"""裁剪审核恢复：失败 PDF/MinerU 任务的人工接管与待补录草稿。

这些用例按冻结的 HTTP 契约（api-contract.md）验证，不依赖恢复模块的内部函数名：
- 失败任务可被本人/管理员显式接管，接管零外部调用、不派发自动阶段；
- 非 owner 既不能接管，也不能从详情/列表看到来源摘要；
- PDF-only 空草稿可保存但不能确认，恢复原因与未分配状态可见；
- 历史任务（无 crop_recovery_policy）保持原有失败行为。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import asyncio
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.config import settings
from app.database import get_async_session, get_source_material_session
from app.models import (
    File,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
)
from app.services.imports.stages.mineru import run_mineru
from app.utils.security import create_jwt_token
from tests.conftest import TEST_DB_SYNC_URL, TestSessionLocal
from tests.mineru_region_fixtures import (
    ADMIN,
    FakeMinerUClient,
    RecordingGateway,
    install_gateway,
    mineru_result,
    seed_region_job,
)

POLICY = "pdf-draft-v1"
PDF_ONLY_KEYS = {"schema_version", "policy", "source_mode", "reason_code", "operation_id", "source_sha256"}


@pytest.fixture
def sessions(clean_business_tables):
    """同步 session 工厂，绑定专用 questionbank_test；用完释放连接池。"""
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _source_sha(session, job_id: uuid.UUID) -> str:
    """从 preparing_pdf 阶段输出取源 PDF 摘要。"""
    job = session.get(ImportJob, job_id)
    file_id = job.stage_outputs["preparing_pdf"]["file_id"]
    file = session.get(File, uuid.UUID(str(file_id)))
    return file.sha256


def _seed_failed(sessions, tmp_path, monkeypatch, *, policy: str | None = POLICY, mineru: bool = False):
    """种一个真实失败的 PDF/MinerU 任务：失败时还没有任何区域草稿。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    with sessions() as session:
        seeded = seed_region_job(session, settings.STORAGE_ROOT)
        job = session.get(ImportJob, seeded["job_id"])
        if mineru:
            run_mineru(session, seeded["job_id"], client=FakeMinerUClient(mineru_result(tmp_path)))
            session.refresh(job)
        inputs = dict(job.stage_inputs)
        inputs.pop("crop_recovery_policy", None)
        if policy is not None:
            inputs["crop_recovery_policy"] = policy
        job.stage_inputs = inputs
        job.status = ImportJobStatus.failed
        job.current_stage = ImportJobStage.locating_questions if mineru else ImportJobStage.mineru
        job.error_code = "REGION_LABELS_INVALID"
        job.error_detail = "标签结果无法用于切题"
        session.commit()
        sha = _source_sha(session, seeded["job_id"])
    return seeded, sha


async def call(method: str, path: str, body: dict | None = None, *, role: str | None = "admin", user_id=None):
    """以真实 JWT 身份调用 API；测试库连接每次请求独立提交。"""
    from app.main import app

    if not path.startswith("/api/v1"):
        path = "/api/v1" + path

    async def session():
        async with TestSessionLocal() as db:
            yield db
            await db.commit()

    app.dependency_overrides[get_async_session] = session
    app.dependency_overrides[get_source_material_session] = session
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as http:
            headers = (
                {}
                if role is None
                else {"Authorization": f"Bearer {create_jwt_token(str(user_id or ADMIN.user_id), role)}"}
            )
            return await http.request(method, path, json=body, headers=headers)
    finally:
        app.dependency_overrides.clear()


def recover_body(sha: str, *, operation_id=None, expected_revision=None, expected_evidence_hash=None):
    """恢复请求体：来源摘要必须与真实 PDF 一致，其余为期望修订/证据。"""
    return {
        "operation_id": str(operation_id or uuid.uuid4()),
        "expected_source_sha256": sha,
        "expected_revision": expected_revision,
        "expected_evidence_hash": expected_evidence_hash,
    }


