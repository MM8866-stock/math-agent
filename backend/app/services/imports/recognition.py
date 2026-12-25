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
    QUESTION_SPLIT_PURPOSE,
    REVIEW_PURPOSE,
    SECONDARY_REVIEW_PURPOSE,
    TEXT_PURPOSE,
    VISION_PURPOSE,
)
from app.config import settings
from app.schemas.process_policy import REVIEW_THINKING_FIELDS
from app.services.imports.ai_review_config import (
    AI_REVIEW_PROMPT_VERSION,
    AI_REVIEW_SCHEMA,
    PDF_CONTENT_POLICY,
    PDF_THINKING_POLICY,
    RECOGNITION_STRATEGY,
    RULE_ASSEMBLY_MODE,
    RULE_ASSEMBLY_STRATEGY,
    REVIEW_POLICY,
    SECONDARY_REVIEW_POLICY_ADJUDICATE,
    SECONDARY_REVIEW_POLICY_OFF,
    SECONDARY_REVIEW_SKIP_REASON_POLICY_OFF,
    SINGLE_VISION_STRATEGY as SINGLE_VISION_STRATEGY,
    ZJW_RESOLUTION_POLICY,
    ZJW_MINERU_PROMPT_VERSION as ZJW_MINERU_PROMPT_VERSION,
    ZJW_SOLUTION_LOCATOR as ZJW_SOLUTION_LOCATOR,
    ZJW_PERFORMANCE_POLICIES,
    ai_review_enabled,
    single_vision_enabled as single_vision_enabled,
    uses_solution_locator,
)
from app.services.imports.layout_config import (
    LABEL_SCHEMA_VERSION_V4,
    mineru_layout_config,
    new_layout_config,
    supported_mineru_layout_config,
)
from app.services.imports.layout_graphic_semantics import LABEL_SCHEMA_VERSION_V5
from app.services.imports.mineru_snapshot import mineru_config_snapshot, require_mineru_snapshot
from app.services.imports.reuse_versions import (
    BLOCK_FIELDS_VERSION, REUSE_POLICY as REUSE_POLICY, REUSE_VERSION as REUSE_VERSION,
    block_fields_enabled, reuse_enabled as reuse_enabled, reuse_extraction_version,
)
from app.services.imports.pdf_admission import pdf_upload_limits
from app.services.imports.llm_question_split import SplitModelCall, SplitModelError, _decrypt_headers, _decrypt_text
from app.services.settings.model_capabilities import (
    current_capabilities, current_capabilities_sync, revision_capabilities, runtime_capabilities_sync,
    model_request_parameters,
)
from app.services.settings.process_policies import current_policy, current_policy_sync
from app.utils.errors import BusinessError, ErrorCode

PIPELINE_REGION = "region-v1"
PIPELINE_LEGACY = "legacy_markdown"
PIPELINE_MINERU_REGION = "mineru-region-v1"
PIPELINE_ZJW_QUESTION = "zjw-question-llm-v1"
ZJW_SOLUTION_FIGURE_PROMPT_VERSION = "zjw-question-vision-v5"
ZJW_ENGLISH_HTML_PROMPT_VERSION = "zjw-english-html-v1"
ZJW_EXTRACT_PROMPT_VERSIONS: frozenset[str] = frozenset({
    "zjw-question-vision-v1",
    "zjw-question-vision-v2",
    "zjw-question-vision-v3",
    "zjw-question-vision-v4",
    ZJW_SOLUTION_FIGURE_PROMPT_VERSION,
    ZJW_MINERU_PROMPT_VERSION,
    ZJW_ENGLISH_HTML_PROMPT_VERSION,
})


def validate_zjw_extract_prompt_version(value: object) -> str:
    """组卷网识别提示词版本白名单校验，防止拼写错误静默回退到旧路线。"""
    if not isinstance(value, str) or value not in ZJW_EXTRACT_PROMPT_VERSIONS:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "组卷网识别提示词版本不受支持")
    return value


