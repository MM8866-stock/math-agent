import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Event

from cryptography.fernet import Fernet
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.config import settings
from app.services.secrets import encrypt_secret

from app.models import (
    EmbeddingRefreshFailure,
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderRevision,
    ModelPurposeControl,
    Paper,
    Question,
    QuestionCandidate,
    QuestionEmbedding,
    QuestionQuality,
    QuestionType,
)
from app.clients.embedding import EmbeddingError
from app.services.questions.embeddings import (
    EMBEDDING_NAMESPACE_QUARANTINED,
    EmbeddingBindingSnapshot,
    EmbeddingRepositoryError,
    candidate_embedding_refresh_scope,
    question_embedding_refresh_scope,
    record_embedding_refresh_failure,
    refresh_candidate_embedding,
    refresh_question_embedding,
    stale_embedding_ids,
)
from app.tasks import question_embedding_tasks as task_module
from tests.conftest import TEST_DB_SYNC_URL, USER_ID


pytestmark = pytest.mark.usefixtures("clean_business_tables")


@pytest.fixture
def sync_session_factory(setup_database):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def test_question_refresh_keeps_binding_provider_revision_and_is_idempotent(
    sync_session_factory,
):
    with sync_session_factory() as session:
        provider, first_revision, binding = _runtime(session)
        question = _question(session, "等待重新向量化的正式题")
        provider.version = 2
        provider.api_base_url = "https://replacement.example/v1"
        provider.api_key_ciphertext = b"replacement-ciphertext"
        second_revision = _revision(session, provider, version=2)
        session.commit()
        seen_revisions = []

        def embed(text, snapshot):
            seen_revisions.append(snapshot.provider_revision_id)
            assert "等待重新向量化" in text
            assert snapshot.embedding_version == binding.embedding_version
            return [1.0] + [0.0] * 1023

        assert refresh_question_embedding(session, question.id, embed=embed) is True
        assert refresh_question_embedding(session, question.id, embed=embed) is False

        stored = session.scalar(
            select(QuestionEmbedding).where(
                QuestionEmbedding.question_id == question.id
            )
        )
        assert seen_revisions == [first_revision.id]
        assert first_revision.id != second_revision.id
        assert stored.embedding_version == binding.embedding_version


def test_candidate_refresh_keeps_frozen_provider_revision(sync_session_factory):
    with sync_session_factory() as session:
        provider, first_revision, binding = _runtime(session)
        snapshot = EmbeddingBindingSnapshot.from_models(binding, first_revision)
        candidate = _candidate(session, snapshot)
        provider.version = 2
        provider.api_base_url = "https://replacement.example/v1"
        provider.api_key_ciphertext = b"replacement-ciphertext"
        _revision(session, provider, version=2)
        session.commit()

        def embed(_text, frozen_snapshot):
            assert frozen_snapshot.provider_revision_id == first_revision.id
            assert frozen_snapshot.provider_revision_version == 1
            return [1.0] + [0.0] * 1023

        assert refresh_candidate_embedding(session, candidate.id, embed=embed) is True

        stored = session.scalar(
            select(QuestionEmbedding).where(
                QuestionEmbedding.candidate_id == candidate.id
            )
        )
        assert stored.embedding_version == snapshot.embedding_version
        assert candidate.embedding_status == "succeeded"


