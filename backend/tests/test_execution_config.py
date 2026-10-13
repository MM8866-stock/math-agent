"""新任务冻结与显式重处理来源：真实数据库，无网络调用。"""

from copy import deepcopy
import uuid

import pytest
from sqlalchemy import select

from app.config import settings
from app.models import (
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderModel,
    ModelProviderRevision,
    Paper,
)
from app.models.process_policy import ProcessPolicy
from app.services.imports.execution_config import (
    current_config,
    execution_summary,
    inherit_config,
    reprocess_preview,
)
from app.services.imports.recognition import freeze_region_selection
from app.utils.errors import BusinessError
from tests.conftest import USER_ID

pytestmark = pytest.mark.usefixtures("clean_business_tables")


async def seed_chat(db):
    provider = ModelProvider(
        display_name=str(uuid.uuid4()),
        provider_type="custom",
        api_base_url="https://example.invalid/v1",
        api_key_ciphertext=b"fake",
        api_key_mask="***",
        is_enabled=True,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    db.add(provider)
    await db.flush()
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type="custom",
        api_base_url=provider.api_base_url,
        api_key_ciphertext=b"fake",
        api_key_mask="***",
        model_configs=[
            {
                "id": "test-chat",
                "supports_images": True,
                "supports_reasoning": True,
                "max_output_tokens": 32768,
            }
        ],
        created_by=USER_ID,
    )
    db.add(revision)
    db.add(ModelProviderModel(provider_id=provider.id, model_id="test-chat", display_name="test-chat", context_window=128000,
                              max_output_tokens=32768, supports_images=True, supports_reasoning=True))
    await db.flush()
    binding = ModelBinding(
        purpose="question_split",
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name="test-chat",
        parameters={
            "max_input_chars": 12000,
            "max_output_tokens": 256,
            "timeout_seconds": 5,
            "supports_images": False,
        },
        config_version=1,
        status=ModelBindingStatus.active,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    db.add(binding)
    await db.flush()
    return binding


@pytest.mark.asyncio
async def test_freeze_full_configuration_inherit_current_and_preview(
    active_embedding_binding, db_session, monkeypatch
):
    await seed_chat(db_session)
    monkeypatch.setattr(settings, "MINERU_TOKEN", "local-placeholder")
    monkeypatch.setattr(
        "app.services.imports.recognition._decrypt_text", lambda _: "local-placeholder"
    )
    monkeypatch.setattr(
        "app.services.imports.recognition._decrypt_headers", lambda _: {}
    )
    # Vector credentials are tested by the existing embedding suite; no gateway is invoked here.
    monkeypatch.setattr(
        "app.services.imports.execution_config._check_vector_credentials",
        lambda *_: None,
    )
    original = await freeze_region_selection(
        db_session, None, version="legacy_markdown"
    )
    assert execution_summary(original)["complete"] is True
    assert original["split_binding"]["request_parameters"]["max_input_chars"] == 24000
    assert original["split_binding"]["request_parameters"]["max_output_tokens"] == 32768
    assert original["split_binding"]["model_capabilities"]["supports_images"] is True
    before = deepcopy(original)
    policy = await db_session.scalar(
        select(ProcessPolicy).where(
            ProcessPolicy.purpose == "question_split",
            ProcessPolicy.is_current.is_(True),
        )
    )
    policy.parameters = {**policy.parameters, "timeout_seconds": 500}
    await db_session.flush()
    inherited = await inherit_config(db_session, original, "legacy_markdown")
    assert inherited == {**before, "configuration_mode": "inherit"}
    current = await current_config(db_session, original, "legacy_markdown")
    assert current["split_binding"]["request_parameters"]["timeout_seconds"] == 500
    assert original == before
    preview = await reprocess_preview(db_session, original)
    assert set(preview) == {
        "original",
        "current",
        "current_error",
        "can_inherit",
        "inherit_reason",
    }
    assert preview["can_inherit"] and preview["current_error"] is None
    assert preview["original"]["complete"] and preview["current"]["complete"]
    with pytest.raises(BusinessError, match="不兼容"):
        await inherit_config(db_session, original, "region-v1")
    assert execution_summary({**original, "split_binding": {}})["complete"] is False
    assert (
        execution_summary({**original, "review_policy_snapshot": {}})["complete"]
        is False
    )
    await db_session.rollback()


@pytest.mark.asyncio
async def test_legacy_preview_is_read_only_and_summary_is_whitelisted(
    db_session, client
):
    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(paper_title="snapshot", source_provider="local_upload")
    db_session.add_all([batch, paper])
    await db_session.flush()
    inputs = {
        "pipeline_version": "legacy_markdown",
        "api_key": "not-for-response",
        "headers": {"Authorization": "secret"},
        "split_binding": {
            "model_name": "test",
            "request_parameters": {
                "max_output_tokens": 512,
                "api_key": "not-for-response",
            },
        },
    }
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.failed,
        stage_inputs=inputs,
        stage_states={},
        stage_outputs={},
    )
    db_session.add(job)
    await db_session.commit()
    response = await client.get(f"/api/v1/imports/{job.id}/execution-config")
    assert response.status_code == 200
    summary = response.json()
    assert summary["source"] == "legacy" and summary["complete"] is False
    assert all(
        isinstance(value, str) for row in summary["values"] for value in row.values()
    )
    assert (
        "not-for-response" not in response.text and "Authorization" not in response.text
    )
    preview = await client.get(f"/api/v1/imports/{job.id}/reprocess-config")
    assert preview.status_code == 200
    assert (
        preview.json()["can_inherit"] is False
        and "current" in preview.json()["inherit_reason"]
    )
    assert preview.json()["current"] is None and preview.json()["current_error"]
    await db_session.refresh(job)
    assert job.stage_inputs == inputs


