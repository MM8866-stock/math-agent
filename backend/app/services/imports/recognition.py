"""先裁题流水线的模式、冻结快照和阶段选择。"""

from __future__ import annotations

from app.services.imports.layout_text_semantics import LABEL_SCHEMA_VERSION_V6

from copy import deepcopy
from typing import Mapping

import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    ImportJobStage,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderRevision,
)
from app.clients.split_constants import (
    LAYOUT_PURPOSE,
    RECOGNITION_REVIEW_PURPOSES,
    RECOGNITION_IMAGE_PURPOSES,
    QUESTION_SPLIT_PURPOSE,
    REVIEW_PURPOSE,
    TEXT_PURPOSE,
    VISION_PURPOSE,
)
from app.config import settings
from app.schemas.process_policy import REVIEW_THINKING_FIELDS, review_policy_parameters
from app.services.imports.ai_review_config import (
    AI_REVIEW_PROMPT_VERSION,
    AI_REVIEW_SCHEMA,
    RECOGNITION_STRATEGY,
    RULE_ASSEMBLY_MODE,
    RULE_ASSEMBLY_STRATEGY,
    REVIEW_POLICY,
    SINGLE_VISION_STRATEGY as SINGLE_VISION_STRATEGY,
    ai_review_enabled,
    single_vision_enabled as single_vision_enabled,
)
from app.services.imports.layout_config import (
    LABEL_SCHEMA_VERSION_V4,
    mineru_layout_config,
    new_layout_config,
    supported_mineru_layout_config,
)
from app.services.imports.layout_graphic_semantics import LABEL_SCHEMA_VERSION_V5
from app.services.imports.limits import MAX_LAYOUT_INPUT_CHARS
from app.services.imports.mineru_snapshot import mineru_config_snapshot
from app.services.imports.reuse_versions import (
    BLOCK_FIELDS_VERSION, REUSE_POLICY as REUSE_POLICY, REUSE_VERSION as REUSE_VERSION,
    block_fields_enabled, reuse_enabled as reuse_enabled, reuse_extraction_version,
)
from app.services.imports.pdf_admission import pdf_upload_limits
from app.services.imports.llm_question_split import SplitModelCall, _decrypt_headers, _decrypt_text
from app.services.settings.model_capabilities import (
    current_capabilities, revision_capabilities, runtime_capabilities_sync,
    model_request_parameters,
)
from app.services.settings.process_policies import current_policy
from app.utils.errors import BusinessError, ErrorCode

PIPELINE_REGION = "region-v1"
PIPELINE_LEGACY = "legacy_markdown"
PIPELINE_MINERU_REGION = "mineru-region-v1"
PIPELINE_ZJW_QUESTION = "zjw-question-llm-v1"
ZJW_SOLUTION_FIGURE_PROMPT_VERSION = "zjw-question-vision-v5"
REGION_PIPELINES = {PIPELINE_REGION, PIPELINE_MINERU_REGION}
MODE_VISION = "vision_llm"
MODE_MINERU = "mineru_llm"  # 历史文本识别模式，不改变旧快照含义。
MODE_RULE_ASSEMBLY = RULE_ASSEMBLY_MODE
RECOGNITION_MODES = {MODE_VISION, MODE_MINERU}
ZJW_WHOLE_PAPER_DEPRECATION = "组卷网整卷流程已弃用，仅保留历史兼容；后续优化仅考虑组卷网逐题流程"
REVIEW_MODE_MANUAL = "manual"
REVIEW_MODE_AUTOMATIC = "automatic"
REVIEW_MODES = {REVIEW_MODE_MANUAL, REVIEW_MODE_AUTOMATIC}
SOURCE_EDITIONS = {"student", "annotated"}
# 实验开关与冻结字段：缺字段的历史任务保持普通流水线。
EVALUATION_FLAG = "recognition_evaluation"
EVALUATION_TEXT_BINDING = "eval_text_binding"


def evaluation_enabled(stage_inputs: Mapping[str, object] | None) -> bool:
    """创建时冻结的实验标志；旧任务没有该字段。"""

    return isinstance(stage_inputs, Mapping) and (stage_inputs or {}).get(EVALUATION_FLAG) is True


def source_edition_fields(value: object) -> dict[str, str]:
    """旧任务无版本选择；新选择只能是入口允许的两种原卷。"""
    if value is None:
        return {}
    if not isinstance(value, str) or value not in SOURCE_EDITIONS:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "原卷版本不受支持")
    return {"source_edition": str(value)}

RENDER_LIMITS = {
    "dpi": 110,
    "padding": 8,
    "max_questions": 80,
    "max_pages": 40,
    "max_pixels": 3_000_000,
}


def pipeline_version(stage_inputs: Mapping[str, object] | None) -> str:
    """没有新字段的历史任务继续走整卷 Markdown 流水线。"""

    version = (stage_inputs or {}).get("pipeline_version") or PIPELINE_LEGACY
    if version not in {PIPELINE_LEGACY, PIPELINE_ZJW_QUESTION, *REGION_PIPELINES}:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "导入流水线版本不受支持，未回退到历史流程")
    return str(version)


def stage_after_prepare(stage_inputs: Mapping[str, object] | None) -> ImportJobStage:
    """历史 region-v1 跳过整卷 MinerU（其定位已退役，由定位门禁拒绝），其余两条都先解析。"""
    if pipeline_version(stage_inputs) == PIPELINE_REGION:
        return ImportJobStage.locating_questions
    return ImportJobStage.mineru


