"""绑定引用、检索租约与向量清理竞争。"""

from __future__ import annotations

import time
import uuid
from datetime import datetime, timedelta, timezone
from threading import Event, Thread

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.api.dependencies import Identity, UserRole
from app.models import (
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    ModelBinding,
    ModelBindingReference,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderRevision,
    ModelPurposeControl,
    Paper,
    Question,
    QuestionEmbedding,
    QuestionQuality,
    QuestionType,
)
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import TEST_DB_SYNC_URL, USER_ID

ADMIN = Identity(user_id=USER_ID, role=UserRole.admin)
pytestmark = pytest.mark.usefixtures("clean_business_tables")


@pytest.fixture
def sync_session_factory(setup_database):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _pid(session) -> int:
    return session.execute(text("SELECT pg_backend_pid()")).scalar_one()


def _wait_for_lock(observer, blocked_pid: int, timeout: float = 5.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        blockers = observer.execute(
            text("SELECT pg_blocking_pids(:pid)"),
            {"pid": blocked_pid},
        ).scalar()
        if blockers:
            return
        time.sleep(0.05)
    raise AssertionError(f"session {blocked_pid} did not wait on a lock")


def _seed_namespace(session, *, vector_count: int = 2):
    from app.services.settings.binding_references import VECTOR_AVAILABLE, utcnow

    provider = ModelProvider(
        display_name=f"ref-{uuid.uuid4().hex[:8]}",
        provider_type="siliconflow",
        api_base_url="https://api.siliconflow.cn/v1",
        api_key_ciphertext=b"ciphertext",
        api_key_mask="****test",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    session.add(provider)
    session.flush()
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=1,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        created_by=USER_ID,
    )
    session.add(revision)
    session.flush()
    current = ModelBinding(
        purpose="question_embedding",
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters={
            "dimension": 1024,
            "encoding_format": "float",
            "vector_text_version": "question-v1",
            "api_path": "/embeddings",
            "max_input_tokens": 8192,
            "batch_token_budget": 32768,
        },
        embedding_version=f"question-v1:binding:{uuid.uuid4()}",
        config_version=2,
        status=ModelBindingStatus.active,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    retired = ModelBinding(
        purpose="question_embedding",
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters=current.parameters,
        embedding_version=f"question-v1:binding:{uuid.uuid4()}",
        config_version=1,
        status=ModelBindingStatus.retired,
        created_by=USER_ID,
        updated_by=USER_ID,
        retired_at=utcnow() - timedelta(days=8),
        vector_storage_state=VECTOR_AVAILABLE,
    )
    session.add_all([current, retired])
    session.flush()
    control = session.get(ModelPurposeControl, "question_embedding")
    control.mode = "managed"
    control.generation = max(int(control.generation), 1)
    control.active_binding_id = current.id
    questions = [
        Question(
            question_type=QuestionType.subjective,
            stem_text=f"引用回收题 {index}",
            content_fingerprint=f"{index:064x}",
            quality_status=QuestionQuality.active,
        )
        for index in range(vector_count)
    ]
    session.add_all(questions)
    session.flush()
    session.add_all(
        [
            QuestionEmbedding(
                question_id=question.id,
                embedding_model=retired.model_name,
                embedding_dimension=1024,
                output_dtype="float",
                embedding_version=retired.embedding_version,
                content_hash=question.content_fingerprint,
                embedding=[1.0] + [0.0] * 1023,
            )
            for question in questions
        ]
    )
    session.flush()
    return current, retired, revision


def _failed_job(session, binding: ModelBinding, revision: ModelProviderRevision) -> ImportJob:
    batch = ImportBatch(
        created_by=USER_ID,
        source="local_upload",
        input_payload={},
    )
    paper = Paper(
        paper_title=f"ref-paper-{uuid.uuid4().hex[:8]}",
        source_provider="local_upload",
    )
    session.add_all([batch, paper])
    session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.failed,
        stage_inputs={
            "embedding_binding_snapshot": {
                "binding_id": str(binding.id),
                "binding_config_version": binding.config_version,
                "provider_revision_id": str(revision.id),
                "provider_revision_version": 1,
                "model_name": binding.model_name,
                "embedding_version": binding.embedding_version,
                "api_path": "/embeddings",
                "max_input_tokens": 8192,
                "batch_token_budget": 32768,
                "batch_size": 16,
                "max_concurrency": 1,
                "timeout_seconds": 60,
                "max_attempts": 3,
            }
        },
    )
    session.add(job)
    session.flush()
    return job


def test_acquire_wins_cleanup_race(sync_session_factory):
    from app.services.settings.binding_references import acquire_reference, begin_cleanup

    factory = sync_session_factory
    t1 = factory()
    t2 = factory()
    observer = factory()
    # Read the PID before the worker owns the connection. Querying this same
    # session while its thread waits on a lock can wait until lock_timeout and
    # make the observer miss the entire blocking interval.
    worker_pid = _pid(t2)
    try:
        _current, retired, revision = _seed_namespace(t1)
        job = _failed_job(t1, retired, revision)
        t1.commit()
        started = Event()
        finished = Event()
        errors: list[BaseException] = []

        def cleanup_worker():
            try:
                t2.execute(text("SET LOCAL lock_timeout = '5s'"))
                started.set()
                begin_cleanup(t2, retired.id, actor=ADMIN)
            except BaseException as exc:  # noqa: BLE001 - capture thread failure
                errors.append(exc)
            finally:
                finished.set()

        t1.execute(
            select(ModelPurposeControl)
            .where(ModelPurposeControl.purpose == "question_embedding")
            .with_for_update()
        )
        acquire_reference(
            t1,
            binding_id=retired.id,
            provider_revision_id=revision.id,
            owner_type="import_job",
            owner_id=job.id,
            execution_token=uuid.uuid4(),
            expires_at=None,
        )
        worker = Thread(target=cleanup_worker)
        worker.start()
        if not started.wait(timeout=5):
            raise AssertionError("cleanup worker did not start")
        _wait_for_lock(observer, worker_pid)
        t1.commit()
        worker.join(timeout=5)
        assert finished.is_set()
        assert errors
        assert isinstance(errors[0], BusinessError)
        assert errors[0].code is ErrorCode.RESOURCE_IN_USE
        remaining = t1.scalar(
            select(func.count()).select_from(QuestionEmbedding).where(
                QuestionEmbedding.embedding_version == retired.embedding_version
            )
        )
        assert remaining > 0
    finally:
        t1.close()
        t2.close()
        observer.close()


def test_cleanup_wins_retry_race(sync_session_factory):
    from app.services.settings.binding_references import acquire_reference, begin_cleanup

    t1 = sync_session_factory()
    t2 = sync_session_factory()
    observer = sync_session_factory()
    worker_pid = _pid(t2)
    try:
        _current, retired, revision = _seed_namespace(t1)
        job = _failed_job(t1, retired, revision)
        t1.commit()
        started = Event()
        finished = Event()
        errors: list[BaseException] = []

        def retry_worker():
            try:
                t2.execute(text("SET LOCAL lock_timeout = '5s'"))
                started.set()
                acquire_reference(
                    t2,
                    binding_id=retired.id,
                    provider_revision_id=revision.id,
                    owner_type="import_job",
                    owner_id=job.id,
                    execution_token=uuid.uuid4(),
                    expires_at=None,
                )
            except BaseException as exc:  # noqa: BLE001
                errors.append(exc)
            finally:
                finished.set()

        begin_cleanup(t1, retired.id, actor=ADMIN)
        worker = Thread(target=retry_worker)
        worker.start()
        if not started.wait(timeout=5):
            raise AssertionError("retry worker did not start")
        _wait_for_lock(observer, worker_pid)
        t1.commit()
        worker.join(timeout=5)
        assert finished.is_set()
        assert errors
        assert isinstance(errors[0], BusinessError)
        assert errors[0].code is ErrorCode.SNAPSHOT_EXPIRED
        t2.rollback()
        remaining_refs = t1.scalar(
            select(func.count()).select_from(ModelBindingReference).where(
                ModelBindingReference.binding_id == retired.id,
                ModelBindingReference.released_at.is_(None),
            )
        )
        assert remaining_refs == 0
    finally:
        t1.close()
        t2.close()
        observer.close()


def test_late_worker_write_after_cancel(sync_session_factory):
    from app.services.settings.binding_references import (
        acquire_reference,
        check_reference,
        release_reference,
        rotate_execution_token,
    )

    session = sync_session_factory()
    try:
        _current, retired, revision = _seed_namespace(session, vector_count=1)
        job = _failed_job(session, retired, revision)
        token1 = uuid.uuid4()
        handle = acquire_reference(
            session,
            binding_id=retired.id,
            provider_revision_id=revision.id,
            owner_type="import_job",
            owner_id=job.id,
            execution_token=token1,
            expires_at=None,
        )
        session.commit()
        token2 = rotate_execution_token(session, handle.id, actor=ADMIN)
        release_reference(session, handle.id, execution_token=token2, reason="cancelled")
        session.commit()
        with pytest.raises(BusinessError) as caught:
            check_reference(session, handle.id, token1)
        assert caught.value.code in {ErrorCode.VERSION_CONFLICT, ErrorCode.RESOURCE_IN_USE}
        assert (
            session.scalar(
                select(func.count()).select_from(QuestionEmbedding).where(
                    QuestionEmbedding.embedding_version == retired.embedding_version
                )
            )
            == 1
        )
    finally:
        session.close()


def test_expired_search_result_is_discarded(sync_session_factory, monkeypatch):
    from app.services.settings import binding_references
    from app.services.settings.binding_references import (
        acquire_reference,
        begin_cleanup,
        check_reference,
        resume_cleanup,
    )

    frozen = {"now": datetime(2026, 1, 1, tzinfo=timezone.utc)}
    monkeypatch.setattr(binding_references, "utcnow", lambda: frozen["now"])
    session = sync_session_factory()
    try:
        _current, retired, revision = _seed_namespace(session, vector_count=1)
        handle = acquire_reference(
            session,
            binding_id=retired.id,
            provider_revision_id=revision.id,
            owner_type="search",
            owner_id=uuid.uuid4(),
            execution_token=uuid.uuid4(),
            expires_at=frozen["now"] + timedelta(seconds=60),
        )
        session.commit()
        frozen["now"] = frozen["now"] + timedelta(seconds=61)
        with pytest.raises(BusinessError):
            check_reference(session, handle.id, handle.execution_token)
        begin_cleanup(session, retired.id, actor=ADMIN)
        session.commit()
        resume_cleanup(session, retired.id, actor=ADMIN)
        session.commit()
        remaining = session.scalar(
            select(func.count()).select_from(QuestionEmbedding).where(
                QuestionEmbedding.embedding_version == retired.embedding_version
            )
        )
        assert remaining == 0
    finally:
        session.close()


def test_cleanup_resumes_after_partial_delete(sync_session_factory, monkeypatch):
    from app.services.settings.binding_references import begin_cleanup, resume_cleanup

    session = sync_session_factory()
    try:
        _current, retired, _revision = _seed_namespace(session, vector_count=25)
        session.commit()
        monkeypatch.setattr(
            "app.services.settings.binding_references.CLEANUP_BATCH_SIZE",
            10,
        )
        calls = {"count": 0}
        original = session.execute

        def crashing_execute(*args, **kwargs):
            result = original(*args, **kwargs)
            statement = str(args[0]) if args else ""
            if "question_embeddings" in statement.lower() and "delete" in statement.lower():
                calls["count"] += 1
                if calls["count"] == 1:
                    raise RuntimeError("injected cleanup crash")
            return result

        begin_cleanup(session, retired.id, actor=ADMIN)
        session.commit()
        monkeypatch.setattr(session, "execute", crashing_execute)
        with pytest.raises(RuntimeError, match="injected cleanup crash"):
            resume_cleanup(session, retired.id, actor=ADMIN)
        session.rollback()
        monkeypatch.undo()
        deleted = resume_cleanup(session, retired.id, actor=ADMIN)
        session.commit()
        remaining = session.scalar(
            select(func.count()).select_from(QuestionEmbedding).where(
                QuestionEmbedding.embedding_version == retired.embedding_version
            )
        )
        assert remaining == 0
        assert deleted >= 0
        again = resume_cleanup(session, retired.id, actor=ADMIN)
        session.commit()
        assert again == 0
    finally:
        session.close()
