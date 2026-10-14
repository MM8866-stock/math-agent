"""本轮唯一独立审查的定向回归；真实 HTTP/DB，无供应商调用。"""

from copy import deepcopy
from datetime import datetime, timezone
from unittest.mock import AsyncMock
import uuid

import fitz
import pytest
from sqlalchemy import select

from app.config import settings
from app.models import (
    ImportJob,
    ImportJobStatus,
    ModelBinding,
    ModelBindingStatus,
    ModelProviderRevision,
    ModelProviderModel,
)
from app.models.process_policy import ProcessPolicy
from app.schemas.settings import ModelBindingResponse, QuestionLayoutParameters
from app.services.imports import execution_config, recognition
from tests.conftest import USER_ID
from tests.test_crop_model_settings import CHAT_MODEL, _seed_provider
from tests.test_execution_config import seed_chat

pytestmark = pytest.mark.usefixtures("clean_business_tables")


def local_credentials(monkeypatch):
    monkeypatch.setattr(settings, "MINERU_TOKEN", "offline-test-placeholder")
    monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", True)
    monkeypatch.setattr(
        recognition, "_decrypt_text", lambda _: "offline-test-placeholder"
    )
    monkeypatch.setattr(recognition, "_decrypt_headers", lambda _: {})
    monkeypatch.setattr(execution_config, "_check_vector_credentials", lambda *_: None)
    monkeypatch.setattr("app.api.imports.dispatch_import_job.delay", lambda *_: None)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    # region-v1 定位已退役、不再能冻结（拒绝行为由 test_recognition_eval 覆盖）。
    "parent_pipeline", ["legacy_markdown", "mineru-region-v1"]
)
async def test_explicit_pdf_current_preview_and_post_select_reuse(
    parent_pipeline, active_embedding_binding, db_session, client, monkeypatch, tmp_path
):
    await seed_chat(db_session)
    await db_session.commit()
    local_credentials(monkeypatch)
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    with fitz.open() as pdf:
        pdf.new_page().insert_text((60, 100), "1. Solve x+1=2.")
        content = pdf.tobytes()
    uploaded = await client.post(
        "/api/v1/imports/file",
        files={"file": ("test.pdf", content, "application/pdf")},
        data={"pipeline_version": "legacy_markdown"},
    )
    assert uploaded.status_code == 202, uploaded.text
    parent = await db_session.get(ImportJob, uuid.UUID(uploaded.json()["job_id"]))
    if parent_pipeline == "legacy_markdown":
        parent.stage_inputs = await recognition.freeze_region_selection(
            db_session, None, version=parent_pipeline
        )
    else:
        # 历史双路快照：新单路标识出现之前冻结的形态（有双路绑定、无识别策略标识）。
        legacy_dual = await recognition.freeze_region_selection(
            db_session, recognition.MODE_VISION, version=parent_pipeline
        )
        legacy_dual.pop("recognition_strategy")
        legacy_dual["recognition_review"] = await recognition.freeze_recognition_review(db_session)
        parent.stage_inputs = legacy_dual
    parent.status = ImportJobStatus.failed
    await db_session.commit()
    original = deepcopy(parent.stage_inputs)
    preview = await client.get(
        f"/api/v1/imports/{parent.id}/reprocess-config",
        params={"mode": "reparse", "pipeline_version": "mineru-region-v1"},
    )
    assert preview.status_code == 200, preview.text
    # 同流水线的历史双路快照仍可原样继承；跨流水线必须显式选择 current。
    assert preview.json()["can_inherit"] is (parent_pipeline == "mineru-region-v1")
    if parent_pipeline == "legacy_markdown":
        refused = await client.post(
            f"/api/v1/imports/{parent.id}/reprocess",
            json={
                "mode": "reparse",
                "pipeline_version": "mineru-region-v1",
                "configuration_mode": "inherit",
            },
        )
        assert refused.status_code == 400, refused.text
        assert (
            refused.json()["error"]["code"] == "VALIDATION_ERROR"
            and "current" in refused.text
        )
        # The refused request rolls back the shared test session.
        await db_session.refresh(parent)
    current = preview.json()["current"]
    assert current is not None, preview.text
    values = {row["key"]: row["value"] for row in current["values"]}
    # current 对老快照显式采用新单路，不按父任务的双路/复用路线预填识别模式。
    assert values["recognition_mode"] == recognition.MODE_VISION
    assert values["recognition_strategy"] == recognition.SINGLE_VISION_STRATEGY
    posted = await client.post(
        f"/api/v1/imports/{parent.id}/reprocess",
        json={
            "mode": "reparse",
            "pipeline_version": "mineru-region-v1",
            "configuration_mode": "current",
            "recognition_mode": recognition.MODE_VISION,
        },
    )
    assert posted.status_code == 202, posted.text
    child = await db_session.get(ImportJob, uuid.UUID(posted.json()["id"]))
    assert child.stage_inputs["recognition_mode"] == recognition.MODE_VISION
    assert child.stage_inputs["recognition_strategy"] == recognition.SINGLE_VISION_STRATEGY
    assert isinstance(child.stage_inputs["extract_binding"], dict)
    for absent in ("reuse_policy", "reuse_extraction_version", "recognition_review"):
        assert absent not in child.stage_inputs
    assert execution_config.execution_summary(child.stage_inputs)["complete"] is True
    await db_session.refresh(parent)
    assert parent.stage_inputs == original