def _detail_workflow(detail: dict) -> dict:
    """详情里的业务阶段；历史响应没有 workflow 时返回空。"""
    return detail.get("workflow") or {}


def test_failed_pdf_job_exposes_authorized_recovery_state(sessions, tmp_path, monkeypatch):
    """失败 PDF 任务在详情里暴露可接管状态，接管后是 PDF-only 空草稿。"""
    seeded, sha = _seed_failed(sessions, tmp_path, monkeypatch)
    job_id = seeded["job_id"]

    detail = asyncio.run(call("GET", f"/imports/{job_id}")).json()
    # 接管前不投影业务阶段；恢复可用性与来源快照必须已经完整。
    assert detail.get("workflow") is None, detail
    recovery = detail.get("crop_recovery") or {}
    assert recovery.get("available") is True, detail
    assert recovery.get("expected_source_sha256") == sha
    assert recovery.get("reason_code")

    taken = asyncio.run(call("POST", f"/imports/{job_id}/regions/recover", recover_body(sha)))
    assert taken.status_code == 200, taken.text
    draft = taken.json()
    assert draft["schema_version"] == "question-regions-v2"
    assert draft["pipeline_version"] == "mineru-region-v1"
    assert draft["recovery"]["schema_version"] == "crop-review-draft-v1"
    assert draft["recovery"]["policy"] == POLICY
    assert draft["recovery"]["source_mode"] == "pdf_only"
    assert draft["recovery"]["requires_manual_confirmation"] is True
    assert draft["recovery"]["manual_content_required"] is True
    assert draft["recovery"]["source_sha256"] == sha
    assert draft["recovery"]["operation_id"]
    assert isinstance(draft["recovery"]["issues"], list)
    assert draft["recovery"]["unassigned_block_ids"] == []
    assert draft["recovery"]["conflicting_block_ids"] == []
    assert draft["blocks"] == []
    assert draft["questions"] == []
    assert len(draft["pages"]) >= 1
    assert draft["workflow"]["phase"] == "crop_review"
    capabilities = draft["capabilities"]
    assert capabilities["create_question"] is True
    assert capabilities["confirm"] is True
    assert capabilities["manual_content"] is True

    reread = asyncio.run(call("GET", f"/imports/{job_id}/regions")).json()
    assert reread["revision"] == draft["revision"]
    assert reread["recovery"]["operation_id"] == draft["recovery"]["operation_id"]


def test_recover_is_idempotent_for_one_operation_and_rejects_another(sessions, tmp_path, monkeypatch):
    """同一 operation 重放幂等；换 operation 或换来源摘要必须冲突而不是覆盖。"""
    seeded, sha = _seed_failed(sessions, tmp_path, monkeypatch)
    job_id = seeded["job_id"]
    body = recover_body(sha)

    first = asyncio.run(call("POST", f"/imports/{job_id}/regions/recover", body))
    assert first.status_code == 200, first.text
    again = asyncio.run(call("POST", f"/imports/{job_id}/regions/recover", body))
    assert again.status_code == 200, again.text
    assert again.json()["revision"] == first.json()["revision"]
    assert again.json()["recovery"]["operation_id"] == body["operation_id"]

    other = asyncio.run(call("POST", f"/imports/{job_id}/regions/recover", recover_body(sha)))
    assert other.status_code in (400, 409), other.text

    tampered = asyncio.run(
        call("POST", f"/imports/{job_id}/regions/recover", recover_body("0" * 64))
    )
    assert tampered.status_code in (400, 409), tampered.text


def test_recover_rejects_succeeded_or_unknown_jobs(sessions, tmp_path, monkeypatch):
    """已成功/不存在的任务不能被接管，避免覆盖已接受结果。"""
    seeded, sha = _seed_failed(sessions, tmp_path, monkeypatch)
    job_id = seeded["job_id"]
    with sessions() as session:
        job = session.get(ImportJob, job_id)
        job.status = ImportJobStatus.succeeded
        session.commit()

    rejected = asyncio.run(call("POST", f"/imports/{job_id}/regions/recover", recover_body(sha)))
    assert rejected.status_code in (400, 409), rejected.text

    missing = asyncio.run(call("POST", f"/imports/{uuid.uuid4()}/regions/recover", recover_body(sha)))
    assert missing.status_code == 404, missing.text


