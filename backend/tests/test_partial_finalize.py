"""组卷网部分登记：只登记已有有效结论的题，其余待审，之后通过的题自动按原题序补入。

候选的单题批准凭证、正式题发布与来源材料核验由各自的测试覆盖；这里替换这几个外部校验，
专注验证登记范围、状态流转与冲突保护。
"""

import uuid

import pytest
from sqlalchemy import select

from app.models import (
    CandidateStatus,
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionQuality,
    QuestionType,
)
from app.services.imports.recognition import PIPELINE_MINERU_REGION, PIPELINE_ZJW_QUESTION
from app.services.questions import source_review
from app.utils.errors import BusinessError, ErrorCode

A, R, X = CandidateStatus.approved, CandidateStatus.review_required, CandidateStatus.rejected


@pytest.fixture
def sessions(clean_business_tables, sync_session_factory):
    del clean_business_tables
    return sync_session_factory


@pytest.fixture(autouse=True)
def _stub_external_checks(monkeypatch):
    """单题凭证、正式题发布、来源材料核验各有专门测试，这里只保留登记逻辑。"""
    published: dict[uuid.UUID, Question] = {}
    monkeypatch.setattr(
        "app.services.questions.automatic_review.valid_system_decision",
        lambda row, _job: row.status is A and row.reviewed_by is None and not row.split_evidence.get("invalid"),
    )
    monkeypatch.setattr(source_review, "_accepted_question", lambda _db, _job, candidate, **_k: published[candidate.id])
    monkeypatch.setattr(source_review, "published_source", lambda *_a, **_k: None)
    monkeypatch.setattr(source_review, "comparable_content_hash", lambda *_a, **_k: "same")
    monkeypatch.setattr(source_review, "refresh_routing_counts", lambda *_a, **_k: None)
    monkeypatch.setattr("app.services.questions.solution_sources.bind_solution_source", lambda *_a, **_k: None)
    return published


def seed(session, published, statuses, *, pipeline=PIPELINE_ZJW_QUESTION):
    """建一份试卷与一个已成功的导入任务，按 statuses 顺序建候选；已通过的题带正式题。"""
    paper = Paper(paper_title="部分登记", subject="math", source_provider="zjw")
    batch = ImportBatch(created_by=uuid.uuid4(), source="zjw", input_payload={})
    session.add_all([paper, batch])
    session.flush()
    job = ImportJob(
        batch_id=batch.id, paper_id=paper.id, job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded, stage_inputs={"pipeline_version": pipeline},
        stage_states={}, stage_outputs={},
    )
    session.add(job)
    session.flush()
    rows = []
    for order, status in enumerate(statuses, 1):
        rows.append(candidate(session, job, order, status))
        if status is A:
            published[rows[-1].id] = question(session, job, order)
    session.commit()
    return paper, job, rows


def candidate(session, job, order, status):
    row = QuestionCandidate(
        import_job_id=job.id, source_order=order, question_type=QuestionType.fill_blank, stem_text=f"题{order}",
        status=status, content_fingerprint=f"{order:032d}{job.id.hex}",
        split_evidence={"content_hash": "c", "bundle_hash": "b",
                        "system_approval": {"decision": "approve", "content_hash": "c", "bundle_hash": "b"}},
    )
    session.add(row)
    session.flush()
    return row


def question(session, job, order):
    row = Question(
        question_type=QuestionType.fill_blank, stem_text=f"题{order}", content_fingerprint=f"q{order:031d}{job.id.hex}",
        quality_status=QuestionQuality.active, created_by_job_id=job.id,
    )
    session.add(row)
    session.flush()
    return row


def relations(session, paper):
    return {r.source_order: r for r in session.scalars(select(PaperQuestion).where(PaperQuestion.paper_id == paper.id))}


def test_partial_registers_only_decided_questions_and_keeps_the_rest_pending(sessions, _stub_external_checks):
    with sessions() as db:
        paper, job, rows = seed(db, _stub_external_checks, [A, R, A])
        assert source_review.finalize_reviewed_import(db, job.id)["status"] == "awaiting"
        assert relations(db, paper) == {}

        result = source_review.finalize_reviewed_import(db, job.id, partial=True)

        assert (result["status"], result["partial"], result["published_count"], result["held_count"]) == ("pending", True, 2, 1)
        assert sorted(relations(db, paper)) == [1, 3]
        db.refresh(paper)
        assert paper.current_result_job_id == job.id
        assert job.stage_outputs["question_review"]["held_count"] == 1
        assert "另有 1 题待审核后补入" in job.stage_states["question_review"]["summary"]


