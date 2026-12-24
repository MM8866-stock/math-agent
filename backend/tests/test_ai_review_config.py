"""新识别策略的冻结合同与入口验收：合法新策略、损坏标记失败关闭、历史任务不升级。

纯配置判据部分不连接数据库；冻结/继承/current 部分使用真实测试库与真实绑定行。
"""

from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
import uuid

import fitz
import pytest
import pytest_asyncio
from sqlalchemy import func, select

from app.config import settings
from app.models import (
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderModel,
    ModelProviderRevision,
)
from app.models.process_policy import ProcessPolicy
from app.services.imports import execution_config, recognition
from app.services.imports.recognition import (
    LAYOUT_PURPOSE,
    MODE_MINERU,
    MODE_VISION,
    PIPELINE_LEGACY,
    PIPELINE_MINERU_REGION,
    PIPELINE_ZJW_QUESTION,
    SINGLE_VISION_STRATEGY,
    VISION_PURPOSE,
    ZJW_WHOLE_PAPER_DEPRECATION,
    recognition_fields,
    single_vision_enabled,
)
from app.services.imports.ai_review_config import (
    AI_REVIEW_PROMPT_VERSION,
    AI_REVIEW_SCHEMA,
    RECOGNITION_STRATEGY,
    REVIEW_POLICY,
    RULE_ASSEMBLY_STRATEGY,
    ai_review_enabled,
    requires_mineru,
    rule_assembly_enabled,
)
from app.services.imports.review_mode import automatic_review_enabled, recognition_requires_human
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.utils.errors import BusinessError
from tests import conftest
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import USER_ID
from tests.test_execution_config import seed_chat


@pytest_asyncio.fixture
async def active_embedding_binding(committed_case):
    """覆盖 conftest 默认夹具，复用本模块 committed_case 基线避免每例双清。"""
    generator = conftest.active_embedding_binding.__wrapped__(committed_case)
    binding_id = await anext(generator)
    try:
        yield binding_id
    finally:
        await generator.aclose()


def _binding(**overrides) -> dict:
    binding = {
        "binding_id": str(uuid.uuid4()),
        "provider_id": str(uuid.uuid4()),
        "config_version": 1,
        "provider_version": 1,
        "process_policy_version": 1,
        "purpose": "question_review",
        "requested_purpose": "question_review",
        "supports_images": True,
        "shared_from": None,
        "model_name": "review-model",
        "model_capabilities": {"supports_images": True},
        "request_parameters": {
            "max_input_chars": 64000,
            "max_output_tokens": 4096,
            "max_attempts": 1,
            "timeout_seconds": 120,
            "response_format": "json_object",
            "prompt_version": AI_REVIEW_PROMPT_VERSION,
            "api_path": "/chat/completions",
            "temperature": 0.0,
            "top_p": 1.0,
        },
    }
    binding.update(overrides)
    return binding


def _inputs(pipeline_version: str = "mineru-region-v1", **overrides) -> dict:
    inputs = {
        "pipeline_version": pipeline_version,
        "recognition_mode": "vision_llm",
        "recognition_strategy": RECOGNITION_STRATEGY,
        "review_policy": REVIEW_POLICY,
        "review_mode": "automatic",
        "ai_review": {
            "schema": AI_REVIEW_SCHEMA,
            "prompt_version": AI_REVIEW_PROMPT_VERSION,
            "binding": _binding(),
        },
    }
    inputs.update(overrides)
    return inputs


# ------------------------------------------------------------ 纯判据（无数据库）


def test_history_without_any_marker_is_not_enabled():
    """无任何新标记的历史任务不启用新审核，也不被隐式升级。"""

    for inputs in ({}, None, {"pipeline_version": "mineru-region-v1"}, {"review_mode": "manual"}):
        assert ai_review_enabled(inputs) is False


def test_valid_new_policy_is_enabled_for_both_pipelines():
    """PDF 与组卷网两条新流水线的合法冻结都能启用。"""

    assert ai_review_enabled(_inputs()) is True
    assert ai_review_enabled(_inputs("zjw-question-llm-v1")) is True


@pytest.mark.parametrize(
    "overrides,reason",
    [
        ({"recognition_strategy": "other-v1"}, "识别策略"),
        ({"review_policy": "two-human-gates-v1"}, "识别策略"),
        ({"review_mode": "manual"}, "识别策略"),
        ({"recognition_mode": "mineru"}, "识别策略"),
        ({"pipeline_version": "region-v1"}, "识别策略"),
        ({"pipeline_version": "legacy_markdown"}, "识别策略"),
        ({"reuse_policy": "whole-v1"}, "历史复用"),
        ({"recognition_review": {"schema": "recognition-review-v1"}}, "历史复用"),
    ],
)
def test_corrupted_policy_markers_fail_closed(overrides, reason):
    """标记存在但内容不匹配时明确拒绝，绝不回退到旧流程或跳过审核。"""

    with pytest.raises(BusinessError, match=reason):
        ai_review_enabled(_inputs(**overrides))


