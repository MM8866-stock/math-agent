"""审核列表 list_papers 分页、状态过滤、重新生成计数与已取代排除测试（隔离测试库）。"""

import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.models import (
    CandidateStatus,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionQuality,
    QuestionType,
)
from app.services.imports.query_contracts import SUPERSEDED_SOURCE_ORDER_BASE
from tests.conftest import USER_ID
from tests.test_review_api import _make_import


@pytest.fixture(autouse=True)
def isolated_database(request):
    if "db_session" in request.fixturenames:
        request.getfixturevalue("clean_business_tables")


def _build_candidate(
    job_id: uuid.UUID,
    *,
    source_order: int,
    status: CandidateStatus,
    reviewed_by: uuid.UUID | None = None,
    split_evidence: dict | None = None,
) -> QuestionCandidate:
    return QuestionCandidate(
        import_job_id=job_id,
        source_order=source_order,
        question_no=str(source_order),
        question_type=QuestionType.subjective,
        stem_text=f"测试题 {source_order}",
        content_fingerprint=f"{job_id.hex[:32]}{source_order:032d}"[:64],
        hard_gate_failed=status is CandidateStatus.review_required,
        status=status,
        reviewed_by=reviewed_by,
        split_evidence=split_evidence,
    )


@pytest.mark.asyncio
async def test_list_papers_filters_actionable_completed_and_all(client, db_session):
    """验证 actionable / completed / all 过滤及临时正式题归入待审的口径。"""
    p_pending, j_pending = await _make_import(db_session, title="待审卷")
    db_session.add(
        _build_candidate(j_pending.id, source_order=1, status=CandidateStatus.review_required)
    )

    p_repairs, j_repairs = await _make_import(db_session, title="退回待修卷")
    db_session.add_all(
        [
            _build_candidate(j_repairs.id, source_order=1, status=CandidateStatus.approved),
            _build_candidate(j_repairs.id, source_order=2, status=CandidateStatus.rejected),
        ]
    )

    p_provisional, j_provisional = await _make_import(db_session, title="临时正式题卷")
    c_prov = _build_candidate(
        j_provisional.id, source_order=1, status=CandidateStatus.approved
    )
    db_session.add(c_prov)
    await db_session.flush()
    q_prov = Question(
        question_type=c_prov.question_type,
        stem_text=c_prov.stem_text,
        content_fingerprint=c_prov.content_fingerprint,
        quality_status=QuestionQuality.provisional,
        created_by_job_id=j_provisional.id,
    )
    db_session.add(q_prov)
    await db_session.flush()
    db_session.add(
        PaperQuestion(
            paper_id=p_provisional.id,
            question_id=q_prov.id,
            candidate_id=c_prov.id,
            source_order=c_prov.source_order,
            question_no=c_prov.question_no,
            linked_by_job_id=j_provisional.id,
        )
    )

    p_done, j_done = await _make_import(db_session, title="已完成卷")
    db_session.add_all(
        [
            _build_candidate(j_done.id, source_order=1, status=CandidateStatus.approved),
            _build_candidate(j_done.id, source_order=2, status=CandidateStatus.duplicate),
        ]
    )
    await db_session.commit()

    actionable_resp = await client.get("/api/v1/reviews/papers", params={"status": "actionable"})
    assert actionable_resp.status_code == 200, actionable_resp.text
    actionable_data = actionable_resp.json()
    assert actionable_data["total"] == 3
    actionable_by_id = {item["paper_id"]: item for item in actionable_data["items"]}
    assert set(actionable_by_id) == {
        str(p_pending.id),
        str(p_repairs.id),
        str(p_provisional.id),
    }
    assert actionable_by_id[str(p_pending.id)]["status"] == "pending"
    assert actionable_by_id[str(p_repairs.id)]["status"] == "approved_with_repairs"
    assert actionable_by_id[str(p_provisional.id)]["pending_count"] == 1
    assert actionable_by_id[str(p_provisional.id)]["approved_count"] == 0

    completed_resp = await client.get("/api/v1/reviews/papers", params={"status": "completed"})
    assert completed_resp.status_code == 200, completed_resp.text
    completed_data = completed_resp.json()
    assert completed_data["total"] == 1
    assert [item["paper_id"] for item in completed_data["items"]] == [str(p_done.id)]
    assert completed_data["items"][0]["status"] == "approved"
    assert completed_data["items"][0]["approved_count"] == 2

    all_resp = await client.get("/api/v1/reviews/papers", params={"status": "all"})
    assert all_resp.status_code == 200, all_resp.text
    all_data = all_resp.json()
    assert all_data["total"] == 4
    assert {item["paper_id"] for item in all_data["items"]} == {
        str(p_pending.id),
        str(p_repairs.id),
        str(p_provisional.id),
        str(p_done.id),
    }


