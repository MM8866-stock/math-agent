"""规则组装、历史主视觉识别与独立 AI 审核的冻结合同；缺标记不升级历史任务。"""

from collections.abc import Mapping
from math import isfinite
from uuid import UUID

from app.clients.split_constants import REVIEW_PURPOSE, SECONDARY_REVIEW_PROMPT_VERSION, SECONDARY_REVIEW_PURPOSE
from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION, REUSE_POLICY
from app.services.questions.pdf_presentation import PDF_LINKS
from app.utils.errors import BusinessError, ErrorCode

RECOGNITION_STRATEGY = "primary-with-ai-review-v1"
RULE_ASSEMBLY_STRATEGY = "rule-assembly-ai-review-v1"
RULE_ASSEMBLY_MODE = "mineru"
SINGLE_VISION_STRATEGY = "single-vision-v1"
REVIEW_POLICY = "ai-exception-review-v1"
AI_REVIEW_SCHEMA = "question-ai-review-v1"
AI_REVIEW_PROMPT_VERSION = "question-ai-review-v1"
PDF_CONTENT_POLICY = "pdf-consistency-v1"
PDF_RECEIPT_POLICY = "pdf-call-receipts-v1"
PDF_THINKING_POLICY = "pdf-initial-thinking-v1"
ZJW_RESOLUTION_POLICY = "zjw-reference-v1"
SECONDARY_REVIEW_POLICY_OFF = "off"
SECONDARY_REVIEW_POLICY_ADJUDICATE = "adjudicate-v1"
SECONDARY_REVIEW_POLICIES = (SECONDARY_REVIEW_POLICY_OFF, SECONDARY_REVIEW_POLICY_ADJUDICATE)
SECONDARY_REVIEW_SKIP_REASON_POLICY_OFF = "secondary_review_policy_off"
SECONDARY_REVIEW_SKIP_REASONS = (
    "secondary_review_unconfigured", "secondary_review_disabled", "secondary_review_unavailable",
    SECONDARY_REVIEW_SKIP_REASON_POLICY_OFF,
)
ZJW_MINERU_PROMPT_VERSION = "zjw-question-vision-v6"
ZJW_SOLUTION_LOCATOR = "zjw-mineru-v1"
ZJW_REVIEW_POLICY = "zjw-audit-v1"
# 同一张表定义新建时的开关与冻结值。执行和继承不回读开关。
ZJW_PERFORMANCE_POLICIES = {
    "zjw_review_policy": (ZJW_REVIEW_POLICY, "ZJW_ENABLE_AUDIT_CONTRACT"),
    "zjw_ready_policy": ("zjw-ready-v1", "ZJW_ENABLE_READY_PIPELINE"),
    "zjw_locator_overlap_policy": ("zjw-overlap-v1", "ZJW_ENABLE_LOCATOR_OVERLAP"),
    "zjw_notes_policy": ("zjw-notes-v1", "ZJW_ENABLE_NOTES_CONTRACT"),
}


def pdf_consistency(request: dict) -> bool:
    """仅新建时显式冻结的 PDF 自动审核；不改变历史任务、人工录入或组卷网的审核依据。"""
    context, bundle = request.get("source_context") or {}, request.get("bundle") or {}
    return (context.get("pipeline_version") == "mineru-region-v1"
            and context.get("content_consistency_policy") == PDF_CONTENT_POLICY
            and bundle.get("source_type") != "pdf_manual" and "recognition_review" not in bundle)


def validate_zjw_performance_policies(inputs: Mapping[str, object]) -> None:
    selected = ZJW_PERFORMANCE_POLICIES.keys() & inputs.keys()
    if not selected:
        return
    from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA

    review = inputs.get("ai_review")
    if (
        not uses_solution_locator(inputs)
        or inputs.get("recognition_strategy") != RECOGNITION_STRATEGY
        or not isinstance(review, Mapping)
        or review.get("response_schema") != TRANSCRIPTION_V7_SCHEMA
        or any(inputs[key] != ZJW_PERFORMANCE_POLICIES[key][0] for key in selected)
    ):
        raise _invalid("性能试验仅支持已冻结的组卷网解析版 V6 + V7 策略")