# 定位执行只接受 current MinerU v5 或完整冻结 v4 模板。
# 旧 region-v1 与退休 MinerU 协议仅保留读取、审核与已完成定位后的下游续跑。
RETIRED_REGION_LOCATING_MESSAGE = (
    "旧区域定位流程（region-v1）已退役，不能再执行定位；"
    "需要重新定位时请显式重新处理并选择当前 MinerU v5 流程（mineru-region-v1，配置来源 current）"
)
RETIRED_LABEL_PROTOCOL_MESSAGE = (
    "任务冻结的旧定位协议已退役，不能再执行定位；"
    "需要重新定位时请显式重新处理并选择当前配置（current），采用当前 MinerU v5 流程"
)
RETIRED_REGION_SELECTION_MESSAGE = (
    "旧区域定位流程（region-v1）已退役；请显式选择当前 MinerU v5 流程（mineru-region-v1）"
)
UNSUPPORTED_LAYOUT_CONFIG_MESSAGE = (
    "任务冻结的定位参数不匹配 MinerU v5 或冻结 v4 执行模板，不能执行定位；"
    "请显式重新处理并选择当前配置（current）"
)
# 每条区域流水线里仍需（重新）执行定位的阶段；之后的阶段属于定位完成后的下游续跑。
_LOCATING_PREREQUISITES = {
    PIPELINE_REGION: frozenset({"preparing_pdf", "locating_questions"}),
    PIPELINE_MINERU_REGION: frozenset({"preparing_pdf", "mineru", "locating_questions"}),
}


def locating_execution_error(stage_inputs: Mapping[str, object] | None) -> str | None:
    """冻结快照能否执行定位；返回拒绝原因，None 表示可执行或不属于区域定位流水线。

    只有完整 current v5 或冻结 v4 快照可执行；未知流水线由既有版本校验拒绝。
    """

    try:
        version = pipeline_version(stage_inputs)
    except BusinessError:
        return None
    if version == PIPELINE_REGION:
        return RETIRED_REGION_LOCATING_MESSAGE
    if version != PIPELINE_MINERU_REGION:
        return None
    config = (stage_inputs or {}).get("layout_config")
    if supported_mineru_layout_config(config):
        return None
    if isinstance(config, Mapping) and config.get("label_schema_version") not in {LABEL_SCHEMA_VERSION_V4, LABEL_SCHEMA_VERSION_V5, LABEL_SCHEMA_VERSION_V6}:
        return RETIRED_LABEL_PROTOCOL_MESSAGE
    return UNSUPPORTED_LAYOUT_CONFIG_MESSAGE


def locating_pending_error(stage_inputs: Mapping[str, object] | None, stage: str | None) -> str | None:
    """从 stage 继续执行仍需定位、而冻结快照不能再定位时返回原因；定位完成后的下游续跑不受影响。"""

    try:
        version = pipeline_version(stage_inputs)
    except BusinessError:
        return None
    if (stage or "preparing_pdf") not in _LOCATING_PREREQUISITES.get(version, frozenset()):
        return None
    return locating_execution_error(stage_inputs)



def is_region_pipeline(stage_inputs: Mapping[str, object] | None) -> bool:
    """判断任务是否走区域识别（MinerU）流水线。"""
    return pipeline_version(stage_inputs) in REGION_PIPELINES


def uses_legacy_markdown(stage_inputs: Mapping[str, object] | None) -> bool:
    """缺省和显式 legacy_markdown 才走旧切题；未知版本由 pipeline_version 拒绝。"""

    return pipeline_version(stage_inputs) == PIPELINE_LEGACY


def stage_after_mineru(stage_inputs: Mapping[str, object] | None) -> ImportJobStage:
    """mineru-region-v1 接着定位区域；旧流水线接着整卷切题。"""
    return ImportJobStage.locating_questions if pipeline_version(stage_inputs) == PIPELINE_MINERU_REGION else ImportJobStage.splitting

def recognition_fields(stage_inputs: Mapping[str, object] | None) -> dict[str, object]:
    fields = _recognition_fields(stage_inputs)
    payload = stage_inputs or {}
    if "crop_recovery_policy" in payload:
        if payload["crop_recovery_policy"] != "pdf-draft-v1":
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪恢复策略版本不受支持")
        fields["crop_recovery_policy"] = payload["crop_recovery_policy"]
    assembled = block_fields_enabled(payload)
    if "recognition_review" in payload and not assembled:
        frozen = payload["recognition_review"]
        if not isinstance(frozen, dict) or frozen.get("schema") != "recognition-review-v1" or not isinstance(frozen.get("bindings"), dict):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "双路识别冻结快照无效")
        fields["recognition_review"] = deepcopy(frozen)
        fields["review_mode"] = REVIEW_MODE_MANUAL
    from app.services.imports.execution_config import CONFIG_KEYS
    for key in CONFIG_KEYS:
        if assembled and key in {"extract_binding", "extract_prompt_version", "split_binding", "recognition_review"}:
            continue
        if key in payload and key not in fields:
            fields[key] = deepcopy(payload[key])
    return fields


