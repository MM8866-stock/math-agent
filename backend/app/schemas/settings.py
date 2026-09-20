"""系统设置接口的数据契约。"""

import math
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    field_validator,
    model_validator,
)

from app.clients.embedding_constants import EMBEDDING_DIMENSION, EMBEDDING_MODEL


def _validate_ratio_input(value: object) -> object:
    if isinstance(value, bool):
        raise ValueError("boolean values are not valid review policy ratios")
    if isinstance(value, float):
        if not math.isfinite(value):
            return "non-finite-number"
        return Decimal(str(value))
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, str):
        raise ValueError("string values are not valid review policy ratios")
    return value


PolicyRatio = Annotated[
    Decimal,
    BeforeValidator(_validate_ratio_input),
    Field(
        ge=Decimal("0"),
        le=Decimal("1"),
        max_digits=5,
        decimal_places=4,
        strict=True,
    ),
    PlainSerializer(lambda value: float(value), return_type=float, when_used="json"),
]


class _StrictSettingsModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class ReviewPolicyValues(_StrictSettingsModel):
    auto_approve_enabled: bool
    auto_approve_min_confidence: PolicyRatio
    provisional_min_confidence: PolicyRatio
    random_sample_rate: PolicyRatio
    similar_candidate_threshold: PolicyRatio
    auto_duplicate_threshold: PolicyRatio

    @model_validator(mode="after")
    def validate_threshold_order(self):
        if self.auto_approve_min_confidence <= self.provisional_min_confidence:
            raise ValueError(
                "auto_approve_min_confidence must exceed provisional_min_confidence"
            )
        if self.auto_duplicate_threshold <= self.similar_candidate_threshold:
            raise ValueError(
                "auto_duplicate_threshold must exceed similar_candidate_threshold"
            )
        return self


class ReviewPolicyUpdate(ReviewPolicyValues):
    version: int = Field(ge=1, strict=True)


class ReviewPolicyRestore(_StrictSettingsModel):
    version: int = Field(ge=1, strict=True)


class ReviewPolicyResponse(ReviewPolicyValues):
    model_config = ConfigDict(
        extra="forbid",
        allow_inf_nan=False,
        from_attributes=True,
    )

    version: int


def _strip_non_empty(value: str, *, field_name: str) -> str:
    normalized = value.strip()
    if not normalized:
        raise ValueError(f"{field_name} must not be empty")
    return normalized


def _normalize_api_url(value: str) -> str:
    normalized = _strip_non_empty(value, field_name="api_url").rstrip("/")
    parsed = urlsplit(normalized)
    if parsed.scheme != "https" or not parsed.netloc:
        raise ValueError("api_url must be an absolute HTTPS URL")
    if parsed.username or parsed.password:
        raise ValueError("api_url must not contain credentials")
    # 业务路径由各绑定的 api_path 追加；带查询串或锚点的基地址拼接后必然是错的。
    if parsed.query or parsed.fragment:
        raise ValueError("api_url must not contain a query string or fragment")
    return normalized


def _normalize_api_key(value: str) -> str:
    normalized = value.strip()
    if len(normalized) < 8:
        raise ValueError("api_key must contain at least 8 characters")
    return normalized


class ModelProviderCreate(_StrictSettingsModel):
    """新建服务商；model_name 专指「题目向量」用途的模型。

    服务商本身不存模型，模型只落在 binding 上。这里的 model_name 是一个便捷入口：
    填写后会顺带创建一条 question_embedding 草稿绑定，因此它必须是向量模型，
    不能填对话模型。切题模型请走 question-split 草稿接口。
    """

    name: str = Field(max_length=128, strict=True)
    provider_type: str = Field(default="custom", max_length=64, strict=True)
    api_url: str = Field(max_length=2048, strict=True)
    api_key: str = Field(min_length=8, max_length=4096, strict=True)
    # 题目向量模型（可选）：填写即创建 question_embedding 草稿。
    model_name: str | None = Field(default=None, max_length=256, strict=True)
    enabled: bool = True

    @field_validator("name", "provider_type")
    @classmethod
    def validate_non_empty_strings(cls, value: str, info):
        return _strip_non_empty(value, field_name=info.field_name)

    @field_validator("model_name")
    @classmethod
    def validate_model_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _strip_non_empty(value, field_name="model_name")

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, value: str) -> str:
        return _normalize_api_key(value)

    @field_validator("api_url")
    @classmethod
    def validate_api_url(cls, value: str) -> str:
        return _normalize_api_url(value)

    @model_validator(mode="after")
    def validate_embedding_draft_requirements(self) -> "ModelProviderCreate":
        # 草稿绑定要求服务商已启用；否则建服务商成功、建草稿失败会整体回滚，
        # 管理员只会看到一个无从解释的冲突错误。
        if self.model_name is not None and not self.enabled:
            raise ValueError(
                "model_name requires enabled=true because it creates a binding draft"
            )
        return self


