from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import asyncio
import threading
from types import SimpleNamespace
import uuid

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.models import (
    AuditEvent,
    ImportBatch,
    ImportJob,
    ImportJobStage,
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
    QuestionType,
)
from app.config import settings
import app.services.imports.stages.embed as embedding_stage
from app.services.imports.stages.embed import (
    _cancel_requested,
    _claim,
    _publish,
    renew_embedding_lease,
    run_embedding,
)
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.questions.embedding_text import build_embedding_text
from app.clients.embedding import EmbeddingClient, EmbeddingError
from app.services.questions.embeddings import (
    EMBEDDING_NAMESPACE_QUARANTINED,
    EmbeddingBindingSnapshot,
    EmbeddingRepositoryError,
    find_similar_questions_for_candidate,
    find_similar_questions,
    resolve_embedding_binding,
    upsert_candidate_embeddings,
)
from app.services.secrets import encrypt_secret
from tests.conftest import TEST_DB_SYNC_URL


USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
VECTOR = [1.0] * 1024
TEST_SECRET_KEY = Fernet.generate_key().decode("ascii")


@pytest.fixture
def sync_session_factory(setup_database):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        _truncate_embedding_test_data(engine)
        yield factory
    finally:
        _truncate_embedding_test_data(engine)
        engine.dispose()


@pytest.fixture(autouse=True)
def model_secret_key(monkeypatch):
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", TEST_SECRET_KEY)


def test_embedding_text_keeps_only_normalized_question_content():
    text = build_embedding_text(
        {
            "question_type": "choice",
            "stem": "1. 求 $ x + 1 $ 的值\n答案：B\n解析：忽略",
            "options": ["A. 1", "B. 2"],
            "formulas": [" x + 1 "],
            "answer": "B",
            "solution": "忽略",
            "source": "试卷甲",
            "difficulty": "hard",
            "topics": ["函数"],
        }
    )

    assert text == "\n".join(
        [
            "type: choice",
            "stem: 求 $x+1$ 的值",
            "option: 1",
            "option: 2",
            "formula: x+1",
        ]
    )
    assert "答案" not in text
    assert "试卷甲" not in text
    assert "函数" not in text


def test_legacy_binding_parameters_use_public_schema_defaults(sync_session_factory):
    with sync_session_factory() as session:
        _job, _candidates, snapshot = _seed_job(session, candidate_count=1)
        binding = session.get(ModelBinding, snapshot.binding_id)
        binding.parameters = {
            "dimension": 1024,
            "encoding_format": "float",
            "vector_text_version": "question-v1",
        }
        session.commit()
        session.refresh(binding)
        revision = session.scalar(
            select(ModelProviderRevision).where(
                ModelProviderRevision.provider_id == binding.provider_id,
                ModelProviderRevision.provider_version == 1,
            )
        )

        restored = EmbeddingBindingSnapshot.from_models(binding, revision)

        assert restored.max_input_tokens == 8192
        assert restored.batch_token_budget == 16384
        assert restored.api_path == "/embeddings"


def test_resolve_rejects_revision_owned_by_another_provider(sync_session_factory):
    with sync_session_factory() as session:
        _job, _candidates, snapshot = _seed_job(session, candidate_count=1)
        other_provider = ModelProvider(
            display_name=f"other-provider-{uuid.uuid4()}",
            provider_type="siliconflow",
            api_base_url="https://other.example/v1",
            api_key_ciphertext=encrypt_secret("other-key"),
            api_key_mask="***-key",
            is_enabled=True,
            version=1,
            created_by=USER_ID,
            updated_by=USER_ID,
        )
        session.add(other_provider)
        session.flush()
        other_revision = ModelProviderRevision(
            provider_id=other_provider.id,
            provider_version=1,
            provider_type=other_provider.provider_type,
            api_base_url=other_provider.api_base_url,
            api_key_ciphertext=other_provider.api_key_ciphertext,
            api_key_mask=other_provider.api_key_mask,
            created_by=USER_ID,
        )
        session.add(other_revision)
        session.commit()
        invalid_snapshot = {
            **snapshot.to_stage_state(),
            "provider_revision_id": str(other_revision.id),
        }

        with pytest.raises(EmbeddingRepositoryError) as caught:
            resolve_embedding_binding(session, saved_snapshot=invalid_snapshot)

        assert caught.value.code == "EMBEDDING_PROVIDER_REVISION_UNAVAILABLE"