async def freeze_region_selection(db: AsyncSession, mode: str | None, *, version: str | None = None,
                                  review_mode: str | None = None, source_edition: str | None = None,
                                  reuse_strategy: bool = False,
                                  require_mineru_token: bool = True) -> dict[str, object]:
    """PDF 新建默认规则组装与独立 AI 审核；旧快照只通过读取/继承入口复制。"""

    if version is not None:
        pipeline_version({"pipeline_version": version or "invalid"})
    if version == PIPELINE_REGION:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, RETIRED_REGION_SELECTION_MESSAGE)
    fields = await _freeze_region_selection(
        db, mode, version=PIPELINE_MINERU_REGION if version is None else version,
        review_mode=review_mode, source_edition=source_edition, reuse_strategy=reuse_strategy,
        require_mineru_token=require_mineru_token,
    )
    from app.services.imports.execution_config import freeze_execution_config
    fields = await freeze_execution_config(db, fields)
    if fields.get("pipeline_version") == PIPELINE_MINERU_REGION:
        fields["crop_recovery_policy"] = "pdf-draft-v1"
    return fields


async def freeze_zjw_whole_selection(
    db: AsyncSession, mode: str | None, *, review_mode: str | None = None,
    source_edition: str | None = None,
) -> dict[str, object]:
    """仅显式组卷网整卷入口使用的旧双路人工合同；不作为新建默认路线。"""

    if review_mode not in (None, REVIEW_MODE_MANUAL):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "旧组卷网整卷入口仅支持人工审核；请改用逐题 AI 审核流程")
    if mode not in (None, "", MODE_VISION):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "组卷网整卷路线保持视觉识别约定")
    edition = source_edition_fields(source_edition)
    _require_mineru_region()
    fields = {
        "pipeline_version": PIPELINE_MINERU_REGION,
        "recognition_mode": MODE_VISION,
        "review_mode": REVIEW_MODE_MANUAL,
        "review_policy": "two-human-gates-v1",
        "layout_binding": await _freeze_binding(db, LAYOUT_PURPOSE, images=False),
        "extract_binding": await _freeze_binding(db, VISION_PURPOSE, images=True),
        "mineru_config": mineru_config_snapshot(),
        "layout_config": mineru_layout_config(),
        "recognition_review": await freeze_recognition_review(db),
        **edition,
    }
    from app.services.imports.execution_config import freeze_execution_config
    return await freeze_execution_config(db, fields)


def _recognition_fields(stage_inputs: Mapping[str, object] | None) -> dict[str, object]:
    """复制到新任务的不可变选择。旧快照不带这些字段。"""

    payload = dict(stage_inputs or {})
    ai_review = ai_review_enabled(payload)
    version = pipeline_version(payload)
    reuse_version = reuse_extraction_version(payload)
    edition = source_edition_fields(payload.get("source_edition"))
    if ai_review:
        assembled = payload.get("recognition_strategy") == RULE_ASSEMBLY_STRATEGY
        required = () if assembled else ("extract_binding",)
        if version == PIPELINE_MINERU_REGION:
            required += ("layout_binding", "mineru_config", "layout_config")
        elif "source_edition" not in edition:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "组卷网逐题导入必须选择学生版或解析版")
        if any(not isinstance(payload.get(key), dict) for key in required):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "AI 审核导入缺少冻结的识别或定位配置")
        keys = ("pipeline_version", "recognition_mode", "recognition_strategy", "review_mode", "review_policy", "ai_review", *required)
        if assembled:
            keys += ("reuse_policy", "reuse_extraction_version")
        return deepcopy({**{key: payload[key] for key in keys}, **edition})
    if version == PIPELINE_LEGACY:
        return edition
    if version == PIPELINE_MINERU_REGION:
        reuse = reuse_enabled(payload)
        if payload.get("recognition_mode") != (MODE_MINERU if reuse else MODE_VISION) or payload.get("review_policy") != "two-human-gates-v1":
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "新版导入识别快照与双人工审核策略不符")
        required = ("layout_binding", "mineru_config", "layout_config")
        if not block_fields_enabled(payload):
            required += ("extract_binding",)
        if any(not isinstance(payload.get(key), dict) for key in required):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "新版导入缺少冻结快照")
        review_mode = payload.get("review_mode") or REVIEW_MODE_MANUAL
        if review_mode not in REVIEW_MODES:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "审核方式不受支持")
        fields = {key: payload[key] for key in ("pipeline_version", "recognition_mode", "review_policy", *required)}
        if reuse:
            fields.update(reuse_policy=REUSE_POLICY, reuse_extraction_version=reuse_version)
            review_mode = REVIEW_MODE_MANUAL
        # 旧快照没有审核方式：缺省仍是双人工门禁，旧任务不因此改变。
        fields["review_mode"] = review_mode
        return deepcopy({**fields, **edition})
    if version == PIPELINE_ZJW_QUESTION:
        if payload.get("recognition_mode") != MODE_VISION or (payload.get("review_mode") or REVIEW_MODE_MANUAL) != REVIEW_MODE_MANUAL:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "组卷网逐题导入只支持视觉识别与人工审核")
        if not isinstance(payload.get("extract_binding"), dict):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "组卷网逐题导入缺少冻结的视觉模型")
        if "source_edition" not in edition:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "组卷网逐题导入必须选择学生版或解析版")
        return deepcopy(_evaluation_fields(payload, {
            "pipeline_version": PIPELINE_ZJW_QUESTION,
            "recognition_mode": MODE_VISION,
            "review_mode": REVIEW_MODE_MANUAL,
            "extract_binding": payload["extract_binding"],
            "extract_prompt_version": payload.get("extract_prompt_version") or "zjw-question-vision-v1",
            **edition,
        }))
    # 历史 region-v1 快照：只原样识别和复制选择供读取；其定位已退役，排队前由定位门禁拒绝。
    mode = payload.get("recognition_mode")
    if mode not in RECOGNITION_MODES:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "导入批次缺少有效的识别路径")
    return _evaluation_fields(payload, {
        "pipeline_version": PIPELINE_REGION,
        "recognition_mode": mode,
        "layout_binding": payload.get("layout_binding"),
        "extract_binding": payload.get("extract_binding"),
        "render_limits": payload.get("render_limits") or RENDER_LIMITS,
        "layout_config": deepcopy(payload.get("layout_config") or new_layout_config()),
        **edition,
    })