@pytest.mark.parametrize(
    "review",
    [
        None,
        "not-a-mapping",
        {},
        {"schema": "other", "prompt_version": AI_REVIEW_PROMPT_VERSION, "binding": _binding()},
        {"schema": AI_REVIEW_SCHEMA, "prompt_version": "other", "binding": _binding()},
        {"schema": AI_REVIEW_SCHEMA, "prompt_version": AI_REVIEW_PROMPT_VERSION},
    ],
)
def test_broken_review_snapshot_is_rejected(review):
    """审核快照缺失、版本未知或没有绑定时都不静默跳过审核。"""

    with pytest.raises(BusinessError):
        ai_review_enabled(_inputs(ai_review=review))


@pytest.mark.parametrize(
    "overrides",
    [
        {"purpose": "question_extract_vision"},
        {"requested_purpose": "question_extract_vision"},
        {"supports_images": False},
        {"shared_from": "question_extract_vision"},
        {"binding_id": "not-a-uuid"},
        {"provider_id": "not-a-uuid"},
        {"config_version": 0},
        {"provider_version": "1"},
        {"process_policy_version": None},
        {"model_name": "   "},
        {"model_capabilities": {"supports_images": False}},
        {"model_capabilities": None},
        {"request_parameters": {}},
        {"request_parameters": {**_binding()["request_parameters"], "max_attempts": 0}},
        {"request_parameters": {**_binding()["request_parameters"], "timeout_seconds": 0}},
        {"request_parameters": {**_binding()["request_parameters"], "response_format": "text"}},
        {"request_parameters": {**_binding()["request_parameters"], "prompt_version": "other"}},
        {"request_parameters": {**_binding()["request_parameters"], "api_path": "  "}},
        {"request_parameters": {**_binding()["request_parameters"], "temperature": None}},
    ],
)
def test_invalid_binding_fields_are_rejected(overrides):
    """审核必须使用独立且支持图片的 question_review 用途，任何一项不符即拒绝。"""

    with pytest.raises(BusinessError, match="AI 审核冻结配置无效"):
        ai_review_enabled(_inputs(ai_review={
            "schema": AI_REVIEW_SCHEMA, "prompt_version": AI_REVIEW_PROMPT_VERSION,
            "binding": _binding(**overrides),
        }))


def test_missing_binding_is_rejected():
    """缺少独立审核模型快照时明确不可创建，不回退主识别模型。"""

    with pytest.raises(BusinessError, match="缺少独立审核模型快照"):
        ai_review_enabled(_inputs(ai_review={
            "schema": AI_REVIEW_SCHEMA, "prompt_version": AI_REVIEW_PROMPT_VERSION,
        }))


def test_only_mineru_and_zjw_question_pipelines_need_mineru():
    """组卷网逐题新流程不依赖 MinerU；PDF 新流程与历史流程仍需要。"""

    assert requires_mineru(_inputs("zjw-question-llm-v1")) is False
    assert requires_mineru(_inputs()) is True
    assert requires_mineru({"pipeline_version": "zjw-question-llm-v1"}) is True
    assert requires_mineru({}) is True


def test_automatic_review_enabled_accepts_new_policy_and_keeps_history():
    """新策略任务开启自动审核；历史规则判据保持原样。"""

    class Job:
        def __init__(self, inputs):
            self.stage_inputs = inputs

    assert automatic_review_enabled(Job(_inputs("zjw-question-llm-v1"))) is True
    assert automatic_review_enabled(Job(_inputs())) is True
    assert automatic_review_enabled(
        Job({"pipeline_version": "mineru-region-v1", "review_mode": "automatic"})
    ) is True
    assert automatic_review_enabled(Job({"pipeline_version": "mineru-region-v1"})) is False
    assert automatic_review_enabled(Job({"recognition_review": {}, "review_mode": "automatic"})) is False


def _rule_inputs() -> dict:
    return _inputs(
        recognition_strategy=RULE_ASSEMBLY_STRATEGY, recognition_mode="mineru",
        reuse_policy="whole-mineru-reuse-v1", reuse_extraction_version="confirmed-block-fields-v2",
        layout_binding=_binding(purpose=VISION_PURPOSE, requested_purpose=LAYOUT_PURPOSE),
        mineru_config={}, layout_config={},
    )


def test_rule_snapshot_is_strict_copyable_and_not_forced_to_manual_review():
    inputs = _rule_inputs()
    before = deepcopy(inputs)
    assert ai_review_enabled(inputs)
    assert rule_assembly_enabled(inputs)
    assert automatic_review_enabled(type("Job", (), {"stage_inputs": inputs})())
    assert not recognition_requires_human(inputs)
    copied = recognition_fields(inputs)
    assert copied["recognition_mode"] == "mineru"
    assert copied["reuse_extraction_version"] == "confirmed-block-fields-v2"
    assert "extract_binding" not in copied
    copied["layout_config"]["changed"] = True
    assert inputs == before
    with pytest.raises(BusinessError):
        recognition_fields({**inputs, "layout_binding": {}})  # 缺失冻结的角色/用途不能恢复执行。
    assert recognition_requires_human({"reuse_policy": "whole-mineru-reuse-v1"})


