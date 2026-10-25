"""新策略下的自动裁剪恢复：阶段与派发器集成（合成 PDF + 替身外部服务）。

覆盖本轮核心路径：
- 新 policy 的 MinerU / 定位协议失败由派发器自动转入 awaiting_region_review 恢复草稿；
- 同一失败在历史（无 policy）任务上仍按原失败与重试语义处理，不升级；
- 取消、未知/存储类错误不得被洗成可操作的恢复草稿。
"""

from __future__ import annotations

import asyncio
import uuid

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.config import settings
from app.models import ImportJob, ImportJobStage, ImportJobStatus
from app.pipeline.mineru_client import MinerUError
from app.services.imports.stages import layout, mineru as mineru_stage
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.tasks.import_pipeline.dispatcher import run_import_job
from tests.conftest import TEST_DB_SYNC_URL
from tests.mineru_region_fixtures import (
    FakeMinerUClient,
    RecordingGateway,
    install_gateway,
    mineru_result,
    seed_region_job,
)
from tests.test_crop_review_recovery import call

POLICY = "pdf-draft-v1"


class _FailingMinerU:
    """submit_file 立即失败的 MinerU 替身，用于验证自动恢复的故障入口。"""

    def __init__(self, code: str = "MINERU_REMOTE_FAILED") -> None:
        self.code = code

    async def submit_file(self, *args, **kwargs):
        raise MinerUError(self.code, "MinerU 远端处理失败", retryable=True)


@pytest.fixture
def sessions(clean_business_tables):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


def _seed(sessions, tmp_path, monkeypatch, *, policy: str | None) -> uuid.UUID:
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


def _state(sessions, job_id: uuid.UUID) -> tuple:
    with sessions() as session:
        job = session.get(ImportJob, job_id)
        return job.status, job.current_stage, dict(job.stage_outputs or {}), job.error_code


def _run(sessions, job_id: uuid.UUID) -> bool:
    with sessions() as session:
        return run_import_job(session, job_id)


def _install_failing_mineru(monkeypatch, code: str = "MINERU_REMOTE_FAILED") -> None:
    monkeypatch.setattr(mineru_stage, "MinerUClient", lambda: _FailingMinerU(code))