def test_non_owner_cannot_see_hashes_or_take_over(sessions, tmp_path, monkeypatch):
    """非本人/非管理员既看不到来源摘要，也不能接管失败任务。"""
    seeded, sha = _seed_failed(sessions, tmp_path, monkeypatch)
    job_id = seeded["job_id"]
    stranger = uuid.uuid4()

    detail = asyncio.run(call("GET", f"/imports/{job_id}", role="user", user_id=stranger))
    assert detail.status_code in (403, 404), detail.text
    if detail.status_code == 200:
        assert "expected_source_sha256" not in (detail.json().get("crop_recovery") or {})

    listing = asyncio.run(call("GET", "/imports", role="user", user_id=stranger))
    assert listing.status_code == 200, listing.text
    for row in listing.json().get("items", listing.json() if isinstance(listing.json(), list) else []):
        recovery = row.get("crop_recovery") or {}
        assert recovery.get("available") is not True
        assert not recovery.get("expected_source_sha256")
        assert not recovery.get("expected_evidence_hash")

    taken = asyncio.run(
        call("POST", f"/imports/{job_id}/regions/recover", recover_body(sha), role="user", user_id=stranger)
    )
    assert taken.status_code in (403, 404), taken.text


def test_recover_never_dispatches_or_calls_a_model(sessions, tmp_path, monkeypatch):
    """接管与保存只读来源、零外部调用；恢复不派发任何自动阶段。"""
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    dispatched: list = []
    from app.api import imports as imports_api

    monkeypatch.setattr(imports_api, "dispatch_import_job", type("Task", (), {"delay": staticmethod(dispatched.append)}))

    seeded, sha = _seed_failed(sessions, tmp_path, monkeypatch)
    job_id = seeded["job_id"]
    taken = asyncio.run(call("POST", f"/imports/{job_id}/regions/recover", recover_body(sha)))
    assert taken.status_code == 200, taken.text
    assert gateway.label_calls == 0
    assert gateway.vision_calls == 0
    assert gateway.embed_calls == 0
    assert dispatched == []


def test_pdf_only_draft_can_be_saved_empty_but_not_confirmed(sessions, tmp_path, monkeypatch):
    """空草稿可读、可逐页预览、可保存，但不能确认进入下游。"""
    seeded, sha = _seed_failed(sessions, tmp_path, monkeypatch)
    job_id = seeded["job_id"]
    taken = asyncio.run(call("POST", f"/imports/{job_id}/regions/recover", recover_body(sha)))
    assert taken.status_code == 200, taken.text
    preview = asyncio.run(call("GET", f"/imports/{job_id}/pages/1/preview"))
    assert preview.status_code == 200, preview.text
    assert preview.headers["content-type"].startswith("image/png")

    saved = asyncio.run(
        call(
            "PUT",
            f"/imports/{job_id}/regions",
            {
                "expected_revision": taken.json()["revision"],
                "manifest": {
                    "schema_version": "question-regions-v2",
                    "questions": [],
                    "shared_materials": [],
                    "block_overrides": [],
                    "manual_regions": [],
                },
            },
        )
    )
    assert saved.status_code == 200, saved.text
    assert saved.json()["questions"] == []

    confirmed = asyncio.run(
        call(
            "POST",
            f"/imports/{job_id}/regions/confirm",
            {
                "expected_revision": saved.json()["revision"],
                "accepted_warnings": [],
                "evidence_hash": saved.json().get("evidence_hash"),
                "page_reviewed": True,
                "bundle_hashes": {},
                "confirmation_mode": "individual",
            },
        )
    )
    assert confirmed.status_code in (400, 409, 422), confirmed.text
    with sessions() as session:
        job = session.get(ImportJob, job_id)
        assert job.status is not ImportJobStatus.succeeded
        assert (job.stage_outputs.get("regions") or {}).get("confirmed_revision") in (None, 0)