def _invalid(reason: str) -> BusinessError:
    return BusinessError(
        ErrorCode.VALIDATION_ERROR,
        f"AI 审核冻结配置无效：{reason}；请显式选择新版流程及 current 重新处理，未回退到历史审核",
    )


def review_wire_schema(review: Mapping) -> str:
    """旧快照未分别冻结 wire，重试沿用升级前的 v6；新任务显式冻结，未知值不回退。"""
    from app.services.imports.ai_review_transcription_v6 import TRANSCRIPTION_V6_SCHEMA
    from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA

    schema = review.get("response_schema", TRANSCRIPTION_V6_SCHEMA)
    if schema not in (TRANSCRIPTION_V6_SCHEMA, TRANSCRIPTION_V7_SCHEMA):
        raise _invalid("图文审核响应协议不受支持")
    return schema


def _positive_integer(value: object) -> bool:
    return type(value) is int and value > 0


def _finite_number(value: object) -> bool:
    return type(value) is int or (type(value) is float and isfinite(value))


def _valid_uuid(value: object) -> bool:
    if not isinstance(value, (str, UUID)):
        return False
    try:
        UUID(str(value))
    except (TypeError, ValueError, AttributeError):
        return False
    return True


def _validate_binding(binding: object, *, purpose: str = REVIEW_PURPOSE) -> None:
    if not isinstance(binding, Mapping):
        raise _invalid("缺少独立审核模型快照")
    if any(not _valid_uuid(binding.get(key)) for key in ("binding_id", "provider_id")):
        raise _invalid("审核模型或服务商标识无效")
    if any(
        not _positive_integer(binding.get(key))
        for key in ("config_version", "provider_version", "process_policy_version")
    ):
        raise _invalid("审核模型、服务商或流程版本无效")
    if (
        binding.get("purpose") != purpose
        or binding.get("requested_purpose") != purpose
        or binding.get("supports_images") is not True
        or binding.get("shared_from") is not None
    ):
        raise _invalid(f"必须使用独立且支持图片的 {purpose} 用途")
    model_name = binding.get("model_name")
    if not isinstance(model_name, str) or not model_name.strip():
        raise _invalid("缺少审核模型名称")
    capabilities = binding.get("model_capabilities")
    if not isinstance(capabilities, Mapping) or capabilities.get("supports_images") is not True:
        raise _invalid("审核模型未记录图片能力")
    parameters = binding.get("request_parameters")
    if not isinstance(parameters, Mapping) or any(
        not _positive_integer(parameters.get(key))
        for key in ("max_input_chars", "max_output_tokens", "max_attempts")
    ):
        raise _invalid("审核请求预算不完整或无效")
    if parameters["max_attempts"] > 5:
        raise _invalid("审核调用次数超出允许范围")
    # 缺字段只表示历史任务没有等待间隔，不用新默认值升级已经冻结的任务。
    delay = parameters.get("retry_delay_seconds", 0)
    if type(delay) is not int or not 0 <= delay <= 60:
        raise _invalid("审核失败重试间隔无效")
    # 输出容量是创建时的模型能力记录，并非流程预算；执行时继续遵循模型容量热读合同。
    timeout = parameters.get("timeout_seconds")
    if not _finite_number(timeout) or timeout <= 0:
        raise _invalid("审核请求超时无效")
    prompt_version = SECONDARY_REVIEW_PROMPT_VERSION if purpose == SECONDARY_REVIEW_PURPOSE else AI_REVIEW_PROMPT_VERSION
    if (
        parameters.get("response_format") != "json_object"
        or parameters.get("prompt_version") != prompt_version
        or not isinstance(parameters.get("api_path"), str)
        or not parameters["api_path"].strip()
    ):
        raise _invalid("审核请求协议或提示词版本无效")
    if any(not _finite_number(parameters.get(key)) for key in ("temperature", "top_p")):
        raise _invalid("审核采样参数不完整或无效")
    thinking_level = parameters.get("thinking_level")
    if thinking_level is not None and thinking_level not in {
        "inherit", "off", "minimal", "low", "medium", "high", "xhigh", "max"
    }:
        raise _invalid("审核思考强度配置无效")


