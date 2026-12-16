"""裁剪审核恢复：失败 PDF/MinerU 任务的人工接管与待补录草稿。

这些用例按冻结的 HTTP 契约（api-contract.md）验证，不依赖恢复模块的内部函数名：
- 失败任务可被本人/管理员显式接管，接管零外部调用、不派发自动阶段；
- 非 owner 既不能接管，也不能从详情/列表看到来源摘要；
- PDF-only 空草稿可保存但不能确认，恢复原因与未分配状态可见；
- 历史任务（无 crop_recovery_policy）保持原有失败行为。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import asyncio
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select, text

from app.config import settings
from app.database import get_async_session, get_source_material_session
from app.models import (
    CandidateStatus,
    File,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
)
from app.pipeline.mineru_client import MinerUError
from app.services.imports.stages import layout, mineru as mineru_stage
from app.services.imports.stages.mineru import run_mineru
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.tasks.import_pipeline.dispatcher import run_import_job
from app.utils.security import create_jwt_token
from tests import conftest
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import TestSessionLocal
from tests.mineru_region_fixtures import (
    ADMIN,
    FakeMinerUClient,
    RecordingGateway,
    install_gateway,
    mineru_result,
    seed_region_job,
)
from tests.snapshot_support import (
    DbStorageSnapshot,
    capture_db_and_storage_snapshot,
    restore_db_and_storage_snapshot,
)

POLICY = "pdf-draft-v1"
PDF_ONLY_KEYS = {"schema_version", "policy", "source_mode", "reason_code", "operation_id", "source_sha256"}


@pytest.fixture
def sessions(committed_case):
    """同步 session 工厂，复用会话级 NullPool 引擎并在每例结束后独占清理（N+1）。"""
    del committed_case
    return conftest._get_sync_session_factory()


def _source_sha(session, job_id: uuid.UUID) -> str:
    """从 preparing_pdf 阶段输出取源 PDF 摘要。"""
    job = session.get(ImportJob, job_id)
    file_id = job.stage_outputs["preparing_pdf"]["file_id"]
    file = session.get(File, uuid.UUID(str(file_id)))
    return file.sha256


_CROP_FAILED_SNAPSHOT_CACHE: dict[tuple[str | None, bool, str], DbStorageSnapshot] = {}


def _seed_failed(sessions, tmp_path, monkeypatch, *, policy: str | None = POLICY, mineru: bool = False):
    """种一个真实失败的 PDF/MinerU 任务：失败时还没有任何区域草稿。"""
    storage_root = tmp_path / "storage"
    monkeypatch.setattr(settings, "STORAGE_ROOT", storage_root)
    cache_key = (policy, bool(mineru), str(settings.MODEL_SECRET_ENCRYPTION_KEY or ""))
    cached = _CROP_FAILED_SNAPSHOT_CACHE.get(cache_key)
    with sessions() as session:
        if cached is not None and session.scalar(select(ImportJob.id).limit(1)) is None:
            meta = restore_db_and_storage_snapshot(session, storage_root, cached)
            return meta["seeded"], meta["sha"]
        can_capture = (
            cache_key not in _CROP_FAILED_SNAPSHOT_CACHE
            and session.scalar(select(ImportJob.id).limit(1)) is None
        )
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
        if can_capture:
            _CROP_FAILED_SNAPSHOT_CACHE[cache_key] = capture_db_and_storage_snapshot(
                session,
                storage_root,
                encryption_key=cache_key[2],
                metadata={"seeded": seeded, "sha": sha},
            )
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


# ---------------------------------------------- 自动裁剪恢复：阶段与派发器集成


class _FailingMinerU:
    """submit_file 立即失败的 MinerU 替身，用于验证自动恢复的故障入口。"""

    def __init__(self, code: str = "MINERU_REMOTE_FAILED") -> None:
        self.code = code

    async def submit_file(self, *args, **kwargs):
        raise MinerUError(self.code, "MinerU 远端处理失败", retryable=True)


def _seed_stage_job(sessions, tmp_path, monkeypatch, *, policy: str | None) -> uuid.UUID:
    """真实 PDF/MinerU 任务，可选写入新策略；其余输入与生产入口一致。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    with sessions() as session:
        seeded = seed_region_job(session, settings.STORAGE_ROOT)
        job = session.get(ImportJob, seeded["job_id"])
        inputs = dict(job.stage_inputs)
        inputs.pop("crop_recovery_policy", None)
        if policy is not None:
            inputs["crop_recovery_policy"] = policy
        job.stage_inputs = inputs
        session.commit()
    return seeded["job_id"]