def test_partial_failure_projects_unassigned_blocks_and_never_accepts(sessions, tmp_path, monkeypatch):
    """MinerU 已成功但定位失败时，恢复草稿保留可信块并显式列出未分配，不生成 accepted 结果。"""
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    seeded, sha = _seed_failed(sessions, tmp_path, monkeypatch, mineru=True)
    job_id = seeded["job_id"]

    taken = asyncio.run(call("POST", f"/imports/{job_id}/regions/recover", recover_body(sha)))
    assert taken.status_code == 200, taken.text
    draft = taken.json()
    assert draft["recovery"]["source_mode"] == "mineru_verified"
    block_ids = [block["id"] for block in draft["blocks"]]
    assert block_ids, draft
    assert draft["recovery"]["unassigned_block_ids"], draft
    assert set(draft["recovery"]["unassigned_block_ids"]) <= set(block_ids)
    assert all(block.get("text") for block in draft["blocks"])
    assert draft["questions"] == []
    assert gateway.label_calls == 0
    with sessions() as session:
        job = session.get(ImportJob, job_id)
        assert (job.stage_outputs.get("regions") or {}).get("confirmed_revision") is None


def test_legacy_retry_and_dispatch_do_not_enable_the_new_policy(sessions, tmp_path, monkeypatch):
    """没有恢复策略的历史任务：普通派发/重试仍走旧路径，不会自动生成恢复草稿或改快照。"""
    from app.tasks.parse_tasks import try_dispatch_import_job

    seeded, _ = _seed_failed(sessions, tmp_path, monkeypatch, policy=None)
    job_id = seeded["job_id"]
    with sessions() as session:
        before = dict(session.get(ImportJob, job_id).stage_inputs)

    dispatched: list[str] = []
    assert try_dispatch_import_job(job_id, dispatcher=dispatched.append) is True
    assert dispatched == [str(job_id)]

    with sessions() as session:
        job = session.get(ImportJob, job_id)
        assert job.stage_inputs == before
        assert "regions" not in job.stage_outputs
        assert job.status is ImportJobStatus.failed
        assert job.error_code == "REGION_LABELS_INVALID"


def test_historical_failure_can_still_be_taken_over_explicitly(sessions, tmp_path, monkeypatch):
    """缺省策略只关闭自动恢复；带 operation/来源快照的显式 POST 仍可接管且不改原快照。"""
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    seeded, sha = _seed_failed(sessions, tmp_path, monkeypatch, policy=None)
    job_id = seeded["job_id"]
    with sessions() as session:
        before = dict(session.get(ImportJob, job_id).stage_inputs)

    detail = asyncio.run(call("GET", f"/imports/{job_id}")).json()
    recovery = detail.get("crop_recovery") or {}
    assert recovery.get("available") is True, detail
    assert recovery.get("expected_source_sha256") == sha
    assert "expected_source_sha256" in recovery

    taken = asyncio.run(call("POST", f"/imports/{job_id}/regions/recover", recover_body(sha)))
    assert taken.status_code == 200, taken.text
    draft = taken.json()
    assert draft["recovery"]["source_mode"] == "pdf_only"
    assert draft["workflow"]["phase"] == "crop_review"
    assert gateway.label_calls == 0
    assert gateway.vision_calls == 0
    with sessions() as session:
        job = session.get(ImportJob, job_id)
        assert job.stage_inputs == before
        assert job.status is not ImportJobStatus.succeeded
        assert job.error_code == "REGION_LABELS_INVALID"