def test_a4_snapshot_accepts_registered_none_auth_and_rejects_revocation(sync_session_factory, monkeypatch):
    monkeypatch.setattr(settings, "MATH_AGENT_INTRANET_ALLOWLIST", [{
        "target_id": "local-ollama", "scheme": "http", "hostname": "127.0.0.1",
        "port": 11434, "base_path": "/v1", "allowed_operations": ["embedding"],
        "resolver": "system", "allowed_addresses": ["127.0.0.1"], "auth_mode": "none",
    }])
    with sync_session_factory() as session:
        _job, _candidates, snapshot = _seed_job(session, candidate_count=1)
        revision = session.get(ModelProviderRevision, snapshot.provider_revision_id)
        revision.api_base_url = "target://local-ollama"
        revision.api_key_ciphertext = encrypt_secret("")
        revision.api_key_mask = ""
        session.commit()
        resolved = resolve_embedding_binding(session, saved_snapshot=snapshot.to_stage_state())
        assert resolved.client_config.api_key == ""
        assert resolved.client_config.api_url == "target://local-ollama"
        monkeypatch.setattr(settings, "MATH_AGENT_INTRANET_ALLOWLIST", [])
        with pytest.raises(EmbeddingRepositoryError) as caught:
            resolve_embedding_binding(session, saved_snapshot=snapshot.to_stage_state())
        assert caught.value.retryable is False


def test_resolve_locks_provider_before_revision(sync_session_factory):
    with sync_session_factory() as setup_session:
        _job, _candidates, snapshot = _seed_job(setup_session, candidate_count=1)
        binding = setup_session.get(ModelBinding, snapshot.binding_id)
        provider_id = binding.provider_id
        revision_id = snapshot.provider_revision_id

    started = threading.Event()

    def resolve_in_worker():
        with sync_session_factory() as worker_session:
            started.set()
            return resolve_embedding_binding(
                worker_session,
                saved_snapshot=snapshot.to_stage_state(),
            )

    with sync_session_factory() as blocker:
        blocker.get(ModelProvider, provider_id, with_for_update=True)
        with ThreadPoolExecutor(max_workers=1) as executor:
            future = executor.submit(resolve_in_worker)
            assert started.wait(timeout=2)
            threading.Event().wait(0.1)
            assert not future.done()
            blocker.execute(text("SET LOCAL lock_timeout = '1s'"))
            revision = blocker.get(
                ModelProviderRevision,
                revision_id,
                with_for_update=True,
            )
            assert revision is not None
            blocker.rollback()
            resolved = future.result(timeout=5)

    assert resolved.snapshot.provider_revision_id == revision_id


def test_candidate_embeddings_are_idempotent_per_candidate_and_version(sync_session_factory):
    with sync_session_factory() as session:
        _job, candidates, snapshot = _seed_job(session, candidate_count=1)

        upsert_candidate_embeddings(session, candidates, [VECTOR], snapshot)
        upsert_candidate_embeddings(session, candidates, [VECTOR], snapshot)
        session.commit()

        rows = session.scalars(select(QuestionEmbedding)).all()
        assert len(rows) == 1
        assert rows[0].candidate_id == candidates[0].id
        assert rows[0].question_id is None
        assert rows[0].embedding_version == snapshot.embedding_version


def test_top_twenty_uses_formal_owner_active_version_and_stable_limit(sync_session_factory):
    with sync_session_factory() as session:
        _job, candidates, snapshot = _seed_job(session, candidate_count=1)
        upsert_candidate_embeddings(session, candidates, [VECTOR], snapshot)
        legacy = _add_question_embedding(session, embedding_version="legacy-v1")
        current = [
            _add_question_embedding(session, embedding_version=snapshot.embedding_version)
            for _ in range(21)
        ]
        session.commit()

        matches = find_similar_questions_for_candidate(
            session,
            candidates[0].id,
            VECTOR,
            limit=99,
        )

        assert len(matches) == 20
        assert {match.question_id for match in matches} <= {item.id for item in current}
        assert legacy.id not in {match.question_id for match in matches}
        assert all(match.embedding_version == snapshot.embedding_version for match in matches)
        assert [match.distance for match in matches] == sorted(
            match.distance for match in matches
        )
        assert [match.question_id for match in matches] == sorted(
            match.question_id for match in matches
        )


