"""本轮唯一独立审查的定向回归；真实 HTTP/DB，无供应商调用。"""

from copy import deepcopy
from unittest.mock import AsyncMock
import uuid

import fitz
import pytest
from sqlalchemy import select

from app.config import settings
from app.utils.errors import BusinessError
from app.models import (
    ImportJob,
    ImportJobStatus,
    ModelBinding,
    ModelProviderModel,
)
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
        legacy_dual.pop("ai_review", None)
        legacy_dual["recognition_review"] = {"schema": "recognition-review-v1", "bindings": {}}
        parent.stage_inputs = legacy_dual
    parent.status = ImportJobStatus.failed
    await db_session.commit()
    original = deepcopy(parent.stage_inputs)
    preview = await client.get(
        f"/api/v1/imports/{parent.id}/reprocess-config",
        params={"mode": "reparse", "pipeline_version": "mineru-region-v1"},
    )
    assert preview.status_code == 200, preview.text
    assert preview.json()["can_inherit"] is False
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
    assert values["recognition_strategy"] == recognition.RULE_ASSEMBLY_STRATEGY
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
    assert child.stage_inputs["recognition_strategy"] == recognition.RULE_ASSEMBLY_STRATEGY
    assert "extract_binding" not in child.stage_inputs and "recognition_review" not in child.stage_inputs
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
    with pytest.raises(BusinessError, match="显式选择"):
        await execution_config.current_config(
            None, {"recognition_mode": recognition.MODE_VISION, "source_edition": "annotated"}, pipeline
        )
    freeze.assert_not_called()


@pytest.mark.asyncio
async def test_layout_and_text_share_the_visual_role_output_limit(
    active_embedding_binding, db_session, client, monkeypatch
):
    vision = await seed_chat(db_session)
    model = await db_session.scalar(select(ModelProviderModel).where(
        ModelProviderModel.provider_id == vision.provider_id, ModelProviderModel.model_id == vision.model_name
    ))
    model.max_output_tokens = 8192
    await db_session.commit()
    local_credentials(monkeypatch)
    response = await client.get("/api/v1/imports/recognition-options")
    assert response.status_code == 200
    assert response.json()["mineru_region"]["available"] is True
    for action in ("question_layout", "question_extract_text", "question_extract_vision"):
        snapshot = await recognition._freeze_binding(db_session, action, images=action == "question_extract_vision")
        assert snapshot["binding_id"] == str(vision.id) and snapshot["requested_purpose"] == action
        assert snapshot["request_parameters"]["max_output_tokens"] == 8192


@pytest.mark.asyncio
async def test_retired_layout_draft_endpoint_rejects_writes(db_session, client):
    provider = await _seed_provider(db_session)
    response = await client.post(
        "/api/v1/settings/model-bindings/question_layout/drafts",
        json={"provider_id": str(provider.id), "model_name": CHAT_MODEL},
    )
    assert response.status_code == 404
    assert not await db_session.scalar(select(ModelBinding.id).where(ModelBinding.purpose == "question_layout"))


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
    assert frozen["recognition_strategy"] == recognition.RULE_ASSEMBLY_STRATEGY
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