@pytest.mark.parametrize("change", [
    {"pipeline_version": "zjw-question-llm-v1"}, {"recognition_mode": "vision_llm"},
    {"reuse_extraction_version": "confirmed-spans-v1"}, {"review_mode": "manual"},
    {"extract_binding": {}}, {"recognition_review": {}}, {"layout_binding": None},
])
def test_rule_strategy_never_silently_falls_back(change):
    with pytest.raises(BusinessError):
        rule_assembly_enabled({**_rule_inputs(), **change})


# ------------------------------------------------- 真实数据库冻结与历史不升级


async def _seed_models(db, *, with_review: bool = True, secondary: bool = False):
    """建立布局/视觉/历史复核/（可选）独立审核绑定，返回 provider。"""

    purposes = ["question_extract_vision"]
    if with_review:
        purposes.append("question_review")
    if secondary:
        purposes.append("question_secondary_review")
    provider = ModelProvider(
        display_name=f"ai-review-{uuid.uuid4()}",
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
    model_ids = [f"test-{purpose}" for purpose in purposes]
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type="custom",
        api_base_url=provider.api_base_url,
        api_key_ciphertext=b"fake",
        api_key_mask="***",
        model_configs=[
            {"id": model_id, "supports_images": True, "supports_chat": True, "max_output_tokens": 32768}
            for model_id in model_ids
        ],
        created_by=USER_ID,
    )
    db.add(revision)
    for model_id in model_ids:
        db.add(ModelProviderModel(
            provider_id=provider.id, model_id=model_id, display_name=model_id,
            context_window=128000, max_output_tokens=32768, supports_images=True,
        ))
    await db.flush()
    for index, purpose in enumerate(purposes, start=1):
        db.add(ModelBinding(
            purpose=purpose, provider_id=provider.id, provider_revision_id=revision.id,
            model_name=f"test-{purpose}",
            parameters={"timeout_seconds": 30, "supports_images": True, "max_output_tokens": 4096},
            config_version=7100 + index, status=ModelBindingStatus.active, is_enabled=True,
            created_by=USER_ID, updated_by=USER_ID,
        ))
    await db.flush()
    return provider


def _patch_credentials(monkeypatch):
    monkeypatch.setattr(settings, "MINERU_TOKEN", "local-placeholder")
    monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", True)
    monkeypatch.setattr("app.services.imports.recognition._decrypt_text", lambda _: "local-placeholder")
    monkeypatch.setattr("app.services.imports.recognition._decrypt_headers", lambda _: {})
    monkeypatch.setattr("app.services.imports.execution_config._check_vector_credentials", lambda *_: None)


@pytest.mark.asyncio
async def test_pdf_default_freezes_rule_assembly_with_independent_review(
    active_embedding_binding, db_session, monkeypatch
):
    """新 PDF 默认冻结块角色规则组装 + 独立审核，不冻结逐题识别/双路配置。"""

    from app.services.imports.ai_review_config import RULE_ASSEMBLY_STRATEGY
    from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION, REUSE_POLICY

    await _seed_models(db_session)
    _patch_credentials(monkeypatch)
    frozen = await _freeze(db_session, None, version="mineru-region-v1")
    assert frozen["recognition_strategy"] == RULE_ASSEMBLY_STRATEGY
    assert frozen["review_policy"] == REVIEW_POLICY
    assert frozen["review_mode"] == "automatic"
    assert frozen["recognition_mode"] == "mineru"
    assert frozen["reuse_policy"] == REUSE_POLICY
    assert frozen["reuse_extraction_version"] == BLOCK_FIELDS_VERSION
    assert frozen["ai_review"]["schema"] == AI_REVIEW_SCHEMA
    assert frozen["ai_review"]["prompt_version"] == AI_REVIEW_PROMPT_VERSION
    review_binding = frozen["ai_review"]["binding"]
    assert review_binding["purpose"] == "question_review"
    assert review_binding["request_parameters"]["thinking_level"] == "minimal"
    assert {"pdf_thinking_level", "zjw_thinking_level"}.isdisjoint(review_binding["request_parameters"])
    # 规则组装不加载逐题识别模型，审核绑定必须独立于定位绑定。
    assert "extract_binding" not in frozen
    assert review_binding["binding_id"] != frozen["layout_binding"]["binding_id"]
    assert "recognition_review" not in frozen
    assert ai_review_enabled(frozen) is True
    await db_session.rollback()


@pytest.mark.asyncio
async def test_zjw_question_default_freezes_ai_review_without_mineru(
    active_embedding_binding, db_session, monkeypatch
):
    """组卷网逐题新流程不需要 MinerU 配置，也不冻结 OCR 快照。"""

    await _seed_models(db_session)
    _patch_credentials(monkeypatch)
    # 显式证明不依赖 MinerU：即使凭证为空也必须冻结成功。
    monkeypatch.setattr(settings, "MINERU_TOKEN", "")
    monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", False)
    frozen = await _freeze(db_session, None, version="zjw-question-llm-v1", source_edition="student")
    assert frozen["pipeline_version"] == "zjw-question-llm-v1"
    assert frozen["source_edition"] == "student"
    assert "mineru_config" not in frozen
    assert "layout_config" not in frozen
    assert frozen["recognition_strategy"] == RECOGNITION_STRATEGY
    review_params = frozen["ai_review"]["binding"]["request_parameters"]
    assert review_params["thinking_level"] == "off"
    assert {"pdf_thinking_level", "zjw_thinking_level"}.isdisjoint(review_params)
    assert ai_review_enabled(frozen) is True
    await db_session.rollback()


