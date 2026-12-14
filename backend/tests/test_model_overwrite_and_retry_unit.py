"""不依赖外部数据库连接的模型直接覆盖、任务重试刷新最新模型及默认重处理配置单元测试。"""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
import uuid

import pytest

from app.api.dependencies import Identity, UserRole
from app.api.imports import ReprocessRequest
from app.clients.split_constants import (
    LAYOUT_PURPOSE,
    QUESTION_SPLIT_PURPOSE,
    REVIEW_PURPOSE,
    SECONDARY_REVIEW_PURPOSE,
    VISION_PURPOSE,
)
from app.models.import_job import ImportJobStage, ImportJobStatus, ImportJobType
from app.models.model_binding import ModelBindingStatus
from app.services.imports import ai_review, control, execution_config, recognition
from app.services.imports.ai_review_config import PDF_THINKING_POLICY
from app.services.imports.ai_review_contract import canonical_hash
from app.services.settings import model_bindings

ADMIN = Identity(user_id=uuid.uuid4(), role=UserRole.admin)


def _snapshot(purpose: str, *, version: int = 1, model: str = "model-a", dynamic: bool = False) -> dict:
    from app.services.imports.ai_review_config import AI_REVIEW_PROMPT_VERSION, SECONDARY_REVIEW_PROMPT_VERSION

    data = {
        "binding_id": str(uuid.uuid4()),
        "provider_id": str(uuid.uuid4()),
        "config_version": version,
        "provider_version": 1,
        "process_policy_version": 1,
        "purpose": purpose,
        "requested_purpose": purpose,
        "model_name": model,
        "supports_images": True,
        "model_capabilities": {"supports_images": True},
        "request_parameters": {
            "max_input_chars": 24000,
            "max_output_tokens": 4096,
            "max_attempts": 3,
            "retry_delay_seconds": 0,
            "timeout_seconds": 30,
            "temperature": 0.0,
            "top_p": 1.0,
            "response_format": "json_object",
            "prompt_version": (
                SECONDARY_REVIEW_PROMPT_VERSION
                if purpose == SECONDARY_REVIEW_PURPOSE
                else AI_REVIEW_PROMPT_VERSION
            ),
            "api_path": "/chat/completions",
        },
    }
    if dynamic:
        data["pdf_dynamic_thinking"] = True
    return data