def _evaluation_fields(payload: Mapping[str, object], fields: dict[str, object]) -> dict[str, object]:
    """实验任务把开关、文本绑定和 MinerU 快照一起复制到子任务；普通任务原样返回。"""

    if payload.get(EVALUATION_FLAG) is not True:
        return fields
    binding = payload.get(EVALUATION_TEXT_BINDING)
    if not isinstance(binding, dict):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "识别对照任务缺少冻结的文本识别模型")
    snapshot = payload.get("mineru_config")
    return {
        **fields,
        EVALUATION_FLAG: True,
        EVALUATION_TEXT_BINDING: binding,
        **({"mineru_config": snapshot} if isinstance(snapshot, dict) else {}),
    }


async def _freeze_region_selection(
    db: AsyncSession,
    mode: str | None,
    *,
    version: str | None = None,
    review_mode: str | None = None,
    source_edition: str | None = None,
    reuse_strategy: bool = False,
    require_mineru_token: bool = True,
) -> dict[str, object]:
    """冻结 PDF 规则组装或组卷网视觉识别及 AI 审核；显式内部复用保留旧合同。

    组卷网默认逐题；已弃用的整卷入口单独保留兼容，不纳入后续优化。
    旧 region-v1 定位已退役，不接受新建。
    """

    edition = source_edition_fields(source_edition)
    version = PIPELINE_MINERU_REGION if version is None else pipeline_version({"pipeline_version": version or "invalid"})
    if review_mode is not None and review_mode not in REVIEW_MODES:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "审核方式不受支持")
    if version == PIPELINE_REGION:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, RETIRED_REGION_SELECTION_MESSAGE)
    if version == PIPELINE_LEGACY:
        if mode:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "历史 Markdown 流程不能携带逐题模式")
        if review_mode == REVIEW_MODE_AUTOMATIC:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "历史 Markdown 流程不支持 AI 自动审核")
        return {"pipeline_version": PIPELINE_LEGACY, **edition}
    if reuse_strategy:
        if version != PIPELINE_MINERU_REGION or mode not in (None, MODE_VISION, MODE_MINERU):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "旧复用策略仅支持整卷 MinerU 流程")
        if review_mode == REVIEW_MODE_AUTOMATIC:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "旧整卷复用策略仅支持人工审核")
        _require_mineru_region(require_token=require_mineru_token)
        return {
            "pipeline_version": PIPELINE_MINERU_REGION, "recognition_mode": MODE_MINERU,
            "reuse_policy": REUSE_POLICY, "reuse_extraction_version": BLOCK_FIELDS_VERSION,
            "review_policy": "two-human-gates-v1", "review_mode": REVIEW_MODE_MANUAL,
            "mineru_config": mineru_config_snapshot(), "layout_config": mineru_layout_config(),
            "layout_binding": await _freeze_binding(db, LAYOUT_PURPOSE, images=False),
            **edition,
        }
    if review_mode == REVIEW_MODE_MANUAL:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "新识别策略仅支持 AI 自动审核；未将人工审核选择自动改写")
    assembled = version == PIPELINE_MINERU_REGION
    if assembled:
        # 当前 PDF 选择兼容旧客户端的识别值，最终快照明确记录规则组装，不加载视觉模型。
        if mode not in (None, "", MODE_RULE_ASSEMBLY, MODE_VISION, MODE_MINERU):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "PDF 新识别策略仅支持已确认块角色的规则组装")
    elif mode not in (None, "", MODE_VISION):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "组卷网逐题策略仅支持主视觉 LLM 识别，不支持 PDF 规则组装")
    fields = {
        "pipeline_version": version,
        "recognition_mode": MODE_RULE_ASSEMBLY if assembled else MODE_VISION,
        "recognition_strategy": RULE_ASSEMBLY_STRATEGY if assembled else RECOGNITION_STRATEGY,
        "review_policy": REVIEW_POLICY,
        "review_mode": REVIEW_MODE_AUTOMATIC,
        **edition,
    }
    if assembled:
        _require_mineru_region(require_token=require_mineru_token)
        fields.update(
            reuse_policy=REUSE_POLICY, reuse_extraction_version=BLOCK_FIELDS_VERSION,
            mineru_config=mineru_config_snapshot(), layout_config=mineru_layout_config(),
            layout_binding=await _freeze_binding(db, LAYOUT_PURPOSE, images=False),
        )
    else:
        if "source_edition" not in edition:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "组卷网逐题导入必须选择学生版或解析版")
        fields["extract_prompt_version"] = (
            ZJW_SOLUTION_FIGURE_PROMPT_VERSION if edition["source_edition"] == "annotated" else "zjw-question-vision-v3"
        )
        extract = await _freeze_binding(db, VISION_PURPOSE, images=True)
        if extract.get("supports_images") is not True:
            raise _recognition_unavailable(VISION_PURPOSE, "必须支持图片")
        fields["extract_binding"] = extract
    from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA

    fields["ai_review"] = {
        "response_schema": TRANSCRIPTION_V7_SCHEMA,
        "schema": AI_REVIEW_SCHEMA,
        "binding": await _freeze_binding(db, REVIEW_PURPOSE, images=True, review_pipeline=version),
        "prompt_version": AI_REVIEW_PROMPT_VERSION,
    }
    ai_review_enabled(fields)
    return fields