def test_top_twenty_falls_back_to_exact_search_after_ann_filtering(
    sync_session_factory,
):
    query_vector = [1.0, *([0.0] * 1023)]
    with sync_session_factory() as session:
        _job, _candidates, snapshot = _seed_job(session, candidate_count=1)
        for _ in range(80):
            _add_question_embedding_with_vector(
                session,
                embedding_version="nearer-legacy-version",
                vector=query_vector,
            )
        expected_questions = [
            _add_question_embedding_with_vector(
                session,
                embedding_version=snapshot.embedding_version,
                vector=[1.0, float(index + 1) / 100, *([0.0] * 1022)],
            )
            for index in range(20)
        ]
        session.commit()
        session.execute(text("ANALYZE question_embeddings"))
        session.execute(text("SET LOCAL enable_seqscan = off"))
        session.execute(text("SET LOCAL hnsw.ef_search = 1"))
        session.execute(text("SET LOCAL hnsw.max_scan_tuples = 1"))

        matches = find_similar_questions(
            session,
            query_vector,
            embedding_version=snapshot.embedding_version,
            limit=20,
        )

        assert [match.question_id for match in matches] == [
            question.id for question in expected_questions
        ]
        assert [match.distance for match in matches] == sorted(
            match.distance for match in matches
        )


def test_top_twenty_reruns_exact_search_when_strict_ann_is_short():
    expected_id = uuid.uuid4()
    exact_id = uuid.uuid4()

    class Result:
        def __init__(self, rows):
            self.rows = rows

        def all(self):
            return self.rows

    class StrictAnnSession:
        def __init__(self):
            self.statements = []
            self.searches = 0
            self.fallback_transaction = SimpleNamespace(rolled_back=False)

        def begin_nested(self):
            self.fallback_transaction.rollback = lambda: setattr(
                self.fallback_transaction,
                "rolled_back",
                True,
            )
            return self.fallback_transaction

        def scalar(self, _statement):
            return SimpleNamespace(embedding_namespace_state="trusted")

        def execute(self, statement):
            self.statements.append(str(statement))
            if getattr(statement, "text", "").startswith("SET LOCAL"):
                return Result([])
            self.searches += 1
            if self.searches == 1:
                return Result(
                    [
                        SimpleNamespace(
                            question_id=expected_id,
                            embedding_version="embedding-v1",
                            distance=0.01,
                        )
                    ]
                )
            return Result(
                [
                    SimpleNamespace(
                        question_id=exact_id,
                        embedding_version="embedding-v1",
                        distance=0.02,
                    )
                ]
            )

    session = StrictAnnSession()
    matches = find_similar_questions(
        session,
        VECTOR,
        embedding_version="embedding-v1",
        limit=2,
    )

    assert [match.question_id for match in matches] == [exact_id]
    assert any("enable_indexscan = off" in statement for statement in session.statements)
    assert any("enable_indexonlyscan = off" in statement for statement in session.statements)
    assert any("enable_bitmapscan = off" in statement for statement in session.statements)
    assert session.fallback_transaction.rolled_back is True


def test_exact_fallback_restores_planner_settings_in_same_transaction(
    sync_session_factory,
    monkeypatch,
):
    with sync_session_factory() as session:
        _job, _candidates, snapshot = _seed_job(session, candidate_count=1)
        expected = _add_question_embedding(session, embedding_version=snapshot.embedding_version)
        session.commit()
        original_execute = session.execute
        original_settings = {
            setting: original_execute(text(f"SHOW {setting}")).scalar_one()
            for setting in (
                "enable_indexscan",
                "enable_indexonlyscan",
                "enable_bitmapscan",
            )
        }
        searches = 0

        def execute(statement, *args, **kwargs):
            nonlocal searches
            if getattr(statement, "is_select", False):
                searches += 1
                if searches == 1:
                    return SimpleNamespace(all=lambda: [])
            return original_execute(statement, *args, **kwargs)

        monkeypatch.setattr(session, "execute", execute)
        matches = find_similar_questions(
            session,
            VECTOR,
            embedding_version=snapshot.embedding_version,
        )

        assert [match.question_id for match in matches] == [expected.id]
        assert {
            setting: original_execute(text(f"SHOW {setting}")).scalar_one()
            for setting in original_settings
        } == original_settings
        assert original_execute(text("SELECT 1")).scalar_one() == 1