class ModelProviderUpdate(_StrictSettingsModel):
    version: int = Field(ge=1, strict=True)
    name: str | None = Field(default=None, max_length=128, strict=True)
    api_url: str | None = Field(default=None, max_length=2048, strict=True)
    api_key: str | None = Field(
        default=None,
        min_length=8,
        max_length=4096,
        strict=True,
    )
    replace_api_key: bool = False
    confirm_replace_api_key: bool = False

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _strip_non_empty(value, field_name="name")

    @field_validator("api_url")
    @classmethod
    def validate_api_url(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_api_url(value)

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_api_key(value)

    @model_validator(mode="after")
    def validate_key_replacement(self):
        if self.replace_api_key:
            if self.api_key is None:
                raise ValueError("api_key must be non-empty when replacing the key")
            if not self.confirm_replace_api_key:
                raise ValueError("confirm_replace_api_key must be true")
        elif self.api_key is not None:
            raise ValueError("api_key requires replace_api_key=true")
        elif self.confirm_replace_api_key:
            raise ValueError("confirm_replace_api_key requires replace_api_key=true")
        if self.name is None and self.api_url is None and not self.replace_api_key:
            raise ValueError("at least one provider field must be changed")
        return self


class ModelProviderVersionRequest(_StrictSettingsModel):
    version: int = Field(ge=1, strict=True)


class ModelProviderResponse(_StrictSettingsModel):
    id: uuid.UUID
    name: str
    provider_type: str
    api_url: str
    enabled: bool
    has_api_key: bool
    key_mask: str
    connection_status: str | None
    last_connection_tested_at: datetime | None
    version: int
    created_at: datetime
    updated_at: datetime


class ModelProviderTestResponse(_StrictSettingsModel):
    """连接测试结果；probe_kind 说明实际验证了哪种能力。

    provider 级测试没有固定口径：有向量绑定就测 /embeddings，只有切题绑定就测
    /chat/completions，完全没有绑定时退到 /models 通用发现。调用方需要知道这次
    到底测了什么，才能把失败原因解释清楚。
    """

    probe_kind: Literal["embedding", "chat", "models"]
    purpose: str | None = None
    model_name: str | None = None
    failure_reason: str | None = None
    status: str
    latency_ms: int = Field(ge=0)
    tested_at: datetime
    version: int = Field(ge=1)


class ModelProviderProbeRequest(_StrictSettingsModel):
    """保存前试探测：不落库，直接拿表单里的地址、密钥和模型名发起真实请求。"""

    api_url: str = Field(max_length=2048, strict=True)
    api_key: str = Field(min_length=8, max_length=4096, strict=True)
    model_name: str = Field(max_length=256, strict=True)

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, value: str) -> str:
        return _normalize_api_key(value)

    @field_validator("api_url")
    @classmethod
    def validate_api_url(cls, value: str) -> str:
        return _normalize_api_url(value)

    @field_validator("model_name")
    @classmethod
    def validate_model_name(cls, value: str) -> str:
        return _strip_non_empty(value, field_name="model_name")


class ModelProviderProbeResponse(_StrictSettingsModel):
    status: str
    latency_ms: int = Field(ge=0)
    tested_at: datetime
    expected_dimension: int = Field(ge=1)
    response_dimension: int | None = None
    response_model: str | None = None
    failure_reason: str | None = None


class ModelProviderModelDiscoveryRequest(_StrictSettingsModel):
    """按表单里的地址与密钥拉取上游模型列表；不落库。"""

    api_url: str = Field(max_length=2048, strict=True)
    api_key: str = Field(min_length=8, max_length=4096, strict=True)

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, value: str) -> str:
        return _normalize_api_key(value)

    @field_validator("api_url")
    @classmethod
    def validate_api_url(cls, value: str) -> str:
        return _normalize_api_url(value)


class ModelProviderModelItem(_StrictSettingsModel):
    """上游模型列表里的一项；只保留界面需要的字段。"""

    id: str
    owned_by: str | None = None


class ModelProviderModelsResponse(_StrictSettingsModel):
    status: Literal["success", "failed"]
    latency_ms: int = Field(ge=0)
    fetched_at: datetime
    models: list[ModelProviderModelItem] = Field(default_factory=list)
    truncated: bool = False
    failure_reason: str | None = None


