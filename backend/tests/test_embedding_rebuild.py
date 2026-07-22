import uuid
from threading import Event, Thread

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.api.dependencies import Identity, UserRole
from app.models import (
    EmbeddingRebuildJob,
    EmbeddingRebuildStatus,
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    Paper,
    Question,
    QuestionEmbedding,
    QuestionQuality,
    QuestionType,
)
from app.services.settings.embedding_rebuilds import (
    cancel_embedding_rebuild,
    cleanup_binding_vectors,
    create_embedding_rebuild,
    recoverable_embedding_rebuild_ids,
    run_embedding_rebuild,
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


def _bindings(session):
    marker = uuid.uuid4().hex[:8]
    purpose = f"question_embedding_{marker}"
    provider = ModelProvider(
        display_name=f"重建测试-{uuid.uuid4().hex[:8]}",
        provider_type="siliconflow",
        api_base_url="https://api.siliconflow.cn/v1",
        api_key_ciphertext=b"ciphertext",
        api_key_mask="****1234",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    session.add(provider)
    session.flush()
    parameters = {
        "dimension": 1024,
        "encoding_format": "float",
        "batch_size": 16,
        "max_concurrency": 4,
        "timeout_seconds": 30,
        "max_attempts": 3,
        "api_path": "/embeddings",
        "max_input_tokens": 8192,
        "batch_token_budget": 32768,
    }
    old = ModelBinding(
        purpose=purpose,
        provider_id=provider.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters={**parameters, "vector_text_version": "question-v1"},
        config_version=1,
        status=ModelBindingStatus.active,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    new = ModelBinding(
        purpose=purpose,
        provider_id=provider.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters={**parameters, "vector_text_version": "question-v1"},
        config_version=2,
        status=ModelBindingStatus.ready,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    session.add_all([old, new])
    session.flush()
    assert old.embedding_version != new.embedding_version
    return old, new


def _questions(session, count=2):
    questions = [
        Question(
            question_type=QuestionType.subjective,
            stem_text=f"向量重建题 {index}",
            content_fingerprint=str(index).ljust(64, "0"),
            quality_status=QuestionQuality.active,
        )
        for index in range(1, count + 1)
    ]
    session.add_all(questions)
    session.flush()
    return questions


def test_activation_without_questions_switches_immediately(sync_session_factory):
    with sync_session_factory() as session:
        old, new = _bindings(session)

        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )

        assert rebuild is None
        assert old.status is ModelBindingStatus.retired
        assert new.status is ModelBindingStatus.active


def test_failed_rebuild_keeps_old_binding_active(sync_session_factory):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        questions = _questions(session)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )

        def fail_one(question):
            if question.id == questions[1].id:
                raise RuntimeError("provider failed")
            return [1.0] + [0.0] * 1023

        run_embedding_rebuild(session, rebuild.id, embed=fail_one)

        assert old.status is ModelBindingStatus.active
        assert new.status is ModelBindingStatus.failed
        assert rebuild.status is EmbeddingRebuildStatus.failed
        assert rebuild.failed_count == 1


def test_successful_rebuild_switches_all_vectors_atomically(sync_session_factory):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        questions = _questions(session, count=3)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )

        run_embedding_rebuild(
            session,
            rebuild.id,
            embed=lambda question: [1.0] + [0.0] * 1023,
        )

        vector_count = session.scalar(
            select(func.count(QuestionEmbedding.id)).where(
                QuestionEmbedding.question_id.in_(
                    [question.id for question in questions]
                ),
                QuestionEmbedding.embedding_version == new.embedding_version,
            )
        )
        assert vector_count == 3
        assert old.status is ModelBindingStatus.retired
        assert new.status is ModelBindingStatus.active
        assert rebuild.status is EmbeddingRebuildStatus.completed
        assert rebuild.processed_count == rebuild.total_count


def test_cancelled_rebuild_removes_only_unactivated_new_vectors(sync_session_factory):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        question = _questions(session, count=1)[0]
        old_vector = QuestionEmbedding(
            question_id=question.id,
            embedding_model=old.model_name,
            embedding_dimension=1024,
            output_dtype="float",
            embedding_version=old.embedding_version,
            content_hash=question.content_fingerprint,
            embedding=[1.0] + [0.0] * 1023,
        )
        new_vector = QuestionEmbedding(
            question_id=question.id,
            embedding_model=new.model_name,
            embedding_dimension=1024,
            output_dtype="float",
            embedding_version=new.embedding_version,
            content_hash=question.content_fingerprint,
            embedding=[0.0, 1.0] + [0.0] * 1022,
        )
        session.add_all([old_vector, new_vector])
        session.flush()
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )

        cancel_embedding_rebuild(session, rebuild.id, actor=ADMIN)
        run_embedding_rebuild(
            session,
            rebuild.id,
            embed=lambda question: [0.0, 1.0] + [0.0] * 1022,
        )

        versions = set(
            session.scalars(
                select(QuestionEmbedding.embedding_version).where(
                    QuestionEmbedding.question_id == question.id
                )
            ).all()
        )
        assert versions == {old.embedding_version}
        assert old.status is ModelBindingStatus.active
        assert new.status is ModelBindingStatus.ready
        assert rebuild.status is EmbeddingRebuildStatus.cancelled