def test_exact_fallback_restores_planner_settings_after_query_error(
    sync_session_factory,
    monkeypatch,
):
    with sync_session_factory() as session:
        _job, _candidates, snapshot = _seed_job(session, candidate_count=1)
        session.commit()
        original_execute = session.execute
        original_settings = {
            setting: original_execute(text(f"SHOW {setting}")).scalar_one()
            for setting in (
                "enable_indexscan",
                "enable_indexonlyscan",
                "enable_bitmapscan",
            )
        }
        searches = 0

        def execute(statement, *args, **kwargs):
            nonlocal searches
            if getattr(statement, "is_select", False):
                searches += 1
                if searches == 1:
                    return SimpleNamespace(all=lambda: [])
                raise RuntimeError("fallback query failed")
            return original_execute(statement, *args, **kwargs)

        monkeypatch.setattr(session, "execute", execute)
        with pytest.raises(RuntimeError, match="fallback query failed"):
            find_similar_questions(
                session,
                VECTOR,
                embedding_version=snapshot.embedding_version,
            )

        assert {
            setting: original_execute(text(f"SHOW {setting}")).scalar_one()
            for setting in original_settings
        } == original_settings


def test_candidate_similarity_uses_frozen_job_embedding_version(sync_session_factory):
    with sync_session_factory() as session:
        job, candidates, snapshot = _seed_job(session, candidate_count=1)
        _add_question_embedding(session, embedding_version=snapshot.embedding_version)
        old_binding = session.scalar(select(ModelBinding).where(ModelBinding.id == snapshot.binding_id))
        old_binding.status = ModelBindingStatus.retired
        replacement = ModelBinding(
            purpose="question_embedding",
            provider_id=old_binding.provider_id,
            provider_revision_id=old_binding.provider_revision_id,
            model_name="Qwen/Qwen3-Embedding-8B",
            parameters={**old_binding.parameters, "vector_text_version": "embedding-v2"},
            config_version=2,
            status=ModelBindingStatus.active,
            is_enabled=True,
            created_by=USER_ID,
            updated_by=USER_ID,
        )
        session.add(replacement)
        session.flush()
        control = session.get(ModelPurposeControl, "question_embedding")
        if control is not None:
            control.active_binding_id = replacement.id
        _add_question_embedding(session, embedding_version="embedding-v2")
        job.stage_inputs = {
            "embedding_binding_snapshot": snapshot.to_stage_state(),
        }
        session.commit()

        matches = find_similar_questions_for_candidate(session, candidates[0].id, VECTOR)

        assert len(matches) == 1
        assert matches[0].embedding_version == snapshot.embedding_version


def test_similarity_rejects_quarantined_namespace(sync_session_factory):
    with sync_session_factory() as session:
        _job, _candidates, snapshot = _seed_job(session, candidate_count=1)
        binding = session.get(ModelBinding, snapshot.binding_id)
        binding.embedding_namespace_state = "quarantined"
        session.commit()

        with pytest.raises(EmbeddingRepositoryError) as raised:
            find_similar_questions(
                session,
                VECTOR,
                embedding_version=snapshot.embedding_version,
            )

        assert raised.value.code == EMBEDDING_NAMESPACE_QUARANTINED
        assert raised.value.retryable is False


def test_embedding_stage_freezes_binding_snapshot_across_retry(sync_session_factory):
    calls: list[SimpleNamespace] = []

    class FlakyClient:
        def __init__(self, config):
            calls.append(SimpleNamespace(config=config))

        async def embed(self, texts, **_kwargs):
            if len(calls) == 1:
                raise RuntimeError("temporary failure")
            return [VECTOR for _ in texts]

    with sync_session_factory() as session:
        job, _candidates, snapshot = _seed_job(session, candidate_count=2)

        with pytest.raises(Exception):
            run_embedding(session, job.id, client_factory=FlakyClient)
        session.expire_all()
        first_snapshot = session.get(ImportJob, job.id).stage_states["embedding"]["binding_snapshot"]

        run_embedding(session, job.id, client_factory=FlakyClient)
        session.expire_all()
        second_snapshot = session.get(ImportJob, job.id).stage_states["embedding"]["binding_snapshot"]

        assert first_snapshot == second_snapshot
        assert first_snapshot["binding_id"] == str(snapshot.binding_id)
        assert len(calls) == 2
        assert calls[0].config.max_input_tokens == snapshot.max_input_tokens
        assert calls[0].config.batch_token_budget == snapshot.batch_token_budget