def _stage_state(sessions, job_id: uuid.UUID) -> tuple:
    with sessions() as session:
        job = session.get(ImportJob, job_id)
        return job.status, job.current_stage, dict(job.stage_outputs or {}), job.error_code


def _run_stage_job(sessions, job_id: uuid.UUID) -> bool:
    with sessions() as session:
        return run_import_job(session, job_id)


def _install_failing_mineru(monkeypatch, code: str = "MINERU_REMOTE_FAILED") -> None:
    monkeypatch.setattr(mineru_stage, "MinerUClient", lambda: _FailingMinerU(code))


def _install_working_mineru(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(mineru_stage, "MinerUClient", lambda: FakeMinerUClient(mineru_result(tmp_path)))


def _fail_labels(*args, **kwargs):
    raise ImportStageError("REGION_LABELS_INVALID", "标签结果无法用于切题", retryable=True)


def _stage_regions(sessions, job_id: uuid.UUID) -> dict:
    return _stage_state(sessions, job_id)[2].get("regions") or {}


def test_new_policy_mineru_failure_reaches_crop_review_with_a_pdf_only_draft(sessions, tmp_path, monkeypatch):
    """MinerU 失败不落成死胡同：派发器自动生成 PDF-only 草稿，可读可保存，零额外模型调用。"""
    job_id = _seed_stage_job(sessions, tmp_path, monkeypatch, policy=POLICY)
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    _install_failing_mineru(monkeypatch)

    assert _run_stage_job(sessions, job_id) is False

    status, stage, _outputs, code = _stage_state(sessions, job_id)
    assert status is ImportJobStatus.awaiting_region_review, code
    assert stage is ImportJobStage.awaiting_region_review
    regions = _stage_regions(sessions, job_id)
    assert regions["recovery"]["schema_version"] == "crop-review-draft-v1"
    assert regions["recovery"]["policy"] == POLICY
    assert regions["recovery"]["source_mode"] == "pdf_only"
    assert regions["recovery"]["reason_code"] == "MINERU_REMOTE_FAILED"

    detail = asyncio.run(call("GET", f"/imports/{job_id}"))
    assert detail.status_code == 200, detail.text
    assert detail.json()["workflow"] == {"phase": "crop_review", "manual_content_required": False}
    draft = asyncio.run(call("GET", f"/imports/{job_id}/regions"))
    assert draft.status_code == 200, draft.text
    assert draft.json()["questions"] == []
    assert draft.json()["recovery"]["source_mode"] == "pdf_only"
    saved = asyncio.run(call("PUT", f"/imports/{job_id}/regions", {
        "expected_revision": draft.json()["revision"],
        "manifest": {"schema_version": "question-regions-v2", "questions": [], "shared_materials": [],
                     "block_overrides": [], "manual_regions": []},
    }))
    assert saved.status_code == 200, saved.text
    assert saved.json()["questions"] == []
    assert gateway.label_calls == 0 and gateway.vision_calls == 0


def test_new_policy_locating_failure_stays_failed_without_crop_recovery_draft(sessions, tmp_path, monkeypatch):
    """定位协议失败不再自动降级为手工裁图草稿，任务保持 failed 且不生成恢复草稿。"""
    job_id = _seed_stage_job(sessions, tmp_path, monkeypatch, policy=POLICY)
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    _install_working_mineru(monkeypatch, tmp_path)
    assert _run_stage_job(sessions, job_id) is True  # MinerU 成功，拨到定位

    monkeypatch.setattr(layout, "_request_labels", _fail_labels)
    assert _run_stage_job(sessions, job_id) is False  # 定位失败保持 failed，不再降级为裁图草稿

    status, stage, _outputs, code = _stage_state(sessions, job_id)
    assert status is ImportJobStatus.failed, code
    assert stage is ImportJobStage.locating_questions
    assert code == "REGION_LABELS_INVALID"
    assert not _stage_regions(sessions, job_id)

    detail = asyncio.run(call("GET", f"/imports/{job_id}"))
    assert detail.status_code == 200, detail.text
    assert detail.json()["status"] == "failed"
    assert detail.json()["stage"] == "locating_questions"
    assert detail.json()["error_code"] == "REGION_LABELS_INVALID"
    assert (detail.json().get("workflow") or {}).get("phase") != "crop_review"
    draft = asyncio.run(call("GET", f"/imports/{job_id}/regions"))
    assert draft.status_code != 200 or not (draft.json().get("recovery") or {})
    assert gateway.label_calls == 0 and gateway.vision_calls == 0


@pytest.mark.parametrize("stage", ["mineru", "locating"])
def test_legacy_jobs_keep_the_failed_retry_behaviour_without_upgrade(sessions, tmp_path, monkeypatch, stage):
    """无策略的历史任务：同一失败保持 failed，不生成草稿、不被派发器悄悄升级。"""
    job_id = _seed_stage_job(sessions, tmp_path, monkeypatch, policy=None)
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    if stage == "mineru":
        _install_failing_mineru(monkeypatch)
        assert _run_stage_job(sessions, job_id) is False
        expected = "MINERU_REMOTE_FAILED"
    else:
        _install_working_mineru(monkeypatch, tmp_path)
        assert _run_stage_job(sessions, job_id) is True
        monkeypatch.setattr(layout, "_request_labels", _fail_labels)
        assert _run_stage_job(sessions, job_id) is False
        expected = "REGION_LABELS_INVALID"

    status, _current, outputs, code = _stage_state(sessions, job_id)
    assert status is ImportJobStatus.failed
    assert code == expected
    assert "regions" not in outputs
    detail = asyncio.run(call("GET", f"/imports/{job_id}"))
    assert detail.json().get("workflow") is None
    # 历史任务允许显式免费接管，但普通 retry/dispatch 不得自动生成草稿。
    assert (detail.json().get("crop_recovery") or {}).get("available") is True
    assert _run_stage_job(sessions, job_id) is False
    assert _stage_state(sessions, job_id)[0] is ImportJobStatus.failed
    assert "regions" not in _stage_state(sessions, job_id)[2]
    assert gateway.label_calls == 0 and gateway.vision_calls == 0


def test_cancelled_job_is_not_washed_into_a_ready_draft(sessions, tmp_path, monkeypatch):
    """取消请求先于失败落库：任务必须停在 cancelled，不生成可操作草稿。"""
    job_id = _seed_stage_job(sessions, tmp_path, monkeypatch, policy=POLICY)
    with sessions() as session:
        job = session.get(ImportJob, job_id)
        job.cancel_requested = True
        session.commit()
    _install_failing_mineru(monkeypatch)

    assert _run_stage_job(sessions, job_id) is False

    status, _stage, outputs, _code = _stage_state(sessions, job_id)
    assert status is ImportJobStatus.cancelled
    assert "regions" not in outputs


@pytest.mark.parametrize("code", ["MINERU_CONFIG_MISMATCH", "STANDARD_ARTIFACT_MISMATCH"])
def test_non_recoverable_storage_or_config_errors_stay_failed(sessions, tmp_path, monkeypatch, code):
    """未知/存储/配置类错误不在恢复白名单内，必须保持 failed 供人工处理。"""
    job_id = _seed_stage_job(sessions, tmp_path, monkeypatch, policy=POLICY)
    _install_failing_mineru(monkeypatch, code)

    assert _run_stage_job(sessions, job_id) is False

    status, _stage, outputs, error = _stage_state(sessions, job_id)
    assert status is ImportJobStatus.failed
    assert error == code
    assert "regions" not in outputs


# ---------------------------------------------- 真实人工恢复闭环与并发终审反例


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
    sessions, tmp_path, monkeypatch, clear_current_result,
):
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    queue = _record_queues(monkeypatch)
    seeded, saved, ids = _create_and_confirm(
        sessions, tmp_path, monkeypatch, clear_current_result=clear_current_result,
    )
    job_id, paper_id = seeded["job_id"], seeded["paper_id"]
    original = _formal_state(sessions, paper_id)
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

    assert _formal_state(sessions, paper_id) == original
    first = _context(ids[0])
    # 来源已经确认不等于题目语义完整；即使录入正文，unknown 也不能通过。
    first = _ok("PATCH", f"/question-candidates/{ids[0]}", {
        **_snapshot(first), "stem_text": "人工核对后的第一道题",
    })
    unknown = _request("POST", f"/question-candidates/{ids[0]}/approve", _snapshot(first))
    assert unknown.status_code in (400, 409), unknown.text
    assert _formal_state(sessions, paper_id) == original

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
            assert _formal_state(sessions, paper_id) == original

    finalized = _ok("GET", f"/imports/{job_id}")
    assert finalized["workflow"]["phase"] == "finalized"
    assert finalized["status"] == "succeeded"
    current_job, new_links, count = _formal_state(sessions, paper_id)
    assert current_job == job_id
    assert len(new_links) == 2
    assert not set(new_links).intersection(seeded["old_question_ids"])
    assert count == 4
    with sessions() as session:
        assert all(session.get(Question, key) is not None for key in seeded["old_question_ids"])
    # 人工内容保存可投递现有向量刷新，但没有执行网络模型或恢复阶段隐式向量调用。
    assert queue
    assert (gateway.label_calls, gateway.vision_calls, gateway.embed_calls) == (0, 0, 0)
    assert saved["revision"] >= 1


