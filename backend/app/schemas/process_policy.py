"""用途流程 API；固定约束不冒充可编辑参数。"""

from datetime import datetime
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    ValidationError,
)

from app.clients.split_constants import (
    CHAT_CHANNEL_PURPOSES,
    LAYOUT_PURPOSE,
    METADATA_PURPOSES,
    REGION_PURPOSES,
    REVIEW_PURPOSE,
    SECONDARY_REVIEW_PROMPT_VERSION,
    SECONDARY_REVIEW_PURPOSE,
    SOLUTION_GENERATION_PURPOSE,
    ENGLISH_GRADING_PURPOSE,
    ENGLISH_GRADING_VERSION,
    QUESTION_ENRICHMENT_PURPOSE,
    QUESTION_ENRICHMENT_VERSION,
)
from app.schemas.settings import (
    MetadataChatParameters,
    QuestionLayoutParameters,
    QuestionReviewParameters,
    QuestionSplitParameters,
    SecondaryReviewParameters,
)
from app.utils.errors import BusinessError, ErrorCode

Scalar = StrictInt | StrictFloat | StrictStr | StrictBool
REVIEW_THINKING_FIELDS = ("pdf_thinking_level", "zjw_thinking_level")


class ProcessPolicyDto(BaseModel):
    purpose: str
    version: int
    parameters: dict[str, Scalar]
    editable_fields: list[str]
    fixed_parameters: dict[str, Scalar]
    initialization_source: str
    created_at: datetime


class ProcessPolicyPatch(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version: int = Field(ge=1, strict=True)
    parameters: dict[str, Scalar]


def fixed_parameters(purpose: str) -> dict:
    # Region transport is always single-attempt; stage budgets remain independent.
    prompt = (
        ENGLISH_GRADING_VERSION
        if purpose == ENGLISH_GRADING_PURPOSE
        else "question-ai-review-v1"
        if purpose == REVIEW_PURPOSE
        else SECONDARY_REVIEW_PROMPT_VERSION
        if purpose == SECONDARY_REVIEW_PURPOSE
        else "metadata-v1"
        if purpose in METADATA_PURPOSES
        else "pipeline-defined"
        if purpose in REGION_PURPOSES
        else QUESTION_ENRICHMENT_VERSION
        if purpose in (QUESTION_ENRICHMENT_PURPOSE, SOLUTION_GENERATION_PURPOSE)
        else "split-v3"
    )
    result = {"response_format": "json_object", "prompt_version": prompt}
    if purpose in (*REGION_PURPOSES, REVIEW_PURPOSE, SECONDARY_REVIEW_PURPOSE, SOLUTION_GENERATION_PURPOSE, ENGLISH_GRADING_PURPOSE):
        result.update(temperature=0.0, top_p=1.0)
    if purpose in (*REGION_PURPOSES, QUESTION_ENRICHMENT_PURPOSE, SECONDARY_REVIEW_PURPOSE, SOLUTION_GENERATION_PURPOSE, ENGLISH_GRADING_PURPOSE):
        result["max_attempts"] = 1
    if purpose in (SECONDARY_REVIEW_PURPOSE, SOLUTION_GENERATION_PURPOSE, ENGLISH_GRADING_PURPOSE):
        result["timeout_seconds"] = 180
    return result


def parameter_defaults(purpose: str) -> dict:
    if purpose not in CHAT_CHANNEL_PURPOSES:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "流程用途不受支持")
    schema = (
        QuestionReviewParameters
        if purpose == REVIEW_PURPOSE
        else SecondaryReviewParameters
        if purpose == SECONDARY_REVIEW_PURPOSE
        else MetadataChatParameters
        if purpose in (*METADATA_PURPOSES, QUESTION_ENRICHMENT_PURPOSE, SOLUTION_GENERATION_PURPOSE, ENGLISH_GRADING_PURPOSE)
        else QuestionLayoutParameters
        if purpose == LAYOUT_PURPOSE
        else QuestionSplitParameters
    )
    values = schema().model_dump(exclude={"api_path", "max_output_tokens"})
    values.update(fixed_parameters(purpose))
    if purpose == LAYOUT_PURPOSE:
        values.update(
            max_input_chars=200000, timeout_seconds=600
        )
    return values


def validate_parameters(purpose: str, values: dict) -> dict:
    defaults = parameter_defaults(purpose)
    fixed = fixed_parameters(purpose)
    if any(type(value) is bool and key not in {"pdf_dynamic_thinking", "import_secondary_review_enabled"} for key, value in values.items()):
        raise BusinessError(ErrorCode.PROCESS_POLICY_INVALID, "非开关参数不能使用布尔值")
    if set(values) - set(defaults) or any(
        key in values and values[key] != value for key, value in fixed.items()
    ):
        raise BusinessError(
            ErrorCode.PROCESS_POLICY_INVALID, "存在未知字段或只读执行约束冲突"
        )
    schema = (
        QuestionReviewParameters
        if purpose == REVIEW_PURPOSE
        else SecondaryReviewParameters
        if purpose == SECONDARY_REVIEW_PURPOSE
        else MetadataChatParameters
        if purpose in (*METADATA_PURPOSES, QUESTION_ENRICHMENT_PURPOSE, SOLUTION_GENERATION_PURPOSE, ENGLISH_GRADING_PURPOSE)
        else QuestionSplitParameters
    )
    try:
        checked = schema.model_validate(
            {key: value for key, value in values.items() if key != "prompt_version"}
        ).model_dump(exclude={"api_path", "max_output_tokens"})
        return {**checked, **fixed}
    except ValidationError:
        raise BusinessError(
            ErrorCode.PROCESS_POLICY_INVALID, "流程参数超出允许范围"
        ) from None
