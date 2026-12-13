"""历史专项：走真实审核路由和数据库，严格限定配图关系。"""
from copy import deepcopy
import json
from datetime import datetime, timedelta, timezone
from uuid import UUID, uuid4

from sqlalchemy import select

from app.auth.identity import Identity, UserRole
from app.models import AuditEvent, CandidateStatus, ImportJobStatus, Paper
from app.services.questions.reprint_repair import repair_scope
from app.services.questions.source_review import content_hash_of, human_approval_payload
from tests.mineru_region_fixtures import ADMIN
from tests.test_figure_duplicates import _seed
from tests.test_mineru_reuse_integration import sessions as _sessions
from tests.test_visual_reparse import http_request

sessions = _sessions


def _request(job, row):
    ids = [f["figure_id"] for f in row.split_evidence["figure_refs"]]
    return {
        **repair_scope(job, row), "confirmed": True,
        "pairs": [{"figure_id": ids[1], "kept_figure_id": ids[0], "reason": "同图，无增补",
                   "visual_evidence": "两图顶点与虚实线一致，无新增标注"}],
    }


def _post(row, body, identity=ADMIN):
    return http_request("POST", f"/api/v1/question-candidates/{row.id}/reprint-repairs", body, identity)


def test_repair_and_restore_only_relations_never_approvals(sessions, tmp_path, monkeypatch):
    with sessions() as db:
        job, row = _seed(db, tmp_path, monkeypatch)
        row.solution_text = "已人工修订，不可覆盖"
        evidence = {**row.split_evidence, "human_content_edited": True, "content_hash": content_hash_of(row)}
        row.split_evidence = evidence
        row.status = CandidateStatus.approved
        row.reviewed_by = ADMIN.user_id
        row.reviewed_at = datetime.now(timezone(timedelta(hours=8)))
        approval = human_approval_payload(row, actor_user_id=ADMIN.user_id, decision="approve",
                                          bundle_hash=evidence["bundle_hash"], content_hash=content_hash_of(row))
        row.split_evidence = {**evidence, "human_approval": approval}
        db.commit()
        original = deepcopy(row.figures)
        request = _request(job, row)
        db.refresh(row)
        assert request == _request(job, row)
        response = _post(row, request)
        assert response.status_code == 200, response.text
        receipt = response.json()
        assert not receipt["replayed"] and receipt["excluded"] == 1
        assert _post(row, request).json()["replayed"]
        db.refresh(row)
        assert row.status == CandidateStatus.review_required
        assert not row.reviewed_by and "human_approval" not in row.split_evidence
        assert row.figures[1]["duplicate_origin"] == "manual"
        event = db.get(AuditEvent, UUID(receipt["event_id"]))
        assert event.changes["before"]["approval"]["human_approval"] == approval
        assert event.changes["after"]["figures"] == row.figures
        restore = {**receipt["next_scope"], "restore_event_id": receipt["event_id"], "confirmed": True}
        assert _post(row, {**restore, "restore_event_id": str(uuid4())}).status_code >= 400
        result = _post(row, restore)
        assert result.status_code == 200, result.text
        assert _post(row, restore).json()["replayed"]
        db.refresh(row)
        assert row.figures == original and row.solution_text == "已人工修订，不可覆盖"
        assert row.status == CandidateStatus.review_required
        assert _post(row, request).status_code >= 400
        assert _post(row, _request(job, row)).status_code == 200


def test_conflicts_authority_and_live_jobs_fail_closed(sessions, tmp_path, monkeypatch):
    with sessions() as db:
        job, row = _seed(db, tmp_path, monkeypatch)
        original = deepcopy(row.figures)
        request = _request(job, row)
        assert _post(row, request, Identity(uuid4(), UserRole.user)).status_code == 403
        for delta in (
            {"candidate_id": str(uuid4())}, {"paper_id": str(uuid4())}, {"job_id": str(uuid4())},
            {"version": row.version + 1}, {"content_hash": "0"*64}, {"review_hash": "0"*64},
            {"bundle_hash": "0"*64}, {"status": "approved"}, {"confirmed": False},
            {"pairs": request["pairs"] * 2}, {"pairs": [{**request["pairs"][0], "figure_id": "foreign"}]},
            {"pairs": []}, {"solution_text": "禁止夹带正文编辑"},
        ):
            assert 400 <= _post(row, {**request, **delta}).status_code < 500
        job.status = ImportJobStatus.running
        db.commit()
        assert _post(row, request).status_code >= 400
        job.status = ImportJobStatus.succeeded
        db.get(Paper, job.paper_id).current_result_job_id = job.id
        db.commit()
        assert _post(row, request).status_code >= 400
        db.refresh(row)
        assert row.figures == original and row.version == request["version"]
        assert not db.scalar(select(AuditEvent.id).where(AuditEvent.action == "review.reprints_applied"))