@pytest.mark.parametrize("owner", ["question", "candidate"])
def test_refresh_releases_all_database_locks_before_remote_embed(sync_session_factory, owner):
    """A slow provider must not prevent edits, cleanup admission or switching."""
    with sync_session_factory() as session:
        _, revision, binding = _runtime(session)
        if owner == "question":
            entity = _question(session, "向量请求期间允许编辑")
            refresh = refresh_question_embedding
        else:
            entity = _candidate(session, EmbeddingBindingSnapshot.from_models(binding, revision))
            refresh = refresh_candidate_embedding
        session.commit()
        owner_type, owner_id = type(entity), entity.id

        def embed(_text, _snapshot):
            assert not session.in_transaction(), "remote HTTP still holds a transaction"
            with sync_session_factory() as probe:
                assert probe.scalar(select(ModelPurposeControl).where(
                    ModelPurposeControl.purpose == "question_embedding",
                ).with_for_update(nowait=True)) is not None
                assert probe.scalar(select(ModelBinding).where(
                    ModelBinding.id == binding.id,
                ).with_for_update(nowait=True)) is not None
                assert probe.scalar(select(owner_type).where(
                    owner_type.id == owner_id,
                ).with_for_update(nowait=True)) is not None
            return [1.0] + [0.0] * 1023

        assert refresh(session, owner_id, embed=embed) is True


@pytest.mark.parametrize("owner", ["question", "candidate"])
def test_refresh_rejects_changed_content_after_remote_embed(sync_session_factory, owner):
    with sync_session_factory() as session:
        _, revision, binding = _runtime(session)
        if owner == "question":
            entity = _question(session, "调用前旧内容")
            refresh = refresh_question_embedding
        else:
            entity = _candidate(session, EmbeddingBindingSnapshot.from_models(binding, revision))
            refresh = refresh_candidate_embedding
        session.commit()
        owner_type, owner_id = type(entity), entity.id

        def embed(_text, _snapshot):
            with sync_session_factory() as writer:
                changed = writer.scalar(select(owner_type).where(
                    owner_type.id == owner_id,
                ).with_for_update(nowait=True))
                changed.stem_text = "HTTP 在途期间提交的新内容"
                changed.content_fingerprint = "c" * 64
                writer.commit()
            return [1.0] + [0.0] * 1023

        with pytest.raises(EmbeddingRepositoryError) as caught:
            refresh(session, owner_id, embed=embed)
        assert caught.value.code == "EMBEDDING_REFRESH_STALE"
        session.rollback()
        session.expire_all()
        assert session.scalar(select(QuestionEmbedding.id)) is None
        assert session.get(owner_type, owner_id).stem_text == "HTTP 在途期间提交的新内容"


def test_dispatch_reloads_question_with_binding_pinned_revision_after_scope_preflight(
    sync_session_factory,
    monkeypatch,
):
    with sync_session_factory() as session:
        provider, first_revision, binding = _runtime(session)
        question = _question(session, "预读时的旧题干")
        session.commit()
        provider_id = provider.id
        question_id = question.id

    updated_revision_id = None

    def scope_loader(session, entity_id):
        nonlocal updated_revision_id
        scope = question_embedding_refresh_scope(session, entity_id)
        with sync_session_factory() as writer:
            saved_question = writer.get(Question, question_id)
            saved_provider = writer.get(ModelProvider, provider_id)
            saved_question.stem_text = "并发提交后的新题干"
            saved_question.content_fingerprint = "b" * 64
            saved_provider.version = 2
            saved_provider.api_base_url = "https://replacement.example/v1"
            saved_provider.api_key_ciphertext = b"replacement-ciphertext"
            revision = _revision(writer, saved_provider, version=2)
            writer.commit()
            updated_revision_id = revision.id
        return scope

    seen = []

    def refresh(session, entity_id):
        return refresh_question_embedding(
            session,
            entity_id,
            embed=lambda text, snapshot: (
                seen.append((text, snapshot.provider_revision_id))
                or [1.0]
                + [0.0] * 1023
            ),
        )

    monkeypatch.setattr(task_module, "SyncSessionLocal", sync_session_factory)
    result = task_module._dispatch_embedding_refresh(
        raw_id=str(question_id),
        owner="question",
        scope_loader=scope_loader,
        refresh=refresh,
    )

    assert result["status"] == "succeeded"
    assert len(seen) == 1
    assert "并发提交后的新题干" in seen[0][0]
    assert seen[0][1] == binding.provider_revision_id == first_revision.id
    assert seen[0][1] != updated_revision_id