class QuestionEmbeddingParameters(_StrictSettingsModel):
    dimension: int = Field(
        default=EMBEDDING_DIMENSION,
        ge=EMBEDDING_DIMENSION,
        le=EMBEDDING_DIMENSION,
        strict=True,
    )
    encoding_format: Literal["float"] = "float"
    batch_size: int = Field(default=16, ge=1, le=64, strict=True)
    max_concurrency: int = Field(default=4, ge=1, le=8, strict=True)
    timeout_seconds: int = Field(default=30, ge=1, le=300, strict=True)
    max_attempts: int = Field(default=3, ge=1, le=5, strict=True)
    max_input_tokens: int = Field(default=8192, ge=256, le=32768, strict=True)
    batch_token_budget: int = Field(default=16384, ge=256, le=131072, strict=True)
    vector_text_version: Literal["question-v1"] = "question-v1"
    api_path: str = Field(default="/embeddings", max_length=128, strict=True)

    @model_validator(mode="after")
    def validate_token_budget(self) -> "QuestionEmbeddingParameters":
        if self.batch_token_budget < self.max_input_tokens:
            raise ValueError("batch_token_budget must be at least max_input_tokens")
        return self

    @field_validator("api_path")
    @classmethod
    def validate_api_path(cls, value: str) -> str:
        parsed = urlsplit(value)
        if (
            not value.startswith("/")
            or value.startswith("//")
            or parsed.scheme
            or parsed.netloc
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "api_path must be a relative path without query or fragment"
            )
        return value.rstrip("/") or "/"


class QuestionEmbeddingDraftCreate(_StrictSettingsModel):
    provider_id: uuid.UUID
    model_name: str = Field(
        default=EMBEDDING_MODEL,
        max_length=256,
        strict=True,
    )
    parameters: QuestionEmbeddingParameters = Field(
        default_factory=QuestionEmbeddingParameters
    )

    @field_validator("model_name")
    @classmethod
    def validate_model_name(cls, value: str) -> str:
        # 模型名不再锁定为单一常量；维度一致性由 binding 测试与向量长度校验兜底。
        return _strip_non_empty(value, field_name="model_name")



class QuestionSplitParameters(_StrictSettingsModel):
    """切题大模型调用参数；不含密钥，密钥始终来自服务商密文。"""

    temperature: float = Field(default=0.0, ge=0.0, le=2.0, strict=True)
    top_p: float = Field(default=1.0, gt=0.0, le=1.0, strict=True)
    max_output_tokens: int = Field(default=4096, ge=256, le=32768, strict=True)
    timeout_seconds: int = Field(default=120, ge=5, le=600, strict=True)
    max_attempts: int = Field(default=2, ge=1, le=5, strict=True)
    max_input_chars: int = Field(default=24000, ge=1000, le=200000, strict=True)
    response_format: Literal["json_object", "text"] = "json_object"
    prompt_version: Literal["split-v1"] = "split-v1"
    api_path: str = Field(default="/chat/completions", max_length=128, strict=True)

    @field_validator("api_path")
    @classmethod
    def validate_split_api_path(cls, value: str) -> str:
        parsed = urlsplit(value)
        if (
            not value.startswith("/")
            or value.startswith("//")
            or parsed.scheme
            or parsed.netloc
            or parsed.query
            or parsed.fragment
        ):
            raise ValueError(
                "api_path must be a relative path without query or fragment"
            )
        return value.rstrip("/") or "/"


class QuestionSplitDraftCreate(_StrictSettingsModel):
    provider_id: uuid.UUID
    model_name: str = Field(max_length=256, strict=True)
    parameters: QuestionSplitParameters = Field(
        default_factory=QuestionSplitParameters
    )

    @field_validator("model_name")
    @classmethod
    def validate_split_model_name(cls, value: str) -> str:
        return _strip_non_empty(value, field_name="model_name")


class ModelBindingTestRequest(_StrictSettingsModel):
    version: int = Field(ge=1, strict=True)


class ModelBindingResponse(_StrictSettingsModel):
    id: uuid.UUID
    purpose: str
    provider_id: uuid.UUID
    model_name: str
    parameters: QuestionEmbeddingParameters | QuestionSplitParameters
    config_version: int = Field(ge=1)
    status: str
    namespace_state: Literal["trusted", "quarantined"]
    enabled: bool
    created_at: datetime
    updated_at: datetime


class EmbeddingRebuildResponse(_StrictSettingsModel):
    id: uuid.UUID
    old_binding_id: uuid.UUID
    new_binding_id: uuid.UUID
    status: str
    total_count: int = Field(ge=0)
    processed_count: int = Field(ge=0)
    failed_count: int = Field(ge=0)
    progress: float = Field(ge=0, le=1)
    current_error: str | None
    cancel_requested: bool
    retry_count: int = Field(ge=0)
    started_at: datetime | None
    completed_at: datetime | None


class ModelBindingPurposeResponse(_StrictSettingsModel):
    purpose: str
    active: ModelBindingResponse | None
    ready: ModelBindingResponse | None
    draft: ModelBindingResponse | None
    versions: list[ModelBindingResponse]
    latest_rebuild: EmbeddingRebuildResponse | None