def is_zjw_english_html_route(stage_inputs: Mapping[str, object] | None) -> bool:
    """仅当任务显式冻结 zjw-english-html-v1 时启用组卷网英语网页原文路线。"""
    return (
        isinstance(stage_inputs, Mapping)
        and stage_inputs.get("extract_prompt_version") == ZJW_ENGLISH_HTML_PROMPT_VERSION
    )
REGION_PIPELINES = {PIPELINE_REGION, PIPELINE_MINERU_REGION}
MODE_VISION = "vision_llm"
MODE_MINERU = "mineru_llm"  # 历史文本识别模式，不改变旧快照含义。
MODE_RULE_ASSEMBLY = RULE_ASSEMBLY_MODE
RECOGNITION_MODES = {MODE_VISION, MODE_MINERU}
ZJW_WHOLE_PAPER_DEPRECATION = "组卷网整卷流程已退役，历史结果仍可查看。请新建组卷网逐题导入"
RETIRED_RECOGNITION_MESSAGE = "旧双路识别和识别对照已退役。请使用当前流程新建导入任务"
RETIRED_SPANS_REUSE_MESSAGE = (
    "旧版复用提取（confirmed-spans-v1）已退役，历史结果只读；需要重新识别时请选择当前配置（current）重新处理"
)
RETIRED_REGION_TEXT_MESSAGE = (
    "旧区域流程逐题 MinerU 文本识别（region-v1 + mineru_llm）已退役；请选择当前配置（current）重新处理"
)
RETIRED_MODEL_SNAPSHOT_MESSAGE = "任务冻结的模型配置与当前角色不兼容。请使用当前配置新建任务"
REVIEW_MODE_MANUAL = "manual"
REVIEW_MODE_AUTOMATIC = "automatic"
REVIEW_MODES = {REVIEW_MODE_MANUAL, REVIEW_MODE_AUTOMATIC}
SOURCE_EDITIONS = {"student", "annotated"}
# 实验开关与冻结字段：缺字段的历史任务保持普通流水线。
EVALUATION_FLAG = "recognition_evaluation"


def evaluation_enabled(stage_inputs: Mapping[str, object] | None) -> bool:
    """创建时冻结的实验标志；旧任务没有该字段。"""

    return isinstance(stage_inputs, Mapping) and (stage_inputs or {}).get(EVALUATION_FLAG) is True


def extraction_purpose(inputs: Mapping[str, object]) -> str:
    return TEXT_PURPOSE if inputs.get("recognition_mode") == MODE_MINERU else VISION_PURPOSE


def recognition_role(operation: str) -> str:
    if operation in (REVIEW_PURPOSE, SECONDARY_REVIEW_PURPOSE):
        return operation
    if operation in (VISION_PURPOSE, LAYOUT_PURPOSE, TEXT_PURPOSE, QUESTION_SPLIT_PURPOSE):
        return VISION_PURPOSE
    raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "未识别的模型业务动作")


def frozen_model_role(snapshot: Mapping[str, object], purpose: str) -> str:
    role = recognition_role(purpose)
    if (
        snapshot.get("purpose") != role
        or snapshot.get("requested_purpose") != purpose
        or not isinstance(snapshot.get("request_parameters"), dict)
        or type(snapshot.get("provider_version")) is not int
        or type(snapshot.get("process_policy_version")) is not int
    ):
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, RETIRED_MODEL_SNAPSHOT_MESSAGE)
    return role


