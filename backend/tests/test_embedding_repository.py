from __future__ import annotations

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
    Paper,
    Question,
    QuestionCandidate,
    QuestionEmbedding,
    QuestionType,
)
from app.config import settings
from app.services.imports.stages.embed import (
    _claim,
    _publish,
    renew_embedding_lease,
    run_embedding,
)
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.questions.embedding_text import build_embedding_text
from app.clients.embedding import EmbeddingError
from app.services.questions.embeddings import (
    EmbeddingBindingSnapshot,
    find_similar_questions_for_candidate,
    find_similar_questions,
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


def test_candidate_similarity_uses_frozen_job_embedding_version(sync_session_factory):
    with sync_session_factory() as session:
        job, candidates, snapshot = _seed_job(session, candidate_count=1)
        _add_question_embedding(session, embedding_version=snapshot.embedding_version)
        old_binding = session.scalar(select(ModelBinding).where(ModelBinding.id == snapshot.binding_id))
        old_binding.status = ModelBindingStatus.retired
        replacement = ModelBinding(
            purpose="question_embedding",
            provider_id=old_binding.provider_id,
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
        _add_question_embedding(session, embedding_version="embedding-v2")
        job.stage_inputs = {
            "embedding_binding_snapshot": snapshot.to_stage_state(),
        }
        session.commit()

        matches = find_similar_questions_for_candidate(session, candidates[0].id, VECTOR)

        assert len(matches) == 1
        assert matches[0].embedding_version == snapshot.embedding_version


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
        old_provider = session.get(ModelProvider, snapshot.provider_id)
        old_binding.status = ModelBindingStatus.retired
        old_provider.api_base_url = "https://changed-old-provider.example/v1"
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
        session.add(
            ModelBinding(
                purpose="question_embedding",
                provider_id=replacement_provider.id,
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
        session.commit()

        run_embedding(session, job.id, client_factory=CapturingClient)

        assert configs[0].api_url == snapshot.api_url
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
    binding = ModelBinding(
        purpose="question_embedding",
        provider_id=provider.id,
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
    session.commit()
    snapshot = EmbeddingBindingSnapshot.from_models(binding, provider)
    job.stage_inputs = {"embedding_binding_snapshot": snapshot.to_stage_state()}
    session.commit()
    return job, candidates, snapshot


def _add_question_embedding(session, *, embedding_version: str) -> Question:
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
            embedding=VECTOR,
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
