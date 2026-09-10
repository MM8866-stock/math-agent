"""模型服务中心新增 DTO；旧 settings schema 只做兼容转换。"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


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
