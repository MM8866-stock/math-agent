import uuid

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.models import (
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderRevision,
    Paper,
    Question,
    QuestionCandidate,
    QuestionEmbedding,
    QuestionQuality,
    QuestionType,
)
from app.services.questions.embeddings import (
    EmbeddingBindingSnapshot,
    refresh_candidate_embedding,
    refresh_question_embedding,
    stale_embedding_ids,
)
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


def test_question_refresh_uses_latest_provider_revision_and_is_idempotent(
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
        assert seen_revisions == [second_revision.id]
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