def test_dispatch_persists_terminal_failure_for_the_pinned_refresh_scope(
    sync_session_factory,
    monkeypatch,
):
    with sync_session_factory() as session:
        provider, first_revision, binding = _runtime(session)
        question = _question(session, "确定性失败前的旧题干")
        session.commit()
        provider_id = provider.id
        question_id = question.id

    updated_revision_id = None

    def scope_loader(session, entity_id):
        nonlocal updated_revision_id
        scope = question_embedding_refresh_scope(session, entity_id)
        with sync_session_factory() as writer:
            saved_question = writer.get(Question, question_id)
            saved_provider = writer.get(ModelProvider, provider_id)
            saved_question.stem_text = "确定性失败时的新题干"
            saved_question.content_fingerprint = "c" * 64
            saved_provider.version = 2
            saved_provider.api_base_url = "https://replacement.example/v1"
            saved_provider.api_key_ciphertext = b"replacement-ciphertext"
            revision = _revision(writer, saved_provider, version=2)
            writer.commit()
            updated_revision_id = revision.id
        return scope

    def refresh(session, entity_id):
        return refresh_question_embedding(
            session,
            entity_id,
            embed=lambda _text, _snapshot: (_ for _ in ()).throw(
                EmbeddingError(
                    "embedding input is too long",
                    retryable=False,
                    code="EMBEDDING_INPUT_TOO_LONG",
                )
            ),
        )

    monkeypatch.setattr(task_module, "SyncSessionLocal", sync_session_factory)
    result = task_module._dispatch_embedding_refresh(
        raw_id=str(question_id),
        owner="question",
        scope_loader=scope_loader,
        refresh=refresh,
    )

    assert result["status"] == "failed"
    assert result["error"]["persisted"] is True
    with sync_session_factory() as session:
        failure = session.scalar(
            select(EmbeddingRefreshFailure).where(
                EmbeddingRefreshFailure.question_id == question_id,
                EmbeddingRefreshFailure.resolved_at.is_(None),
            )
        )
        assert failure.content_fingerprint == "c" * 64
        assert failure.provider_revision_id == binding.provider_revision_id == first_revision.id
        assert failure.provider_revision_id != updated_revision_id
        assert stale_embedding_ids(session) == ([], [])


def test_concurrent_failure_is_resolved_by_refresh_success(
    sync_session_factory,
):
    with sync_session_factory() as session:
        _provider, _revision_row, _binding = _runtime(session)
        question = _question(session, "成功与失败并发竞态题")
        session.commit()
        question_id = question.id

    success_started = Event()
    failure_started = Event()
    release_success = Event()

    def run_success():
        with sync_session_factory() as session:
            return refresh_question_embedding(
                session,
                question_id,
                embed=lambda _text, _snapshot: (
                    success_started.set()
                    or (release_success.wait(5) and [1.0] + [0.0] * 1023)
                ),
            )

    def run_failure():
        with sync_session_factory() as session:
            scope = question_embedding_refresh_scope(session, question_id)
            assert scope is not None
            failure_started.set()
            return record_embedding_refresh_failure(
                session,
                scope,
                error_code="EMBEDDING_INPUT_TOO_LONG",
                error_detail="stale failure after concurrent success",
            )

    with ThreadPoolExecutor(max_workers=2) as executor:
        success_future = executor.submit(run_success)
        assert success_started.wait(5)
        failure_future = executor.submit(run_failure)
        assert failure_started.wait(5)
        # HTTP is intentionally outside every database lock. The terminal
        # failure may commit first, but the successful P2 transaction must
        # resolve that exact scope before it commits its vector.
        assert failure_future.result(timeout=5) is not None
        release_success.set()
        assert success_future.result(timeout=5) is True

    with sync_session_factory() as session:
        unresolved = session.scalar(
            select(EmbeddingRefreshFailure).where(
                EmbeddingRefreshFailure.question_id == question_id,
                EmbeddingRefreshFailure.resolved_at.is_(None),
            )
        )
        assert unresolved is None