@pytest.mark.asyncio
async def test_zjw_question_requires_explicit_edition(active_embedding_binding, db_session, monkeypatch):
    """组卷网逐题导入必须选择学生版或解析版。"""

    await _seed_models(db_session)
    _patch_credentials(monkeypatch)
    with pytest.raises(BusinessError, match="学生版或解析版"):
        await _freeze(db_session, None, version="zjw-question-llm-v1")
    await db_session.rollback()


@pytest.mark.asyncio
async def test_missing_independent_review_binding_blocks_creation(
    active_embedding_binding, db_session, monkeypatch
):
    """缺少独立审核模型时明确不可创建，不静默回退到视觉识别模型。"""

    await _seed_models(db_session, with_review=False)
    _patch_credentials(monkeypatch)
    with pytest.raises(BusinessError, match="请先配置AI 审核模型角色"):
        await _freeze(db_session, None, version="mineru-region-v1")
    await db_session.rollback()


@pytest.mark.asyncio
async def test_manual_review_selection_is_rejected_not_rewritten(
    active_embedding_binding, db_session, monkeypatch
):
    """新策略不接受显式人工审核选择，也不把它偷偷改写成自动。"""

    await _seed_models(db_session)
    _patch_credentials(monkeypatch)
    with pytest.raises(BusinessError, match="仅支持 AI 自动审核"):
        await _freeze(db_session, None, version="mineru-region-v1", review_mode="manual")
    await db_session.rollback()


@pytest.mark.asyncio
async def test_inherit_keeps_history_and_current_requires_explicit_pipeline(
    active_embedding_binding, db_session, monkeypatch
):
    """历史快照 inherit 原样保留；未显式选新流程时 current 拒绝隐式升级。"""

    from app.services.imports.execution_config import current_config, inherit_config

    await _seed_models(db_session)
    _patch_credentials(monkeypatch)
    # 历史快照按改造前的形态构造：无新策略标记，保留旧双路识别复核合同。
    fresh = await _freeze(db_session, None, version="mineru-region-v1")
    history = {
        key: value for key, value in fresh.items()
        if key not in {"ai_review", "recognition_strategy"}
    }
    history["review_policy"] = "two-human-gates-v1"
    history["review_mode"] = "manual"
    history["recognition_review"] = {"schema": "recognition-review-v1", "bindings": {}}
    with pytest.raises(BusinessError):
        await inherit_config(db_session, history, "mineru-region-v1")
    # 未显式选新流程时，current 拒绝隐式升级。
    with pytest.raises(BusinessError, match="未自动升级历史任务"):
        await current_config(db_session, history, "mineru-region-v1")
    # 显式选择同一新版流水线时 current 允许升级，并跟随当前默认规则组装。
    upgraded = await current_config(
        db_session, history, "mineru-region-v1", requested_pipeline="mineru-region-v1"
    )
    from app.services.imports.ai_review_config import RULE_ASSEMBLY_STRATEGY

    assert ai_review_enabled(upgraded) is True
    assert upgraded["review_policy"] == REVIEW_POLICY
    assert upgraded["recognition_strategy"] == RULE_ASSEMBLY_STRATEGY
    assert upgraded["recognition_mode"] == "mineru"
    assert upgraded["reuse_extraction_version"] == "confirmed-block-fields-v2"
    assert "extract_binding" not in upgraded
    # 原快照不被就地改写。
    assert history["review_policy"] == "two-human-gates-v1"
    await db_session.rollback()


@pytest.mark.asyncio
async def test_current_rejects_source_provider_mismatch(active_embedding_binding, db_session, monkeypatch):
    """真实来源约束：组卷网不能用 PDF 流程，本地 PDF 不能用逐题流程。"""

    from app.services.imports.execution_config import current_config

    await _seed_models(db_session)
    _patch_credentials(monkeypatch)
    zjw_parent = {
        "pipeline_version": "zjw-question-llm-v1",
        "source_edition": "student",
        "source_url": "https://zujuan.xkw.com/11p123.html",
    }
    with pytest.raises(BusinessError, match="组卷网来源不能使用 PDF AI 流程"):
        await current_config(
            db_session, zjw_parent, "mineru-region-v1",
            requested_pipeline="mineru-region-v1", source_provider="zjw",
        )
    with pytest.raises(BusinessError, match="原试卷来源不符"):
        await current_config(
            db_session, {}, "zjw-question-llm-v1",
            requested_pipeline="zjw-question-llm-v1", source_provider="local_upload",
        )
    await db_session.rollback()