def test_reopen_invalidates_confirmed_manual_candidates_and_materials(sessions, tmp_path, monkeypatch):
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    queue = _record_queues(monkeypatch)
    seeded, saved, ids = _create_and_confirm(sessions, tmp_path, monkeypatch, count=1)
    original = _formal_state(sessions, seeded["paper_id"])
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
    assert _formal_state(sessions, seeded["paper_id"]) == original
    assert queue == []
    assert (gateway.label_calls, gateway.vision_calls, gateway.embed_calls) == (0, 0, 0)


@pytest.mark.parametrize("tampered", ["source_pdf", "crop_pdf", "part_png"])
def test_manual_material_tampering_is_rejected(sessions, tmp_path, monkeypatch, tampered):
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    queue = _record_queues(monkeypatch)
    seeded, _saved, ids = _create_and_confirm(sessions, tmp_path, monkeypatch, count=1)
    original = _formal_state(sessions, seeded["paper_id"])
    candidate = _context(ids[0])
    materials = candidate["split_evidence"]["materials"]
    with sessions() as session:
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
    assert _formal_state(sessions, seeded["paper_id"]) == original
    with sessions() as session:
        row = session.get(QuestionCandidate, uuid.UUID(str(candidate["id"])))
        assert row.stem_text == ""
        assert row.version == candidate["version"]
        # 被拒绝的编辑不得改写已确认资产摘要或 bundle 摘要。
        assert row.split_evidence["materials"] == materials
        assert row.split_evidence["bundle_hash"] == candidate["split_evidence"]["bundle_hash"]
        assert session.scalar(select(func.count()).select_from(QuestionCandidate)) == 1
    assert queue == []
    assert (gateway.label_calls, gateway.vision_calls, gateway.embed_calls) == (0, 0, 0)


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
    sessions, tmp_path, monkeypatch,
):
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    queue = _record_queues(monkeypatch)
    seeded, _saved, ids = _create_and_confirm(sessions, tmp_path, monkeypatch, count=1)
    candidate_id = ids[0]
    # 先把正文补录完整，让终审走到"关系切换"门，而不是内容未就绪门。
    edited = _ok("PATCH", f"/question-candidates/{candidate_id}", {
        **_snapshot(_context(candidate_id)),
        "stem_text": "人工核对的恢复题正文",
        "question_type": "subjective",
    })
    snapshot = _snapshot(edited)

    newer_job_id = _publish_newer_result(sessions, seeded)
    before = _formal_state(sessions, seeded["paper_id"])
    assert before[0] == newer_job_id

    queued_before = len(queue)
    approved = _request("POST", f"/question-candidates/{candidate_id}/approve", snapshot)
    assert approved.status_code in (409, 422), approved.text
    assert approved.json()["error"]["code"] in ("DRAFT_NOT_PUBLISHABLE", "VERSION_CONFLICT")

    after = _formal_state(sessions, seeded["paper_id"])
    assert after == before
    with sessions() as session:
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


