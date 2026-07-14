import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.models import (
    CandidateStatus,
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionEmbedding,
    QuestionQuality,
    QuestionType,
)
from app.services.questions.publishing import publish_candidate
from app.tasks.import_pipeline.dispatcher import STAGE_ORDER, next_stage
from app.tasks.import_pipeline.dispatcher import _finalize
from tests.conftest import TEST_DB_SYNC_URL, USER_ID


@pytest.fixture
def sync_session_factory(setup_database):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def test_pipeline_uses_approved_job_stage_order():
    assert STAGE_ORDER == (
        "preparing_pdf",
        "mineru",
        "splitting",
        "embedding",
        "deduplicating",
        "routing",
    )
    assert next_stage("embedding") == "deduplicating"
    assert next_stage("routing") is None


@pytest.mark.parametrize("status", ["succeeded", "cancelled"])
def test_terminal_jobs_have_no_next_stage(status):
    assert next_stage(None, status=status) is None


def test_reprocess_defers_relations_until_atomic_result_switch(sync_session_factory):
    with sync_session_factory() as session:
        batch = ImportBatch(
            created_by=USER_ID,
            source="local_upload",
            input_payload={},
        )
        paper = Paper(paper_title="原子切换试卷", source_provider="local_upload")
        session.add_all([batch, paper])
        session.flush()
        old_job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.succeeded,
        )
        new_job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.resplit,
            parent_job_id=old_job.id,
            status=ImportJobStatus.running,
            current_stage=ImportJobStage.routing,
            stage_states={"routing": {"status": "succeeded"}},
            stage_inputs={},
            stage_outputs={},
        )
        session.add_all([old_job, new_job])
        session.flush()
        old_question = Question(
            question_type=QuestionType.subjective,
            stem_text="旧切题结果",
            content_fingerprint="1" * 64,
            quality_status=QuestionQuality.active,
            created_by_job_id=old_job.id,
        )
        candidate = QuestionCandidate(
            import_job_id=new_job.id,
            source_order=1,
            question_no="1",
            question_type=QuestionType.subjective,
            stem_text="新切题结果",
            content_fingerprint="2" * 64,
            status=CandidateStatus.processing,
        )
        session.add_all([old_question, candidate])
        session.flush()
        session.add_all(
            [
                PaperQuestion(
                    paper_id=paper.id,
                    question_id=old_question.id,
                    source_order=1,
                    question_no="1",
                    linked_by_job_id=old_job.id,
                ),
                QuestionEmbedding(
                    candidate_id=candidate.id,
                    embedding_model="BAAI/bge-m3",
                    embedding_dimension=1024,
                    output_dtype="float",
                    embedding_version="test:v1",
                    content_hash=candidate.content_fingerprint,
                    embedding=[1.0] + [0.0] * 1023,
                ),
            ]
        )
        session.flush()

        publication = publish_candidate(
            session,
            candidate=candidate,
            paper_id=paper.id,
            job_id=new_job.id,
            kind="active",
            embedding_version="test:v1",
            link_relation=False,
        )

        assert publication.paper_question is None
        old_relation = session.scalar(
            select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
        )
        assert old_relation.question_id == old_question.id
        new_job.stage_outputs = {
            "routing": {
                "relations": [
                    {
                        "candidate_id": str(candidate.id),
                        "question_id": str(publication.question_id),
                    }
                ]
            }
        }
        _finalize(session, new_job)
        session.commit()

        relation = session.scalar(
            select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
        )
        assert relation.question_id == publication.question_id
        assert relation.candidate_id == candidate.id
        assert relation.linked_by_job_id == new_job.id
        assert paper.current_result_job_id == new_job.id
        assert session.get(Question, old_question.id) is not None