@pytest.mark.asyncio
async def test_zjw_current_requires_edition_and_source_url(active_embedding_binding, db_session, monkeypatch):
    """组卷网 current 升级必须来自带明确版本与有效来源地址的原任务。"""

    from app.services.imports.execution_config import current_config

    await _seed_models(db_session)
    _patch_credentials(monkeypatch)
    with pytest.raises(BusinessError, match="缺少明确原卷版本"):
        await current_config(
            db_session, {"pipeline_version": "zjw-question-llm-v1", "source_url": "https://zujuan.xkw.com/11p123.html"},
            "zjw-question-llm-v1", requested_pipeline="zjw-question-llm-v1", source_provider="zjw",
        )
    with pytest.raises(BusinessError, match="缺少有效组卷网来源地址"):
        await current_config(
            db_session, {"pipeline_version": "zjw-question-llm-v1", "source_edition": "student"},
            "zjw-question-llm-v1", requested_pipeline="zjw-question-llm-v1", source_provider="zjw",
        )
    await db_session.rollback()


@pytest.mark.asyncio
async def test_execution_summary_exposes_review_metadata_without_secrets(
    active_embedding_binding, db_session, monkeypatch
):
    """执行配置摘要展示审核 schema/提示词版本与绑定，且不泄露凭证。"""

    from app.services.imports.execution_config import execution_summary

    await _seed_models(db_session)
    _patch_credentials(monkeypatch)
    frozen = await _freeze(db_session, None, version="mineru-region-v1")
    summary = execution_summary(frozen)
    assert summary["complete"] is True, summary
    from app.services.imports.ai_review_config import RULE_ASSEMBLY_STRATEGY

    values = {row["key"]: row["value"] for row in summary["values"]}
    assert values["recognition_strategy"] == RULE_ASSEMBLY_STRATEGY
    assert values["review_policy"] == REVIEW_POLICY
    assert values["ai_review.schema"] == AI_REVIEW_SCHEMA
    assert values["ai_review.prompt_version"] == AI_REVIEW_PROMPT_VERSION
    assert any("AI 审核" in row["label"] for row in summary["values"])
    assert "fake" not in str(summary) and "api_key" not in str(summary)
    await db_session.rollback()


@pytest.mark.asyncio
async def test_ai_review_job_without_mineru_config_is_complete(
    active_embedding_binding, db_session, monkeypatch
):
    """组卷网 AI 任务的完整性判据不要求 OCR 快照。"""

    from app.services.imports.execution_config import execution_summary

    await _seed_models(db_session)
    _patch_credentials(monkeypatch)
    frozen = await _freeze(db_session, None, version="zjw-question-llm-v1", source_edition="student")
    assert "mineru_config" not in frozen
    assert execution_summary(frozen)["complete"] is True, execution_summary(frozen)
    await db_session.rollback()


@pytest.mark.asyncio
async def test_reprocess_preview_uses_selected_source_policy_and_keeps_original_level(
    active_embedding_binding, db_session, monkeypatch
):
    from app.services.imports.execution_config import reprocess_preview
    from app.services.imports.recognition import load_frozen_model

    await _seed_models(db_session)
    _patch_credentials(monkeypatch)
    pdf = await _freeze(db_session, None, version=PIPELINE_MINERU_REGION)
    zjw = await _freeze(db_session, None, version=PIPELINE_ZJW_QUESTION, source_edition="student")
    zjw["source_url"] = "https://zujuan.xkw.com/11p123.html"
    pdf_binding, zjw_binding = (snapshot["ai_review"]["binding"] for snapshot in (pdf, zjw))
    assert pdf_binding["binding_id"] == zjw_binding["binding_id"]
    assert pdf_binding["model_name"] == zjw_binding["model_name"]
    originals = deepcopy((pdf, zjw))

    policy = await db_session.scalar(
        select(ProcessPolicy).where(ProcessPolicy.purpose == "question_review")
    )
    policy.parameters = {**policy.parameters, "pdf_thinking_level": "medium", "zjw_thinking_level": "low"}
    await db_session.flush()

    for inputs, pipeline, provider, label, frozen, current in [
        (pdf, PIPELINE_MINERU_REGION, "local_upload", "PDF 审核思考强度", "minimal", "medium"),
        (zjw, PIPELINE_ZJW_QUESTION, "zjw", "组卷网审核思考强度", "off", "low"),
    ]:
        preview = await reprocess_preview(db_session, inputs, pipeline_version=pipeline, source_provider=provider)
        assert preview["current_error"] is None and preview["can_inherit"], preview
        for section, level in (("original", frozen), ("current", current)):
            values = {row["key"]: row for row in preview[section]["values"]}
            assert values["ai_review.binding.thinking_level"]["label"] == label
            assert values["ai_review.binding.thinking_level"]["value"] == level
        loaded = await db_session.run_sync(
            lambda sync: load_frozen_model(
                sync,
                inputs["ai_review"]["binding"],
                purpose="question_review",
                images=True,
                review_pipeline=pipeline,
            )
        )
        assert loaded.thinking_level == current

    assert (pdf, zjw) == originals
    await db_session.rollback()


