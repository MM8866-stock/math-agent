"""真实人工恢复闭环；仅合成来源、专用测试库与受控外部边界。

不能用 mock 人工 bundle reader 掩盖 PDF-only 来源不通的问题。
恢复/保存/确认应零外发；之后明确人工补录沿用已有异步向量投递，
本文件只记录投递、绝不执行外部任务或向量请求。
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, delete, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.models import (
    CandidateStatus,
    File,
    ImportJob,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
)
from tests.conftest import TEST_DB_SYNC_URL
from tests.mineru_region_fixtures import RecordingGateway, install_gateway
from tests.test_crop_review_recovery import _seed_failed, call, recover_body


@pytest.fixture
def workflow_sessions(clean_business_tables):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _request(method, path, body=None):
    return asyncio.run(call(method, path, body))


def _ok(method, path, body=None):
    response = _request(method, path, body)
    assert response.status_code == 200, response.text
    return response.json()


def _snapshot(candidate):
    evidence = candidate["split_evidence"]
    return {
        "version": candidate["version"],
        "bundle_hash": evidence["bundle_hash"],
        "content_hash": evidence["content_hash"],
    }


def _context(candidate_id):
    return _ok("GET", f"/question-candidates/{candidate_id}/review-context")["candidate"]


def _formal_state(sessions, paper_id):
    with sessions() as session:
        paper = session.get(Paper, paper_id)
        links = session.scalars(
            select(PaperQuestion.question_id)
            .where(PaperQuestion.paper_id == paper_id)
            .order_by(PaperQuestion.source_order)
        ).all()
        return paper.current_result_job_id, links, session.scalar(select(func.count()).select_from(Question))


def _create_and_confirm(sessions, tmp_path, monkeypatch, *, count=2, clear_current_result=False):
    seeded, sha = _seed_failed(sessions, tmp_path, monkeypatch)
    job_id = seeded["job_id"]
    # 接管前已有更晚发布的旧结果：显式固定代际时序（同事务 now() 相同，不能靠 UUID 排序）。
    with sessions() as session:
        session.get(ImportJob, job_id).created_at = datetime.now(timezone.utc) - timedelta(days=1)
        session.get(ImportJob, seeded["old_job_id"]).created_at = datetime.now(timezone.utc)
        session.commit()

    if clear_current_result:
        # 首次导入形态：尚无正式结果指针/关系；旧 Question 实体保留，旧结果任务不再是本卷结果。
        with sessions() as session:
            paper = session.get(Paper, seeded["paper_id"])
            paper.current_result_job_id = None
            session.execute(delete(PaperQuestion).where(PaperQuestion.paper_id == seeded["paper_id"]))
            session.execute(delete(ImportJob).where(ImportJob.id == seeded["old_job_id"]))
            session.commit()
    draft = _ok("POST", f"/imports/{job_id}/regions/recover", recover_body(sha))
    assert draft["questions"] == []
    questions = []
    manual = []
    for index in range(1, count + 1):
        key = f"manualq{index}"
        questions.append({
            "question_key": key,
            "source_order": index,
            "question_no": str(index),
            "section_key": None,
            "shared_material_keys": [],
            "answer_status": "source_absent",
            "solution_status": "source_absent",
            "reviewed": True,
            "parts": [],
        })
        # 人工显式输入的 0..1000 显示空间坐标，不通过解析文本/邻接猜题。
        top = 100 if index == 1 else 480
        manual.append({
            "manual_id": f"manualpart{index}",
            "question_key": key,
            "owner_type": "question",
            "owner_key": key,
            "role": "question",
            "page_no": 1,
            "rect": [80, top, 700, top + 150],
            "reason": "人工对照原页圈定",
        })
    saved = _ok("PUT", f"/imports/{job_id}/regions", {
        "expected_revision": draft["revision"],
        "manifest": {
            "schema_version": "question-regions-v2",
            "questions": questions,
            "shared_materials": [],
            "manual_regions": manual,
            "block_overrides": [],
        },
    })
    assert len(saved["questions"]) == count
    assert not saved["hard_errors"], saved
    assert all(question["valid"] and question["preview_urls"] for question in saved["questions"])
    for question in saved["questions"]:
        for preview in question["preview_urls"]:
            # Region preview DTO 的字段由既有 API 管理；实际材料在确认后逐项读取。
            assert preview
    tokens = saved["warning_tokens"]
    body = {
        "expected_revision": saved["revision"],
        "evidence_hash": saved["evidence_hash"],
        "bundle_hashes": saved["draft_bundle_hashes"],
        "accepted_warnings": tokens,
        "accepted_warning_reasons": {token: "逐页人工核对后保留" for token in tokens},
        "page_reviewed": True,
        "confirmation_mode": "individual",
    }
    confirmed = _ok("POST", f"/imports/{job_id}/regions/confirm", body)
    assert confirmed["confirmed"] is True
    assert confirmed["dispatched"] is False
    assert confirmed["candidate_count"] == count
    assert confirmed["workflow"]["phase"] == "manual_content_required"
    # 受控重传只复核同一结果，不产生第二批候选。
    assert _ok("POST", f"/imports/{job_id}/regions/confirm", body) == confirmed
    with sessions() as session:
        candidates = session.scalars(
            select(QuestionCandidate)
            .where(QuestionCandidate.import_job_id == job_id)
            .order_by(QuestionCandidate.source_order)
        ).all()
        assert len(candidates) == count
        assert all(row.status is CandidateStatus.review_required for row in candidates)
        candidate_ids = [row.id for row in candidates]
    return seeded, saved, candidate_ids


def _record_queues(monkeypatch):
    from celery.app.task import Task

    from app.api import reviews

    queue = []

    def record_task(task, *args, **kwargs):
        queue.append((task.name, args))
        return SimpleNamespace(id=str(uuid.uuid4()))

    # 即使产品错误派发了确认后的阶段任务，也只能记录，不能送入实际 broker。
    monkeypatch.setattr(Task, "apply_async", record_task)
    monkeypatch.setattr(reviews, "try_dispatch_embedding_refresh", lambda *args, **kwargs: queue.append(args))
    return queue


@pytest.mark.parametrize("clear_current_result", [False, True], ids=["published", "null-anchor"])
def test_pdf_only_confirmation_source_edit_review_and_finalization(
    workflow_sessions, tmp_path, monkeypatch, clear_current_result,
):
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    queue = _record_queues(monkeypatch)
    seeded, saved, ids = _create_and_confirm(
        workflow_sessions, tmp_path, monkeypatch, clear_current_result=clear_current_result,
    )
    job_id, paper_id = seeded["job_id"], seeded["paper_id"]
    original = _formal_state(workflow_sessions, paper_id)
    if clear_current_result:
        # NULL 指针不得让首次导入的恢复任务在按 paper 查询时整体不可见。
        assert original[0] is None
        assert original[1] == []
        assert original[2] == 2
    else:
        assert original[0] == seeded["old_job_id"]
        assert original[1] == seeded["old_question_ids"]
        assert original[2] == 2
    assert queue == []
    assert (gateway.label_calls, gateway.vision_calls, gateway.embed_calls) == (0, 0, 0)

    # 现有按 paper 打开的工作台必须选新恢复任务，不能因保留旧结果指针而掉回旧卷。
    paper_rows = _ok("GET", f"/reviews/papers/{paper_id}/candidates")
    assert {row["id"] for row in paper_rows["items"]} == {str(key) for key in ids}
    for candidate_id in ids:
        candidate = _context(candidate_id)
        assert candidate["question_type"] == "unknown"
        assert candidate["stem_text"] == ""
        assert candidate["split_evidence"]["manual_content_required"] is True
        assert candidate["split_evidence"]["requires_human_review"] is True
        source = _ok("GET", f"/question-candidates/{candidate_id}/source-comparison")
        assert source["source_type"] == "pdf_manual"
        assert source["parts"]
        pdf = _request("GET", source["crop_pdf_path"])
        assert pdf.status_code == 200, pdf.text
        assert pdf.content.startswith(b"%PDF")
        for part in source["parts"]:
            png = _request("GET", part["image_path"])
            assert png.status_code == 200, png.text
            assert png.content.startswith(b"\x89PNG\r\n\x1a\n")
        missing = _request("POST", f"/question-candidates/{candidate_id}/approve", _snapshot(candidate))
        assert missing.status_code in (400, 409), missing.text

    assert _formal_state(workflow_sessions, paper_id) == original
    first = _context(ids[0])
    # 来源已经确认不等于题目语义完整；即使录入正文，unknown 也不能通过。
    first = _ok("PATCH", f"/question-candidates/{ids[0]}", {
        **_snapshot(first), "stem_text": "人工核对后的第一道题",
    })
    unknown = _request("POST", f"/question-candidates/{ids[0]}/approve", _snapshot(first))
    assert unknown.status_code in (400, 409), unknown.text
    assert _formal_state(workflow_sessions, paper_id) == original

    for index, candidate_id in enumerate(ids):
        candidate = _context(candidate_id)
        edited = _ok("PATCH", f"/question-candidates/{candidate_id}", {
            **_snapshot(candidate),
            "stem_text": f"人工逐页核实的第{index + 1}题正文",
            "question_type": "subjective",
        })
        assert edited["split_evidence"]["manual_content_required"] is False
        assert edited["split_evidence"]["requires_human_review"] is True
        assert "human_approval" not in edited["split_evidence"]
        assert edited["status"] == "review_required"
        approved = _ok("POST", f"/question-candidates/{candidate_id}/approve", _snapshot(edited))
        if index == 0:
            assert approved["formal_question"] is None
            assert _formal_state(workflow_sessions, paper_id) == original

    finalized = _ok("GET", f"/imports/{job_id}")
    assert finalized["workflow"]["phase"] == "finalized"
    assert finalized["status"] == "succeeded"
    current_job, new_links, count = _formal_state(workflow_sessions, paper_id)
    assert current_job == job_id
    assert len(new_links) == 2
    assert not set(new_links).intersection(seeded["old_question_ids"])
    assert count == 4
    with workflow_sessions() as session:
        assert all(session.get(Question, key) is not None for key in seeded["old_question_ids"])
    # 人工内容保存可投递现有向量刷新，但没有执行网络模型或恢复阶段隐式向量调用。
    assert queue
    assert (gateway.label_calls, gateway.vision_calls, gateway.embed_calls) == (0, 0, 0)
    assert saved["revision"] >= 1


def test_reopen_invalidates_confirmed_manual_candidates_and_materials(workflow_sessions, tmp_path, monkeypatch):
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    queue = _record_queues(monkeypatch)
    seeded, saved, ids = _create_and_confirm(workflow_sessions, tmp_path, monkeypatch, count=1)
    original = _formal_state(workflow_sessions, seeded["paper_id"])
    old = _context(ids[0])
    reopened = _ok("POST", f"/imports/{seeded['job_id']}/regions/reopen", {
        "expected_revision": saved["revision"],
    })
    assert reopened["workflow"]["phase"] == "crop_review"
    stale_source = _request("GET", f"/question-candidates/{ids[0]}/source-materials/pdf")
    assert stale_source.status_code in (400, 403, 404, 409, 422), stale_source.text
    if stale_source.status_code == 422:
        assert stale_source.json()["error"]["code"] == "DRAFT_NOT_PUBLISHABLE"
    stale_approval = _request("POST", f"/question-candidates/{ids[0]}/approve", _snapshot(old))
    assert stale_approval.status_code in (400, 403, 404, 409, 422), stale_approval.text
    if stale_approval.status_code == 422:
        assert stale_approval.json()["error"]["code"] == "DRAFT_NOT_PUBLISHABLE"
    stale_edit = _request("PATCH", f"/question-candidates/{ids[0]}", {
        **_snapshot(old), "stem_text": "旧页面迟到的编辑",
    })
    assert stale_edit.status_code in (400, 403, 404, 409, 422), stale_edit.text
    if stale_edit.status_code == 422:
        assert stale_edit.json()["error"]["code"] == "DRAFT_NOT_PUBLISHABLE"
    assert _formal_state(workflow_sessions, seeded["paper_id"]) == original
    assert queue == []
    assert (gateway.label_calls, gateway.vision_calls, gateway.embed_calls) == (0, 0, 0)


@pytest.mark.parametrize("tampered", ["source_pdf", "crop_pdf", "part_png"])
def test_manual_material_tampering_is_rejected(workflow_sessions, tmp_path, monkeypatch, tampered):
    from app.config import settings

    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    queue = _record_queues(monkeypatch)
    seeded, _saved, ids = _create_and_confirm(workflow_sessions, tmp_path, monkeypatch, count=1)
    original = _formal_state(workflow_sessions, seeded["paper_id"])
    candidate = _context(ids[0])
    materials = candidate["split_evidence"]["materials"]
    with workflow_sessions() as session:
        job = session.get(ImportJob, seeded["job_id"])
        if tampered == "source_pdf":
            file = session.get(File, uuid.UUID(str(job.stage_outputs["preparing_pdf"]["file_id"])))
        else:
            wanted = materials["crop_pdf_sha256"] if tampered == "crop_pdf" else materials["image_sha256"][0]
            file = session.scalars(select(File).where(File.sha256 == wanted)).one()
        path = settings.STORAGE_ROOT / file.storage_key
        path.write_bytes(path.read_bytes() + b"\n%tampered-asset\n")

    material = _request("GET", f"/question-candidates/{ids[0]}/source-materials/pdf")
    assert material.status_code in (400, 403, 404, 409, 422), material.text
    bad_edit = _request("PATCH", f"/question-candidates/{ids[0]}", {
        **_snapshot(candidate), "stem_text": "试图使用已换源的裁片",
    })
    assert bad_edit.status_code in (400, 403, 404, 409, 422), bad_edit.text
    assert _formal_state(workflow_sessions, seeded["paper_id"]) == original
    with workflow_sessions() as session:
        row = session.get(QuestionCandidate, uuid.UUID(str(candidate["id"])))
        assert row.stem_text == ""
        assert row.version == candidate["version"]
        # 被拒绝的编辑不得改写已确认资产摘要或 bundle 摘要。
        assert row.split_evidence["materials"] == materials
        assert row.split_evidence["bundle_hash"] == candidate["split_evidence"]["bundle_hash"]
        assert session.scalar(select(func.count()).select_from(QuestionCandidate)) == 1
    assert queue == []
    assert (gateway.label_calls, gateway.vision_calls, gateway.embed_calls) == (0, 0, 0)