def _validate_single_vision(inputs: Mapping[str, object]) -> None:
    """只兼容已部署的单路人工快照，不接收新 AI 标记或旧双路/复用配置。"""

    if "ai_review" in inputs or inputs.get("review_policy") == REVIEW_POLICY:
        raise _invalid("历史单路视觉识别不能混用 AI 审核配置")
    if (
        inputs.get("pipeline_version") not in ("mineru-region-v1", "zjw-question-llm-v1")
        or inputs.get("recognition_mode") != "vision_llm"
        or inputs.get("review_mode") != "manual"
        or (inputs.get("pipeline_version") == "mineru-region-v1"
            and inputs.get("review_policy") != "two-human-gates-v1")
        or any(key in inputs for key in ("reuse_policy", "reuse_extraction_version", "recognition_review"))
    ):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "单路视觉识别快照与冻结策略不符")


def _validate_rule_assembly(inputs: Mapping[str, object]) -> None:
    """规则识别是独立 PDF 合同，不放宽历史主视觉或人工复用快照。"""

    if (
        inputs.get("pipeline_version") != "mineru-region-v1"
        or inputs.get("recognition_mode") != RULE_ASSEMBLY_MODE
        or inputs.get("reuse_policy") != REUSE_POLICY
        or inputs.get("reuse_extraction_version") != BLOCK_FIELDS_VERSION
        or inputs.get("review_policy") != REVIEW_POLICY
        or inputs.get("review_mode") != "automatic"
    ):
        raise _invalid("规则组装的流水线、提取版本或审核方式不匹配")
    if any(key in inputs for key in (
        "extract_binding", "extract_prompt_version", "split_binding", "recognition_review",
    )):
        raise _invalid("规则组装不能混用逐题识别或双路识别配置")
    if any(not isinstance(inputs.get(key), Mapping) for key in (
        "layout_binding", "mineru_config", "layout_config",
    )):
        raise _invalid("规则组装缺少冻结的定位或 MinerU 配置")


