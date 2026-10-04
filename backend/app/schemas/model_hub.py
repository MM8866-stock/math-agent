"""模型服务中心新增 DTO；旧 settings schema 只做兼容转换。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    field_validator,
    model_validator,
)

from app.llm.prompts import (
    MODEL_HUB_SPLIT_PROMPT_VERSION,
    SPLIT_OUTPUT_SCHEMA_VERSION,
)
from app.services.settings.usage_accounting import parse_price

LLM_ANALYZER_PURPOSE = "llm_analyzer"
LLM_AUDITOR_PURPOSE = "llm_auditor"
LLM_BINDING_PURPOSES = frozenset({LLM_ANALYZER_PURPOSE, LLM_AUDITOR_PURPOSE})
LLM_AUDITOR_PROMPT_VERSION = "model-hub-audit-v1"
LLM_AUDITOR_OUTPUT_SCHEMA_VERSION = "audit-v1"

MetricsWindow = Literal["24h", "7d"]
MetricsPurpose = Literal["question_embedding", "llm_analyzer", "llm_auditor", "mineru_ocr"]
MetricsCallKind = Literal["diagnostic", "production", "production_split", "unknown"]


class ModelMetricGroup(BaseModel):
    purpose: MetricsPurpose
    call_kind: MetricsCallKind
    logical_calls: int = 0
    completed_calls: int = 0
    succeeded_calls: int = 0
    failed_calls: int = 0
    cancelled_calls: int = 0
    rejected_calls: int = 0
    unknown_outcome_calls: int = 0
    attempts: int = 0
    success_rate: float | None = None
    avg_duration_ms: float | None = None
    p95_duration_ms: float | None = None
    total_tokens: int | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None
    known_usage_count: int = 0
    unknown_usage_count: int = 0
    estimated_usage_count: int = 0


class ModelCallAttemptDto(BaseModel):
    attempt_id: uuid.UUID
    logical_call_id: uuid.UUID
    purpose: MetricsPurpose
    call_kind: MetricsCallKind
    binding_id: uuid.UUID | None
    revision_id: uuid.UUID | None
    model: str
    operation: str
    status: str
    logical_status: Literal["succeeded", "failed", "cancelled", "rejected", "unknown"]
    duration_ms: int
    token_usage: int | None
    usage_estimated: bool
    fallback_reason: str | None
    task_id: uuid.UUID | None
    created_at: datetime


class ModelCallPage(BaseModel):
    window: MetricsWindow
    purpose: MetricsPurpose | None
    window_start: datetime
    window_end: datetime
    items: list[ModelCallAttemptDto]
    next_cursor: str | None


class ModelTaskMetric(BaseModel):
    task_id: uuid.UUID
    logical_calls: int
    attempts: int
    total_tokens: int | None
    unknown_usage_count: int
    estimated_usage_count: int
    last_call_at: datetime


class ModelMetricsDto(BaseModel):
    window: MetricsWindow
    purpose: MetricsPurpose | None
    generated_at: datetime
    window_start: datetime
    window_end: datetime
    groups: list[ModelMetricGroup]
    recent_calls: list[ModelCallAttemptDto]
    next_cursor: str | None
    tasks: list[ModelTaskMetric]


class _StrictModelHubModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class PurposeSelection(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    purpose: str
    mode: Literal["legacy", "managed", "disabled"]
    generation: int
    binding_id: uuid.UUID | None
    provider_revision_id: uuid.UUID | None


class ModelBindingActivateRequest(_StrictModelHubModel):
    version: int = Field(ge=1, strict=True)
    expected_generation: int | None = Field(default=None, ge=0, strict=True)
    expected_active_binding_id: uuid.UUID | None = None
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128, strict=True)

    @model_validator(mode="after")
    def validate_cas_contract(self):
        cas_fields = {"expected_generation", "expected_active_binding_id", "idempotency_key"}
        if cas_fields & self.model_fields_set:
            if (not cas_fields <= self.model_fields_set
                or self.expected_generation is None or not self.idempotency_key
                or not self.idempotency_key.strip()):
                raise ValueError("CAS activation requires generation, active binding and idempotency key")
        return self


class LlmJsonObjectResponseFormat(_StrictModelHubModel):
    """The only response-format adapter B1 can prove without provider shims."""

    type: Literal["json_object"] = "json_object"


class _LlmParametersBase(_StrictModelHubModel):
    """Strict, immutable model parameters shared by managed LLM roles."""

    schema_version: Literal[1] = 1
    temperature: StrictFloat = Field(default=0.1, ge=0, le=2)
    max_tokens: StrictInt = Field(default=4096, ge=256, le=16_384)
    timeout_seconds: StrictInt = Field(default=30, ge=5, le=120)
    response_format: LlmJsonObjectResponseFormat = Field(
        default_factory=LlmJsonObjectResponseFormat
    )


class LlmAnalyzerParameters(_LlmParametersBase):
    """Parameters accepted for the production splitting analyzer role."""


class LlmAuditorParameters(_LlmParametersBase):
    """Independent auditor parameters; a fallback is intentionally not allowed."""


def _validate_model_name(value: str) -> str:
    normalized = value.strip()
    if not normalized or len(normalized) > 256 or any(not char.isprintable() for char in normalized):
        raise ValueError("model_name is invalid")
    return normalized


class LlmAnalyzerFallbackDraft(_StrictModelHubModel):
    """A separately approved, non-recursive analyzer fallback candidate."""

    provider_id: uuid.UUID
    model_name: StrictStr = Field(min_length=1, max_length=256)
    parameters: LlmAnalyzerParameters = Field(default_factory=LlmAnalyzerParameters)
    prompt_version: Literal[MODEL_HUB_SPLIT_PROMPT_VERSION] = MODEL_HUB_SPLIT_PROMPT_VERSION
    output_schema_version: Literal[SPLIT_OUTPUT_SCHEMA_VERSION] = SPLIT_OUTPUT_SCHEMA_VERSION

    _validated_model_name = field_validator("model_name")(_validate_model_name)


class LlmAnalyzerDraftCreate(_StrictModelHubModel):
    provider_id: uuid.UUID
    model_name: StrictStr = Field(min_length=1, max_length=256)
    parameters: LlmAnalyzerParameters = Field(default_factory=LlmAnalyzerParameters)
    prompt_version: Literal[MODEL_HUB_SPLIT_PROMPT_VERSION] = MODEL_HUB_SPLIT_PROMPT_VERSION
    output_schema_version: Literal[SPLIT_OUTPUT_SCHEMA_VERSION] = SPLIT_OUTPUT_SCHEMA_VERSION
    fallback: LlmAnalyzerFallbackDraft | None = None
    fallback_data_transfer_authorized: StrictBool = False

    _validated_model_name = field_validator("model_name")(_validate_model_name)

    @model_validator(mode="after")
    def validate_fallback_authorization(self):
        if self.fallback is None and self.fallback_data_transfer_authorized:
            raise ValueError("fallback authorization requires a fallback configuration")
        if self.fallback is not None and not self.fallback_data_transfer_authorized:
            raise ValueError("analyzer fallback requires explicit data-transfer authorization")
        return self


class LlmAuditorDraftCreate(_StrictModelHubModel):
    provider_id: uuid.UUID
    model_name: StrictStr = Field(min_length=1, max_length=256)
    parameters: LlmAuditorParameters = Field(default_factory=LlmAuditorParameters)
    prompt_version: Literal[LLM_AUDITOR_PROMPT_VERSION] = LLM_AUDITOR_PROMPT_VERSION
    output_schema_version: Literal[LLM_AUDITOR_OUTPUT_SCHEMA_VERSION] = (
        LLM_AUDITOR_OUTPUT_SCHEMA_VERSION
    )

    _validated_model_name = field_validator("model_name")(_validate_model_name)


class LlmBindingFallbackResponse(_StrictModelHubModel):
    id: uuid.UUID
    provider_revision_id: uuid.UUID
    model_name: str
    parameters: LlmAnalyzerParameters
    prompt_version: str
    output_schema_version: str
    approved_by: uuid.UUID
    approved_at: datetime


class BindingProbeSummary(_StrictModelHubModel):
    operation: Literal["binding_test"] = "binding_test"
    status: Literal["succeeded", "failed"]
    provider_revision_id: uuid.UUID
    tested_at: datetime
    duration_ms: int | None = Field(default=None, ge=0, strict=True)


class LlmBindingResponse(_StrictModelHubModel):
    id: uuid.UUID
    purpose: Literal["llm_analyzer", "llm_auditor"]
    provider_id: uuid.UUID
    provider_revision_id: uuid.UUID
    model_name: str
    parameters: LlmAnalyzerParameters | LlmAuditorParameters
    prompt_version: str
    output_schema_version: str
    fallback: LlmBindingFallbackResponse | None = None
    last_probe: BindingProbeSummary | None = None
    config_version: int = Field(ge=1, strict=True)
    status: str
    namespace_state: Literal["trusted", "quarantined"]
    enabled: bool
    created_at: datetime
    updated_at: datetime


class LlmBindingPurposeResponse(_StrictModelHubModel):
    purpose: Literal["llm_analyzer", "llm_auditor"]
    mode: Literal["legacy", "managed", "disabled"]
    generation: int = Field(ge=0, strict=True)
    active: LlmBindingResponse | None
    ready: LlmBindingResponse | None
    draft: LlmBindingResponse | None
    versions: list[LlmBindingResponse]


class MineruStatusResponse(_StrictModelHubModel):
    """Deployment configuration presence, never a probe or endpoint disclosure."""

    purpose: Literal["mineru_ocr"] = "mineru_ocr"
    read_only: Literal[True] = True
    source: Literal["deployment"] = "deployment"
    configured: bool
    status: Literal["configured_unverified", "not_configured"]


class ActivateBindingResult(_StrictModelHubModel):
    binding_id: uuid.UUID
    generation: int = Field(ge=0)
    active_binding_id: uuid.UUID
    result: dict[str, Any]


class ModelProviderPresetDto(_StrictModelHubModel):
    """纯配置模板；不表示模型可用性，不包含内网地址或任何凭据。"""

    id: str
    display_name: str
    provider_type: str
    api_url: str | None = None
    target_id: str | None = None
    auth_mode: Literal["bearer", "none"] = "bearer"
    allowed_operations: list[Literal["models", "embedding", "chat"]]


class ModelDiscoveryModelDto(_StrictModelHubModel):
    """服务商公开的模型标识；能力未证实时显式标为 unknown。"""

    id: str = Field(min_length=1, max_length=256, strict=True)
    type: Literal["embedding", "chat", "unknown"] = "unknown"

    @model_validator(mode="after")
    def validate_model_id(self):
        if not self.id.strip() or any(not char.isprintable() for char in self.id):
            raise ValueError("model ID is invalid")
        return self


class ModelDiscoveryDto(_StrictModelHubModel):
    """模型发现结果及其可追溯来源，不将降级伪装为上游健康。"""

    provider_id: uuid.UUID
    revision_id: uuid.UUID
    models: list[ModelDiscoveryModelDto]
    source: Literal["remote_api", "stale_cache", "preset"]
    is_fallback: bool
    fallback_reason: Literal[
        "upstream_http_403",
        "upstream_http_404",
        "upstream_http_429",
        "upstream_http_5xx",
        "upstream_timeout",
        "upstream_network_error",
        "upstream_invalid_response",
    ] | None = None
    stale: bool
    fetched_at: datetime | None


class EmbeddingSimilarityRequest(_StrictModelHubModel):
    """仅在当前请求内存中使用的向量试算输入。"""

    binding_id: uuid.UUID
    text_a: str = Field(min_length=1, max_length=4000, strict=True)
    text_b: str = Field(min_length=1, max_length=4000, strict=True)

    @field_validator("text_a", "text_b")
    @classmethod
    def validate_non_blank_text(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("playground text must not be blank")
        return value


class EmbeddingSimilarityThresholdsDto(_StrictModelHubModel):
    similar_candidate: float = Field(ge=0, le=1)
    auto_duplicate: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def validate_threshold_order(self):
        if self.auto_duplicate <= self.similar_candidate:
            raise ValueError("embedding similarity thresholds are invalid")
        return self


class EmbeddingSimilarityDto(_StrictModelHubModel):
    """无副作用向量试算的固定快照和业务解释。"""

    binding_id: uuid.UUID
    model_name: str = Field(min_length=1, max_length=256, strict=True)
    config_version: int = Field(ge=1, strict=True)
    policy_version: int = Field(ge=1, strict=True)
    evaluation_only: Literal[True] = True
    similarity: float = Field(ge=-1, le=1)
    decision: Literal[
        "auto_duplicate",
        "similar_candidate",
        "below_candidate_threshold",
    ]
    thresholds: EmbeddingSimilarityThresholdsDto
    dimensions: int = Field(ge=1, strict=True)
    duration_ms: int = Field(ge=0, strict=True)
    is_calibrated: Literal[False] = False
    calibration_id: uuid.UUID | None = None
    notice: str = Field(min_length=1, max_length=512, strict=True)


class LlmPlaygroundRequest(_StrictModelHubModel):
    """One administrator-only, in-memory structured-splitting trial.

    The request deliberately carries neither a provider reference nor prompt,
    model, credential, output budget, or rendering option.  Those values are
    frozen by the selected analyzer binding and the server-side B3 contract.
    """

    binding_id: uuid.UUID
    content: StrictStr = Field(min_length=1, max_length=8_000)
    mode: Literal["split"] = "split"

    @field_validator("content")
    @classmethod
    def validate_playground_content(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("playground content must not be blank")
        return value


_LlmPlaygroundErrorCode = Literal[
    "OUTPUT_TRUNCATED",
    "SPLIT_SCHEMA_INVALID",
    "SPLIT_SOURCE_INVALID",
    "SPLIT_COVERAGE_GAP",
    "SPLIT_BOUNDARY_INCOMPLETE",
]


class LlmPlaygroundResult(_StrictModelHubModel):
    """A bounded evaluation result; it never represents a persisted split."""

    binding_id: uuid.UUID
    revision_id: uuid.UUID
    config_version: StrictInt = Field(ge=1)
    prompt_version: StrictStr = Field(min_length=1, max_length=128)
    output_schema_version: StrictStr = Field(min_length=1, max_length=128)
    evaluation_only: Literal[True] = True
    # ``output`` is request-scoped only.  The service enforces the one-MiB
    # UTF-8 wire boundary before constructing this DTO.
    output: StrictStr = Field(max_length=1_048_576)
    # For a valid result this is reconstructed from local source units, never
    # a direct echo of provider-authored body fields.
    parsed_json: dict[str, Any] | None = None
    json_valid: StrictBool
    schema_valid: StrictBool
    output_truncated: StrictBool = False
    error_code: _LlmPlaygroundErrorCode | None = None
    tokens_used: StrictInt | None = Field(default=None, ge=0)
    duration_ms: StrictInt = Field(ge=0)

    @model_validator(mode="after")
    def validate_result_state(self):
        if self.schema_valid and (not self.json_valid or self.error_code is not None):
            raise ValueError("valid playground schema result has an invalid state")
        if self.output_truncated:
            if self.error_code != "OUTPUT_TRUNCATED" or self.schema_valid:
                raise ValueError("truncated playground result has an invalid state")
        elif self.error_code == "OUTPUT_TRUNCATED":
            raise ValueError("output truncation must be explicit")
        return self


class ModelPriceUpdate(_StrictModelHubModel):
    """单价更新请求：金额是十进制字符串（元 / 百万 token），两价必须同空同非空。"""

    input_price: str | None = Field(default=None, max_length=32)
    output_price: str | None = Field(default=None, max_length=32)
    backfill_unpriced: StrictBool = True

    @field_validator("input_price", "output_price")
    @classmethod
    def validate_price(cls, value: str | None) -> str | None:
        """价格必须是 0–1000 元、最多 6 位小数的十进制字符串；空值表示未定价。"""

        parse_price(value)
        return value

    @model_validator(mode="after")
    def validate_price_pair(self):
        """输入与输出单价要么都为空，要么都填。"""

        if (self.input_price is None) != (self.output_price is None):
            raise ValueError("input_price and output_price must be set together")
        return self


class ModelPriceResponse(_StrictModelHubModel):
    """单价写入结果：目标模型条目、当前单价、改价时间与本次补算条数。"""

    provider_model_id: uuid.UUID
    provider_id: uuid.UUID
    model: str
    input_price: str | None
    output_price: str | None
    price_updated_at: datetime
    backfilled: int = Field(ge=0)