def test_binding_rows_are_not_locked_during_remote_embed(
    sync_session_factory,
    monkeypatch,
):
    monkeypatch.setattr(
        settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode()
    )
    with sync_session_factory() as session:
        provider, revision, binding = _runtime(session)
        # 只更新 revision 密文：解析凭据读的是 revision；改 provider 会触发
        # 乐观锁 version 自增，导致快照找不到匹配版本的 revision。
        revision.api_key_ciphertext = encrypt_secret("embedding-test-key")
        question = _question(session, "外部调用期间不应持有配置行锁")
        session.commit()
        question_id = question.id
        binding_id = binding.id
        provider_id = provider.id
        revision_id = revision.id

    embed_started = Event()
    probe_finished = Event()

    class BlockingEmbeddingClient:
        def __init__(self, *, config, gateway):
            assert config.api_key == "embedding-test-key"

        async def embed(self, _texts):
            embed_started.set()
            assert probe_finished.wait(5)
            return [[1.0] + [0.0] * 1023]

    monkeypatch.setattr(task_module, "SyncSessionLocal", sync_session_factory)
    monkeypatch.setattr(task_module, "EmbeddingClient", BlockingEmbeddingClient)
    monkeypatch.setattr(task_module, "get_model_http_gateway", lambda: object())

    def run_refresh():
        with sync_session_factory() as session:
            return refresh_question_embedding(
                session,
                question_id,
                embed=lambda text, snapshot: task_module._embed(
                    session, text, snapshot
                ),
            )

    with ThreadPoolExecutor(max_workers=1) as executor:
        refresh_future = executor.submit(run_refresh)
        if not embed_started.wait(5):
            # 未到达 embed 说明线程内更早抛错；result() 把真实异常浮出。
            refresh_future.result(timeout=1)
            pytest.fail("remote embed was never reached")
        # 外部调用挂起期间，binding/provider/revision 三行都必须能被
        # 其他事务 NOWAIT 锁定；若解析仍在外层事务持锁，这里会抛错。
        with sync_session_factory() as probe:
            for row_model, row_id in (
                (ModelBinding, binding_id),
                (ModelProvider, provider_id),
                (ModelProviderRevision, revision_id),
            ):
                locked = probe.scalar(
                    select(row_model)
                    .where(row_model.id == row_id)
                    .with_for_update(nowait=True)
                )
                assert locked is not None
            probe.rollback()
        probe_finished.set()
        assert refresh_future.result(timeout=5) is True

    with sync_session_factory() as session:
        stored = session.scalar(
            select(QuestionEmbedding).where(
                QuestionEmbedding.question_id == question_id
            )
        )
        assert stored is not None


def test_question_refresh_rechecks_namespace_after_remote_embed(
    sync_session_factory,
):
    with sync_session_factory() as session:
        _provider, _revision_row, binding = _runtime(session)
        question = _question(session, "远程调用期间被隔离的正式题")
        session.commit()
        question_id = question.id
        binding_id = binding.id

    embed_started = Event()
    release_embed = Event()

    def run_refresh():
        with sync_session_factory() as session:
            return refresh_question_embedding(
                session,
                question_id,
                embed=lambda _text, _snapshot: (
                    embed_started.set()
                    or (release_embed.wait(5) and [1.0] + [0.0] * 1023)
                ),
            )

    with ThreadPoolExecutor(max_workers=1) as executor:
        refresh_future = executor.submit(run_refresh)
        assert embed_started.wait(5)
        with sync_session_factory() as quarantine_session:
            locked_binding = quarantine_session.get(ModelBinding, binding_id)
            locked_binding.embedding_namespace_state = "quarantined"
            quarantine_session.commit()
        release_embed.set()
        with pytest.raises(EmbeddingRepositoryError) as caught:
            refresh_future.result(timeout=5)

    assert caught.value.code == EMBEDDING_NAMESPACE_QUARANTINED
    with sync_session_factory() as session:
        assert session.scalar(select(QuestionEmbedding.id)) is None


