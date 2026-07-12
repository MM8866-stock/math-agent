"""系统设置接口的数据契约。"""

import math
import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated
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
    return normalized


def _normalize_api_key(value: str) -> str:
    normalized = value.strip()
    if len(normalized) < 8:
        raise ValueError("api_key must contain at least 8 characters")
    return normalized


class ModelProviderCreate(_StrictSettingsModel):
    name: str = Field(max_length=128, strict=True)
    provider_type: str = Field(max_length=64, strict=True)
    api_url: str = Field(max_length=2048, strict=True)
    api_key: str = Field(min_length=8, max_length=4096, strict=True)
    enabled: bool = True

    @field_validator("name", "provider_type")
    @classmethod
    def validate_non_empty_strings(cls, value: str, info):
        return _strip_non_empty(value, field_name=info.field_name)

    @field_validator("api_key")
    @classmethod
    def validate_api_key(cls, value: str) -> str:
        return _normalize_api_key(value)

    @field_validator("api_url")
    @classmethod
    def validate_api_url(cls, value: str) -> str:
        return _normalize_api_url(value)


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
    status: str
    latency_ms: int = Field(ge=0)
    tested_at: datetime
    version: int = Field(ge=1)