def test_restore_conflict_after_review_edit(sessions, tmp_path, monkeypatch):
    with sessions() as db:
        job, row = _seed(db, tmp_path, monkeypatch)
        receipt = _post(row, _request(job, row)).json()
        db.refresh(row)
        row.notes_text = "此后有人工修订"
        row.split_evidence = {**row.split_evidence, "content_hash": content_hash_of(row)}
        db.commit()
        for scope in (receipt["next_scope"], repair_scope(job, row)):
            response = _post(row, {**scope, "confirmed": True, "restore_event_id": receipt["event_id"]})
            assert 400 <= response.status_code < 500
        db.refresh(row)
        assert row.notes_text == "此后有人工修订" and row.figures[1]["duplicate_of"]



def test_in_flight_reparse_blocks_freshly_generated_scope(sessions, tmp_path, monkeypatch):
    from app.services.questions.reprint_repair import repair_blocked

    with sessions() as db:
        job, row = _seed(db, tmp_path, monkeypatch)
        for state in ("queued", "running"):
            row.split_evidence = {**row.split_evidence, "regeneration": {"status": state, "id": str(uuid4())}}
            db.commit()
            assert repair_blocked(row)
            request = _request(job, row)
            assert 400 <= _post(row, request).status_code < 500
            db.refresh(row)
            assert row.version == request["version"] and row.split_evidence["regeneration"]["status"] == state
        for malformed in ({}, [], ""):
            row.split_evidence = {**row.split_evidence, "regeneration": malformed}
            assert repair_blocked(row)
        row.split_evidence = {**row.split_evidence, "regeneration": {"status": "completed"}}
        assert not repair_blocked(row)



def test_visual_preview_requires_all_current_figures_and_never_auto_confirms(sessions, tmp_path, monkeypatch):
    from tests.test_pdf_reprint_audit import audit

    with sessions() as db:
        job, row = _seed(db, tmp_path, monkeypatch)
        db.rollback()
        db.connection().exec_driver_sql("SET TRANSACTION READ ONLY")
        original = deepcopy(row.figures)
        first = tmp_path / "first"
        report = audit._visual_preview(db, job, [row], first, {})
        assert report == {"questions": 1, "review_forms": 0, "unresolved": 3}
        assert first.stat().st_mode & 0o777 == 0o700
        assert len(list(first.glob("*-figure-*.png"))) == 3
        data = json.loads((first / "decisions.json").read_text())
        decision = data[str(row.id)]
        decision["pairs"] = _request(job, row)["pairs"]
        decision["keep"] = [decision["pairs"][0]["kept_figure_id"]]
        incomplete = audit._visual_preview(db, job, [row], tmp_path / "incomplete", data)
        assert incomplete["review_forms"] == 0 and incomplete["unresolved"] == 1
        decision["keep"].append(row.split_evidence["figure_refs"][2]["figure_id"])
        final = tmp_path / "final"
        report = audit._visual_preview(db, job, [row], final, data)
        assert report["review_forms"] == 1 and report["unresolved"] == 0
        exported, = final.glob("review-*.json")
        assert json.loads(exported.read_text()) == {**_request(job, row), "confirmed": False}
        assert not db.dirty and row.figures == original
        row.split_evidence = {**row.split_evidence, "regeneration": {"status": "queued"}}
        decision["scope"] = repair_scope(job, row)
        with db.no_autoflush:
            blocked = audit._visual_preview(db, job, [row], tmp_path / "blocked", data)
        assert blocked["review_forms"] == 0
        db.rollback()