def test_retired_cleanup_never_deletes_active_binding_vectors(sync_session_factory):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        question = _questions(session, count=1)[0]
        session.add(
            QuestionEmbedding(
                question_id=question.id,
                embedding_model=old.model_name,
                embedding_dimension=1024,
                output_dtype="float",
                embedding_version=old.embedding_version,
                content_hash=question.content_fingerprint,
                embedding=[1.0] + [0.0] * 1023,
            )
        )
        session.flush()
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        run_embedding_rebuild(
            session,
            rebuild.id,
            embed=lambda question: [0.0, 1.0] + [0.0] * 1022,
        )

        deleted = cleanup_binding_vectors(session, old.id, actor=ADMIN)
        versions = set(
            session.scalars(
                select(QuestionEmbedding.embedding_version).where(
                    QuestionEmbedding.question_id == question.id
                )
            ).all()
        )

        assert deleted == 1
        assert versions == {new.embedding_version}


def test_retired_cleanup_rejects_nonterminal_frozen_import_reference(
    sync_session_factory,
):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        _questions(session, count=1)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        run_embedding_rebuild(
            session,
            rebuild.id,
            embed=lambda _question: [1.0] + [0.0] * 1023,
        )
        batch = ImportBatch(
            created_by=USER_ID,
            source="local_upload",
            input_payload={},
        )
        paper = Paper(
            paper_title="冻结向量引用",
            source_provider="local_upload",
        )
        session.add_all([batch, paper])
        session.flush()
        session.add(
            ImportJob(
                batch_id=batch.id,
                paper_id=paper.id,
                job_type=ImportJobType.initial_import,
                status=ImportJobStatus.queued,
                stage_inputs={
                    "embedding_binding_snapshot": {"binding_id": str(old.id)}
                },
            )
        )
        session.commit()

        with pytest.raises(BusinessError) as raised:
            cleanup_binding_vectors(session, old.id, actor=ADMIN)

        assert raised.value.code is ErrorCode.RESOURCE_IN_USE


def test_completed_rebuild_is_idempotent_under_duplicate_delivery(sync_session_factory):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        question = _questions(session, count=1)[0]
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        calls = 0

        def embed(_question):
            nonlocal calls
            calls += 1
            return [1.0] + [0.0] * 1023

        run_embedding_rebuild(session, rebuild.id, embed=embed)
        run_embedding_rebuild(session, rebuild.id, embed=embed)

        assert calls == 1
        assert rebuild.status is EmbeddingRebuildStatus.completed
        assert new.status is ModelBindingStatus.active
        assert (
            session.scalar(
                select(func.count(QuestionEmbedding.id)).where(
                    QuestionEmbedding.question_id == question.id,
                    QuestionEmbedding.embedding_version == new.embedding_version,
                )
            )
            == 1
        )