def test_reconciliation_finds_missing_formal_and_stale_candidate(
    sync_session_factory,
):
    with sync_session_factory() as session:
        _provider, revision, binding = _runtime(session)
        question = _question(session, "缺失向量的正式题")
        candidate = _candidate(
            session,
            EmbeddingBindingSnapshot.from_models(binding, revision),
        )
        session.commit()

        question_ids, candidate_ids = stale_embedding_ids(session)

        assert question_ids == [question.id]
        assert candidate_ids == [candidate.id]


def test_terminal_failures_suppress_only_the_matching_refresh_scope(
    sync_session_factory,
):
    with sync_session_factory() as session:
        provider, revision, binding = _runtime(session)
        question = _question(session, "确定性失败的正式题")
        candidate = _candidate(
            session,
            EmbeddingBindingSnapshot.from_models(binding, revision),
        )
        session.commit()
        question_scope = question_embedding_refresh_scope(session, question.id)
        candidate_scope = candidate_embedding_refresh_scope(session, candidate.id)
        assert question_scope is not None
        assert candidate_scope is not None

        record_embedding_refresh_failure(
            session,
            question_scope,
            error_code="EMBEDDING_INPUT_TOO_LONG",
            error_detail="question input is too long",
        )
        record_embedding_refresh_failure(
            session,
            candidate_scope,
            error_code="EMBEDDING_INPUT_TOO_LONG",
            error_detail="candidate input is too long",
        )

        assert stale_embedding_ids(session) == ([], [])

        question.content_fingerprint = "b" * 64
        candidate.content_fingerprint = "c" * 64
        session.commit()

        assert stale_embedding_ids(session) == ([question.id], [candidate.id])

        question.content_fingerprint = question_scope.content_fingerprint
        session.commit()
        provider.version = 2
        _revision(session, provider, version=2)
        session.commit()

        assert stale_embedding_ids(session) == ([], [candidate.id])


def test_success_resolves_terminal_failure_and_repeated_failure_upserts(
    sync_session_factory,
):
    with sync_session_factory() as session:
        _provider, _revision_row, _binding = _runtime(session)
        question = _question(session, "可手动恢复的正式题")
        session.commit()
        scope = question_embedding_refresh_scope(session, question.id)
        assert scope is not None

        first = record_embedding_refresh_failure(
            session,
            scope,
            error_code="EMBEDDING_RESPONSE_INVALID",
            error_detail="first failure",
        )
        second = record_embedding_refresh_failure(
            session,
            scope,
            error_code="EMBEDDING_RESPONSE_INVALID",
            error_detail="latest failure",
        )

        assert first.id == second.id
        unresolved = list(
            session.scalars(
                select(EmbeddingRefreshFailure).where(
                    EmbeddingRefreshFailure.question_id == question.id,
                    EmbeddingRefreshFailure.resolved_at.is_(None),
                )
            ).all()
        )
        assert len(unresolved) == 1
        assert unresolved[0].error_detail == "latest failure"

        assert refresh_question_embedding(
            session,
            question.id,
            embed=lambda _text, _snapshot: [1.0] + [0.0] * 1023,
        )
        session.refresh(unresolved[0])
        assert unresolved[0].resolved_at is not None