def _require_mineru_region(*, require_token: bool = True) -> None:
    if not settings.MINERU_REGION_ENABLED:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "整卷 MinerU 定位入口尚未开放")
    if require_token and not settings.MINERU_TOKEN:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "整卷 MinerU 服务尚未配置")


def _evaluation_option(vision: dict | None, text: dict | None, vision_reason: str | None, text_reason: str | None) -> dict[str, object]:
    """实验开关状态与两路模型是否就绪；关闭时明确说明未开启。"""

    enabled = False  # 新任务不进入对照实验；历史读取由任务快照决定。
    reason = None
    if not enabled:
        reason = "识别对照实验不再接受新任务；历史结果仍可读取"
    elif vision is None or vision.get("supports_images") is not True:
        reason = vision_reason or "识别对照需要支持图片的视觉模型"
    elif text is None:
        reason = text_reason or "识别对照需要可用的逐题文本识别模型"
    elif not settings.MINERU_TOKEN:
        reason = "识别对照需要已配置的 MinerU 服务"
    return {
        "enabled": enabled,
        "available": reason is None,
        "reason": reason,
        "a_model_name": (vision or {}).get("model_name"),
        "b_model_name": (text or {}).get("model_name"),
    }


def _binding_input_limit(parameters: dict, *, dedicated_layout: bool, frozen: bool = False) -> int:
    # 历史冻结快照缺字段时沿用原 24000；新快照显式冻结用途默认，不能读取时扩容。
    default = MAX_LAYOUT_INPUT_CHARS if dedicated_layout and not frozen else 24000
    return int(parameters.get("max_input_chars") or default)


def load_frozen_model(db, snapshot: object, *, images: bool) -> SplitModelCall:
    """按任务创建时的绑定版本读取凭证，不跟随后来切换的当前绑定。"""

    if not isinstance(snapshot, dict):
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "区域识别模型快照无效")
    try:
        binding_id = uuid.UUID(str(snapshot["binding_id"]))
        config_version = int(snapshot["config_version"])
    except (KeyError, TypeError, ValueError) as exc:
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "区域识别模型快照无效") from exc
    binding = db.get(ModelBinding, binding_id)
    if binding is None or binding.config_version != config_version or not binding.is_enabled:
        raise BusinessError(
            ErrorCode.MODEL_NOT_CONFIGURED,
            "任务冻结的模型配置已被替换或停用；请显式选择 current 重新处理",
        )
    purpose = snapshot.get("requested_purpose") or binding.purpose
    active = db.scalar(select(ModelBinding).where(ModelBinding.purpose == purpose, ModelBinding.status == ModelBindingStatus.active))
    if active is not None and not active.is_enabled:
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "模型用途已停用，请先恢复该用途")
    parameters = binding.parameters if isinstance(binding.parameters, dict) else {}
    if isinstance(snapshot.get("request_parameters"), dict):
        parameters = snapshot["request_parameters"]
    # 凭证与图像能力保持任务版本；容量与默认思考级别使用该模型当前配置。
    provider = db.get(ModelProvider, binding.provider_id)
    if provider is None or not provider.is_enabled:
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "冻结的模型服务商已停用")
    revision = db.scalar(
        select(ModelProviderRevision).where(
            ModelProviderRevision.provider_id == provider.id,
            ModelProviderRevision.provider_version == int(snapshot.get("provider_version") or provider.version),
        )
    )
    if revision is None or revision.revoked_at is not None or not revision.api_key_ciphertext or not revision.api_base_url:
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "冻结的模型凭证不可用")
    capabilities = revision_capabilities(revision, binding.model_name)
    if images and capabilities.get("supports_images") is not True:
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "冻结的模型版本未记录图片能力")
    parameters = model_request_parameters(parameters, runtime_capabilities_sync(db, provider.id, binding.model_name))
    modern = snapshot.get("process_policy_version") is not None
    return SplitModelCall(
        binding_id=binding.id,
        config_version=binding.config_version,
        api_url=revision.api_base_url,
        api_key=_decrypt_text(revision.api_key_ciphertext),
        api_style=revision.api_style or "chat_completions",
        custom_headers=_decrypt_headers(revision.headers_ciphertext),
        model_name=binding.model_name,
        temperature=float(parameters.get("temperature", 0)) if modern else 0,
        top_p=float(parameters.get("top_p", 1)) if modern else 1,
        max_output_tokens=parameters["max_output_tokens"],
        timeout_seconds=float(parameters.get("timeout_seconds") or 120),
        max_attempts=int(parameters.get("max_attempts", 1)) if modern else 1,
        max_input_chars=_binding_input_limit(parameters, dedicated_layout=binding.purpose == LAYOUT_PURPOSE, frozen=True),
        response_format="json_object",
        api_path=str(parameters.get("api_path") or "/chat/completions"),
        provider_id=provider.id,
        revision_id=revision.id,
        context_window=parameters["context_window"],
        default_thinking_level=parameters.get("default_thinking_level"),
        thinking_level=(
            parameters.get("thinking_level")
            if parameters.get("thinking_level") not in (None, "", "inherit")
            else None
        ),
    )


def _output_tokens(parameters: dict) -> int:
    """Explicit request budget; reasoning is not permission to enlarge it."""
    try:
        value = int(parameters.get("max_output_tokens") or 4096)
    except (TypeError, ValueError):
        return 4096
    return max(1, value)