@pytest.mark.asyncio
async def test_list_papers_pagination_order_and_out_of_bounds_total(client, db_session):
    """验证按 imported_at 倒序分页以及越界页码仍返回准确 total。"""
    base_time = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)
    papers_desc: list[str] = []
    for idx in range(4):
        paper, job = await _make_import(db_session, title=f"分页试卷-{idx}")
        job.created_at = base_time + timedelta(minutes=idx)
        db_session.add(
            _build_candidate(job.id, source_order=1, status=CandidateStatus.review_required)
        )
        papers_desc.insert(0, str(paper.id))
    await db_session.commit()

    page1 = await client.get(
        "/api/v1/reviews/papers", params={"status": "actionable", "page": 1, "page_size": 2}
    )
    assert page1.status_code == 200, page1.text
    page1_data = page1.json()
    assert page1_data["total"] == 4
    assert page1_data["page"] == 1
    assert page1_data["page_size"] == 2
    assert [item["paper_id"] for item in page1_data["items"]] == papers_desc[:2]

    page2 = await client.get(
        "/api/v1/reviews/papers", params={"status": "actionable", "page": 2, "page_size": 2}
    )
    assert page2.status_code == 200, page2.text
    page2_data = page2.json()
    assert page2_data["total"] == 4
    assert page2_data["page"] == 2
    assert page2_data["page_size"] == 2
    assert [item["paper_id"] for item in page2_data["items"]] == papers_desc[2:]

    oob = await client.get(
        "/api/v1/reviews/papers", params={"status": "actionable", "page": 3, "page_size": 2}
    )
    assert oob.status_code == 200, oob.text
    oob_data = oob.json()
    assert oob_data == {"items": [], "total": 4, "page": 3, "page_size": 2}

    completed_oob = await client.get(
        "/api/v1/reviews/papers", params={"status": "completed", "page": 2, "page_size": 5}
    )
    assert completed_oob.status_code == 200, completed_oob.text
    assert completed_oob.json() == {"items": [], "total": 0, "page": 2, "page_size": 5}


@pytest.mark.asyncio
async def test_list_papers_regeneration_counts(client, db_session):
    """验证 regenerating_count / regeneration_failed_count / regenerated_pending_count 聚合计数。"""
    paper, job = await _make_import(db_session, title="重生成计数卷")
    db_session.add_all(
        [
            _build_candidate(
                job.id,
                source_order=1,
                status=CandidateStatus.rejected,
                split_evidence={"regeneration": {"status": "queued"}},
            ),
            _build_candidate(
                job.id,
                source_order=2,
                status=CandidateStatus.rejected,
                split_evidence={"regeneration": {"status": "running"}},
            ),
            _build_candidate(
                job.id,
                source_order=3,
                status=CandidateStatus.rejected,
                split_evidence={"regeneration": {"status": "failed"}},
            ),
            _build_candidate(
                job.id,
                source_order=4,
                status=CandidateStatus.review_required,
                split_evidence={"regenerated_from_id": str(uuid.uuid4())},
            ),
            _build_candidate(
                job.id,
                source_order=5,
                status=CandidateStatus.approved,
                reviewed_by=USER_ID,
            ),
            _build_candidate(
                job.id,
                source_order=6,
                status=CandidateStatus.approved,
                reviewed_by=None,
            ),
        ]
    )
    await db_session.commit()

    resp = await client.get("/api/v1/reviews/papers", params={"status": "actionable"})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["total"] == 1
    item = data["items"][0]
    assert item["paper_id"] == str(paper.id)
    assert item["total_count"] == 6
    assert item["pending_count"] == 1
    assert item["approved_count"] == 2
    assert item["manual_approved_count"] == 1
    assert item["rejected_count"] == 3
    assert item["regenerating_count"] == 2
    assert item["regeneration_failed_count"] == 1
    assert item["regenerated_pending_count"] == 1
    assert item["status"] == "approved_with_repairs"


@pytest.mark.asyncio
async def test_list_papers_excludes_superseded_candidates(client, db_session):
    """验证已被取代（superseded 或 source_order 越界）的候选题不参与计数与状态判定。"""
    p_active, j_active = await _make_import(db_session, title="含已取代候选卷")
    db_session.add_all(
        [
            _build_candidate(
                j_active.id,
                source_order=1,
                status=CandidateStatus.approved,
                reviewed_by=USER_ID,
            ),
            _build_candidate(
                j_active.id,
                source_order=2,
                status=CandidateStatus.superseded,
                split_evidence={"regeneration": {"status": "queued"}},
            ),
            _build_candidate(
                j_active.id,
                source_order=SUPERSEDED_SOURCE_ORDER_BASE + 1,
                status=CandidateStatus.review_required,
                split_evidence={
                    "regeneration": {"status": "failed"},
                    "regenerated_from_id": str(uuid.uuid4()),
                },
            ),
        ]
    )

    _p_only_superseded, j_only_superseded = await _make_import(
        db_session, title="全部已取代卷"
    )
    db_session.add(
        _build_candidate(
            j_only_superseded.id,
            source_order=1,
            status=CandidateStatus.superseded,
        )
    )
    await db_session.commit()

    actionable_resp = await client.get("/api/v1/reviews/papers", params={"status": "actionable"})
    assert actionable_resp.status_code == 200, actionable_resp.text
    assert actionable_resp.json() == {"items": [], "total": 0, "page": 1, "page_size": 20}

    completed_resp = await client.get("/api/v1/reviews/papers", params={"status": "completed"})
    assert completed_resp.status_code == 200, completed_resp.text
    completed_data = completed_resp.json()
    assert completed_data["total"] == 1
    item = completed_data["items"][0]
    assert item["paper_id"] == str(p_active.id)
    assert item["total_count"] == 1
    assert item["pending_count"] == 0
    assert item["approved_count"] == 1
    assert item["manual_approved_count"] == 1
    assert item["rejected_count"] == 0
    assert item["regenerating_count"] == 0
    assert item["regeneration_failed_count"] == 0
    assert item["regenerated_pending_count"] == 0
    assert item["status"] == "approved"

    all_resp = await client.get("/api/v1/reviews/papers", params={"status": "all"})
    assert all_resp.status_code == 200, all_resp.text
    assert all_resp.json()["total"] == 1
    assert [row["paper_id"] for row in all_resp.json()["items"]] == [str(p_active.id)]