def ai_review_enabled(inputs: object) -> bool:
    """合法 AI 为 True，合法历史单路或无标记为 False；损坏标记绝不回退。"""

    if not isinstance(inputs, Mapping):
        return False
    validate_zjw_performance_policies(inputs)
    if inputs.get("recognition_strategy") == SINGLE_VISION_STRATEGY:
        _validate_single_vision(inputs)
        return False
    if not (
        "ai_review" in inputs
        or "recognition_strategy" in inputs
        or inputs.get("review_policy") == REVIEW_POLICY
    ):
        return False
    if inputs.get("recognition_strategy") == RULE_ASSEMBLY_STRATEGY:
        _validate_rule_assembly(inputs)
    else:
        if (
            inputs.get("recognition_strategy") != RECOGNITION_STRATEGY
            or inputs.get("review_policy") != REVIEW_POLICY
            or inputs.get("review_mode") != "automatic"
            or inputs.get("recognition_mode") != "vision_llm"
            or inputs.get("pipeline_version") not in ("mineru-region-v1", "zjw-question-llm-v1")
        ):
            raise _invalid("识别策略、流水线或审核方式不匹配")
        if any(key in inputs for key in ("reuse_policy", "reuse_extraction_version", "recognition_review")):
            raise _invalid("新策略不能混用历史复用或双路识别配置")
    review = inputs.get("ai_review")
    if (
        not isinstance(review, Mapping)
        or review.get("schema") != AI_REVIEW_SCHEMA
        or review.get("prompt_version") != AI_REVIEW_PROMPT_VERSION
    ):
        raise _invalid("审核快照或提示词版本不受支持")
    schema = review_wire_schema(review)
    if {"content_consistency_policy", "initial_thinking_policy", "receipt_policy", "presentation_policy"} & review.keys():
        from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA

        if (inputs.get("pipeline_version") != "mineru-region-v1" or schema != TRANSCRIPTION_V7_SCHEMA
                or inputs.get("source_type") == "pdf_manual" or "recognition_review" in inputs
                or review.get("content_consistency_policy") != PDF_CONTENT_POLICY
                or review.get("receipt_policy", PDF_RECEIPT_POLICY) != PDF_RECEIPT_POLICY
                or review.get("presentation_policy", PDF_LINKS) != PDF_LINKS
                or review.get("initial_thinking_policy", PDF_THINKING_POLICY) != PDF_THINKING_POLICY):
            raise _invalid("图文核对与动态初审仅支持新版 PDF 自动审核")
    if "resolution_policy" in review:
        from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA

        if (review["resolution_policy"] != ZJW_RESOLUTION_POLICY
                or schema != TRANSCRIPTION_V7_SCHEMA or not uses_solution_locator(inputs)):
            raise _invalid("参考解析复核仅支持组卷网解析版 V6 + V7 策略")
    if "secondary_review_policy" in review:
        from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA

        sec_policy = review["secondary_review_policy"]
        if sec_policy not in SECONDARY_REVIEW_POLICIES or schema != TRANSCRIPTION_V7_SCHEMA:
            raise _invalid("二次审核策略不受支持")
    _validate_binding(review.get("binding"))
    if "secondary_review" in review:
        secondary = review["secondary_review"]
        skip_reason = review.get("secondary_review_skip_reason")
        sec_policy = review.get("secondary_review_policy")
        if sec_policy == SECONDARY_REVIEW_POLICY_OFF:
            if secondary is not None or skip_reason != SECONDARY_REVIEW_SKIP_REASON_POLICY_OFF:
                raise _invalid("已关闭导入自动二次审核时不应绑定二审模型")
        elif secondary is None:
            if skip_reason not in SECONDARY_REVIEW_SKIP_REASONS or skip_reason == SECONDARY_REVIEW_SKIP_REASON_POLICY_OFF:
                raise _invalid("缺少二次审核跳过原因")
        else:
            _validate_binding(secondary, purpose=SECONDARY_REVIEW_PURPOSE)
            if skip_reason is not None or secondary["binding_id"] == review["binding"]["binding_id"]:
                raise _invalid("二次审核必须使用独立角色的绑定")
    return True


def rule_assembly_enabled(inputs: object) -> bool:
    """仅合法规则组装快照返回 True；损坏或混用的 AI 标记不能回退。"""

    ai_review_enabled(inputs)
    return isinstance(inputs, Mapping) and inputs.get("recognition_strategy") == RULE_ASSEMBLY_STRATEGY


def single_vision_enabled(stage_inputs: Mapping[str, object] | None) -> bool:
    """兼容历史调用方：统一校验策略后仅单路人工返回 True。"""

    ai_review_enabled(stage_inputs)
    return isinstance(stage_inputs, Mapping) and stage_inputs.get("recognition_strategy") == SINGLE_VISION_STRATEGY


def uses_solution_locator(inputs: Mapping[str, object]) -> bool:
    """两个标记必须配套，损坏的解析版快照不能静默回到视觉猜框。"""
    v6 = inputs.get("extract_prompt_version") == ZJW_MINERU_PROMPT_VERSION
    if not v6 and "solution_locator" not in inputs:
        return False
    if (not v6 or inputs.get("solution_locator") != ZJW_SOLUTION_LOCATOR
            or inputs.get("pipeline_version") != "zjw-question-llm-v1"
            or inputs.get("source_edition") != "annotated"):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "组卷网解析版配图定位策略与识别版本不符")
    return True


def requires_mineru(inputs: object) -> bool:
    """新解析版只需配图定位。学生版和旧逐题单路不依赖 MinerU。"""

    ai_review = ai_review_enabled(inputs)
    if isinstance(inputs, Mapping) and uses_solution_locator(inputs):
        return True
    return not (
        isinstance(inputs, Mapping)
        and inputs.get("pipeline_version") == "zjw-question-llm-v1"
        and (ai_review or inputs.get("recognition_strategy") == SINGLE_VISION_STRATEGY)
    )