async def _freeze_binding(
    db: AsyncSession, purpose: str, *, images: bool, review_pipeline: str | None = None,
) -> dict[str, object]:
    snapshot, reason = await _resolve_binding(db, purpose, images=images, review_pipeline=review_pipeline)
    if snapshot is None:
        raise _recognition_unavailable(purpose, reason or "不可用")
    return snapshot


async def _resolve_model_binding(
    db: AsyncSession, purpose: str, *, images: bool
) -> tuple[dict[str, object] | None, str | None]:
    """解析用途绑定；AI 审核独立配置，历史用途保留原有继承规则。"""

    if purpose == REVIEW_PURPOSE:
        binding = await db.scalar(select(ModelBinding).where(
            ModelBinding.purpose == REVIEW_PURPOSE,
            ModelBinding.status == ModelBindingStatus.active,
        ))
        if binding is None:
            return None, "独立 AI 审核模型尚未配置；不会回退到视觉识别或切题模型"
        if not binding.is_enabled:
            return None, "独立 AI 审核用途已停用；请先恢复该用途"
    # 历史复核用途动态继承视觉用途；显式配置不可用时不静默换模型。
    elif purpose in RECOGNITION_REVIEW_PURPOSES:
        explicit = await db.scalar(select(ModelBinding).where(
            ModelBinding.purpose == purpose,
            ModelBinding.status == ModelBindingStatus.active,
        ))
        if explicit is None:
            inherited, reason = await _resolve_model_binding(db, VISION_PURPOSE, images=images)
            if inherited is None:
                return None, reason
            return {**inherited, "requested_purpose": purpose, "shared_from": VISION_PURPOSE}, None
        if not explicit.is_enabled:
            return None, "专用配置已停用；请恢复配置或恢复继承"
        binding = explicit
    else:
        binding = await _active_binding(db, purpose)
    shared = False
    if binding is None:
        binding = await _active_binding(db, QUESTION_SPLIT_PURPOSE)
        shared = binding is not None
    if binding is None:
        return None, "尚未启用"
    try:
        images_ok = await binding_images_ok(db, binding)
    except BusinessError as exc:
        return None, exc.message
    if images and not images_ok and not shared:
        return None, "该模型的图片能力未开启；请在模型设置中确认模型能力后再绑定"
    provider = await db.get(ModelProvider, binding.provider_id)
    if provider is None or not provider.is_enabled:
        return None, "的服务商已停用"
    request_parameters = {"api_path": (binding.parameters or {}).get("api_path", "/chat/completions")}
    return (
        {
            "binding_id": str(binding.id),
            "config_version": binding.config_version,
            "purpose": binding.purpose,
            "model_name": binding.model_name,
            "supports_images": bool(images_ok),
            "shared_from": QUESTION_SPLIT_PURPOSE if shared else None,
            "provider_id": str(provider.id),
            "provider_version": provider.version,
            "request_parameters": request_parameters,
        },
        None,
    )


async def freeze_recognition_review(db: AsyncSession) -> dict[str, object]:
    """解析并冻结新路线的有效用途；不在旧任务读取时补写。"""
    bindings = {}
    for purpose in RECOGNITION_REVIEW_PURPOSES:
        binding = await _freeze_binding(db, purpose, images=purpose in RECOGNITION_IMAGE_PURPOSES)
        if purpose in RECOGNITION_IMAGE_PURPOSES and binding.get("supports_images") is not True:
            raise _recognition_unavailable(purpose, "必须支持图片")
        bindings[purpose] = binding
    bindings[TEXT_PURPOSE] = await _freeze_binding(db, TEXT_PURPOSE, images=False)
    return {"schema": "recognition-review-v1", "bindings": bindings, "mineru_config": mineru_config_snapshot()}


async def binding_images_ok(db: AsyncSession, binding) -> bool:
    return (await current_capabilities(db, binding)).get("supports_images") is True


def binding_images_ok_sync(session, binding, provider_version=None) -> bool:
    provider = session.get(ModelProvider, binding.provider_id)
    if provider is None:
        return False
    revision = session.scalar(select(ModelProviderRevision).where(
        ModelProviderRevision.provider_id == binding.provider_id,
        ModelProviderRevision.provider_version == (provider_version or provider.version)))
    return revision_capabilities(revision, binding.model_name).get("supports_images") is True


def frozen_binding_images_ok(session, snapshot: object) -> tuple[bool, str | None]:
    """冻结绑定能否接收图片；定位与识别共用同一套能力来源，避免两处判定不一致。

    返回 (是否可用, 不可用原因)。原因会写进定位阶段的状态，界面据此说明为什么要
    改用文本路径。
    """

    if not isinstance(snapshot, dict):
        return False, "任务缺少模型快照"
    try:
        binding_id = uuid.UUID(str(snapshot["binding_id"]))
    except (KeyError, TypeError, ValueError):
        return False, "任务缺少模型快照"
    binding = session.get(ModelBinding, binding_id)
    if binding is None:
        return False, "冻结的模型配置已被替换或停用"
    if binding_images_ok_sync(session, binding, snapshot.get("provider_version")):
        return True, None
    return False, "绑定参数与模型发现记录都没有标记该模型支持图片"


async def _active_binding(db: AsyncSession, purpose: str) -> ModelBinding | None:
    binding = await db.scalar(
        select(ModelBinding).where(
            ModelBinding.purpose == purpose,
            ModelBinding.status == ModelBindingStatus.active,
        )
    )
    if binding is None or not binding.is_enabled:
        return None
    return binding