@pytest.mark.asyncio
@pytest.mark.parametrize("pipeline", ["mineru-region-v1", "zjw-question-llm-v1"])
async def test_current_without_explicit_new_pdf_selection_preserves_parent_route(
    pipeline, monkeypatch
):
    freeze = AsyncMock(return_value={"pipeline_version": pipeline})
    monkeypatch.setattr(recognition, "freeze_region_selection", freeze)
    monkeypatch.setattr(execution_config, "inherit_config", AsyncMock())
    await execution_config.current_config(
        None,
        {"recognition_mode": recognition.MODE_VISION, "source_edition": "annotated"},
        pipeline,
    )
    assert freeze.call_args.args[1] == recognition.MODE_VISION
    assert freeze.call_args.kwargs["version"] == pipeline
    # current 只声明新单路；不再向冻结入口请求复用策略，历史双路/复用快照由 inherit 原样复制。
    assert "reuse_strategy" not in freeze.call_args.kwargs


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "blocked", ["question_extract_vision", "question_extract_text"]
)
async def test_options_use_model_output_limit_instead_of_legacy_policy_budget(
    blocked, active_embedding_binding, db_session, client, monkeypatch
):
    split = await seed_chat(db_session)
    revision = await db_session.get(ModelProviderRevision, split.provider_revision_id)
    revision.model_configs = [
        *revision.model_configs,
        {
            "id": "limited-chat",
            "supports_chat": True,
            "supports_images": True,
            "max_output_tokens": 8192,
        },
    ]
    db_session.add(
        ModelProviderModel(provider_id=split.provider_id, model_id="limited-chat", display_name="limited-chat", supports_images=True, max_output_tokens=8192)
    )
    db_session.add(
        ModelBinding(
            purpose=blocked,
            provider_id=split.provider_id,
            provider_revision_id=split.provider_revision_id,
            model_name="limited-chat",
            parameters={"api_path": "/chat/completions"},
            config_version=1,
            status=ModelBindingStatus.active,
            created_by=USER_ID,
            updated_by=USER_ID,
        )
    )
    policy = await db_session.scalar(
        select(ProcessPolicy).where(
            ProcessPolicy.purpose == blocked, ProcessPolicy.is_current.is_(True)
        )
    )
    policy.parameters = {**policy.parameters, "max_output_tokens": 32768}
    legacy_policy_budget = policy.parameters["max_output_tokens"]
    await db_session.commit()
    local_credentials(monkeypatch)
    response = await client.get("/api/v1/imports/recognition-options")
    assert response.status_code == 200, response.text
    modes = {mode["value"]: mode for mode in response.json()["modes"]}
    blocked_mode = (
        recognition.MODE_VISION
        if blocked == "question_extract_vision"
        else recognition.MODE_MINERU
    )
    other_mode = (
        recognition.MODE_MINERU
        if blocked == "question_extract_vision"
        else recognition.MODE_VISION
    )
    # 旧区域流程的逐题模式选择已退役：不能再靠这两条路绕过下面的输出上限判定。
    assert modes[blocked_mode]["available"] is False
    assert modes[other_mode]["available"] is False
    assert modes[blocked_mode]["reason"] == recognition.RETIRED_REGION_SELECTION_MESSAGE
    assert modes[other_mode]["reason"] == recognition.RETIRED_REGION_SELECTION_MESSAGE
    assert response.json()["mineru_region"]["available"] is True
    # 旧流程预算仍写着 32768，但冻结快照必须取模型真实输出上限 8192。
    assert legacy_policy_budget == 32768
    snapshot = await recognition._freeze_binding(
            db_session, blocked, images=blocked == "question_extract_vision"
        )
    assert snapshot["request_parameters"]["max_output_tokens"] == 8192
    allowed = (
        "question_extract_text"
        if blocked == "question_extract_vision"
        else "question_extract_vision"
    )
    assert (
        await recognition._freeze_binding(
            db_session, allowed, images=allowed == "question_extract_vision"
        )
    )["requested_purpose"] == allowed