@pytest.mark.asyncio
async def test_inherited_binding_uses_requested_purpose_policy(db_session):
    await seed_chat(db_session)
    from app.services.imports.recognition import _freeze_binding

    layout = await _freeze_binding(db_session, "question_layout", images=True)
    text = await _freeze_binding(db_session, "question_extract_text", images=False)
    compare = await _freeze_binding(
        db_session, "question_recognition_compare", images=False
    )
    assert layout["request_parameters"]["max_input_chars"] == 200000
    assert layout["request_parameters"]["timeout_seconds"] == 600
    assert layout["request_parameters"]["max_output_tokens"] == 32768
    assert text["request_parameters"]["max_input_chars"] == 24000
    assert compare["requested_purpose"] == "question_recognition_compare"
    assert compare["request_parameters"]["max_output_tokens"] == 32768


@pytest.mark.asyncio
async def test_upload_then_explicit_reprocess_preserves_full_config(
    active_embedding_binding, db_session, client, monkeypatch, tmp_path
):
    import pymupdf

    await seed_chat(db_session)
    await db_session.commit()
    monkeypatch.setattr(settings, "MINERU_TOKEN", "local-placeholder")
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    monkeypatch.setattr(
        "app.services.imports.recognition._decrypt_text", lambda _: "local-placeholder"
    )
    monkeypatch.setattr(
        "app.services.imports.recognition._decrypt_headers", lambda _: {}
    )
    monkeypatch.setattr(
        "app.services.imports.execution_config._check_vector_credentials",
        lambda *_: None,
    )
    dispatched = []
    monkeypatch.setattr("app.api.imports.dispatch_import_job.delay", dispatched.append)
    with pymupdf.open() as pdf:
        page = pdf.new_page()
        page.insert_text((60, 100), "1. Solve x + 1 = 2.")
        content = pdf.tobytes()
    upload = await client.post(
        "/api/v1/imports/file",
        files={"file": ("test.pdf", content, "application/pdf")},
        data={"pipeline_version": "mineru-region-v1"},
    )
    assert upload.status_code == 202, upload.text
    job = await db_session.get(ImportJob, uuid.UUID(upload.json()["job_id"]))
    original = deepcopy(job.stage_inputs)
    assert execution_summary(original)["complete"], execution_summary(original)
    batch = await db_session.get(ImportBatch, job.batch_id)
    assert (
        batch.input_payload["review_policy_snapshot"]
        == original["review_policy_snapshot"]
    )
    job.status = ImportJobStatus.failed
    await db_session.commit()
    child = await client.post(
        f"/api/v1/imports/{job.id}/reprocess",
        json={
            "mode": "reparse",
            "configuration_mode": "inherit",
            "pipeline_version": "mineru-region-v1",
        },
    )
    assert child.status_code == 202, child.text
    recorded = await db_session.get(ImportJob, uuid.UUID(child.json()["id"]))
    for key in (
        "layout_binding",
        "extract_binding",
        "review_policy_snapshot",
        "mineru_config",
        "embedding_binding_snapshot",
        "layout_config",
    ):
        assert recorded.stage_inputs[key] == original[key]
    assert recorded.stage_inputs["configuration_mode"] == "inherit"
    assert dispatched == [str(job.id), str(recorded.id)]
    assert recorded.stage_states == {}  # New task, never refunds parent counters.
    await db_session.refresh(job)
    assert job.stage_inputs == original