def retired_recognition_error(stage_inputs: Mapping[str, object] | None) -> str | None:
    """在排队和执行前拒绝已退役识别配置；历史记录读取无需解析当前绑定。"""
    inputs = stage_inputs or {}
    if "recognition_review" in inputs or evaluation_enabled(inputs):
        return RETIRED_RECOGNITION_MESSAGE
    if inputs.get("reuse_extraction_version") == REUSE_VERSION:
        return RETIRED_SPANS_REUSE_MESSAGE
    bindings = {
        "layout_binding": LAYOUT_PURPOSE,
        "split_binding": QUESTION_SPLIT_PURPOSE,
    }
    if inputs.get("reuse_extraction_version") != BLOCK_FIELDS_VERSION:
        bindings["extract_binding"] = extraction_purpose(inputs)
    try:
        for key, purpose in bindings.items():
            snapshot = inputs.get(key)
            if isinstance(snapshot, Mapping):
                frozen_model_role(snapshot, purpose)
    except BusinessError as exc:
        return exc.message
    return None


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
    if retired := retired_recognition_error(stage_inputs):
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, retired)
    fields = _recognition_fields(stage_inputs)
    payload = stage_inputs or {}
    # 复制只核对策略，已完成定位的下游重试不依赖当前服务凭证。
    uses_solution_locator(payload)
    if "crop_recovery_policy" in payload:
        if payload["crop_recovery_policy"] != "pdf-draft-v1":
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "裁剪恢复策略版本不受支持")
        fields["crop_recovery_policy"] = payload["crop_recovery_policy"]
    assembled = block_fields_enabled(payload)
    from app.services.imports.execution_config import CONFIG_KEYS
    for key in CONFIG_KEYS:
        if assembled and key in {"extract_binding", "extract_prompt_version", "split_binding", "recognition_review"}:
            continue
        if key in payload and key not in fields:
            fields[key] = deepcopy(payload[key])
    if fields.get("pipeline_version") == PIPELINE_ZJW_QUESTION and "extract_prompt_version" in fields:
        validate_zjw_extract_prompt_version(fields["extract_prompt_version"])
    return fields


async def freeze_region_selection(db: AsyncSession, mode: str | None, *, version: str | None = None,
                                  review_mode: str | None = None, source_edition: str | None = None,
                                  subject: str | None = None,
                                  reuse_strategy: bool = False,
                                  require_mineru_token: bool = True) -> dict[str, object]:
    """PDF 新建默认规则组装与独立 AI 审核；旧快照只通过读取/继承入口复制。"""

    if version is not None:
        pipeline_version({"pipeline_version": version or "invalid"})
    if version == PIPELINE_REGION:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, RETIRED_REGION_SELECTION_MESSAGE)
    fields = await _freeze_region_selection(
        db, mode, version=PIPELINE_MINERU_REGION if version is None else version,
        review_mode=review_mode, source_edition=source_edition, subject=subject,
        reuse_strategy=reuse_strategy,
        require_mineru_token=require_mineru_token,
    )
    from app.services.imports.execution_config import freeze_execution_config
    fields = await freeze_execution_config(db, fields)
    if fields.get("pipeline_version") == PIPELINE_MINERU_REGION:
        fields["crop_recovery_policy"] = "pdf-draft-v1"
    return fields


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
        return deepcopy({
            "pipeline_version": PIPELINE_ZJW_QUESTION,
            "recognition_mode": MODE_VISION,
            "review_mode": REVIEW_MODE_MANUAL,
            "extract_binding": payload["extract_binding"],
            "extract_prompt_version": payload.get("extract_prompt_version") or "zjw-question-vision-v1",
            **edition,
        })
    # 历史 region-v1 快照：只原样识别和复制选择供读取；其定位已退役，排队前由定位门禁拒绝。
    mode = payload.get("recognition_mode")
    if mode not in RECOGNITION_MODES:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "导入批次缺少有效的识别路径")
    return {
        "pipeline_version": PIPELINE_REGION,
        "recognition_mode": mode,
        "layout_binding": payload.get("layout_binding"),
        "extract_binding": payload.get("extract_binding"),
        "render_limits": payload.get("render_limits") or RENDER_LIMITS,
        "layout_config": deepcopy(payload.get("layout_config") or new_layout_config()),
        **edition,
    }