def test_embedding_stage_rechecks_namespace_before_publishing(
    sync_session_factory,
):
    binding_id = None

    class QuarantiningClient:
        def __init__(self, _config):
            pass

        async def embed(self, texts, **_kwargs):
            with sync_session_factory() as writer:
                binding = writer.get(ModelBinding, binding_id)
                binding.embedding_namespace_state = "quarantined"
                writer.commit()
            return [VECTOR for _text in texts]

    with sync_session_factory() as session:
        job, _candidates, snapshot = _seed_job(session, candidate_count=1)
        binding_id = snapshot.binding_id

        with pytest.raises(ImportStageError) as caught:
            run_embedding(session, job.id, client_factory=QuarantiningClient)

        assert caught.value.code == EMBEDDING_NAMESPACE_QUARANTINED
        assert caught.value.retryable is False
        session.expire_all()
        saved_job = session.get(ImportJob, job.id)
        assert saved_job.status is ImportJobStatus.failed
        assert session.scalar(select(func.count(QuestionEmbedding.id))) == 0


def test_embedding_stage_uses_frozen_provider_configuration_after_binding_switch(
    sync_session_factory,
):
    configs = []

    class CapturingClient:
        def __init__(self, config):
            configs.append(config)

        async def embed(self, texts, **_kwargs):
            return [VECTOR for _ in texts]

    with sync_session_factory() as session:
        job, _candidates, snapshot = _seed_job(session, candidate_count=1)
        old_binding = session.get(ModelBinding, snapshot.binding_id)
        provider_revision = session.get(ModelProviderRevision, snapshot.provider_revision_id)
        old_provider = session.get(ModelProvider, provider_revision.provider_id)
        old_binding.status = ModelBindingStatus.retired
        old_provider.api_base_url = "https://changed-old-provider.example/v1"
        old_provider.api_key_ciphertext = encrypt_secret("changed-old-key")
        old_provider.version += 1
        replacement_provider = ModelProvider(
            display_name="替代服务商",
            provider_type="siliconflow",
            api_base_url="https://replacement-provider.example/v1",
            api_key_ciphertext=encrypt_secret("replacement-key"),
            api_key_mask="***-key",
            is_enabled=True,
            version=1,
            created_by=USER_ID,
            updated_by=USER_ID,
        )
        session.add(replacement_provider)
        session.flush()
        replacement_revision = ModelProviderRevision(
            provider_id=replacement_provider.id,
            provider_version=replacement_provider.version,
            provider_type=replacement_provider.provider_type,
            api_base_url=replacement_provider.api_base_url,
            api_key_ciphertext=replacement_provider.api_key_ciphertext,
            api_key_mask=replacement_provider.api_key_mask,
            created_by=USER_ID,
        )
        session.add(replacement_revision)
        session.flush()
        session.add(
            ModelBinding(
                purpose="question_embedding",
                provider_id=replacement_provider.id,
                provider_revision_id=replacement_revision.id,
                model_name="Qwen/Qwen3-Embedding-8B",
                parameters={
                    **old_binding.parameters,
                    "vector_text_version": "embedding-v2",
                },
                config_version=2,
                status=ModelBindingStatus.active,
                is_enabled=True,
                created_by=USER_ID,
                updated_by=USER_ID,
            )
        )
        session.flush()
        replacement_binding = session.scalar(select(ModelBinding).where(
            ModelBinding.purpose == "question_embedding", ModelBinding.status == ModelBindingStatus.active,
        ))
        control = session.get(ModelPurposeControl, "question_embedding")
        control.active_binding_id = replacement_binding.id
        control.generation += 1
        session.commit()

        run_embedding(session, job.id, client_factory=CapturingClient)

        assert configs[0].api_url == "https://api.siliconflow.cn/v1"
        assert configs[0].api_key == "test-key"
        assert configs[0].max_input_tokens == snapshot.max_input_tokens
        assert configs[0].batch_token_budget == snapshot.batch_token_budget


def test_embedding_stage_cancellation_fails_before_remote_call(sync_session_factory):
    called = False

    class ForbiddenClient:
        def __init__(self, config):
            nonlocal called
            called = True

        async def embed(self, texts):
            return [VECTOR for _ in texts]

    with sync_session_factory() as session:
        job, _candidates, _snapshot = _seed_job(session, candidate_count=1)
        job.cancel_requested = True
        session.commit()

        with pytest.raises(Exception):
            run_embedding(session, job.id, client_factory=ForbiddenClient)

        session.expire_all()
        state = session.get(ImportJob, job.id).stage_states["embedding"]
        assert called is False
        assert state["status"] == "cancelled"