@pytest.mark.asyncio
async def test_capacities_update_live_while_credentials_and_image_capability_keep_revision(
    db_session, monkeypatch
):
    from datetime import datetime, timezone
    from app.services.imports.recognition import _freeze_binding, load_frozen_model

    binding = await seed_chat(db_session)
    first = await _freeze_binding(db_session, "question_extract_text", images=False)
    provider = await db_session.get(ModelProvider, binding.provider_id)
    provider.version += 1
    newer = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type="custom",
        api_base_url=provider.api_base_url,
        api_key_ciphertext=b"fake",
        api_key_mask="***",
        model_configs=[
            {
                "id": binding.model_name,
                "supports_images": False,
                "supports_reasoning": False,
                "max_output_tokens": 1024,
            }
        ],
        created_by=USER_ID,
    )
    db_session.add(newer)
    await db_session.flush()
    model = await db_session.scalar(select(ModelProviderModel).where(ModelProviderModel.provider_id == provider.id))
    model.max_output_tokens = 1024
    model.context_window = 500000
    await db_session.flush()
    latest = await _freeze_binding(db_session, "question_extract_text", images=False)
    assert latest["request_parameters"]["max_output_tokens"] == 1024
    policy = await db_session.scalar(
        select(ProcessPolicy).where(
            ProcessPolicy.purpose == "question_extract_text",
            ProcessPolicy.is_current.is_(True),
        )
    )
    assert "max_output_tokens" not in policy.parameters
    monkeypatch.setattr(
        "app.services.imports.recognition._decrypt_text", lambda _: "local-placeholder"
    )
    monkeypatch.setattr(
        "app.services.imports.recognition._decrypt_headers", lambda _: {}
    )
    historical = await db_session.run_sync(
        lambda db: load_frozen_model(db, first, images=True)
    )
    assert historical.max_output_tokens == 1024
    assert historical.context_window == 500000
    assert historical.revision_id == binding.provider_revision_id
    assert first["model_capabilities"]["supports_images"] is True
    binding.is_enabled = False
    await db_session.flush()
    with pytest.raises(BusinessError, match="停用"):
        await db_session.run_sync(lambda db: load_frozen_model(db, first, images=True))
    binding.is_enabled = True
    revision = await db_session.get(ModelProviderRevision, binding.provider_revision_id)
    revision.revoked_at = datetime.now(timezone.utc)
    await db_session.flush()
    with pytest.raises(BusinessError, match="凭证不可用"):
        await db_session.run_sync(lambda db: load_frozen_model(db, first, images=True))


@pytest.mark.asyncio
async def test_model_removal_reports_all_active_purposes_without_changes(db_session):
    from app.schemas.settings import ModelProviderModelInput
    from app.services.settings.model_providers import _replace_provider_models

    binding = await seed_chat(db_session)
    with pytest.raises(BusinessError) as captured:
        await _replace_provider_models(
            db_session,
            binding.provider_id,
            [ModelProviderModelInput(id="other", supports_chat=True)],
        )
    assert captured.value.details == {"purposes": ["question_split"]}
    assert binding.status is ModelBindingStatus.active
    revision = await db_session.get(ModelProviderRevision, binding.provider_revision_id)
    assert revision.model_configs[0]["id"] == "test-chat"


@pytest.mark.asyncio
async def test_preview_rejects_nested_missing_config_and_unavailable_ocr(
    active_embedding_binding, db_session, monkeypatch
):
    await seed_chat(db_session)
    monkeypatch.setattr(settings, "MINERU_TOKEN", "local-placeholder")
    original = await freeze_region_selection(db_session, "vision_llm")
    assert execution_summary(original)["complete"] is True
    unavailable = await reprocess_preview(db_session, original)
    assert (
        unavailable["can_inherit"] is False
        and "凭证不可用" in unavailable["inherit_reason"]
    )
    assert (
        unavailable["current"] is None and "凭证不可用" in unavailable["current_error"]
    )
    for key, value in (
        ("recognition_review", {}),
        ("recognition_review", "bad"),
        ("layout_config", {}),
        ("render_limits", {}),
    ):
        assert execution_summary({**original, key: value})["complete"] is False
    broken_ocr = {**original["mineru_config"], "max_submits": 0}
    assert (
        execution_summary({**original, "mineru_config": broken_ocr})["complete"]
        is False
    )
    monkeypatch.setattr(settings, "MINERU_TOKEN", "")
    preview = await reprocess_preview(db_session, original)
    assert preview["can_inherit"] is False
    assert preview["current"] is None and preview["current_error"]
    # Corrupt legacy dictionaries still render a safe, incomplete summary.
    assert (
        execution_summary(
            {
                "mineru_config": "bad",
                "recognition_review": "bad",
                "layout_binding": {"request_parameters": "bad"},
            }
        )["complete"]
        is False
    )


