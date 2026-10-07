"""模块职责：后端自动化测试（backend/tests/test_import_job_pipeline.py）。"""

from datetime import datetime, timedelta, timezone
import uuid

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
from app.tasks.parse_tasks import reconcile_import_jobs, try_dispatch_import_job
from app.services.imports.stages.route import _routing_counts
from tests.conftest import TEST_DB_SYNC_URL, USER_ID


@pytest.fixture
def sync_session_factory(setup_database):
    """提供绑定测试库的同步 session 工厂，用完释放连接池。"""
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def test_pipeline_uses_approved_job_stage_order():
    """校验流水线阶段顺序与相邻阶段推进符合约定。"""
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


def test_routing_summary_uses_persisted_candidate_outcomes():
    """校验路由汇总按候选的落库状态统计。"""
    class Candidate:
        def __init__(self, status):
            self.status = status

    candidates = [
        Candidate(CandidateStatus.approved),
        Candidate(CandidateStatus.approved),
        Candidate(CandidateStatus.review_required),
        Candidate(CandidateStatus.duplicate),
    ]

    assert _routing_counts(candidates) == {
        "candidate_count": 4,
        "review_required_count": 1,
        "created_count": 2,
        "duplicate_count": 1,
    }


@pytest.mark.parametrize("status", ["succeeded", "cancelled"])
def test_terminal_jobs_have_no_next_stage(status):
    """校验终态任务没有下一阶段。"""
    assert next_stage(None, status=status) is None


def test_dispatch_failure_is_deferred_to_reconciliation():
    """校验派发失败时交由对账流程兜底。"""
    def unavailable(_job_id: str):
        raise ConnectionError("broker unavailable")

    assert try_dispatch_import_job(uuid.uuid4(), dispatcher=unavailable) is False


def test_reconciler_dispatches_queued_and_recoverable_running_jobs(
    sync_session_factory,
):
    """校验对账只派发排队中与可恢复的运行中任务。"""
    with sync_session_factory() as session:
        batch = ImportBatch(
            created_by=USER_ID,
            source="local_upload",
            input_payload={},
        )
        papers = [
            Paper(paper_title=f"派发恢复 {index}", source_provider="local_upload")
            for index in range(3)
        ]
        session.add_all([batch, *papers])
        session.flush()
        now = datetime.now(timezone.utc)
        queued = ImportJob(
            batch_id=batch.id,
            paper_id=papers[0].id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.queued,
            current_stage=ImportJobStage.preparing_pdf,
            stage_states={},
        )
        recoverable = ImportJob(
            batch_id=batch.id,
            paper_id=papers[1].id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.running,
            current_stage=ImportJobStage.mineru,
            stage_states={"mineru": {"status": "succeeded"}},
        )
        active = ImportJob(
            batch_id=batch.id,
            paper_id=papers[2].id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.running,
            current_stage=ImportJobStage.embedding,
            stage_states={
                "embedding": {
                    "status": "running",
                    "attempt_expires_at": (now + timedelta(minutes=5)).isoformat(),
                }
            },
        )
        session.add_all([queued, recoverable, active])
        session.commit()
        queued_id = str(queued.id)
        recoverable_id = str(recoverable.id)

    calls: list[str] = []
    with sync_session_factory() as session:
        result = reconcile_import_jobs(
            session,
            dispatcher=lambda job_id: calls.append(job_id),
            now=datetime.now(timezone.utc),
            minimum_age_seconds=0,
        )

    assert set(calls) == {queued_id, recoverable_id}
    assert result == {
        "scanned": 3,
        "dispatched": 2,
        "skipped_active": 1,
        "failed": 0,
    }


def test_reprocess_defers_relations_until_atomic_result_switch(sync_session_factory):
    """校验重处理在结果原子切换前不落关联关系。"""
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