async def describe_recognition_options(db: AsyncSession, user_id: uuid.UUID | None = None) -> dict[str, object]:
    """导入界面用：说明每条逐题识别路径是否可用、会用哪个模型、缺什么。

    PDF 使用 MinerU v5 定位与块角色规则组装；组卷网默认逐题视觉识别，均由独立 AI 审核。
    zjw_mineru_region 已弃用，仅兼容保留；旧 modes 一律不可用。
    """

    label_layout, label_reason = await _resolve_binding(db, LAYOUT_PURPOSE, images=False)
    vision, extract_reason = await _resolve_binding(db, VISION_PURPOSE, images=True)
    text, text_reason = await _resolve_binding(db, TEXT_PURPOSE, images=False)
    pdf_review, pdf_review_reason = await _resolve_binding(
        db, REVIEW_PURPOSE, images=True, review_pipeline=PIPELINE_MINERU_REGION,
    )
    zjw_review, zjw_review_reason = await _resolve_binding(
        db, REVIEW_PURPOSE, images=True, review_pipeline=PIPELINE_ZJW_QUESTION,
    )

    vision_reason = extract_reason
    if vision_reason is None and (vision is None or vision.get("supports_images") is not True):
        vision_reason = "视觉识别需要支持图片的模型；当前可用模型只支持文本"
    modes = [
        {
            "value": MODE_MINERU,
            "label": "MinerU + LLM",
            "available": False,
            "reason": RETIRED_REGION_SELECTION_MESSAGE,
            "model_name": (text or {}).get("model_name"),
            "shared": bool((text or {}).get("shared_from")),
        },
        {
            "value": MODE_VISION,
            "label": "视觉 LLM",
            "available": False,
            "reason": RETIRED_REGION_SELECTION_MESSAGE,
            "model_name": (vision or {}).get("model_name"),
            "shared": bool((vision or {}).get("shared_from")),
        },
    ]
    available = [item["value"] for item in modes if item["available"]]
    upload_limits = pdf_upload_limits().public()
    if label_layout is not None:
        parameters = label_layout.get("request_parameters") or {}
        model_limit = parameters.get("max_input_chars") or _binding_input_limit({}, dedicated_layout=label_layout.get("purpose") == LAYOUT_PURPOSE)
        if type(model_limit) is int and model_limit > 0:
            upload_limits["max_layout_input_chars"] = min(upload_limits["max_layout_input_chars"], model_limit)
    from app.services.imports.embedding_snapshot import freeze_embedding_binding_snapshot
    from app.services.zjw.question_cookie import cookie_availability

    missing_review_images = "独立 AI 审核需要支持图片的模型"
    if pdf_review_reason is None and (pdf_review or {}).get("supports_images") is not True:
        pdf_review_reason = missing_review_images
    if zjw_review_reason is None and (zjw_review or {}).get("supports_images") is not True:
        zjw_review_reason = missing_review_images
    vector_reason = None
    try:
        await freeze_embedding_binding_snapshot(db)
    except BusinessError:
        vector_reason = "题目向量模型尚未配置或不可用"
    zjw_reason = vision_reason or zjw_review_reason or vector_reason
    pdf_reason = _mineru_region_reason(
        enabled=settings.MINERU_REGION_ENABLED,
        configured=bool(settings.MINERU_TOKEN),
        label_layout=label_layout,
        label_reason=label_reason,
        embedding_reason=vector_reason,
    ) or pdf_review_reason
    cookie = cookie_availability(user_id)
    from app.services.imports.metadata_analysis import describe_metadata_analysis

    metadata_analysis = await describe_metadata_analysis(db)
    return {
        "metadata_analysis": metadata_analysis,
        "pdf_upload_limits": upload_limits,
        "layout": {
            "available": label_layout is not None,
            "reason": label_reason,
            "model_name": (label_layout or {}).get("model_name"),
            "shared": bool((label_layout or {}).get("shared_from")),
        },
        "modes": modes,
        "default_mode": available[0] if available else None,
        "zjw_question": {
            "pipeline_version": PIPELINE_ZJW_QUESTION,
            "recognition_mode": MODE_VISION,
            "recognition_strategy": RECOGNITION_STRATEGY,
            "review_policy": REVIEW_POLICY,
            "review_mode": REVIEW_MODE_AUTOMATIC,
            "available": zjw_reason is None,
            "reason": zjw_reason,
            "model_name": (vision or {}).get("model_name"),
            "review_model_name": (zjw_review or {}).get("model_name"),
            "cookie_available": cookie.available,
        },
        "zjw_mineru_region": {
            "deprecated": True,
            "deprecation_reason": ZJW_WHOLE_PAPER_DEPRECATION,
            "pipeline_version": PIPELINE_MINERU_REGION, "recognition_mode": MODE_VISION,
            "review_policy": "two-human-gates-v1", "review_mode": REVIEW_MODE_MANUAL,
            "enabled": settings.MINERU_REGION_ENABLED,
            "configured": bool(settings.MINERU_TOKEN),
            "available": bool(settings.MINERU_REGION_ENABLED and settings.MINERU_TOKEN and label_layout is not None and vision is not None and vision.get("supports_images") is True),
            "reason": label_reason or extract_reason or (None if settings.MINERU_REGION_ENABLED and settings.MINERU_TOKEN else "整卷 MinerU 服务尚未开放或配置"),
        },
        "mineru_region": {
            "pipeline_version": PIPELINE_MINERU_REGION,
            "recognition_mode": MODE_RULE_ASSEMBLY,
            "recognition_strategy": RULE_ASSEMBLY_STRATEGY,
            "reuse_policy": REUSE_POLICY,
            "reuse_extraction_version": BLOCK_FIELDS_VERSION,
            "review_policy": REVIEW_POLICY,
            "review_mode": REVIEW_MODE_AUTOMATIC,
            "model_name": None,
            "review_model_name": (pdf_review or {}).get("model_name"),
            "enabled": settings.MINERU_REGION_ENABLED,
            "configured": bool(settings.MINERU_TOKEN),
            "available": pdf_reason is None,
            "reason": pdf_reason,
        },
        "recognition_evaluation": _evaluation_option(vision, text, vision_reason, text_reason),
    }