def _reject_edit_and_finalize(sessions, seeded, candidate_id, snapshot, gateway, queue, expected_stem=""):
    queued_before = len(queue)
    before = _formal_state(sessions, seeded["paper_id"])
    edit = _request("PATCH", f"/question-candidates/{candidate_id}", {
        **snapshot, "stem_text": "并发变化后仍试图写入的正文", "question_type": "subjective",
    })
    assert edit.status_code in (409, 422), edit.text
    approved = _request("POST", f"/question-candidates/{candidate_id}/approve", snapshot)
    assert approved.status_code in (409, 422), approved.text
    assert approved.json()["error"]["code"] in ("DRAFT_NOT_PUBLISHABLE", "VERSION_CONFLICT")
    assert _formal_state(sessions, seeded["paper_id"]) == before
    with sessions() as session:
        row = session.get(QuestionCandidate, uuid.UUID(str(candidate_id)))
        assert row.stem_text == expected_stem
        assert row.version == snapshot["version"]
        assert session.scalar(select(func.count()).select_from(Question)) == before[2]
        assert session.scalar(select(func.count()).select_from(PaperQuestion)) == len(before[1])
    assert len(queue) == queued_before
    assert (gateway.label_calls, gateway.vision_calls, gateway.embed_calls) == (0, 0, 0)