@pytest.mark.asyncio
async def test_incomplete_review_policy_blocks_both_sources(active_embedding_binding, db_session, monkeypatch):
    await _seed_models(db_session)
    _patch_credentials(monkeypatch)
    row = await db_session.scalar(
        select(ProcessPolicy).where(ProcessPolicy.purpose == "question_review")
    )
    legacy = {
        **{key: value for key, value in row.parameters.items() if key not in {"pdf_thinking_level", "zjw_thinking_level"}},
        "thinking_level": "high",
    }
    row.parameters = legacy
    await db_session.flush()
    for pipeline in (PIPELINE_MINERU_REGION, PIPELINE_ZJW_QUESTION):
        with pytest.raises(BusinessError, match="缺少思考强度设置"):
            await _freeze(db_session, None, version=pipeline, source_edition="student")
    assert row.parameters == legacy
    await db_session.rollback()


@pytest.mark.asyncio
async def test_recognition_options_report_unsupported_review_level_only_for_affected_source(
    active_embedding_binding, db_session, monkeypatch
):
    from app.services.imports.recognition import describe_recognition_options

    provider = await _seed_models(db_session)
    _patch_credentials(monkeypatch)
    model = await db_session.scalar(select(ModelProviderModel).where(
        ModelProviderModel.provider_id == provider.id,
        ModelProviderModel.model_id == "test-question_review",
    ))
    model.thinking_levels = ["off"]
    await db_session.flush()

    options = await describe_recognition_options(db_session, USER_ID)
    assert options["mineru_region"]["available"] is False
    assert "PDF 审核思考强度 minimal" in options["mineru_region"]["reason"]
    assert options["zjw_question"]["available"] is True
    assert options["zjw_question"]["review_model_name"] == model.model_id
    with pytest.raises(BusinessError, match="PDF 审核思考强度 minimal"):
        await _freeze(db_session, None, version=PIPELINE_MINERU_REGION)
    await db_session.rollback()


@pytest.mark.asyncio
async def test_recognition_options_report_unsupported_vision_thinking_level(
    active_embedding_binding, db_session, monkeypatch
):
    from app.services.imports.recognition import describe_recognition_options

    provider = await _seed_models(db_session)
    _patch_credentials(monkeypatch)
    vision_model = await db_session.scalar(select(ModelProviderModel).where(
        ModelProviderModel.provider_id == provider.id,
        ModelProviderModel.model_id == "test-question_extract_vision",
    ))
    vision_model.thinking_levels = ["off"]
    vision_policy = await db_session.scalar(select(ProcessPolicy).where(
        ProcessPolicy.purpose == "question_extract_vision",
    ))
    vision_policy.parameters = {**vision_policy.parameters, "thinking_level": "high"}
    await db_session.flush()

    options = await describe_recognition_options(db_session, USER_ID)
    assert options["mineru_region"]["available"] is False
    assert "题目定位模型不支持思考强度 high" in options["mineru_region"]["reason"]
    with pytest.raises(BusinessError, match="题目定位模型不支持思考强度 high"):
        await _freeze(db_session, None, version=PIPELINE_MINERU_REGION)
    await db_session.rollback()


# ------------------------------------------------- 入口默认冻结与退役入口

DETAIL_URL = "https://zujuan.xkw.com/gzsx/shijuan/950001p1.html"


class RecordingDispatcher:
    """记录派发调用的假调度器：不触达 broker。"""

    def __init__(self) -> None:
        self.calls: list[uuid.UUID] = []

    async def dispatch(self, batch_id: uuid.UUID) -> str:
        self.calls.append(batch_id)
        return "fake-discovery-task"


def _override_dispatcher(dispatcher: RecordingDispatcher) -> None:
    from app.main import app
    from app.tasks.discovery_tasks import get_zjw_discovery_dispatcher

    app.dependency_overrides[get_zjw_discovery_dispatcher] = lambda: dispatcher


def _write_cookie(tmp_path, monkeypatch) -> None:
    path = tmp_path / "zjw-cookie.txt"
    path.write_text("user_token=offline-test", encoding="utf-8")
    path.chmod(0o600)
    monkeypatch.setattr(settings, "ZJW_COOKIE_FILE", str(path))
    monkeypatch.setattr(settings, "ZJW_COOKIE_OWNER_ID", str(USER_ID))