def test_frozen_layout_config_keeps_previous_block_budget_supported():
    """内容块上限提高后，提高前冻结的任务配置仍须被识别为受支持。"""
    from app.services.imports.layout_config import (
        mineru_layout_config,
        mineru_layout_config_v3,
        supported_mineru_layout_config,
    )
    from app.services.imports.limits import MAX_LAYOUT_BLOCKS, PREVIOUS_MAX_LAYOUT_BLOCKS

    current = mineru_layout_config()
    assert current["budgets"]["max_blocks"] == MAX_LAYOUT_BLOCKS
    assert supported_mineru_layout_config(current) is True

    frozen = mineru_layout_config_v3()
    frozen["budgets"]["max_blocks"] = PREVIOUS_MAX_LAYOUT_BLOCKS
    assert supported_mineru_layout_config(frozen) is True

    # 任意手改其他冻结字段仍不受支持，放宽块预算不等于放松整份配置校验。
    tampered = deepcopy(frozen)
    tampered["budgets"]["max_pages"] = 999
    assert supported_mineru_layout_config(tampered) is False


def test_new_tasks_freeze_v4_and_only_real_v3_historical_configs_stay_supported():
    """新任务只用当前 v4；旧容量组合仅属于实际存在的 v3 冻结历史。"""
    from app.services.imports.layout_config import (
        mineru_layout_config,
        mineru_layout_config_v3,
        supported_mineru_layout_config,
    )
    from app.services.imports.limits import MAX_LAYOUT_BLOCKS, PREVIOUS_MAX_LAYOUT_BLOCKS

    current = mineru_layout_config()
    frozen_v3 = mineru_layout_config_v3()
    assert current["label_schema_version"] == "question-block-labels-v4"
    assert frozen_v3["label_schema_version"] == "question-block-labels-v3"
    assert {key: value for key, value in current.items() if key != "label_schema_version"} == {
        key: value for key, value in frozen_v3.items() if key != "label_schema_version"
    }
    assert current["budgets"]["max_blocks"] == MAX_LAYOUT_BLOCKS
    assert supported_mineru_layout_config(current) is True

    previous = deepcopy(frozen_v3)
    previous["budgets"]["max_blocks"] = PREVIOUS_MAX_LAYOUT_BLOCKS
    legacy = deepcopy(frozen_v3)
    legacy["layout_version"] = "mineru-block-labels-v1"
    legacy["budgets"]["max_input_chars"] = 24000
    legacy_previous = deepcopy(legacy)
    legacy_previous["budgets"]["max_blocks"] = PREVIOUS_MAX_LAYOUT_BLOCKS
    for frozen in (frozen_v3, previous, legacy, legacy_previous):
        assert supported_mineru_layout_config(frozen) is True
    for frozen in (previous, legacy, legacy_previous):
        invented_v4 = deepcopy(frozen)
        invented_v4["label_schema_version"] = "question-block-labels-v4"
        assert supported_mineru_layout_config(invented_v4) is False

    for template in (current, frozen_v3):
        unknown = deepcopy(template)
        unknown["label_schema_version"] = "question-block-labels-v9"
        assert supported_mineru_layout_config(unknown) is False
        tampered = deepcopy(template)
        tampered["geometry_version"] = "content-envelope-v9"
        assert supported_mineru_layout_config(tampered) is False


def test_capacity_recovery_accepts_both_protocols_of_the_current_capacity_only():
    """显式容量恢复只认当前字符容量下的两种协议模板，旧字符上限、旧块上限与未知协议都不认。"""
    from app.services.imports.layout_config import (
        mineru_layout_config,
        mineru_layout_config_recoverable,
        mineru_layout_config_v3,
    )
    from app.services.imports.limits import PREVIOUS_MAX_LAYOUT_BLOCKS

    assert mineru_layout_config_recoverable(mineru_layout_config()) is True
    assert mineru_layout_config_recoverable(mineru_layout_config_v3()) is True

    legacy_capacity = deepcopy(mineru_layout_config_v3())
    legacy_capacity["layout_version"] = "mineru-block-labels-v1"
    legacy_capacity["budgets"]["max_input_chars"] = 24000
    assert mineru_layout_config_recoverable(legacy_capacity) is False

    previous_blocks = deepcopy(mineru_layout_config())
    previous_blocks["budgets"]["max_blocks"] = PREVIOUS_MAX_LAYOUT_BLOCKS
    assert mineru_layout_config_recoverable(previous_blocks) is False

    unknown = deepcopy(mineru_layout_config())
    unknown["label_schema_version"] = "question-block-labels-v9"
    assert mineru_layout_config_recoverable(unknown) is False
    assert mineru_layout_config_recoverable(None) is False