def test_recovery_candidates_are_visible_when_a_newer_published_result_exists(sessions, tmp_path, monkeypatch):
    """历史失败任务接管后，较晚发布的旧结果不得把恢复候选挤出 /reviews?paper。"""
    seeded, _sha = _seed_failed(sessions, tmp_path, monkeypatch)
    job_id = seeded["job_id"]
    # 接管前就存在更晚发布的旧结果：先固定代际时序，再发起恢复，避免同事务 now()+随机 id 碰运气。
    with sessions() as session:
        session.get(ImportJob, job_id).created_at = datetime.now(timezone.utc) - timedelta(days=1)
        session.get(ImportJob, seeded["old_job_id"]).created_at = datetime.now(timezone.utc)
        session.commit()
    draft = asyncio.run(call("POST", f"/imports/{job_id}/regions/recover", recover_body(_sha)))
    assert draft.status_code == 200, draft.text
    # 空草稿本身没有候选；先真实画一个框并确认，才进入待补录候选队列。
    saved = asyncio.run(
        call(
            "PUT",
            f"/imports/{job_id}/regions",
            {
                "expected_revision": draft.json()["revision"],
                "manifest": {
                    "schema_version": "question-regions-v2",
                    "questions": [{
                        "question_key": "manualq1",
                        "source_order": 1,
                        "question_no": "1",
                        "section_key": None,
                        "shared_material_keys": [],
                        "answer_status": "source_absent",
                        "solution_status": "source_absent",
                        "reviewed": True,
                        "parts": [],
                    }],
                    "shared_materials": [],
                    "block_overrides": [],
                    "manual_regions": [{
                        "manual_id": "manualpart1",
                        "question_key": "manualq1",
                        "owner_type": "question",
                        "owner_key": "manualq1",
                        "role": "question",
                        "page_no": 1,
                        "rect": [80, 100, 700, 250],
                        "reason": "人工对照原页圈定",
                    }],
                },
            },
        )
    )
    assert saved.status_code == 200, saved.text
    tokens = saved.json()["warning_tokens"]
    confirmed = asyncio.run(
        call(
            "POST",
            f"/imports/{job_id}/regions/confirm",
            {
                "expected_revision": saved.json()["revision"],
                "evidence_hash": saved.json()["evidence_hash"],
                "bundle_hashes": saved.json()["draft_bundle_hashes"],
                "accepted_warnings": tokens,
                "accepted_warning_reasons": {token: "逐页人工核对后保留" for token in tokens},
                "page_reviewed": True,
                "confirmation_mode": "individual",
            },
        )
    )
    assert confirmed.status_code == 200, confirmed.text
    assert confirmed.json()["candidate_count"] == 1

    rows = asyncio.run(call("GET", f"/reviews/papers/{seeded['paper_id']}/candidates"))
    assert rows.status_code == 200, rows.text
    items = rows.json()["items"]
    assert items, "恢复草稿的候选必须在 /reviews?paper 可见"
    assert all(item["source_type"] == "pdf_manual" for item in items)


def test_unknown_policy_fails_closed_before_any_write(sessions, tmp_path, monkeypatch):
    """未知的非空策略必须拒绝，不能当成缺省或静默升级。"""
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    seeded, sha = _seed_failed(sessions, tmp_path, monkeypatch, policy="pdf-draft-v9")
    job_id = seeded["job_id"]
    with sessions() as session:
        before = dict(session.get(ImportJob, job_id).stage_inputs)

    detail = asyncio.run(call("GET", f"/imports/{job_id}")).json()
    recovery = detail.get("crop_recovery") or {}
    assert recovery.get("available") is not True, detail
    assert not recovery.get("expected_source_sha256")

    taken = asyncio.run(call("POST", f"/imports/{job_id}/regions/recover", recover_body(sha)))
    assert taken.status_code in (400, 409), taken.text
    assert gateway.label_calls == 0
    with sessions() as session:
        job = session.get(ImportJob, job_id)
        assert job.stage_inputs == before
        assert job.status is ImportJobStatus.failed
        assert "regions" not in job.stage_outputs