def test_old_embedding_attempt_cannot_publish_over_new_attempt(sync_session_factory):
    with sync_session_factory() as session:
        job, candidates, _snapshot = _seed_job(session, candidate_count=1)
        attempt = _claim(session, job.id)
        current = session.get(ImportJob, job.id, with_for_update=True)
        states = dict(current.stage_states)
        state = dict(states["embedding"])
        state["attempt_token"] = "newer-attempt"
        states["embedding"] = state
        current.stage_states = states
        session.commit()

        with pytest.raises(ImportStageError) as raised:
            _publish(session, attempt, [VECTOR])

        assert raised.value.code == "EMBEDDING_ATTEMPT_STALE"
        assert session.scalar(select(func.count(QuestionEmbedding.id))) == 0
        assert candidates[0].embedding_status is None


def test_renew_embedding_lease_rejects_superseded_attempt(sync_session_factory):
    with sync_session_factory() as session:
        job, _candidates, _snapshot = _seed_job(session, candidate_count=1)
        attempt = _claim(session, job.id)
        current = session.get(ImportJob, job.id, with_for_update=True)
        states = dict(current.stage_states)
        state = dict(states["embedding"])
        state["attempt_token"] = "newer-attempt"
        states["embedding"] = state
        current.stage_states = states
        session.commit()

        assert renew_embedding_lease(session, attempt) is False


def test_renew_embedding_lease_keeps_active_attempt_claimed(sync_session_factory):
    with sync_session_factory() as session:
        job, _candidates, _snapshot = _seed_job(session, candidate_count=1)
        attempt = _claim(session, job.id)
        before = session.get(ImportJob, job.id).stage_states["embedding"]["attempt_expires_at"]

        assert renew_embedding_lease(session, attempt) is True

        session.expire_all()
        state = session.get(ImportJob, job.id).stage_states["embedding"]
        assert state["attempt_token"] == attempt.token
        assert state["attempt_expires_at"] >= before


def test_throttled_heartbeat_only_renews_after_half_lease(
    sync_session_factory, monkeypatch
):
    with sync_session_factory() as session:
        job, _candidates, _snapshot = _seed_job(session, candidate_count=1)
        attempt = _claim(session, job.id)
        assert (
            session.get(ImportJob, job.id)
            .stage_states["embedding"]
            .get("last_heartbeat_at")
            is None
        )
        clock = {"now": 1000.0}
        monkeypatch.setattr(embedding_stage.time, "monotonic", lambda: clock["now"])

        heartbeat = embedding_stage._throttled_lease_heartbeat(session, attempt)

        # 租约刚建立：逐秒回调只返回 True，不应产生续期写入。
        clock["now"] += 5
        assert heartbeat() is True
        session.expire_all()
        state = session.get(ImportJob, job.id).stage_states["embedding"]
        assert state.get("last_heartbeat_at") is None

        # 越过半租约后才真正写库续期。
        clock["now"] += embedding_stage.ATTEMPT_LEASE_SECONDS / 2
        assert heartbeat() is True
        session.expire_all()
        state = session.get(ImportJob, job.id).stage_states["embedding"]
        assert state.get("last_heartbeat_at") is not None

        # 接管使 attempt 失效后，到期续期返回 False 终止旧尝试。
        current = session.get(ImportJob, job.id, with_for_update=True)
        states = dict(current.stage_states)
        stale = dict(states["embedding"])
        stale["attempt_token"] = "newer-attempt"
        states["embedding"] = stale
        current.stage_states = states
        session.commit()
        clock["now"] += embedding_stage.ATTEMPT_LEASE_SECONDS
        assert heartbeat() is False


def test_partial_embedding_failure_publishes_no_vectors_and_audits(sync_session_factory):
    class PartialFailureClient:
        def __init__(self, config):
            pass

        async def embed(self, texts):
            raise RuntimeError("second batch failed")

    with sync_session_factory() as session:
        job, _candidates, _snapshot = _seed_job(session, candidate_count=2)

        with pytest.raises(Exception):
            run_embedding(session, job.id, client_factory=PartialFailureClient)

        session.expire_all()
        assert session.scalar(select(func.count(QuestionEmbedding.id))) == 0
        assert session.get(ImportJob, job.id).stage_states["embedding"]["status"] == "failed"
        assert session.scalar(
            select(func.count(AuditEvent.id)).where(AuditEvent.action == "import.embedding_failed")
        ) == 1