def test_quarantined_namespace_blocks_refresh_and_reconciliation(
    sync_session_factory,
):
    with sync_session_factory() as session:
        _provider, revision, binding = _runtime(session)
        question = _question(session, "隔离中的正式题")
        candidate = _candidate(
            session,
            EmbeddingBindingSnapshot.from_models(binding, revision),
        )
        binding.embedding_namespace_state = "quarantined"
        session.commit()

        assert stale_embedding_ids(session) == ([], [])
        with pytest.raises(EmbeddingRepositoryError) as question_error:
            refresh_question_embedding(
                session,
                question.id,
                embed=lambda *_args: pytest.fail("quarantined namespace was written"),
            )
        assert question_error.value.code == EMBEDDING_NAMESPACE_QUARANTINED
        session.rollback()

        with pytest.raises(EmbeddingRepositoryError) as candidate_error:
            refresh_candidate_embedding(
                session,
                candidate.id,
                embed=lambda *_args: pytest.fail("quarantined namespace was written"),
            )
        assert candidate_error.value.code == EMBEDDING_NAMESPACE_QUARANTINED


def test_quarantined_active_keeps_trusted_frozen_candidate_reconciliation(
    sync_session_factory,
):
    with sync_session_factory() as session:
        provider, revision, old_binding = _runtime(session)
        old_snapshot = EmbeddingBindingSnapshot.from_models(old_binding, revision)
        candidate = _candidate(session, old_snapshot)
        old_binding.status = ModelBindingStatus.retired
        old_binding.is_enabled = False
        quarantined = ModelBinding(
            purpose="question_embedding",
            provider_id=provider.id,
            provider_revision_id=revision.id,
            model_name=old_binding.model_name,
            parameters=dict(old_binding.parameters),
            embedding_version=f"question-v1:binding:{uuid.uuid4()}",
            embedding_namespace_state="quarantined",
            config_version=2,
            status=ModelBindingStatus.active,
            is_enabled=True,
            created_by=USER_ID,
            updated_by=USER_ID,
        )
        session.add(quarantined)
        control = session.get(ModelPurposeControl, "question_embedding")
        if control is not None:
            control.active_binding_id = quarantined.id
        session.commit()

        assert stale_embedding_ids(session) == ([], [candidate.id])


def _runtime(session):
    provider = ModelProvider(
        display_name=f"refresh-provider-{uuid.uuid4()}",
        provider_type="siliconflow",
        api_base_url="https://api.siliconflow.cn/v1",
        api_key_ciphertext=b"first-ciphertext",
        api_key_mask="****first",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    session.add(provider)
    session.flush()
    revision = _revision(session, provider, version=1)
    binding = ModelBinding(
        purpose="question_embedding",
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters={
            "dimension": 1024,
            "encoding_format": "float",
            "batch_size": 2,
            "max_concurrency": 1,
            "timeout_seconds": 12,
            "max_attempts": 2,
            "max_input_tokens": 8192,
            "batch_token_budget": 16384,
            "vector_text_version": "question-v1",
            "api_path": "/embeddings",
        },
        embedding_version=f"question-v1:binding:{uuid.uuid4()}",
        config_version=1,
        status=ModelBindingStatus.active,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    session.add(binding)
    session.flush()
    control = session.get(ModelPurposeControl, "question_embedding")
    if control is not None:
        control.mode = "managed"
        control.generation = max(int(control.generation), 1)
        control.active_binding_id = binding.id
    return provider, revision, binding


def _revision(session, provider, *, version):
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=version,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        created_by=USER_ID,
    )
    session.add(revision)
    session.flush()
    return revision


def _question(session, stem_text):
    question = Question(
        question_type=QuestionType.subjective,
        stem_text=stem_text,
        content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
        quality_status=QuestionQuality.active,
    )
    session.add(question)
    session.flush()
    return question


def _candidate(session, snapshot):
    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(paper_title="单题向量补偿", source_provider="local_upload")
    session.add_all([batch, paper])
    session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded,
        stage_inputs={"embedding_binding_snapshot": snapshot.to_stage_state()},
    )
    session.add(job)
    session.flush()
    candidate = QuestionCandidate(
        import_job_id=job.id,
        source_order=1,
        question_type=QuestionType.subjective,
        stem_text="等待重新向量化的候选题",
        content_fingerprint=uuid.uuid4().hex.ljust(64, "0"),
        embedding_status="stale",
    )
    session.add(candidate)
    session.flush()
    return candidate
