"""模型服务中心新增 DTO；旧 settings schema 只做兼容转换。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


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