@pytest.mark.asyncio
async def test_activate_chat_binding_deletes_old_active_and_retired_bindings(monkeypatch):
    """启用新对话模型时应直接删除同用途的旧生效与已停用配置，不再保留 retired。"""
    new_binding = SimpleNamespace(
        id=uuid.uuid4(),
        purpose=VISION_PURPOSE,
        provider_id=uuid.uuid4(),
        model_name="new-vision",
        config_version=3,
        status=ModelBindingStatus.ready,
        is_enabled=True,
        effective_at=None,
        updated_by=None,
        parameters={},
        embedding_version=f"none:{VISION_PURPOSE}:3",
        embedding_namespace_state="trusted",
        tested_at=datetime.now(timezone.utc),
        last_probe_status="success",
        last_probe_latency_ms=10,
        last_probe_error_code=None,
        last_probe_error_message=None,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    old_active = SimpleNamespace(id=uuid.uuid4(), purpose=VISION_PURPOSE, status=ModelBindingStatus.active)
    old_retired = SimpleNamespace(id=uuid.uuid4(), purpose=VISION_PURPOSE, status=ModelBindingStatus.retired)

    scalars_result = SimpleNamespace(all=lambda: [old_active, old_retired])
    db = AsyncMock()
    db.scalar = AsyncMock(return_value=new_binding)
    db.scalars = AsyncMock(return_value=scalars_result)
    db.flush = AsyncMock()
    db.commit = AsyncMock()
    db.refresh = AsyncMock()

    monkeypatch.setattr(model_bindings, "_lock_chat_purpose", AsyncMock(return_value=VISION_PURPOSE))
    monkeypatch.setattr(model_bindings, "_require_enabled_binding_provider", AsyncMock())

    deleted_ids: list[uuid.UUID] = []

    async def fake_delete_row(_db, binding, *, cleanup_history, rebuilds):
        assert cleanup_history is True
        assert rebuilds == []
        deleted_ids.append(binding.id)

    monkeypatch.setattr(model_bindings, "_delete_binding_row", fake_delete_row)

    result = await model_bindings.activate_chat_binding(
        db, binding_id=new_binding.id, expected_version=3, actor=ADMIN
    )

    assert deleted_ids == [old_active.id, old_retired.id]
    assert new_binding.status is ModelBindingStatus.active
    assert new_binding.is_enabled is True
    assert result.id == new_binding.id
    db.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_refresh_chat_model_snapshots_respects_include_ai_review(monkeypatch):
    """刷新快照时应更新存在的对话模型，并在 include_ai_review=False 时保护已有审核快照。"""
    old_layout = _snapshot(LAYOUT_PURPOSE, version=1, model="old-layout")
    old_extract = _snapshot(VISION_PURPOSE, version=1, model="old-vision")
    old_split = _snapshot(QUESTION_SPLIT_PURPOSE, version=1, model="old-split")
    old_review = _snapshot(REVIEW_PURPOSE, version=1, model="old-review")
    old_secondary = _snapshot(SECONDARY_REVIEW_PURPOSE, version=1, model="old-sec")

    new_layout = _snapshot(LAYOUT_PURPOSE, version=2, model="new-layout")
    new_extract = _snapshot(VISION_PURPOSE, version=2, model="new-vision")
    new_split = _snapshot(QUESTION_SPLIT_PURPOSE, version=2, model="new-split")
    new_review = _snapshot(REVIEW_PURPOSE, version=2, model="new-review", dynamic=True)
    new_secondary = _snapshot(SECONDARY_REVIEW_PURPOSE, version=2, model="new-sec")

    async def fake_freeze(db, purpose, *, images, review_pipeline=None):
        mapping = {
            LAYOUT_PURPOSE: new_layout,
            VISION_PURPOSE: new_extract,
            QUESTION_SPLIT_PURPOSE: new_split,
            REVIEW_PURPOSE: new_review,
        }
        return mapping[purpose]

    async def fake_resolve(db, purpose, *, images, review_pipeline=None):
        assert purpose == SECONDARY_REVIEW_PURPOSE
        return new_secondary, None

    monkeypatch.setattr(recognition, "_freeze_binding", fake_freeze)
    monkeypatch.setattr(recognition, "_resolve_binding", fake_resolve)

    stage_inputs = {
        "pipeline_version": recognition.PIPELINE_MINERU_REGION,
        "layout_binding": old_layout,
        "extract_binding": old_extract,
        "split_binding": old_split,
        "ai_review": {
            "binding": old_review,
            "secondary_review": old_secondary,
            "secondary_review_skip_reason": None,
        },
    }

    refreshed_all, changes_all = await execution_config.refresh_chat_model_snapshots(
        AsyncMock(), stage_inputs, include_ai_review=True
    )
    assert refreshed_all["layout_binding"] == new_layout
    assert refreshed_all["extract_binding"] == new_extract
    assert refreshed_all["split_binding"] == new_split
    assert refreshed_all["ai_review"]["initial_thinking_policy"] == PDF_THINKING_POLICY
    assert "pdf_dynamic_thinking" not in refreshed_all["ai_review"]["binding"]
    assert refreshed_all["ai_review"]["binding"]["model_name"] == "new-review"
    assert refreshed_all["ai_review"]["secondary_review"] == new_secondary
    assert [item["slot"] for item in changes_all] == [
        "layout_binding",
        "extract_binding",
        "split_binding",
        "ai_review.binding",
        "ai_review.secondary_review",
    ]

    kept_review, changes_no_review = await execution_config.refresh_chat_model_snapshots(
        AsyncMock(), stage_inputs, include_ai_review=False
    )
    assert kept_review["extract_binding"] == new_extract
    assert kept_review["ai_review"] == stage_inputs["ai_review"]
    assert [item["slot"] for item in changes_no_review] == [
        "layout_binding",
        "extract_binding",
        "split_binding",
    ]


@pytest.mark.asyncio
async def test_retry_job_refreshes_latest_models_and_keeps_finished_ai_review_fingerprint(monkeypatch):
    """失败重试应在 ai_review 未完成时刷新全量模型，在 ai_review 已完成后保留其指纹并同步 recovery 指纹。"""
    old_extract = _snapshot(VISION_PURPOSE, version=1, model="old-vision")
    old_review = _snapshot(REVIEW_PURPOSE, version=1, model="old-review")
    new_extract = _snapshot(VISION_PURPOSE, version=2, model="new-vision")
    new_review = _snapshot(REVIEW_PURPOSE, version=2, model="new-review")

    monkeypatch.setattr(control, "_assert_control_permission", AsyncMock())
    monkeypatch.setattr(control, "_pre_manifest_retry_error", lambda job: None)
    monkeypatch.setattr(control, "locating_pending_error", lambda inputs, stage: None)
    monkeypatch.setattr(control, "restore_import_trace", lambda sync, job: "trace-1")

    # 场景 1：extracting_questions 失败，ai_review 尚未成功 -> 一并刷新 extract 与 ai_review
    async def fake_freeze_all(db, purpose, *, images, review_pipeline=None):
        return new_extract if purpose == VISION_PURPOSE else new_review

    monkeypatch.setattr(recognition, "_freeze_binding", fake_freeze_all)
    monkeypatch.setattr(recognition, "_resolve_binding", AsyncMock(return_value=(None, "secondary_review_unconfigured")))

    job_extract = SimpleNamespace(
        id=uuid.uuid4(),
        paper_id=uuid.uuid4(),
        batch_id=None,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.failed,
        current_stage=ImportJobStage.extracting_questions,
        cancel_requested=False,
        retry_count=0,
        finished_at=datetime.now(timezone.utc),
        celery_task_id="old-celery",
        error_code="ERR",
        error_detail={"message": "boom"},
        stage_inputs={
            "pipeline_version": recognition.PIPELINE_ZJW_QUESTION,
            "extract_binding": old_extract,
            "ai_review": {"binding": old_review, "secondary_review": None},
        },
        stage_states={"extracting_questions": {"status": "failed", "questions": {}}},
    )
    db1 = AsyncMock()
    db1.scalar = AsyncMock(return_value=job_extract)
    db1.run_sync = AsyncMock(return_value="trace-1")
    db1.add = lambda obj: None
    db1.commit = AsyncMock()

    await control.retry_job(db1, job_id=job_extract.id, identity=ADMIN)
    assert job_extract.status is ImportJobStatus.queued
    assert job_extract.stage_inputs["extract_binding"] == new_extract
    assert job_extract.stage_inputs["ai_review"]["binding"] == new_review

    # 场景 2：ai_review 已 succeeded（或处于 ai_review_recovery 续跑中）-> 保留 ai_review，仅刷新前置模型并同步指纹
    inputs_with_old = {
        "pipeline_version": recognition.PIPELINE_ZJW_QUESTION,
        "extract_binding": old_extract,
        "ai_review": {"binding": old_review, "secondary_review": None},
    }
    recovery_marker = {
        "operation_id": str(uuid.uuid4()),
        "status": "succeeded",
        "candidate_ids": [str(uuid.uuid4())],
        "input_fingerprint": canonical_hash(inputs_with_old),
    }
    job_downstream = SimpleNamespace(
        id=uuid.uuid4(),
        paper_id=uuid.uuid4(),
        batch_id=None,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.failed,
        current_stage=ImportJobStage.routing,
        cancel_requested=False,
        retry_count=0,
        finished_at=datetime.now(timezone.utc),
        celery_task_id="old-celery",
        error_code="ERR",
        error_detail={"message": "boom"},
        stage_inputs=inputs_with_old,
        stage_states={
            "ai_review": {"status": "succeeded"},
            "ai_review_recovery": recovery_marker,
        },
    )
    db2 = AsyncMock()
    db2.scalar = AsyncMock(return_value=job_downstream)
    db2.run_sync = AsyncMock(return_value="trace-2")
    db2.add = lambda obj: None
    db2.commit = AsyncMock()

    await control.retry_job(db2, job_id=job_downstream.id, identity=ADMIN)
    assert job_downstream.stage_inputs["extract_binding"] == new_extract
    assert job_downstream.stage_inputs["ai_review"]["binding"] == old_review
    assert job_downstream.stage_states["ai_review_recovery"]["input_fingerprint"] == canonical_hash(
        job_downstream.stage_inputs
    )


def test_ai_review_record_binding_reads_latest_binding_from_regular_retry_marker():
    """常规 retry_ai_review 写入最新 binding 到 recovery marker 后，重放校验应直接消费该 binding。"""
    candidate_id = uuid.uuid4()
    op_id = str(uuid.uuid4())
    frozen_old = _snapshot(REVIEW_PURPOSE, version=1, model="old-review")
    marker_latest = _snapshot(REVIEW_PURPOSE, version=4, model="latest-review")
    stage_inputs = {"ai_review": {"binding": frozen_old}}

    job = SimpleNamespace(
        stage_inputs=stage_inputs,
        stage_states={
            "ai_review_recovery": {
                "operation_id": op_id,
                "candidate_ids": [str(candidate_id)],
                "input_fingerprint": canonical_hash(stage_inputs),
                "binding": marker_latest,
                "binding_fingerprint": canonical_hash(marker_latest),
            }
        },
    )
    candidate = SimpleNamespace(id=candidate_id)
    record = {"_recovery_operation_id": op_id}

    resolved = ai_review._record_binding(candidate, job, record)
    assert resolved == marker_latest


def test_reprocess_request_defaults_to_current_configuration_mode():
    req = ReprocessRequest(mode="reparse")
    assert req.configuration_mode == "current"
