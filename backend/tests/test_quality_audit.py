"""自动通过题事后抽检：确定性抽样、幂等登记、结论校验与错误率统计。"""

from decimal import Decimal
import uuid

import pytest
from sqlalchemy import func, select

from app.models import AuditEvent, CandidateStatus, QuestionCandidate, QuestionType
from app.services.questions import quality_audit as qa
from app.services.questions.quality_router import is_sampled
from tests.test_review_api import _make_import


@pytest.fixture(autouse=True)
def isolated_database(request):
    if "db_session" in request.fixturenames:
        request.getfixturevalue("clean_business_tables")


def _candidate(job, order, *, corrections=()):
    return QuestionCandidate(
        import_job_id=job.id, source_order=order, question_type=QuestionType.fill_blank, stem_text=f"题{order}",
        status=CandidateStatus.approved, content_fingerprint=f"{order:064d}",
        split_evidence={"content_hash": "c", "ai_review": {
            "model": {"model_name": "m1"}, "result": {"applied_corrections": [{"field": f} for f in corrections]}}},
    )


def test_sampling_is_deterministic_and_respects_the_rate_bounds():
    row = QuestionCandidate(id=uuid.UUID(int=7))
    assert is_sampled(row, Decimal("0")) is False and is_sampled(row, Decimal("1")) is True
    assert [is_sampled(row, Decimal("0.1")) for _ in range(5)] == [is_sampled(row, Decimal("0.1"))] * 5
    ids = [QuestionCandidate(id=uuid.uuid4()) for _ in range(2000)]
    share = sum(is_sampled(item, Decimal("0.1")) for item in ids) / len(ids)
    assert 0.07 < share < 0.13


@pytest.mark.asyncio
async def test_sample_is_recorded_once_and_carries_the_source_identity(db_session):
    _, job = await _make_import(db_session)
    job.stage_inputs = {"pipeline_version": "mineru-region-v1", "source_edition": "annotated"}
    row = _candidate(job, 1, corrections=("stem_text", "solution_text"))
    db_session.add(row)
    await db_session.commit()

    def run(sync):
        assert qa.record_sample(sync, sync.get(type(job), job.id), sync.get(QuestionCandidate, row.id), Decimal("0")) is False
        assert qa.record_sample(sync, sync.get(type(job), job.id), sync.get(QuestionCandidate, row.id), Decimal("1")) is True
        sync.flush()
        assert qa.record_sample(sync, sync.get(type(job), job.id), sync.get(QuestionCandidate, row.id), Decimal("1")) is False
        sync.commit()

    await db_session.run_sync(run)
    events = (await db_session.scalars(select(AuditEvent).where(AuditEvent.action == qa.SAMPLED))).all()
    assert len(events) == 1
    assert events[0].evidence["pipeline_version"] == "mineru-region-v1"
    assert events[0].evidence["model"] == "m1"
    assert events[0].evidence["corrected_fields"] == ["solution_text", "stem_text"]


@pytest.mark.asyncio
async def test_results_are_validated_first_wins_and_feed_the_report(db_session):
    _, job = await _make_import(db_session)
    job.stage_inputs = {"pipeline_version": "zjw-question-llm-v1", "source_edition": "student"}
    rows = [_candidate(job, order) for order in range(1, 6)]
    db_session.add_all(rows)
    await db_session.commit()
    ids = [row.id for row in rows]

    def run(sync):
        for candidate_id in ids:
            qa.record_sample(sync, sync.get(type(job), job.id), sync.get(QuestionCandidate, candidate_id), Decimal("1"))
        sync.flush()
        with pytest.raises(ValueError, match="不在抽检名单"):
            qa.record_result(sync, uuid.uuid4(), verdict="correct", fields=[], note="", reviewer="甲")
        with pytest.raises(ValueError, match="必须指出出错字段"):
            qa.record_result(sync, ids[0], verdict="error", fields=[], note="", reviewer="甲")
        with pytest.raises(ValueError, match="未知出错字段"):
            qa.record_result(sync, ids[0], verdict="error", fields=["标题"], note="", reviewer="甲")
        with pytest.raises(ValueError, match="不应带出错字段"):
            qa.record_result(sync, ids[0], verdict="correct", fields=["stem"], note="", reviewer="甲")
        assert qa.record_result(sync, ids[0], verdict="correct", fields=[], note="", reviewer="甲") is True
        assert qa.record_result(sync, ids[1], verdict="error", fields=["answer", "solution"], note="答案漏负号", reviewer="甲") is True
        assert qa.record_result(sync, ids[2], verdict="error", fields=["answer"], note="", reviewer="甲") is True
        # 同一题只记第一次结论，后来的改判不改变统计。
        assert qa.record_result(sync, ids[0], verdict="error", fields=["stem"], note="", reviewer="乙") is False
        sync.commit()
        assert len(qa.pending_samples(sync)) == 2
        return qa.audit_report(sync)

    report = (await db_session.run_sync(run))[0]
    assert (report.sampled, report.audited, report.errors) == (5, 3, 2)
    assert report.fields == {"answer": 2, "solution": 1}
    assert report.error_rate == pytest.approx(2 / 3)
    # 只核对了 3 题：上界必须远高于点估计，提示样本不足。
    assert report.upper_bound > 0.85
    assert "zjw-question-llm-v1" in qa.format_audit_report([report])
    assert await db_session.scalar(select(func.count()).select_from(AuditEvent).where(AuditEvent.action == qa.RESULT)) == 3


def test_upper_bound_shrinks_with_sample_size_and_is_not_zero_for_a_clean_sample():
    small = qa.AuditRow("p", "e", "m", 10, 10, 0, {})
    large = qa.AuditRow("p", "e", "m", 400, 400, 0, {})
    assert small.error_rate == 0 and small.upper_bound > 0.2
    assert 0 < large.upper_bound < 0.02
    assert qa.AuditRow("p", "e", "m", 5, 0, 0, {}).upper_bound is None