def _install_working_mineru(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(mineru_stage, "MinerUClient", lambda: FakeMinerUClient(mineru_result(tmp_path)))


def _fail_labels(*args, **kwargs):
    raise ImportStageError("REGION_LABELS_INVALID", "标签结果无法用于切题", retryable=True)


def _regions(sessions, job_id: uuid.UUID) -> dict:
    return _state(sessions, job_id)[2].get("regions") or {}


def test_new_policy_mineru_failure_reaches_crop_review_with_a_pdf_only_draft(sessions, tmp_path, monkeypatch):
    """MinerU 失败不落成死胡同：派发器自动生成 PDF-only 草稿，可读可保存，零额外模型调用。"""
    job_id = _seed(sessions, tmp_path, monkeypatch, policy=POLICY)
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    _install_failing_mineru(monkeypatch)

    assert _run(sessions, job_id) is False

    status, stage, _outputs, code = _state(sessions, job_id)
    assert status is ImportJobStatus.awaiting_region_review, code
    assert stage is ImportJobStage.awaiting_region_review
    regions = _regions(sessions, job_id)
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


def test_new_policy_locating_failure_keeps_verified_blocks_for_manual_review(sessions, tmp_path, monkeypatch):
    """定位协议失败保留可信 MinerU 块与未分配状态，自动进入人工裁剪审核。"""
    job_id = _seed(sessions, tmp_path, monkeypatch, policy=POLICY)
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    _install_working_mineru(monkeypatch, tmp_path)
    assert _run(sessions, job_id) is True  # MinerU 成功，拨到定位

    monkeypatch.setattr(layout, "_request_labels", _fail_labels)
    _run(sessions, job_id)  # 定位失败被收口为恢复草稿，派发器正常返回

    status, stage, _outputs, code = _state(sessions, job_id)
    assert status is ImportJobStatus.awaiting_region_review, code
    assert stage is ImportJobStage.awaiting_region_review
    regions = _regions(sessions, job_id)
    assert regions["recovery"]["source_mode"] == "mineru_verified"
    assert regions["recovery"]["reason_code"] == "REGION_LABELS_INVALID"
    assert regions["recovery"]["requires_manual_confirmation"] is True
    assert regions["recovery"]["manual_content_required"] is True

    detail = asyncio.run(call("GET", f"/imports/{job_id}"))
    assert detail.json()["workflow"]["phase"] == "crop_review"
    draft = asyncio.run(call("GET", f"/imports/{job_id}/regions"))
    assert draft.status_code == 200, draft.text
    assert draft.json()["recovery"]["source_mode"] == "mineru_verified"
    assert draft.json()["recovery"]["unassigned_block_ids"]
    assert gateway.label_calls == 0 and gateway.vision_calls == 0


@pytest.mark.parametrize("stage", ["mineru", "locating"])
def test_legacy_jobs_keep_the_failed_retry_behaviour_without_upgrade(sessions, tmp_path, monkeypatch, stage):
    """无策略的历史任务：同一失败保持 failed，不生成草稿、不被派发器悄悄升级。"""
    job_id = _seed(sessions, tmp_path, monkeypatch, policy=None)
    gateway = RecordingGateway()
    install_gateway(monkeypatch, gateway)
    if stage == "mineru":
        _install_failing_mineru(monkeypatch)
        assert _run(sessions, job_id) is False
        expected = "MINERU_REMOTE_FAILED"
    else:
        _install_working_mineru(monkeypatch, tmp_path)
        assert _run(sessions, job_id) is True
        monkeypatch.setattr(layout, "_request_labels", _fail_labels)
        assert _run(sessions, job_id) is False
        expected = "REGION_LABELS_INVALID"

    status, current, outputs, code = _state(sessions, job_id)
    assert status is ImportJobStatus.failed
    assert code == expected
    assert "regions" not in outputs
    detail = asyncio.run(call("GET", f"/imports/{job_id}"))
    assert detail.json().get("workflow") is None
    # 历史任务允许显式免费接管，但普通 retry/dispatch 不得自动生成草稿。
    assert (detail.json().get("crop_recovery") or {}).get("available") is True
    assert _run(sessions, job_id) is False
    assert _state(sessions, job_id)[0] is ImportJobStatus.failed
    assert "regions" not in _state(sessions, job_id)[2]
    assert gateway.label_calls == 0 and gateway.vision_calls == 0


def test_cancelled_job_is_not_washed_into_a_ready_draft(sessions, tmp_path, monkeypatch):
    """取消请求先于失败落库：任务必须停在 cancelled，不生成可操作草稿。"""
    job_id = _seed(sessions, tmp_path, monkeypatch, policy=POLICY)
    with sessions() as session:
        job = session.get(ImportJob, job_id)
        job.cancel_requested = True
        session.commit()
    _install_failing_mineru(monkeypatch)

    assert _run(sessions, job_id) is False

    status, _stage, outputs, _code = _state(sessions, job_id)
    assert status is ImportJobStatus.cancelled
    assert "regions" not in outputs


@pytest.mark.parametrize("code", ["MINERU_CONFIG_MISMATCH", "STANDARD_ARTIFACT_MISMATCH"])
def test_non_recoverable_storage_or_config_errors_stay_failed(sessions, tmp_path, monkeypatch, code):
    """未知/存储/配置类错误不在恢复白名单内，必须保持 failed 供人工处理。"""
    job_id = _seed(sessions, tmp_path, monkeypatch, policy=POLICY)
    _install_failing_mineru(monkeypatch, code)

    assert _run(sessions, job_id) is False

    status, _stage, outputs, error = _state(sessions, job_id)
    assert status is ImportJobStatus.failed
    assert error == code
    assert "regions" not in outputs