def _no_cookie(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(settings, "ZJW_COOKIE_FILE", str(tmp_path / "absent.txt"))
    monkeypatch.setattr(settings, "ZJW_COOKIE_OWNER_ID", str(USER_ID))


@pytest.mark.asyncio
async def test_zjw_batch_api_defaults_to_ai_review_pipeline(
    active_embedding_binding, db_session, client, monkeypatch, tmp_path
):
    """未指定流水线与审核方式时：组卷网批次默认冻结逐题 + 自动 AI 审核并校验 cookie。"""

    from app.services.imports.execution_config import execution_summary

    await _seed_models(db_session)
    _patch_credentials(monkeypatch)
    _write_cookie(tmp_path, monkeypatch)
    dispatcher = RecordingDispatcher()
    _override_dispatcher(dispatcher)

    response = await client.post("/api/v1/imports/zjw-batches", json={"urls": [DETAIL_URL]})
    assert response.status_code == 202, response.text
    batch_id = uuid.UUID(response.json()["batch_id"])
    batch = await db_session.get(ImportBatch, batch_id)
    frozen = batch.input_payload
    assert frozen["pipeline_version"] == PIPELINE_ZJW_QUESTION
    assert frozen["recognition_strategy"] == RECOGNITION_STRATEGY
    assert frozen["review_policy"] == REVIEW_POLICY
    assert frozen["review_mode"] == "automatic"
    assert frozen["source_edition"] == "annotated"
    assert frozen["ai_review"]["schema"] == AI_REVIEW_SCHEMA
    assert frozen["ai_review"]["prompt_version"] == AI_REVIEW_PROMPT_VERSION
    for absent in ("reuse_policy", "reuse_extraction_version", "recognition_review"):
        assert absent not in frozen
    assert execution_summary(frozen)["complete"] is True
    assert dispatcher.calls == [batch_id]


@pytest.mark.asyncio
async def test_zjw_batch_api_student_edition_needs_no_cookie(
    active_embedding_binding, db_session, client, monkeypatch, tmp_path
):
    """显式学生版不需要 cookie，批次仍冻结逐题 + 自动 AI 审核。"""

    await _seed_models(db_session)
    _patch_credentials(monkeypatch)
    _no_cookie(tmp_path, monkeypatch)
    _override_dispatcher(RecordingDispatcher())

    response = await client.post(
        "/api/v1/imports/zjw-batches",
        json={"urls": [DETAIL_URL], "source_edition": "student"},
    )
    assert response.status_code == 202, response.text
    batch = await db_session.get(ImportBatch, uuid.UUID(response.json()["batch_id"]))
    frozen = batch.input_payload
    assert frozen["source_edition"] == "student"
    assert frozen["pipeline_version"] == PIPELINE_ZJW_QUESTION
    assert frozen["recognition_strategy"] == RECOGNITION_STRATEGY


@pytest.mark.asyncio
async def test_zjw_batch_api_refuses_annotated_default_without_cookie(
    active_embedding_binding, db_session, client, monkeypatch, tmp_path
):
    """缺省 annotated 必须 cookie 可用：缺失时拒绝创建，不静默换成 student。"""

    await _seed_models(db_session)
    _patch_credentials(monkeypatch)
    _no_cookie(tmp_path, monkeypatch)
    _override_dispatcher(RecordingDispatcher())

    response = await client.post("/api/v1/imports/zjw-batches", json={"urls": [DETAIL_URL]})
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert "Cookie" in response.text
    assert await db_session.scalar(select(func.count()).select_from(ImportBatch)) == 0


@pytest.mark.asyncio
async def test_zjw_whole_paper_batch_entry_is_retired(
    active_embedding_binding, db_session, client, monkeypatch, tmp_path
):
    """组卷网整卷入口已退役：显式选择整卷流水线直接拒绝，不写入批次。"""

    await _seed_models(db_session)
    _patch_credentials(monkeypatch)
    _no_cookie(tmp_path, monkeypatch)
    _override_dispatcher(RecordingDispatcher())

    response = await client.post(
        "/api/v1/imports/zjw-batches",
        json={
            "urls": [DETAIL_URL],
            "pipeline_version": PIPELINE_MINERU_REGION,
            "source_edition": "student",
        },
    )
    assert response.status_code == 400, response.text
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert ZJW_WHOLE_PAPER_DEPRECATION in response.text
    assert await db_session.scalar(select(func.count()).select_from(ImportBatch)) == 0


# ------------------------------------------------- 配置预览、角色上限与策略快照回归


def _local_credentials(monkeypatch):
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
    _local_credentials(monkeypatch)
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
async def test_layout_and_text_share_the_visual_role_output_limit(
    active_embedding_binding, db_session, client, monkeypatch
):
    vision = await seed_chat(db_session)
    model = await db_session.scalar(select(ModelProviderModel).where(
        ModelProviderModel.provider_id == vision.provider_id, ModelProviderModel.model_id == vision.model_name
    ))
    model.max_output_tokens = 8192
    await db_session.commit()
    _local_credentials(monkeypatch)
    response = await client.get("/api/v1/imports/recognition-options")
    assert response.status_code == 200
    assert response.json()["mineru_region"]["available"] is True
    for action in ("question_layout", "question_extract_text", "question_extract_vision"):
        snapshot = await recognition._freeze_binding(db_session, action, images=action == "question_extract_vision")
        assert snapshot["binding_id"] == str(vision.id) and snapshot["requested_purpose"] == action
        assert snapshot["request_parameters"]["max_output_tokens"] == 8192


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
    _local_credentials(monkeypatch)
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


# ------------------------------------------------- 历史单视觉快照兼容


def _single_vision_payload(**overrides) -> dict:
    payload = {
        "pipeline_version": PIPELINE_MINERU_REGION,
        "recognition_mode": MODE_VISION,
        "recognition_strategy": SINGLE_VISION_STRATEGY,
        "review_mode": "manual",
        "review_policy": "two-human-gates-v1",
    }
    payload.update(overrides)
    return payload


def test_single_vision_marker_accepts_both_single_vision_pipelines():
    """两条新单路流水线（PDF / 组卷网逐题）都接受标识；缺标识一律视为历史快照。"""

    assert single_vision_enabled(_single_vision_payload()) is True
    assert (
        single_vision_enabled(
            {
                "pipeline_version": PIPELINE_ZJW_QUESTION,
                "recognition_mode": MODE_VISION,
                "recognition_strategy": SINGLE_VISION_STRATEGY,
                "review_mode": "manual",
            }
        )
        is True
    )
    assert single_vision_enabled({"pipeline_version": PIPELINE_MINERU_REGION}) is False
    assert single_vision_enabled(None) is False


@pytest.mark.parametrize(
    "overrides",
    [
        {"recognition_strategy": "dual-v2"},
        {"recognition_review": {"schema": "recognition-review-v1", "bindings": {}}},
        {"reuse_policy": "block-fields-v1"},
        {"reuse_extraction_version": "confirmed-spans-v1"},
        {"recognition_mode": MODE_MINERU},
        {"review_mode": "automatic"},
        {"review_policy": "single-pass"},
        {"pipeline_version": PIPELINE_LEGACY},
    ],
)
def test_single_vision_marker_rejects_unknown_or_conflicting_snapshots(overrides):
    """未知策略或与复用/双路/自动审核混用的快照必须被拒，不静默按新单路执行。"""

    payload = _single_vision_payload(**overrides)
    with pytest.raises(BusinessError) as excinfo:
        single_vision_enabled(payload)
    expected = (
        "识别策略、流水线或审核方式不匹配"
        if overrides.get("recognition_strategy") == "dual-v2"
        else "单路视觉识别快照与冻结策略不符"
    )
    assert expected in excinfo.value.message


def test_extract_dispatcher_validates_marker_and_routes_reuse_versions(monkeypatch):
    """抽题分发先校验标识：非法快照拒绝；程序组装复用照常分发，已退役的 spans-v1 在分发前拒绝。"""

    from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION, REUSE_POLICY as LEGACY_REUSE_POLICY, REUSE_VERSION
    from app.services.imports.stages import extract as extract_stage

    job = SimpleNamespace(id=uuid.uuid4())
    calls: list[str] = []

    class Session:
        def __init__(self, inputs):
            self.inputs = inputs

        def get(self, *_args, **_kwargs):
            return SimpleNamespace(stage_inputs=self.inputs, id=job.id)

    monkeypatch.setattr(
        "app.services.imports.mineru_reuse.run_reuse_extract",
        lambda *a, **k: calls.append("reuse"),
    )
    monkeypatch.setattr(
        "app.services.zjw.question_llm.run_zjw_question_extract",
        lambda *a, **k: calls.append("zjw"),
    )

    with pytest.raises(BusinessError, match="不符"):
        extract_stage.run_extracting_questions(
            Session(_single_vision_payload(review_mode="automatic")), job.id
        )
    assert calls == []

    zjw_single = {
        "pipeline_version": PIPELINE_ZJW_QUESTION,
        "recognition_mode": MODE_VISION,
        "recognition_strategy": SINGLE_VISION_STRATEGY,
        "review_mode": "manual",
    }
    extract_stage.run_extracting_questions(Session(zjw_single), job.id)
    assert calls == ["zjw"]

    block_reuse = {
        "pipeline_version": PIPELINE_MINERU_REGION,
        "recognition_mode": MODE_MINERU,
        "reuse_policy": LEGACY_REUSE_POLICY,
        "reuse_extraction_version": BLOCK_FIELDS_VERSION,
    }
    extract_stage.run_extracting_questions(Session(block_reuse), job.id)
    assert calls == ["zjw", "reuse"]

    retired_spans = {**block_reuse, "reuse_extraction_version": REUSE_VERSION}
    with pytest.raises(ImportStageError, match="confirmed-spans-v1"):
        extract_stage.run_extracting_questions(Session(retired_spans), job.id)
    assert calls == ["zjw", "reuse"]


# ------------------------------------------------------------------ 测试辅助


async def _freeze(db, mode, *, version, **kwargs):
    from app.services.imports.recognition import freeze_region_selection

    return await freeze_region_selection(db, mode, version=version, **kwargs)


async def _binding_snapshot(db, purpose, *, images: bool = True):
    from app.services.imports.recognition import _freeze_binding

    return await _freeze_binding(db, purpose, images=images)


def _mineru_snapshot():
    from app.services.imports.mineru_snapshot import mineru_config_snapshot

    return mineru_config_snapshot()


def _layout_config():
    from app.services.imports.layout_config import mineru_layout_config

    return mineru_layout_config()


def _policy_snapshot():
    return {
        "version": 1, "auto_approve_enabled": True, "auto_approve_min_confidence": 0.99,
        "provisional_min_confidence": 0.8, "random_sample_rate": 0, "similar_candidate_threshold": 0.9,
        "auto_duplicate_threshold": 0.98,
    }