def test_embedding_stage_cancellation_during_client_publishes_no_vectors(sync_session_factory):
    class CancellingClient:
        def __init__(self, config):
            pass

        async def embed(self, texts, *, cancel_requested, heartbeat):
            assert heartbeat() is True
            current = session.get(ImportJob, job.id, with_for_update=True)
            current.cancel_requested = True
            session.commit()
            assert cancel_requested() is True
            raise EmbeddingError(
                "embedding request cancelled",
                retryable=False,
                code="EMBEDDING_CANCELLED",
            )

    with sync_session_factory() as session:
        job, _candidates, _snapshot = _seed_job(session, candidate_count=2)

        with pytest.raises(ImportStageError) as raised:
            run_embedding(session, job.id, client_factory=CancellingClient)

        assert raised.value.code == "EMBEDDING_CANCELLED"
        session.expire_all()
        assert session.scalar(select(func.count(QuestionEmbedding.id))) == 0
        assert session.get(ImportJob, job.id).stage_states["embedding"]["status"] == "cancelled"


def test_embedding_stage_observes_cross_session_cancellation_during_remote_call(
    sync_session_factory,
):
    started = threading.Event()
    request_cancelled = threading.Event()

    class SlowGateway:
        async def embed(self, **_kwargs):
            started.set()
            try:
                await asyncio.sleep(3)
            except asyncio.CancelledError:
                request_cancelled.set()
                raise
            return {"data": [{"index": 0, "embedding": VECTOR}]}

    def client_factory(config):
        return EmbeddingClient(config=config, gateway=SlowGateway())

    with sync_session_factory() as session:
        job, _candidates, _snapshot = _seed_job(session, candidate_count=1)
        job_id = job.id

    def run_in_worker():
        with sync_session_factory() as worker_session:
            return run_embedding(worker_session, job_id, client_factory=client_factory)

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(run_in_worker)
        assert started.wait(timeout=2)
        with sync_session_factory() as cancelling_session:
            cancelling_job = cancelling_session.get(ImportJob, job_id, with_for_update=True)
            cancelling_job.cancel_requested = True
            cancelling_session.commit()

        with pytest.raises(ImportStageError) as raised:
            future.result(timeout=5)

    assert raised.value.code == "EMBEDDING_CANCELLED"
    assert request_cancelled.is_set()
    with sync_session_factory() as session:
        job = session.get(ImportJob, job_id)
        assert job.status is ImportJobStatus.cancelled
        assert job.stage_states["embedding"]["status"] == "cancelled"
        assert session.scalar(select(func.count(QuestionEmbedding.id))) == 0
        assert session.scalar(
            select(func.count(AuditEvent.id)).where(
                AuditEvent.import_job_id == job_id,
                AuditEvent.action == "import.embedding_cancelled",
            )
        ) == 1


def test_cancel_check_ignores_stale_identity_map_state(sync_session_factory):
    with sync_session_factory() as first_session:
        job, _candidates, _snapshot = _seed_job(first_session, candidate_count=1)
        attempt = _claim(first_session, job.id)
        assert first_session.get(ImportJob, job.id).cancel_requested is False

        with sync_session_factory() as second_session:
            cancelled = second_session.get(ImportJob, job.id, with_for_update=True)
            cancelled.cancel_requested = True
            second_session.commit()

        assert _cancel_requested(first_session, attempt) is True


def test_heartbeat_renews_slow_remote_call_before_second_worker_claims(
    sync_session_factory,
    monkeypatch,
):
    started = threading.Event()
    monkeypatch.setattr(embedding_stage, "ATTEMPT_LEASE_SECONDS", 1)

    class SlowGateway:
        async def embed(self, **_kwargs):
            started.set()
            await asyncio.sleep(2.2)
            return {"data": [{"index": 0, "embedding": VECTOR}]}

    def client_factory(config):
        return EmbeddingClient(config=config, gateway=SlowGateway())

    with sync_session_factory() as session:
        job, _candidates, _snapshot = _seed_job(session, candidate_count=1)
        job_id = job.id

    def run_in_worker():
        with sync_session_factory() as worker_session:
            return run_embedding(worker_session, job_id, client_factory=client_factory)

    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(run_in_worker)
        assert started.wait(timeout=2)
        threading.Event().wait(1.25)
        with sync_session_factory() as second_session:
            with pytest.raises(ImportStageError) as raised:
                _claim(second_session, job_id)

        assert raised.value.code == "EMBEDDING_IN_PROGRESS"
        future.result(timeout=5)


