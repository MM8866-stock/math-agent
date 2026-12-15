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
from app.services.imports.reuse_versions import REUSE_VERSION
from app.utils.errors import BusinessError
from tests.conftest import USER_ID

_uses_business_tables = pytest.mark.usefixtures("clean_business_tables")

def _frozen_v3_layout_config() -> dict:
    """历史 `question-block-labels-v3` 冻结快照：产品已删除该模板，按历史字段构造字面量。

    退役前 `mineru_layout_config_v3()` 除 `label_schema_version` 外与 v4 模板逐字段相同；
    历史快照没有 `label_contract_version`，不继承当前任务的冻结契约。
    """

    from app.services.imports.layout_config import mineru_layout_config_v4

    return {**mineru_layout_config_v4(), "label_schema_version": "question-block-labels-v3"}


async def seed_chat(db, *, with_review=True):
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
        purpose="question_extract_vision",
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
    if with_review:
        db.add(ModelBinding(
            purpose="question_review", provider_id=provider.id, provider_revision_id=revision.id,
            model_name=binding.model_name, parameters={}, config_version=1,
            status=ModelBindingStatus.active, created_by=USER_ID, updated_by=USER_ID,
        ))
    await db.flush()
    return binding


@_uses_business_tables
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
            ProcessPolicy.purpose == "question_extract_vision",
        )
    )
    policy.parameters = {"thinking_level": "low"}
    policy.version += 1
    await db_session.flush()
    inherited = await inherit_config(db_session, original, "legacy_markdown")
    assert inherited == {**before, "configuration_mode": "inherit"}
    current = await current_config(db_session, original, "legacy_markdown")
    assert current["split_binding"]["request_parameters"]["thinking_level"] == "low"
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


@_uses_business_tables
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
        and "当前" in preview.json()["inherit_reason"]
    )
    assert preview.json()["current"] is None and preview.json()["current_error"]
    await db_session.refresh(job)
    assert job.stage_inputs == inputs


@_uses_business_tables
@pytest.mark.asyncio
async def test_inherited_binding_uses_requested_purpose_policy(db_session):
    await seed_chat(db_session)
    from app.services.imports.recognition import _freeze_binding

    layout = await _freeze_binding(db_session, "question_layout", images=True)
    text = await _freeze_binding(db_session, "question_extract_text", images=False)
    with pytest.raises(BusinessError, match="未识别"):
        await _freeze_binding(db_session, "question_recognition_compare", images=False)
    assert layout["request_parameters"]["max_input_chars"] == 200000
    assert layout["request_parameters"]["timeout_seconds"] == 600
    assert layout["request_parameters"]["max_output_tokens"] == 32768
    assert text["request_parameters"]["max_input_chars"] == 24000
    assert layout["binding_id"] == text["binding_id"]
    assert layout["requested_purpose"] == "question_layout"
    assert text["requested_purpose"] == "question_extract_text"


@_uses_business_tables
@pytest.mark.asyncio
async def test_upload_then_explicit_reprocess_preserves_full_config(
    active_embedding_binding, db_session, client, monkeypatch, tmp_path
):
    import pymupdf

    await seed_chat(db_session)
    await db_session.commit()
    monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", True)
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
    # PDF 规则组装只冻结定位和审核配置。
    assert original["recognition_strategy"] == "rule-assembly-ai-review-v1"
    assert "extract_binding" not in original
    assert "recognition_review" not in original
    for key in (
        "layout_binding",
        "ai_review",
        "recognition_strategy",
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


@_uses_business_tables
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
            ProcessPolicy.purpose == "question_extract_vision",
        )
    )
    assert "max_output_tokens" not in policy.parameters
    monkeypatch.setattr(
        "app.services.imports.recognition._decrypt_text", lambda _: "local-placeholder"
    )
    monkeypatch.setattr(
        "app.services.imports.recognition._decrypt_headers", lambda _: {}
    )
    with pytest.raises(BusinessError, match="未开启图片能力"):
        await db_session.run_sync(
            lambda db: load_frozen_model(db, first, purpose="question_extract_text", images=True)
        )
    latest_text = await db_session.run_sync(
        lambda db: load_frozen_model(db, first, purpose="question_extract_text", images=False)
    )
    assert latest_text.max_output_tokens == 1024
    assert latest_text.context_window == 500000
    assert latest_text.revision_id == newer.id
    assert first["model_capabilities"]["supports_images"] is True
    binding.is_enabled = False
    await db_session.flush()
    with pytest.raises(BusinessError, match="停用"):
        await db_session.run_sync(lambda db: load_frozen_model(db, first, purpose="question_extract_text", images=False))
    binding.is_enabled = True
    newer.revoked_at = datetime.now(timezone.utc)
    await db_session.flush()
    with pytest.raises(BusinessError, match="凭证不可用"):
        await db_session.run_sync(lambda db: load_frozen_model(db, first, purpose="question_extract_text", images=False))