@pytest.mark.parametrize("timeout", [120, 301])
@pytest.mark.parametrize("explicit", [False, True])
def test_layout_response_has_purpose_default_without_overwriting_history(
    timeout, explicit
):
    parameters = {"api_path": "/chat/completions", "timeout_seconds": timeout}
    if explicit:
        parameters["max_input_chars"] = 24000
    result = ModelBindingResponse(
        id=uuid.uuid4(),
        purpose="question_layout",
        provider_id=uuid.uuid4(),
        model_name="fixture",
        parameters=parameters,
        config_version=1,
        status="draft",
        namespace_state="trusted",
        enabled=True,
        created_at=datetime.now(timezone.utc),
        updated_at=datetime.now(timezone.utc),
    )
    assert isinstance(result.parameters, QuestionLayoutParameters)
    assert result.parameters.max_input_chars == (24000 if explicit else 200000)
    assert result.parameters.timeout_seconds == timeout


@pytest.mark.asyncio
async def test_new_layout_draft_response_uses_layout_schema(db_session, client):
    provider = await _seed_provider(db_session)
    response = await client.post(
        "/api/v1/settings/model-bindings/question_layout/drafts",
        json={"provider_id": str(provider.id), "model_name": CHAT_MODEL},
    )
    assert response.status_code == 201, response.text
    assert response.json()["parameters"]["max_input_chars"] == 200000
    saved = await db_session.get(ModelBinding, uuid.UUID(response.json()["id"]))
    assert saved.parameters == {"api_path": "/chat/completions"}


@pytest.mark.asyncio
async def test_persisted_review_policy_snapshot_round_trips_without_relaxing_requests(
    active_embedding_binding, db_session, monkeypatch
):
    from app.models import ReviewPolicy
    from app.schemas.settings import ReviewPolicyValues
    from app.services.settings.review_policy import DEFAULT_REVIEW_POLICY
    from pydantic import ValidationError

    await seed_chat(db_session)
    db_session.add(
        ReviewPolicy(
            version=7, created_by=USER_ID, **DEFAULT_REVIEW_POLICY.model_dump()
        )
    )
    await db_session.commit()
    local_credentials(monkeypatch)
    frozen = await recognition.freeze_region_selection(
        db_session, None, version="mineru-region-v1"
    )
    assert frozen["recognition_strategy"] == recognition.SINGLE_VISION_STRATEGY
    policy = frozen["review_policy_snapshot"]
    assert policy["version"] == 7 and isinstance(policy["random_sample_rate"], str)
    assert execution_config.execution_summary(frozen)["complete"] is True
    preview = await execution_config.reprocess_preview(
        db_session, frozen, pipeline_version="mineru-region-v1"
    )
    assert preview["can_inherit"] and preview["current"]["complete"], preview
    with pytest.raises(ValidationError, match="string values"):
        ReviewPolicyValues.model_validate(
            {k: v for k, v in policy.items() if k != "version"}
        )
    for invalid in ("not-a-ratio", "NaN", "Infinity"):
        broken = deepcopy(frozen)
        broken["review_policy_snapshot"]["random_sample_rate"] = invalid
        assert "审核策略无效" in execution_config.incomplete_reason(broken)
    assert frozen["review_policy_snapshot"] == policy