def test_paper_version_change_after_takeover_rejects_write_and_finalize(
    sessions, tmp_path, monkeypatch,
):
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    queue = _record_queues(monkeypatch)
    seeded, _saved, ids = _create_and_confirm(sessions, tmp_path, monkeypatch, count=1)
    candidate = _context(ids[0])
    _bump_paper_version(sessions, seeded["paper_id"])
    _reject_edit_and_finalize(sessions, seeded, ids[0], _snapshot(candidate), gateway, queue)


def test_new_failed_generation_after_takeover_rejects_write_and_finalize(
    sessions, tmp_path, monkeypatch,
):
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    queue = _record_queues(monkeypatch)
    seeded, _saved, ids = _create_and_confirm(sessions, tmp_path, monkeypatch, count=1)
    candidate = _context(ids[0])
    _add_failed_generation(sessions, seeded)
    _reject_edit_and_finalize(sessions, seeded, ids[0], _snapshot(candidate), gateway, queue)


def test_recover_replay_does_not_recapture_newer_generations(
    sessions, tmp_path, monkeypatch,
):
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    queue = _record_queues(monkeypatch)
    seeded, _saved, ids = _create_and_confirm(sessions, tmp_path, monkeypatch, count=1)
    before = _recovery_state(sessions, seeded["job_id"])
    assert before.get("operation_id") and before.get("source_sha256")
    candidate = _context(ids[0])
    _bump_paper_version(sessions, seeded["paper_id"])
    _add_failed_generation(sessions, seeded)

    replay = _request("POST", f"/imports/{seeded['job_id']}/regions/recover", {
        "operation_id": before["operation_id"],
        "expected_source_sha256": before["source_sha256"],
        "expected_revision": None,
        "expected_evidence_hash": None,
    })
    assert replay.status_code in (200, 409, 422), replay.text
    # 幂等重放不得把新的代际/版本状态吸收为重新授权：持久恢复快照必须逐字段不变。
    assert _recovery_state(sessions, seeded["job_id"]) == before

    _reject_edit_and_finalize(sessions, seeded, ids[0], _snapshot(candidate), gateway, queue)


def test_service_level_candidate_edit_rejects_tampered_crop_pdf_without_side_effects(
    sessions, tmp_path, monkeypatch,
):
    """不经 HTTP 直接调用 update_candidate 也必须强读已确认裁片并拒绝篡改。"""
    from app.api.dependencies import Identity, UserRole
    from app.models import AuditEvent
    from app.services.questions.review import update_candidate
    from app.utils.errors import BusinessError, ErrorCode
    from tests.conftest import USER_ID

    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    queue = _record_queues(monkeypatch)
    seeded, _saved, ids = _create_and_confirm(sessions, tmp_path, monkeypatch, count=1)
    candidate_id = ids[0]
    candidate = _context(candidate_id)
    materials = candidate["split_evidence"]["materials"]
    with sessions() as session:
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

    with sessions() as session:
        row = session.get(QuestionCandidate, uuid.UUID(str(candidate_id)))
        assert row.stem_text == ""
        assert row.version == candidate["version"]
        assert row.split_evidence["materials"] == materials
        assert session.scalar(select(func.count()).select_from(AuditEvent)) == before_audit
        assert session.scalar(select(func.count()).select_from(QuestionCandidate)) == 1
    assert queue == []
    assert (gateway.label_calls, gateway.vision_calls, gateway.embed_calls) == (0, 0, 0)


def test_confirmed_recovery_without_authority_fails_closed_on_save(
    sessions, tmp_path, monkeypatch,
):
    """缺 authority 的已确认恢复不得热补或继续保存。"""
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    queue = _record_queues(monkeypatch)
    seeded, saved, _ids = _create_and_confirm(sessions, tmp_path, monkeypatch, count=1)
    job_id = seeded["job_id"]
    with sessions() as session:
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
    with sessions() as session:
        job = session.get(ImportJob, job_id)
        assert (job.stage_outputs["regions"]).get("revision") == before_revision
        assert "authority" not in job.stage_outputs["regions"]["recovery"]
    assert queue == []