@_uses_business_tables
@pytest.mark.asyncio
async def test_model_removal_keeps_referenced_rows_and_active_bindings(db_session):
    """移除仍被 active 绑定引用的模型不阻断保存：只改可用性，引用与历史修订不变。"""

    from app.schemas.settings import ModelProviderModelInput
    from app.services.settings.model_providers import _replace_provider_models

    binding = await seed_chat(db_session)
    revision = await db_session.get(ModelProviderRevision, binding.provider_revision_id)
    removed = await db_session.scalar(
        select(ModelProviderModel).where(
            ModelProviderModel.provider_id == binding.provider_id,
            ModelProviderModel.model_id == "test-chat",
        )
    )
    removed_id = removed.id

    await _replace_provider_models(
        db_session,
        binding.provider_id,
        [ModelProviderModelInput(id="other", supports_chat=True)],
    )
    await db_session.flush()

    # 被移除的模型保留历史行，只标记为不可再选；新模型正常可用。
    rows = {
        row.model_id: row
        for row in (
            await db_session.scalars(
                select(ModelProviderModel).where(
                    ModelProviderModel.provider_id == binding.provider_id
                )
            )
        ).all()
    }
    assert rows["test-chat"].id == removed_id
    assert rows["test-chat"].is_configured is False
    assert rows["other"].is_configured is True
    # 已生效绑定与其历史修订都不受移除影响。
    await db_session.refresh(binding)
    assert binding.status is ModelBindingStatus.active
    assert binding.model_name == "test-chat"
    await db_session.refresh(revision)
    assert revision.model_configs[0]["id"] == "test-chat"


@_uses_business_tables
@pytest.mark.asyncio
async def test_preview_rejects_nested_missing_config_and_unavailable_ocr(
    active_embedding_binding, db_session, monkeypatch
):
    await seed_chat(db_session)
    monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", True)
    monkeypatch.setattr(settings, "MINERU_TOKEN", "local-placeholder")
    original = await freeze_region_selection(db_session, None)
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
        ("layout_config", {}),
        ("layout_binding", {}),
        ("mineru_config", {}),
        ("review_policy_snapshot", {}),
    ):
        assert execution_summary({**original, key: value})["complete"] is False
    # 新规则组装的冻结快照拒绝混入旧版提取策略。
    assert original["recognition_strategy"] == "rule-assembly-ai-review-v1"
    assert "extract_binding" not in original
    assert execution_summary({**original, "reuse_extraction_version": REUSE_VERSION})["complete"] is False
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


def test_execution_whitelist_accepts_current_v6_and_frozen_v4_v5_templates():
    """新执行使用 v6，完整冻结 v4/v5 继续兼容；退役协议与手改配置拒绝执行。"""
    from app.services.imports.layout_config import (
        mineru_layout_config,
        supported_mineru_layout_config,
    )
    from app.services.imports.limits import MAX_LAYOUT_BLOCKS

    from app.services.imports.layout_config import (
        mineru_layout_config_v4,
        mineru_layout_config_v5,
        mineru_layout_config_v6,
    )

    def without_contract(config):
        return {k: v for k, v in config.items() if k != "label_contract_version"}

    current = mineru_layout_config()
    assert current["label_schema_version"] == "question-block-labels-v6"
    assert current["label_contract_version"] == "source-complete-v3"
    assert current["budgets"]["max_blocks"] == MAX_LAYOUT_BLOCKS
    assert supported_mineru_layout_config(current) is True
    for frozen in (mineru_layout_config_v4(), mineru_layout_config_v5(), mineru_layout_config_v6()):
        assert supported_mineru_layout_config(frozen) is True
        # 历史完整模板没有当前任务的冻结契约字段，仍按原值精确匹配。
        assert "label_contract_version" not in frozen
        assert {k: v for k, v in frozen.items() if k != "label_schema_version"} == {
            k: v
            for k, v in current.items()
            if k not in ("label_schema_version", "label_contract_version")
        }

    frozen_v3 = _frozen_v3_layout_config()
    # 除协议标识外与 v4 逐字段相同：这正是退役前的 v3 冻结模板。
    assert {
        key: value for key, value in without_contract(current).items() if key != "label_schema_version"
    } == {key: value for key, value in frozen_v3.items() if key != "label_schema_version"}
    previous_blocks = deepcopy(current)
    previous_blocks["budgets"]["max_blocks"] = 400  # 2026-10-12 提高块上限前的冻结值
    legacy_protocol = deepcopy(frozen_v3)
    legacy_protocol["layout_version"] = "mineru-block-labels-v1"
    legacy_protocol["budgets"]["max_input_chars"] = 24000
    unknown_protocol = deepcopy(current)
    unknown_protocol["label_schema_version"] = "question-block-labels-v9"
    tampered = deepcopy(current)
    tampered["geometry_version"] = "content-envelope-v9"
    tampered_budget = deepcopy(current)
    tampered_budget["budgets"]["max_pages"] = 999
    for config in (
        frozen_v3, previous_blocks, legacy_protocol, unknown_protocol,
        tampered, tampered_budget, "bad", None,
    ):
        assert supported_mineru_layout_config(config) is False


