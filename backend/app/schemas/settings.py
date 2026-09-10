"""系统设置接口的数据契约。"""

import math
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal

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
from app.clients.provider_targets import (
    get_deployment_target,
    normalize_public_url,
    target_reference,
    validate_credential,
    validate_operation_path,
)
from app.utils.errors import BusinessError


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
    return normalize_public_url(_strip_non_empty(value, field_name="api_url"))


def _normalize_api_key(value: str) -> str:
    normalized = value.strip()
    if len(normalized) < 8:
        raise ValueError("api_key must contain at least 8 characters")
    return normalized


class ModelProviderCreate(_StrictSettingsModel):
    name: str = Field(max_length=128, strict=True)
    provider_type: str = Field(max_length=64, strict=True)
    api_url: str | None = Field(default=None, max_length=2048, strict=True)
    target_id: str | None = Field(default=None, max_length=64, strict=True)
    api_key: str = Field(default="", max_length=4096, strict=True, repr=False)
    enabled: bool = True

    @field_validator("name", "provider_type")
    @classmethod
    def validate_non_empty_strings(cls, value: str, info):
        return _strip_non_empty(value, field_name=info.field_name)

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, value: str) -> str:
        return _normalize_api_key(value) if value.strip() else ""

    @field_validator("api_url")
    @classmethod
    def validate_api_url(cls, value: str | None) -> str | None:
        return None if value is None else _normalize_api_url(value)

    @model_validator(mode="after")
    def validate_connection(self):
        if (self.api_url is None) == (self.target_id is None):
            raise ValueError("provide exactly one of api_url or target_id")
        try:
            if self.target_id is not None:
                get_deployment_target(self.target_id)
            validate_credential(self.connection_reference, self.api_key)
        except BusinessError:
            raise ValueError("provider target or credential is not allowed") from None
        return self

    @property
    def connection_reference(self) -> str:
        return target_reference(self.target_id) if self.target_id is not None else self.api_url


class ModelProviderUpdate(_StrictSettingsModel):
    version: int = Field(ge=1, strict=True)
    name: str | None = Field(default=None, max_length=128, strict=True)
    api_url: str | None = Field(default=None, max_length=2048, strict=True)
    target_id: str | None = Field(default=None, max_length=64, strict=True)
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
        if self.api_url is not None and self.target_id is not None:
            raise ValueError("api_url and target_id are mutually exclusive")
        if self.target_id is not None:
            try:
                get_deployment_target(self.target_id)
            except BusinessError:
                raise ValueError("deployment target is not allowed") from None
        if self.replace_api_key:
            if self.api_key is None:
                raise ValueError("api_key must be non-empty when replacing the key")
            if not self.confirm_replace_api_key:
                raise ValueError("confirm_replace_api_key must be true")
        elif self.api_key is not None:
            raise ValueError("api_key requires replace_api_key=true")
        elif self.confirm_replace_api_key:
            raise ValueError("confirm_replace_api_key requires replace_api_key=true")
        if self.name is None and self.api_url is None and self.target_id is None and not self.replace_api_key:
            raise ValueError("at least one provider field must be changed")
        return self


class ModelProviderVersionRequest(_StrictSettingsModel):
    version: int = Field(ge=1, strict=True)


class ModelProviderResponse(_StrictSettingsModel):
    id: uuid.UUID
    name: str
    provider_type: str
    api_url: str | None
    target_id: str | None = None
    enabled: bool
    has_api_key: bool
    key_mask: str
    connection_status: str | None
    last_connection_tested_at: datetime | None
    version: int
    created_at: datetime
    updated_at: datetime


class ModelProviderTestResponse(_StrictSettingsModel):
    status: str
    latency_ms: int = Field(ge=0)
    tested_at: datetime
    version: int = Field(ge=1)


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
        return validate_operation_path("embedding", value)


class QuestionEmbeddingDraftCreate(_StrictSettingsModel):
    provider_id: uuid.UUID
    model_name: Literal[EMBEDDING_MODEL] = Field(
        default=EMBEDDING_MODEL,
    )
    parameters: QuestionEmbeddingParameters = Field(
        default_factory=QuestionEmbeddingParameters
    )


class ModelBindingTestRequest(_StrictSettingsModel):
    version: int = Field(ge=1, strict=True)


class ModelBindingResponse(_StrictSettingsModel):
    id: uuid.UUID
    purpose: str
    provider_id: uuid.UUID
    provider_revision_id: uuid.UUID
    model_name: str
    parameters: QuestionEmbeddingParameters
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
    mode: Literal["legacy", "managed", "disabled"]
    generation: int = Field(ge=0)
    active: ModelBindingResponse | None
    ready: ModelBindingResponse | None
    draft: ModelBindingResponse | None
    versions: list[ModelBindingResponse]
    latest_rebuild: EmbeddingRebuildResponse | None
