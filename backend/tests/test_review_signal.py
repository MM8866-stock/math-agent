"""AI 审核修正率信号：按来源分组的只读统计口径。"""

import pytest

from app.models import CandidateStatus, QuestionCandidate, QuestionType
from app.services.imports.review_signal import correction_signal, format_report
from tests.test_review_api import _make_import


@pytest.fixture(autouse=True)
def isolated_database(request):
    if "db_session" in request.fixturenames:
        request.getfixturevalue("clean_business_tables")


def _candidate(job, order, *, status=CandidateStatus.approved, review=None):
    evidence = {"ai_review": review} if review is not None else {}
    return QuestionCandidate(
        import_job_id=job.id, source_order=order, question_type=QuestionType.fill_blank,
        stem_text=f"题{order}", status=status, content_fingerprint=f"{order:064d}", split_evidence=evidence,
    )


def _review(corrections=(), *, status="passed", secondary=False, model="m1"):
    record = {"status": status, "model": {"model_name": model}, "result": {"applied_corrections": list(corrections)}}
    if secondary:
        record["post_repair_verification"] = {"verified": True}
    return record


@pytest.mark.asyncio
async def test_signal_groups_by_source_and_counts_corrections(db_session):
    _, pdf_job = await _make_import(db_session)
    pdf_job.stage_inputs = {"pipeline_version": "mineru-region-v1", "source_edition": "annotated", "subject": "math"}
    _, zjw_job = await _make_import(db_session)
    zjw_job.stage_inputs = {"pipeline_version": "zjw-question-llm-v1", "source_edition": "student"}
    db_session.add_all([
        _candidate(pdf_job, 1, review=_review([{"field": "stem_text"}, {"field": "solution_text"}], secondary=True)),
        _candidate(pdf_job, 2, review=_review([{"field": "solution_text"}])),
        _candidate(pdf_job, 3, review=_review()),
        _candidate(pdf_job, 4, status=CandidateStatus.review_required, review=_review(status="failed")),
        _candidate(pdf_job, 5, status=CandidateStatus.superseded, review=_review([{"field": "stem_text"}])),
        _candidate(pdf_job, 6),
        _candidate(zjw_job, 1, review=_review(model="m2")),
    ])
    await db_session.commit()

    rows = await db_session.run_sync(lambda sync: correction_signal(sync, days=1))

    by_key = {(row.pipeline, row.edition, row.model): row for row in rows}
    pdf = by_key[("mineru-region-v1", "annotated", "m1")]
    # 被取代的第 5 题不计；第 6 题没有审核记录，计入总数但不计入已审核。
    assert (pdf.reviewed, pdf.corrected, pdf.secondary, pdf.failed) == (4, 2, 1, 1)
    assert pdf.fields == {"stem_text": 1, "solution_text": 2}
    assert pdf.correction_rate == pytest.approx(0.5)
    assert by_key[("zjw-question-llm-v1", "student", "m2")].correction_rate == 0
    # 无审核记录的分组不产生除零。
    assert by_key[("mineru-region-v1", "annotated", "")].correction_rate is None
    report = format_report(rows)
    assert "mineru-region-v1" in report and "solution_text×2" in report