def test_switch_catches_question_created_after_initial_snapshot(sync_session_factory):
    with sync_session_factory() as session:
        _old, new = _bindings(session)
        _questions(session, count=1)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        late_question = None

        def embed(_question):
            nonlocal late_question
            if late_question is None:
                late_question = _questions(session, count=1)[0]
            return [1.0] + [0.0] * 1023

        run_embedding_rebuild(session, rebuild.id, embed=embed)

        assert late_question is not None
        assert rebuild.status is EmbeddingRebuildStatus.completed
        assert rebuild.total_count == 2
        assert (
            session.scalar(
                select(func.count(QuestionEmbedding.id)).where(
                    QuestionEmbedding.embedding_version == new.embedding_version
                )
            )
            == 2
        )


def test_rebuild_batches_with_binding_size_and_concurrency(sync_session_factory):
    with sync_session_factory() as session:
        _old, new = _bindings(session)
        new.parameters = {
            **new.parameters,
            "batch_size": 2,
            "max_concurrency": 2,
        }
        _questions(session, count=5)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        windows = []

        def embed_many(questions, *, cancel_requested, heartbeat):
            windows.append(len(questions))
            assert cancel_requested() is False
            assert heartbeat() is True
            return [[1.0] + [0.0] * 1023 for _question in questions]

        run_embedding_rebuild(session, rebuild.id, embed_many=embed_many)

        assert windows == [4, 1]
        assert rebuild.status is EmbeddingRebuildStatus.completed
        assert rebuild.processed_count == 5


def test_cancel_during_final_catch_up_wins_over_failed_status(sync_session_factory):
    with sync_session_factory() as session:
        old, new = _bindings(session)
        _questions(session, count=1)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        calls = 0

        def embed_many(questions, *, cancel_requested, heartbeat):
            nonlocal calls
            calls += 1
            if calls == 1:
                _questions(session, count=1)
                return [[1.0] + [0.0] * 1023 for _question in questions]
            rebuild.cancel_requested = True
            session.flush()
            raise RuntimeError("cancelled during final catch-up")

        run_embedding_rebuild(session, rebuild.id, embed_many=embed_many)

        assert calls == 2
        assert rebuild.status is EmbeddingRebuildStatus.cancelled
        assert old.status is ModelBindingStatus.active
        assert new.status is ModelBindingStatus.ready
        assert session.scalar(
            select(func.count(QuestionEmbedding.id)).where(
                QuestionEmbedding.embedding_version == new.embedding_version
            )
        ) == 0


def test_duplicate_worker_cannot_cross_commit_advisory_lock(sync_session_factory):
    with sync_session_factory() as session:
        _old, new = _bindings(session)
        _questions(session, count=1)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )
        rebuild_id = rebuild.id

    started = Event()
    release = Event()
    errors = []

    def first_worker():
        try:
            with sync_session_factory() as session:
                run_embedding_rebuild(
                    session,
                    rebuild_id,
                    embed=lambda _question: _blocking_vector(started, release),
                )
        except Exception as exc:  # pragma: no cover - asserted through errors
            errors.append(exc)

    worker = Thread(target=first_worker)
    worker.start()
    assert started.wait(timeout=5)
    try:
        with sync_session_factory() as session:
            duplicate_calls = 0

            def duplicate_embed(_question):
                nonlocal duplicate_calls
                duplicate_calls += 1
                return [1.0] + [0.0] * 1023

            current = run_embedding_rebuild(
                session,
                rebuild_id,
                embed=duplicate_embed,
            )

            assert current.status is EmbeddingRebuildStatus.running
            assert duplicate_calls == 0
    finally:
        release.set()
        worker.join(timeout=5)

    assert not worker.is_alive()
    assert errors == []
    with sync_session_factory() as session:
        completed = session.get(EmbeddingRebuildJob, rebuild_id)
        assert completed.status is EmbeddingRebuildStatus.completed


