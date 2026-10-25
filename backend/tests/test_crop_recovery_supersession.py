"""恢复草稿的并发终审反例：接管后出现更新正式结果时不得切换关系。

对照（父 workflow 用例）：旧较晚结果在接管前已存在，属于显式历史接管，
允许完整终审；本文件只覆盖"确认后才出现更新的 succeeded 结果"。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.models import ImportJob, ImportJobStage, ImportJobStatus, ImportJobType, Paper, PaperQuestion, Question, QuestionCandidate
from tests.conftest import TEST_DB_SYNC_URL
from tests.mineru_region_fixtures import RecordingGateway, install_gateway
from tests.test_crop_review_recovery_workflow import (
    _context,
    _create_and_confirm,
    _formal_state,
    _ok,
    _record_queues,
    _request,
    _snapshot,
)


@pytest.fixture
def supersession_sessions(clean_business_tables):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _publish_newer_result(sessions, seeded):
    """在接管确认之后写入一份更新的 succeeded 结果，并切换当前正式结果。"""
    with sessions() as session:
        recovery = session.get(ImportJob, seeded["job_id"])
        newer = ImportJob(
            batch_id=recovery.batch_id,
            paper_id=seeded["paper_id"],
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.succeeded,
            current_stage=ImportJobStage.routing,
            stage_inputs={"pipeline_version": "mineru-region-v1"},
            stage_outputs={"question_review": {"status": "finalized"}},
            stage_states={"routing": {"status": "succeeded"}},
        )
        session.add(newer)
        session.flush()
        link = PaperQuestion(
            paper_id=seeded["paper_id"],
            question_id=seeded["old_question_ids"][0],
            linked_by_job_id=newer.id,
            source_order=100,
        )
        session.add(link)
        paper = session.get(Paper, seeded["paper_id"])
        paper.current_result_job_id = newer.id
        session.commit()
        return newer.id


def test_newer_success_after_confirmation_blocks_the_late_finalize(
    supersession_sessions, tmp_path, monkeypatch,
):
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    queue = _record_queues(monkeypatch)
    seeded, _saved, ids = _create_and_confirm(supersession_sessions, tmp_path, monkeypatch, count=1)
    candidate_id = ids[0]
    # 先把正文补录完整，让终审走到"关系切换"门，而不是内容未就绪门。
    edited = _ok("PATCH", f"/question-candidates/{candidate_id}", {
        **_snapshot(_context(candidate_id)),
        "stem_text": "人工核对的恢复题正文",
        "question_type": "subjective",
    })
    snapshot = _snapshot(edited)

    newer_job_id = _publish_newer_result(supersession_sessions, seeded)
    before = _formal_state(supersession_sessions, seeded["paper_id"])
    assert before[0] == newer_job_id

    queued_before = len(queue)
    approved = _request("POST", f"/question-candidates/{candidate_id}/approve", snapshot)
    assert approved.status_code in (409, 422), approved.text
    assert approved.json()["error"]["code"] in ("DRAFT_NOT_PUBLISHABLE", "VERSION_CONFLICT")

    after = _formal_state(supersession_sessions, seeded["paper_id"])
    assert after == before
    with supersession_sessions() as session:
        assert session.scalar(select(func.count()).select_from(Question)) == before[2]
        assert session.scalar(select(func.count()).select_from(PaperQuestion)) == len(before[1])
        assert session.get(ImportJob, seeded["job_id"]).status is ImportJobStatus.awaiting_region_review
    # 内容编辑本身可以排队向量刷新；被拒绝的终审不得新增任何外发。
    assert len(queue) == queued_before
    assert (gateway.label_calls, gateway.vision_calls, gateway.embed_calls) == (0, 0, 0)


def _recovery_state(sessions, job_id):
    with sessions() as session:
        regions = (session.get(ImportJob, job_id).stage_outputs or {}).get("regions") or {}
        return dict(regions.get("recovery") or {})


def _bump_paper_version(sessions, paper_id):
    """模拟接管后试卷元数据被并发修改：乐观锁版本前进，正式结果指针不变。"""
    with sessions() as session:
        session.execute(text("update papers set version = version + 1 where id = :id"), {"id": paper_id})
        session.commit()


def _add_failed_generation(sessions, seeded):
    """接管后同卷又出现一次失败处理：新的处理代际，正式结果指针不变。"""
    with sessions() as session:
        recovery = session.get(ImportJob, seeded["job_id"])
        failed = ImportJob(
            batch_id=recovery.batch_id,
            paper_id=seeded["paper_id"],
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.failed,
            current_stage=ImportJobStage.mineru,
            error_code="REGION_LABELS_INVALID",
            stage_inputs={"pipeline_version": "mineru-region-v1", "crop_recovery_policy": "pdf-draft-v1"},
        )
        session.add(failed)
        session.commit()
        return failed.id


def _reject_edit_and_finalize(supersession_sessions, seeded, candidate_id, snapshot, gateway, queue, expected_stem=""):
    queued_before = len(queue)
    before = _formal_state(supersession_sessions, seeded["paper_id"])
    edit = _request("PATCH", f"/question-candidates/{candidate_id}", {
        **snapshot, "stem_text": "并发变化后仍试图写入的正文", "question_type": "subjective",
    })
    assert edit.status_code in (409, 422), edit.text
    approved = _request("POST", f"/question-candidates/{candidate_id}/approve", snapshot)
    assert approved.status_code in (409, 422), approved.text
    assert approved.json()["error"]["code"] in ("DRAFT_NOT_PUBLISHABLE", "VERSION_CONFLICT")
    assert _formal_state(supersession_sessions, seeded["paper_id"]) == before
    with supersession_sessions() as session:
        row = session.get(QuestionCandidate, uuid.UUID(str(candidate_id)))
        assert row.stem_text == expected_stem
        assert row.version == snapshot["version"]
        assert session.scalar(select(func.count()).select_from(Question)) == before[2]
        assert session.scalar(select(func.count()).select_from(PaperQuestion)) == len(before[1])
    assert len(queue) == queued_before
    assert (gateway.label_calls, gateway.vision_calls, gateway.embed_calls) == (0, 0, 0)


def test_paper_version_change_after_takeover_rejects_write_and_finalize(
    supersession_sessions, tmp_path, monkeypatch,
):
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    queue = _record_queues(monkeypatch)
    seeded, _saved, ids = _create_and_confirm(supersession_sessions, tmp_path, monkeypatch, count=1)
    candidate = _context(ids[0])
    _bump_paper_version(supersession_sessions, seeded["paper_id"])
    _reject_edit_and_finalize(supersession_sessions, seeded, ids[0], _snapshot(candidate), gateway, queue)


def test_new_failed_generation_after_takeover_rejects_write_and_finalize(
    supersession_sessions, tmp_path, monkeypatch,
):
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    queue = _record_queues(monkeypatch)
    seeded, _saved, ids = _create_and_confirm(supersession_sessions, tmp_path, monkeypatch, count=1)
    candidate = _context(ids[0])
    _add_failed_generation(supersession_sessions, seeded)
    _reject_edit_and_finalize(supersession_sessions, seeded, ids[0], _snapshot(candidate), gateway, queue)


def test_recover_replay_does_not_recapture_newer_generations(
    supersession_sessions, tmp_path, monkeypatch,
):
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    queue = _record_queues(monkeypatch)
    seeded, _saved, ids = _create_and_confirm(supersession_sessions, tmp_path, monkeypatch, count=1)
    before = _recovery_state(supersession_sessions, seeded["job_id"])
    assert before.get("operation_id") and before.get("source_sha256")
    candidate = _context(ids[0])
    _bump_paper_version(supersession_sessions, seeded["paper_id"])
    _add_failed_generation(supersession_sessions, seeded)

    replay = _request("POST", f"/imports/{seeded['job_id']}/regions/recover", {
        "operation_id": before["operation_id"],
        "expected_source_sha256": before["source_sha256"],
        "expected_revision": None,
        "expected_evidence_hash": None,
    })
    assert replay.status_code in (200, 409, 422), replay.text
    # 幂等重放不得把新的代际/版本状态吸收为重新授权：持久恢复快照必须逐字段不变。
    assert _recovery_state(supersession_sessions, seeded["job_id"]) == before

    _reject_edit_and_finalize(supersession_sessions, seeded, ids[0], _snapshot(candidate), gateway, queue)


def test_service_level_candidate_edit_rejects_tampered_crop_pdf_without_side_effects(
    supersession_sessions, tmp_path, monkeypatch,
):
    """不经 HTTP 直接调用 update_candidate 也必须强读已确认裁片并拒绝篡改。"""
    import asyncio

    from app.config import settings
    from app.models import AuditEvent, File
    from app.services.questions.review import update_candidate
    from app.api.dependencies import Identity, UserRole
    from app.utils.errors import BusinessError, ErrorCode
    from tests.conftest import TestSessionLocal, USER_ID

    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    queue = _record_queues(monkeypatch)
    seeded, _saved, ids = _create_and_confirm(supersession_sessions, tmp_path, monkeypatch, count=1)
    candidate_id = ids[0]
    candidate = _context(candidate_id)
    materials = candidate["split_evidence"]["materials"]
    with supersession_sessions() as session:
        file = session.scalars(select(File).where(File.sha256 == materials["crop_pdf_sha256"])).one()
        path = settings.STORAGE_ROOT / file.storage_key
        path.write_bytes(path.read_bytes() + b"\n%service-tamper\n")
        before_audit = session.scalar(select(func.count()).select_from(AuditEvent))

    async def edit():
        async with TestSessionLocal() as session:
            row = await session.get(QuestionCandidate, uuid.UUID(str(candidate_id)))
            await update_candidate(
                session,
                candidate=row,
                values={"stem_text": "绕过 HTTP 的编辑"},
                identity=Identity(user_id=USER_ID, role=UserRole.admin),
            )
            await session.commit()

    with pytest.raises(BusinessError) as caught:
        asyncio.run(edit())
    assert caught.value.code in {
        ErrorCode.DRAFT_NOT_PUBLISHABLE,
        ErrorCode.VERSION_CONFLICT,
        ErrorCode.RESOURCE_NOT_FOUND,
    }

    with supersession_sessions() as session:
        row = session.get(QuestionCandidate, uuid.UUID(str(candidate_id)))
        assert row.stem_text == ""
        assert row.version == candidate["version"]
        assert row.split_evidence["materials"] == materials
        assert session.scalar(select(func.count()).select_from(AuditEvent)) == before_audit
        assert session.scalar(select(func.count()).select_from(QuestionCandidate)) == 1
    assert queue == []
    assert (gateway.label_calls, gateway.vision_calls, gateway.embed_calls) == (0, 0, 0)


def test_confirmed_recovery_without_authority_fails_closed_on_save(
    supersession_sessions, tmp_path, monkeypatch,
):
    """缺 authority 的已确认恢复不得热补或继续保存。"""
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    queue = _record_queues(monkeypatch)
    seeded, saved, ids = _create_and_confirm(supersession_sessions, tmp_path, monkeypatch, count=1)
    job_id = seeded["job_id"]
    with supersession_sessions() as session:
        job = session.get(ImportJob, job_id)
        outputs = dict(job.stage_outputs)
        regions = dict(outputs["regions"])
        recovery = dict(regions["recovery"])
        recovery.pop("authority", None)
        regions["recovery"] = recovery
        outputs["regions"] = regions
        job.stage_outputs = outputs
        session.commit()
        before_revision = regions["revision"]

    response = _request("PUT", f"/imports/{job_id}/regions", {
        "expected_revision": saved["revision"],
        "manifest": {
            "schema_version": "question-regions-v2",
            "questions": saved["questions"],
            "shared_materials": [],
            "block_overrides": [],
            "manual_regions": [],
        },
    })
    assert response.status_code in (400, 409, 422), response.text
    with supersession_sessions() as session:
        job = session.get(ImportJob, job_id)
        assert (job.stage_outputs["regions"]).get("revision") == before_revision
        assert "authority" not in job.stage_outputs["regions"]["recovery"]
    assert queue == []