def _seed_job(session, *, candidate_count: int):
    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(paper_title="向量测试卷", source_provider="local_upload")
    session.add_all([batch, paper])
    session.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.running,
        current_stage=ImportJobStage.embedding,
        stage_states={"splitting": {"status": "succeeded"}},
    )
    provider = ModelProvider(
        display_name=f"硅基流动-{uuid.uuid4()}",
        provider_type="siliconflow",
        api_base_url="https://api.siliconflow.cn/v1",
        api_key_ciphertext=encrypt_secret("test-key"),
        api_key_mask="***-key",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    session.add_all([job, provider])
    session.flush()
    provider_revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        created_by=USER_ID,
    )
    session.add(provider_revision)
    session.flush()
    binding = ModelBinding(
        purpose="question_embedding",
        provider_id=provider.id,
        provider_revision_id=provider_revision.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters={
            "dimension": 1024,
            "encoding_format": "float",
            "vector_text_version": "embedding-v1",
            "api_path": "/embeddings",
            "max_input_tokens": 256,
            "batch_token_budget": 512,
        },
        config_version=1,
        status=ModelBindingStatus.active,
        is_enabled=True,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    candidates = [
        QuestionCandidate(
            import_job_id=job.id,
            source_order=index + 1,
            question_type=QuestionType.choice,
            stem_text=f"第 {index + 1} 题",
            options_json=["A. 1", "B. 2"],
            formulas=["x+1"],
            content_fingerprint=f"{index + 1:064x}",
        )
        for index in range(candidate_count)
    ]
    session.add_all([binding, *candidates])
    session.flush()
    control = session.get(ModelPurposeControl, "question_embedding")
    if control is None:
        control = ModelPurposeControl(purpose="question_embedding", mode="managed", generation=1, active_binding_id=binding.id)
        session.add(control)
    else:
        control.mode = "managed"
        control.generation = max(int(control.generation), 1)
        control.active_binding_id = binding.id
    snapshot = EmbeddingBindingSnapshot.from_models(binding, provider_revision)
    job.stage_inputs = {"embedding_binding_snapshot": snapshot.to_stage_state()}
    session.commit()
    return job, candidates, snapshot


def _add_question_embedding(session, *, embedding_version: str) -> Question:
    return _add_question_embedding_with_vector(
        session,
        embedding_version=embedding_version,
        vector=VECTOR,
    )


def _add_question_embedding_with_vector(
    session,
    *,
    embedding_version: str,
    vector: list[float],
) -> Question:
    question = Question(
        question_type=QuestionType.choice,
        stem_text=f"正式题 {uuid.uuid4()}",
        content_fingerprint=uuid.uuid4().hex,
    )
    session.add(question)
    session.flush()
    session.add(
        QuestionEmbedding(
            question_id=question.id,
            embedding_model="Qwen/Qwen3-Embedding-8B",
            embedding_dimension=1024,
            output_dtype="float",
            embedding_version=embedding_version,
            content_hash=uuid.uuid4().hex,
            embedding=vector,
        )
    )
    return question


def _truncate_embedding_test_data(engine) -> None:
    with engine.begin() as connection:
        connection.execute(
            text(
                "TRUNCATE audit_events, question_embeddings, question_candidates, "
                "questions, model_bindings, model_providers, import_jobs, "
                "papers, import_batches CASCADE"
            )
        )
        # TRUNCATE ... CASCADE 会一并清掉 model_purpose_controls；恢复测试基线，
        # 避免后续模块把“控制行缺失”误当作业务配置不可用。
        for purpose in (
            "question_embedding",
            "llm_analyzer",
            "llm_auditor",
            "mineru_ocr",
        ):
            connection.execute(
                text(
                    "INSERT INTO model_purpose_controls "
                    "(purpose, mode, generation, active_binding_id) "
                    "VALUES (:purpose, 'legacy', 0, NULL)"
                ),
                {"purpose": purpose},
            )