def test_queued_and_running_rebuilds_are_discoverable_for_recovery(
    sync_session_factory,
):
    with sync_session_factory() as session:
        _old, new = _bindings(session)
        _questions(session, count=1)
        rebuild = create_embedding_rebuild(
            session,
            new.id,
            expected_version=new.config_version,
            actor=ADMIN,
        )

        assert recoverable_embedding_rebuild_ids(session) == [rebuild.id]
        rebuild.status = EmbeddingRebuildStatus.running
        rebuild.processed_count = 1
        rebuild.progress = 1
        session.commit()
        assert recoverable_embedding_rebuild_ids(session) == [rebuild.id]

        run_embedding_rebuild(
            session,
            rebuild.id,
            embed=lambda _question: [1.0] + [0.0] * 1023,
        )

        assert rebuild.status is EmbeddingRebuildStatus.completed
        assert rebuild.processed_count == 1


def _blocking_vector(started: Event, release: Event):
    started.set()
    if not release.wait(timeout=5):
        raise TimeoutError("test worker was not released")
    return [1.0] + [0.0] * 1023


@pytest.mark.asyncio
async def test_admin_rebuild_endpoints_survive_broker_dispatch_failure(
    client,
    db_session,
    monkeypatch,
):
    marker = uuid.uuid4().hex[:8]
    provider = ModelProvider(
        display_name=f"API 重建-{marker}",
        provider_type="siliconflow",
        api_base_url="https://api.siliconflow.cn/v1",
        api_key_ciphertext=b"ciphertext",
        api_key_mask="****1234",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    db_session.add(provider)
    await db_session.flush()
    parameters = {
        "dimension": 1024,
        "encoding_format": "float",
        "vector_text_version": "question-v1",
        "api_path": "/embeddings",
        "max_input_tokens": 8192,
        "batch_token_budget": 32768,
    }
    old = ModelBinding(
        purpose="question_embedding",
        provider_id=provider.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters=parameters,
        config_version=101,
        status=ModelBindingStatus.active,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    new = ModelBinding(
        purpose="question_embedding",
        provider_id=provider.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters=parameters,
        config_version=102,
        status=ModelBindingStatus.ready,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    question = Question(
        question_type=QuestionType.subjective,
        stem_text=f"API 重建题-{marker}",
        content_fingerprint=marker.ljust(64, "0"),
        quality_status=QuestionQuality.active,
    )
    db_session.add_all([old, new, question])
    await db_session.commit()
    calls = []
    def unavailable_dispatch(rebuild_id):
        calls.append(rebuild_id)
        raise RuntimeError("broker unavailable")

    monkeypatch.setattr(
        "app.api.settings.dispatch_embedding_rebuild.delay",
        unavailable_dispatch,
    )

    activated = await client.post(
        f"/api/v1/settings/model-bindings/{new.id}/activate",
        json={"version": new.config_version},
    )
    rebuild_id = activated.json()["rebuild"]["id"]
    status = await client.get(f"/api/v1/settings/embedding-rebuilds/{rebuild_id}")
    bindings = await client.get("/api/v1/settings/model-bindings")
    cancelled = await client.post(
        f"/api/v1/settings/embedding-rebuilds/{rebuild_id}/cancel"
    )

    assert activated.status_code == 202
    assert activated.json()["activated"] is False
    assert status.status_code == 200
    assert status.json()["status"] == "queued"
    assert bindings.status_code == 200
    assert bindings.json()[0]["latest_rebuild"] == status.json()
    assert cancelled.status_code == 200
    assert cancelled.json()["cancel_requested"] is True
    assert calls == [rebuild_id, rebuild_id]