def test_historical_layout_record_completeness_ignores_the_new_contract_field():
    """历史完整快照不因缺少新 current 的契约字段被判不完整；真正缺历史字段才不完整。"""
    from app.services.imports.execution_config import _mineru_layout_record_complete
    from app.services.imports.layout_config import (
        mineru_layout_config,
        mineru_layout_config_v4,
        mineru_layout_config_v5,
        mineru_layout_config_v6,
    )

    for frozen in (
        mineru_layout_config_v4(),
        mineru_layout_config_v5(),
        mineru_layout_config_v6(),
        {**mineru_layout_config_v6(), "label_contract_version": "source-complete-v1"},
        mineru_layout_config(),
        _frozen_v3_layout_config(),
    ):
        assert _mineru_layout_record_complete(frozen) is True
    missing_geometry = {
        key: value
        for key, value in mineru_layout_config_v4().items()
        if key != "geometry_version"
    }
    assert _mineru_layout_record_complete(missing_geometry) is False
    assert _mineru_layout_record_complete(
        {**mineru_layout_config_v4(), "budgets": {"max_pages": 1}}
    ) is False


def test_historical_v3_snapshot_keeps_recorded_values_and_reports_retirement():
    """历史 v3 冻结快照照常展示记录值（不刷新协议、不清预算），另提示定位已退役。"""
    from app.services.imports.layout_config import mineru_layout_config
    from app.services.imports.recognition import RETIRED_LABEL_PROTOCOL_MESSAGE

    def budgets_of(summary):
        return {
            row["key"]: row["value"]
            for row in summary["values"]
            if row["key"].startswith("layout_config.budgets.")
        }

    frozen = _frozen_v3_layout_config()
    summary = execution_summary({"pipeline_version": "mineru-region-v1", "layout_config": frozen})
    budgets = budgets_of(summary)
    # 记录值原样展示：不刷新到当前 v4 模板，也不清空历史阶段预算。
    assert budgets["layout_config.budgets.max_input_chars"] == str(
        mineru_layout_config()["budgets"]["max_input_chars"]
    )
    assert budgets["layout_config.budgets.label_attempts"] == "3"
    assert RETIRED_LABEL_PROTOCOL_MESSAGE in summary["warnings"]
    current = execution_summary(
        {"pipeline_version": "mineru-region-v1", "layout_config": mineru_layout_config()}
    )
    assert RETIRED_LABEL_PROTOCOL_MESSAGE not in current["warnings"]
    # 摘要能区分新旧契约：历史快照没有该字段，新 current 明确显示冻结契约。
    summary_keys = {row["key"] for row in summary["values"]}
    assert "layout_config.label_contract_version" not in summary_keys
    current_values = {row["key"]: row["value"] for row in current["values"]}
    assert current_values["layout_config.label_contract_version"] == "source-complete-v3"
    assert current_values["layout_config.label_schema_version"] == "question-block-labels-v6"



def test_capacity_recovery_only_accepts_the_current_v4_template():
    """显式容量恢复只认当前 v4 模板；旧协议、旧字符上限、旧块上限与未知协议都不认。"""
    from app.services.imports.layout_config import (
        mineru_layout_config,
        mineru_layout_config_recoverable,
    )

    assert mineru_layout_config_recoverable(mineru_layout_config()) is True
    assert mineru_layout_config_recoverable(_frozen_v3_layout_config()) is False

    legacy_capacity = deepcopy(_frozen_v3_layout_config())
    legacy_capacity["layout_version"] = "mineru-block-labels-v1"
    legacy_capacity["budgets"]["max_input_chars"] = 24000
    assert mineru_layout_config_recoverable(legacy_capacity) is False

    previous_blocks = deepcopy(mineru_layout_config())
    previous_blocks["budgets"]["max_blocks"] = 400
    assert mineru_layout_config_recoverable(previous_blocks) is False

    unknown = deepcopy(mineru_layout_config())
    unknown["label_schema_version"] = "question-block-labels-v9"
    assert mineru_layout_config_recoverable(unknown) is False
    assert mineru_layout_config_recoverable(None) is False