def _mineru_region_reason(*, enabled, configured, label_layout, label_reason, embedding_reason):
    if not enabled:
        return "整卷 MinerU 定位入口尚未开放"
    if not configured:
        return "整卷 MinerU 服务尚未配置"
    if label_layout is None:
        return label_reason or "题目定位模型尚未启用"
    return embedding_reason



_PURPOSE_LABELS = {
    "question_layout": "题目定位模型",
    "question_extract_vision": "视觉识别模型",
    "question_extract_text": "逐题文本识别模型",
    REVIEW_PURPOSE: "AI 审核模型",
}




async def refresh_region_selection(db: AsyncSession, job) -> bool:
    """Compatibility entry point: ordinary retry never refreshes recorded settings."""
    return False


def _discard_extraction_progress(job) -> None:
    """换用别的识别模型后，旧的逐题结果不能再复用。"""

    res = (job.stage_states or {}).get("extracting_questions") or {}
    if not res.get("questions"):
        return
    states = dict(job.stage_states or {})
    states["extracting_questions"] = {**res, "questions": {}}
    job.stage_states = states


def frozen_binding_reason(session, snapshot: object, *, images: bool) -> str | None:
    """同步检查冻结绑定当前是否仍可用；不可用时返回可读原因。"""

    if not isinstance(snapshot, dict):
        return "任务缺少模型快照，请重新创建导入"
    try:
        binding = session.get(ModelBinding, uuid.UUID(str(snapshot["binding_id"])))
    except (KeyError, TypeError, ValueError):
        return "任务缺少模型快照，请重新创建导入"
    if binding is None or binding.config_version != int(snapshot.get("config_version") or 0):
        return "冻结的模型配置已被替换或停用；可重试以采用当前配置"
    if not binding.is_enabled or binding.status is not ModelBindingStatus.active:
        return "冻结的模型已停用；可重试以采用当前配置"
    provider = session.get(ModelProvider, binding.provider_id)
    if provider is None or not provider.is_enabled:
        return "冻结的模型服务商已停用"
    if images and not binding_images_ok_sync(session, binding, snapshot.get("provider_version")):
        return "当前模型未标记图片能力，无法用于视觉识别；请在模型设置中确认该模型支持图片"
    revision = session.scalar(
        select(ModelProviderRevision).where(
            ModelProviderRevision.provider_id == provider.id,
            ModelProviderRevision.provider_version == int(snapshot.get("provider_version") or provider.version),
        )
    )
    if revision is None or revision.revoked_at is not None or not revision.api_key_ciphertext or not revision.api_base_url:
        return "冻结的模型凭证不可用"
    return None


def _recognition_unavailable(purpose: str, reason: str) -> BusinessError:
    label = _PURPOSE_LABELS.get(purpose, "所选识别模型")
    return BusinessError(ErrorCode.RECOGNITION_MODEL_UNAVAILABLE, f"{label}{reason}")


async def _resolve_binding(db, purpose, *, images, review_pipeline: str | None = None):
    if purpose == REVIEW_PURPOSE and review_pipeline is None:
        return None, "冻结 AI 审核配置需要指定导入流水线"
    snapshot, reason = await _resolve_model_binding(db, purpose, images=images)
    if snapshot is None:
        return None, reason
    try:
        policy = await current_policy(db, purpose)
        binding = await db.get(ModelBinding, uuid.UUID(snapshot["binding_id"]))
        capabilities = await current_capabilities(db, binding)
        parameters = {**policy.parameters, "api_path": snapshot["request_parameters"].get("api_path", "/chat/completions")}
        if purpose == REVIEW_PURPOSE:
            parameters = review_policy_parameters(parameters)
            zjw = review_pipeline == PIPELINE_ZJW_QUESTION
            level = parameters["zjw_thinking_level" if zjw else "pdf_thinking_level"]
            supported = capabilities.get("thinking_levels")
            if level != "inherit" and isinstance(supported, list) and supported and level not in supported:
                source = "组卷网" if zjw else "PDF"
                return None, f"审核模型不支持 {source} 审核思考强度 {level}，请调整对应流程设置"
            parameters["thinking_level"] = level
            for field in REVIEW_THINKING_FIELDS:
                del parameters[field]
        parameters = model_request_parameters(parameters, capabilities)
    except BusinessError as exc:
        if exc.code not in {ErrorCode.VALIDATION_ERROR, ErrorCode.MODEL_NOT_CONFIGURED, ErrorCode.CONFIG_UNAVAILABLE}:
            raise
        return None, exc.message
    return {**snapshot, "requested_purpose": purpose, "request_parameters": parameters,
            "process_policy_version": policy.version, "model_capabilities": capabilities}, None