def test_held_question_with_invalid_system_approval_goes_back_to_review(sessions, _stub_external_checks):
    with sessions() as db:
        paper, job, rows = seed(db, _stub_external_checks, [A, A])
        rows[1].split_evidence = {**rows[1].split_evidence, "invalid": True}
        db.commit()
        result = source_review.finalize_reviewed_import(db, job.id, partial=True)
        assert (result["held_count"], result["published_count"]) == (1, 1)
        db.refresh(rows[1])
        assert rows[1].status is R and "system_approval" not in rows[1].split_evidence


def test_rejected_questions_are_held_not_registered(sessions, _stub_external_checks):
    with sessions() as db:
        paper, job, _ = seed(db, _stub_external_checks, [A, X, A])
        result = source_review.finalize_reviewed_import(db, job.id, partial=True)
        assert (result["held_count"], result["rejected_count"], result["published_count"]) == (1, 1, 2)
        assert sorted(relations(db, paper)) == [1, 3]


def test_later_approval_is_appended_in_source_order_without_touching_registered_questions(sessions, _stub_external_checks):
    with sessions() as db:
        paper, job, rows = seed(db, _stub_external_checks, [A, R, A])
        source_review.finalize_reviewed_import(db, job.id, partial=True)
        before = {order: (r.id, r.question_id) for order, r in relations(db, paper).items()}

        rows[1].status = A
        _stub_external_checks[rows[1].id] = question(db, job, 2)
        db.commit()
        result = source_review.finalize_reviewed_import(db, job.id)  # 之后的普通定稿调用自动补入

        assert (result["partial"], result["held_count"], result["published_count"]) == (False, 0, 3)
        after = relations(db, paper)
        assert sorted(after) == [1, 2, 3]
        assert {order: (after[order].id, after[order].question_id) for order in before} == before


def test_partial_call_is_idempotent_once_registered(sessions, _stub_external_checks):
    with sessions() as db:
        paper, job, _ = seed(db, _stub_external_checks, [A, R])
        source_review.finalize_reviewed_import(db, job.id, partial=True)
        source_review.finalize_reviewed_import(db, job.id, partial=True)
        assert sorted(relations(db, paper)) == [1]
        assert db.scalar(select(PaperQuestion.id).where(PaperQuestion.paper_id == paper.id).limit(1)) is not None


def test_partial_with_nothing_decided_registers_nothing(sessions, _stub_external_checks):
    with sessions() as db:
        paper, job, _ = seed(db, _stub_external_checks, [R, R])
        assert source_review.finalize_reviewed_import(db, job.id, partial=True) == {"status": "awaiting", "pending": 2}
        assert relations(db, paper) == {}
        db.refresh(paper)
        assert paper.current_result_job_id is None


def test_partial_with_everything_decided_is_a_normal_full_finalization(sessions, _stub_external_checks):
    with sessions() as db:
        paper, job, _ = seed(db, _stub_external_checks, [A, A])
        result = source_review.finalize_reviewed_import(db, job.id, partial=True)
        assert (result["partial"], result["published_count"]) == (False, 2)
        assert sorted(relations(db, paper)) == [1, 2]


def test_partial_cannot_replace_an_existing_result_of_another_job(sessions, _stub_external_checks):
    with sessions() as db:
        paper, job, _ = seed(db, _stub_external_checks, [A, R])
        older = ImportJob(
            batch_id=job.batch_id, paper_id=paper.id, job_type=ImportJobType.initial_import,
            status=ImportJobStatus.succeeded, stage_inputs={}, stage_states={}, stage_outputs={},
        )
        db.add(older)
        db.flush()
        paper.current_result_job_id = older.id
        db.commit()
        with pytest.raises(BusinessError) as err:
            source_review.finalize_reviewed_import(db, job.id, partial=True)
        assert err.value.code == ErrorCode.VERSION_CONFLICT
        db.rollback()
        assert relations(db, paper) == {}


def test_append_refuses_a_slot_already_taken_by_another_question(sessions, _stub_external_checks):
    with sessions() as db:
        paper, job, rows = seed(db, _stub_external_checks, [A, R])
        source_review.finalize_reviewed_import(db, job.id, partial=True)
        stranger = question(db, job, 99)
        db.add(PaperQuestion(
            paper_id=paper.id, question_id=stranger.id, candidate_id=None, source_order=2, linked_by_job_id=job.id,
        ))
        rows[1].status = A
        _stub_external_checks[rows[1].id] = question(db, job, 2)
        db.commit()
        with pytest.raises(BusinessError, match="题序已被其他结果占用"):
            source_review.finalize_reviewed_import(db, job.id)


def test_partial_is_only_for_zjw_jobs(sessions, _stub_external_checks):
    with sessions() as db:
        _paper, job, _ = seed(db, _stub_external_checks, [A, R], pipeline=PIPELINE_MINERU_REGION)
        with pytest.raises(BusinessError, match="仅组卷网试卷支持部分登记"):
            source_review.finalize_reviewed_import(db, job.id, partial=True)