async def _freeze_region_selection(
    db: AsyncSession,
    mode: str | None,
    *,
    version: str | None = None,
    review_mode: str | None = None,
    source_edition: str | None = None,
    subject: str | None = None,
    reuse_strategy: bool = False,
    require_mineru_token: bool = True,
) -> dict[str, object]:
    """冻结 PDF 规则组装或组卷网视觉识别及 AI 审核；显式内部复用保留旧合同。

    组卷网默认逐题，历史双路整卷仅保留结果读取。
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
        if edition["source_edition"] == "annotated":
            fields.update(
                extract_prompt_version=validate_zjw_extract_prompt_version(ZJW_MINERU_PROMPT_VERSION),
                solution_locator=ZJW_SOLUTION_LOCATOR,
                mineru_config=mineru_config_snapshot(),
            )
            require_zjw_solution_locator(fields, require_token=require_mineru_token)
            fields.update({
                key: value for key, (value, flag) in ZJW_PERFORMANCE_POLICIES.items()
                if getattr(settings, flag)
            })
        else:
            from app.services.subjects import is_english_subject as _is_english_subject_code

            prompt_version = (
                ZJW_ENGLISH_HTML_PROMPT_VERSION
                if _is_english_subject_code(subject)
                else "zjw-question-vision-v3"
            )
            fields["extract_prompt_version"] = validate_zjw_extract_prompt_version(prompt_version)
        fields["extract_binding"] = await _freeze_binding(db, VISION_PURPOSE, images=True)
    from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA

    auto_secondary = await import_secondary_review_enabled(db)
    if not auto_secondary:
        secondary = None
        secondary_skip_reason = SECONDARY_REVIEW_SKIP_REASON_POLICY_OFF
        secondary_policy = SECONDARY_REVIEW_POLICY_OFF
    else:
        secondary, secondary_reason = await _resolve_binding(db, SECONDARY_REVIEW_PURPOSE, images=True)
        if isinstance(secondary, dict) and isinstance(secondary.get("request_parameters"), dict):
            # 仅独立二审复核动作放开 1 次瞬时技术故障/格式纠错自动补试（共 2 次），不污染单题视觉重解析与元数据复核角色基线。
            secondary = {
                **secondary,
                "request_parameters": {**secondary["request_parameters"], "max_attempts": 2},
            }
        secondary_skip_reason = secondary_reason if secondary_reason in {
            "secondary_review_unconfigured", "secondary_review_disabled",
        } else "secondary_review_unavailable" if secondary is None else None
        secondary_policy = SECONDARY_REVIEW_POLICY_ADJUDICATE
    fields["ai_review"] = {
        "response_schema": TRANSCRIPTION_V7_SCHEMA,
        **({"resolution_policy": ZJW_RESOLUTION_POLICY} if uses_solution_locator(fields) else {}),
        "schema": AI_REVIEW_SCHEMA,
        "binding": await _freeze_binding(db, REVIEW_PURPOSE, images=True, review_pipeline=version),
        "prompt_version": AI_REVIEW_PROMPT_VERSION,
        "secondary_review_policy": secondary_policy,
        "secondary_review": secondary,
        "secondary_review_skip_reason": secondary_skip_reason,
    }
    if assembled:
        review = fields["ai_review"]
        from app.services.imports.ai_review_config import PDF_RECEIPT_POLICY
        from app.services.questions.pdf_presentation import PDF_LINKS
        review["content_consistency_policy"] = PDF_CONTENT_POLICY
        review["receipt_policy"] = PDF_RECEIPT_POLICY
        review["presentation_policy"] = PDF_LINKS
        if review["binding"].get("pdf_dynamic_thinking") is True:
            review["initial_thinking_policy"] = PDF_THINKING_POLICY
            review["binding"] = {key: value for key, value in review["binding"].items() if key != "pdf_dynamic_thinking"}
    ai_review_enabled(fields)
    return fields


def require_zjw_solution_locator(inputs: Mapping[str, object], *, require_token: bool = True) -> bool:
    """只检查组卷网解析定位所需的服务快照，不加载 PDF 布局配置。"""
    if ZJW_PERFORMANCE_POLICIES.keys() & inputs.keys():
        ai_review_enabled(inputs)
    if not uses_solution_locator(inputs):
        return False
    snapshot = require_mineru_snapshot(inputs.get("mineru_config"))
    if snapshot["request_parameters"]["model_version"] != "vlm":
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "组卷网解析版配图定位仅支持 MinerU vlm")
    if require_token:
        from app.pipeline.mineru_client import MinerUClient, MinerUError

        try:
            MinerUClient()._require_configured()
        except MinerUError as exc:
            raise BusinessError(
                ErrorCode.MODEL_NOT_CONFIGURED, "组卷网解析版需要有效的 MinerU 服务地址和凭证"
            ) from exc
    return True


def _require_mineru_region(*, require_token: bool = True) -> None:
    if not settings.MINERU_REGION_ENABLED:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "整卷 MinerU 定位入口尚未开放")
    if require_token and not settings.MINERU_TOKEN:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "整卷 MinerU 服务尚未配置")


def load_frozen_model(
    db,
    snapshot: object,
    *,
    purpose: str,
    images: bool,
    review_pipeline: str | None = None,
) -> SplitModelCall:
    """按用途实时读取当前启用的模型绑定与凭证，支持排队与运行中任务热切换模型。"""

    if not isinstance(snapshot, dict):
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "区域识别模型快照无效")
    role = frozen_model_role(snapshot, purpose)
    active = db.scalar(
        select(ModelBinding).where(
            ModelBinding.purpose == role,
            ModelBinding.status == ModelBindingStatus.active,
        )
    )
    if active is None or not active.is_enabled:
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "模型用途已停用，请先恢复该用途")
    provider = db.get(ModelProvider, active.provider_id)
    if provider is None or not provider.is_enabled:
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "当前启用的模型服务商已停用")
    revision = db.scalar(
        select(ModelProviderRevision).where(
            ModelProviderRevision.provider_id == provider.id,
            ModelProviderRevision.provider_version == provider.version,
        )
    )
    if revision is None or revision.revoked_at is not None or not revision.api_key_ciphertext or not revision.api_base_url:
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "当前启用的模型凭证不可用")
    capabilities = revision_capabilities(revision, active.model_name)
    if images and capabilities.get("supports_images") is not True:
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "当前启用的模型未开启图片能力")
    policy = current_policy_sync(db, role, operation=purpose)
    parameters = {
        **policy.parameters,
        "api_path": (active.parameters or {}).get("api_path", "/chat/completions"),
    }
    parameters.pop("pdf_dynamic_thinking", None)
    parameters.pop("import_secondary_review_enabled", None)
    if purpose == REVIEW_PURPOSE:
        effective_pipeline = review_pipeline or (
            PIPELINE_MINERU_REGION if snapshot.get("pdf_dynamic_thinking") else PIPELINE_ZJW_QUESTION
        )
        zjw = effective_pipeline == PIPELINE_ZJW_QUESTION
        parameters["thinking_level"] = parameters["zjw_thinking_level" if zjw else "pdf_thinking_level"]
        for field in REVIEW_THINKING_FIELDS:
            parameters.pop(field, None)
    runtime_caps = runtime_capabilities_sync(db, provider.id, active.model_name)
    supported_levels = runtime_caps.get("thinking_levels")
    level = parameters.get("thinking_level")
    if (
        isinstance(level, str)
        and level != "inherit"
        and isinstance(supported_levels, list)
        and supported_levels
        and level not in supported_levels
    ):
        parameters["thinking_level"] = None
    parameters = model_request_parameters(parameters, runtime_caps)
    return SplitModelCall(
        binding_id=active.id,
        config_version=active.config_version,
        api_url=revision.api_base_url,
        api_key=_decrypt_text(revision.api_key_ciphertext),
        api_style=revision.api_style or "chat_completions",
        custom_headers=_decrypt_headers(revision.headers_ciphertext),
        model_name=active.model_name,
        temperature=float(parameters.get("temperature", 0)),
        top_p=float(parameters.get("top_p", 1)),
        max_output_tokens=parameters["max_output_tokens"],
        timeout_seconds=float(parameters.get("timeout_seconds") or 120),
        max_attempts=int(parameters.get("max_attempts", 1)),
        max_input_chars=int(parameters.get("max_input_chars") or 24000),
        response_format="json_object",
        api_path=str(parameters.get("api_path") or "/chat/completions"),
        provider_id=provider.id,
        revision_id=revision.id,
        context_window=parameters["context_window"],
        default_thinking_level=parameters.get("default_thinking_level"),
        thinking_levels=(tuple(parameters["thinking_levels"])
                         if parameters.get("supports_reasoning") is True and isinstance(parameters.get("thinking_levels"), list)
                         else ()),
        thinking_level=(
            parameters.get("thinking_level")
            if parameters.get("thinking_level") not in (None, "", "inherit")
            else None
        ),
    )


async def _freeze_binding(
    db: AsyncSession, purpose: str, *, images: bool, review_pipeline: str | None = None,
) -> dict[str, object]:
    snapshot, reason = await _resolve_binding(db, purpose, images=images, review_pipeline=review_pipeline)
    if snapshot is None:
        raise _recognition_unavailable(purpose, reason or "不可用")
    return snapshot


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
        role = frozen_model_role(snapshot, LAYOUT_PURPOSE)
        binding_id = uuid.UUID(str(snapshot["binding_id"]))
    except BusinessError as exc:
        return False, exc.message
    except (KeyError, TypeError, ValueError):
        return False, "任务缺少模型快照"
    binding = session.get(ModelBinding, binding_id)
    if binding is None or binding.purpose != role:
        return False, "冻结的模型配置已被替换或停用"
    if binding_images_ok_sync(session, binding, snapshot.get("provider_version")):
        return True, None
    return False, "绑定参数与模型发现记录都没有标记该模型支持图片"


async def describe_recognition_options(db: AsyncSession, user_id: uuid.UUID | None = None) -> dict[str, object]:
    """导入界面用：说明每条逐题识别路径是否可用、会用哪个模型、缺什么。

    PDF 使用 MinerU v5 定位与块角色规则组装；组卷网默认逐题视觉识别，均由独立 AI 审核。
    zjw_mineru_region 已弃用，仅兼容保留；旧 modes 一律不可用。
    """

    label_layout, label_reason = await _resolve_binding(db, LAYOUT_PURPOSE, images=False)
    vision, extract_reason = await _resolve_binding(db, VISION_PURPOSE, images=True)
    pdf_review, pdf_review_reason = await _resolve_binding(
        db, REVIEW_PURPOSE, images=True, review_pipeline=PIPELINE_MINERU_REGION,
    )
    zjw_review, zjw_review_reason = await _resolve_binding(
        db, REVIEW_PURPOSE, images=True, review_pipeline=PIPELINE_ZJW_QUESTION,
    )

    modes = [
        {
            "value": MODE_MINERU,
            "label": "MinerU + LLM",
            "available": False,
            "reason": RETIRED_REGION_SELECTION_MESSAGE,
            "model_name": None,
            "shared": False,
        },
        {
            "value": MODE_VISION,
            "label": "视觉 LLM",
            "available": False,
            "reason": RETIRED_REGION_SELECTION_MESSAGE,
            "model_name": (vision or {}).get("model_name"),
            "shared": False,
        },
    ]
    upload_limits = pdf_upload_limits().public()
    if label_layout is not None:
        model_limit = label_layout["request_parameters"]["max_input_chars"]
        upload_limits["max_layout_input_chars"] = min(upload_limits["max_layout_input_chars"], model_limit)
    from app.services.imports.embedding_snapshot import freeze_embedding_binding_snapshot
    from app.services.zjw.question_cookie import cookie_availability

    vector_reason = None
    try:
        await freeze_embedding_binding_snapshot(db)
    except BusinessError:
        vector_reason = "题目向量模型尚未配置或不可用"
    zjw_reason = extract_reason or zjw_review_reason or vector_reason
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
            "shared": label_layout is not None,
        },
        "modes": modes,
        "default_mode": None,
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
            "available": False,
            "reason": RETIRED_RECOGNITION_MESSAGE,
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
        "recognition_evaluation": {
            "enabled": False, "available": False, "reason": RETIRED_RECOGNITION_MESSAGE,
            "a_model_name": None, "b_model_name": None,
        },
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
    LAYOUT_PURPOSE: "题目定位",
    VISION_PURPOSE: "视觉识别",
    TEXT_PURPOSE: "逐题文本识别",
    QUESTION_SPLIT_PURPOSE: "切题",
    REVIEW_PURPOSE: "AI 审核模型",
    SECONDARY_REVIEW_PURPOSE: "二次审核模型",
}


def frozen_binding_reason(session, snapshot: object, *, purpose: str, images: bool) -> str | None:
    """同步检查冻结绑定当前是否仍可用；不可用时返回可读原因。"""

    try:
        load_frozen_model(session, snapshot, purpose=purpose, images=images)
    except BusinessError as exc:
        return exc.message
    except SplitModelError as exc:
        return exc.safe_message
    return None


def _recognition_unavailable(purpose: str, reason: str) -> BusinessError:
    label = _PURPOSE_LABELS.get(purpose, "所选识别模型")
    return BusinessError(ErrorCode.RECOGNITION_MODEL_UNAVAILABLE, f"{label}不可用，{reason}")


def _missing_binding_reason(role: str, *, disabled: bool = False) -> str:
    if role == SECONDARY_REVIEW_PURPOSE:
        return "secondary_review_disabled" if disabled else "secondary_review_unconfigured"
    if disabled:
        return f"{_PURPOSE_LABELS[role]}角色已停用"
    return f"请先配置{_PURPOSE_LABELS[role]}角色"


def _build_binding_snapshot(
    binding, provider, capabilities: dict, policy, *,
    purpose: str, role: str, review_pipeline: str | None,
) -> tuple[dict[str, object] | None, str | None]:
    parameters = {**policy.parameters, "api_path": (binding.parameters or {}).get("api_path", "/chat/completions")}
    dynamic = parameters.pop("pdf_dynamic_thinking", False)
    parameters.pop("import_secondary_review_enabled", None)
    if purpose == REVIEW_PURPOSE:
        zjw = review_pipeline == PIPELINE_ZJW_QUESTION
        level = parameters["zjw_thinking_level" if zjw else "pdf_thinking_level"]
        unsupported_reason = f"审核模型不支持 {'组卷网' if zjw else 'PDF'} 审核思考强度 {level}，请调整对应流程设置"
        parameters["thinking_level"] = level
        for field in REVIEW_THINKING_FIELDS:
            del parameters[field]
    else:
        level = parameters.get("thinking_level")
        unsupported_reason = f"{_PURPOSE_LABELS.get(purpose, '所选')}模型不支持思考强度 {level}，请调整对应流程设置"
    supported = capabilities.get("thinking_levels")
    if (
        isinstance(level, str)
        and level != "inherit"
        and isinstance(supported, list)
        and supported
        and level not in supported
    ):
        return None, unsupported_reason
    parameters = model_request_parameters(parameters, capabilities)
    return {
        "binding_id": str(binding.id),
        "config_version": binding.config_version,
        "purpose": role,
        "requested_purpose": purpose,
        "model_name": binding.model_name,
        "supports_images": capabilities.get("supports_images") is True,
        "provider_id": str(provider.id),
        "provider_version": provider.version,
        "request_parameters": parameters,
        "process_policy_version": policy.version,
        "model_capabilities": capabilities,
        **({"pdf_dynamic_thinking": True} if (purpose == REVIEW_PURPOSE and review_pipeline == PIPELINE_MINERU_REGION
                                              and dynamic is True) else {}),
    }, None


async def import_secondary_review_enabled(db: AsyncSession) -> bool:
    """读取新建导入任务是否启用自动二次审核；与模型绑定启停和单题重解析解耦。"""
    policy = await current_policy(db, SECONDARY_REVIEW_PURPOSE)
    value = policy.parameters.get("import_secondary_review_enabled", True)
    return value is not False


def import_secondary_review_enabled_sync(db) -> bool:
    """同步读取导入自动二次审核开关，供补解析等后台同步路径使用。"""
    policy = current_policy_sync(db, SECONDARY_REVIEW_PURPOSE)
    value = policy.parameters.get("import_secondary_review_enabled", True)
    return value is not False


def resolve_binding_sync(db, purpose: str, *, images: bool, review_pipeline: str | None = None):
    """同步解析当前启用用途的模型绑定与流程参数快照，仅供后台慢补等同步会话使用。"""
    if purpose == REVIEW_PURPOSE and review_pipeline is None:
        return None, "冻结 AI 审核配置需要指定导入流水线"
    role = recognition_role(purpose)
    binding = db.scalar(select(ModelBinding).where(
        ModelBinding.purpose == role,
        ModelBinding.status == ModelBindingStatus.active,
    ))
    if binding is None:
        return None, _missing_binding_reason(role)
    if not binding.is_enabled:
        return None, _missing_binding_reason(role, disabled=True)
    try:
        capabilities = current_capabilities_sync(db, binding)
        if images and capabilities.get("supports_images") is not True:
            return None, "所用模型未开启图片能力"
        provider = db.get(ModelProvider, binding.provider_id)
        if provider is None or not provider.is_enabled or not provider.api_key_ciphertext or not provider.api_base_url:
            return None, "模型服务商或凭证不可用"
        policy = current_policy_sync(db, role, operation=purpose)
        return _build_binding_snapshot(
            binding, provider, capabilities, policy,
            purpose=purpose, role=role, review_pipeline=review_pipeline,
        )
    except BusinessError as exc:
        if exc.code not in {ErrorCode.VALIDATION_ERROR, ErrorCode.MODEL_NOT_CONFIGURED, ErrorCode.CONFIG_UNAVAILABLE}:
            raise
        return None, exc.message


async def _resolve_binding(db, purpose, *, images, review_pipeline: str | None = None):
    if purpose == REVIEW_PURPOSE and review_pipeline is None:
        return None, "冻结 AI 审核配置需要指定导入流水线"
    role = recognition_role(purpose)
    binding = await db.scalar(select(ModelBinding).where(
        ModelBinding.purpose == role,
        ModelBinding.status == ModelBindingStatus.active,
    ))
    if binding is None:
        return None, _missing_binding_reason(role)
    if not binding.is_enabled:
        return None, _missing_binding_reason(role, disabled=True)
    try:
        capabilities = await current_capabilities(db, binding)
        if images and capabilities.get("supports_images") is not True:
            return None, "所用模型未开启图片能力"
        provider = await db.get(ModelProvider, binding.provider_id)
        if provider is None or not provider.is_enabled or not provider.api_key_ciphertext or not provider.api_base_url:
            return None, "模型服务商或凭证不可用"
        policy = await current_policy(db, role, operation=purpose)
        return _build_binding_snapshot(
            binding, provider, capabilities, policy,
            purpose=purpose, role=role, review_pipeline=review_pipeline,
        )
    except BusinessError as exc:
        if exc.code not in {ErrorCode.VALIDATION_ERROR, ErrorCode.MODEL_NOT_CONFIGURED, ErrorCode.CONFIG_UNAVAILABLE}:
            raise
        return None, exc.message
