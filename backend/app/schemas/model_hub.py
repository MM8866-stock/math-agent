"""服务商只读预设与独立切题任务的冻结参数。"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictFloat, StrictInt

LLM_ANALYZER_PURPOSE = "llm_analyzer"
LLM_AUDITOR_PURPOSE = "llm_auditor"
LLM_AUDITOR_PROMPT_VERSION = "model-hub-audit-v1"
LLM_AUDITOR_OUTPUT_SCHEMA_VERSION = "audit-v1"


class _StrictModelHubModel(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class LlmJsonObjectResponseFormat(_StrictModelHubModel):
    """The only response-format adapter B1 can prove without provider shims."""

    type: Literal["json_object"] = "json_object"


class _LlmParametersBase(_StrictModelHubModel):
    """Strict, immutable model parameters shared by managed LLM roles."""

    schema_version: Literal[1] = 1
    temperature: StrictFloat = Field(default=0.1, ge=0, le=2)
    # 旧绑定字段仅用于读取兼容；生产调用使用服务商模型当前 max_output_tokens。
    max_tokens: StrictInt = Field(default=4096, ge=1, le=1_000_000)
    timeout_seconds: StrictInt = Field(default=30, ge=5, le=120)
    response_format: LlmJsonObjectResponseFormat = Field(
        default_factory=LlmJsonObjectResponseFormat
    )


class LlmAnalyzerParameters(_LlmParametersBase):
    """Parameters accepted for the production splitting analyzer role."""


class LlmAuditorParameters(_LlmParametersBase):
    """Independent auditor parameters; a fallback is intentionally not allowed."""


class ModelProviderPresetDto(_StrictModelHubModel):
    """纯配置模板；不表示模型可用性，不包含内网地址或任何凭据。"""

    id: str
    display_name: str
    provider_type: str
    api_url: str | None = None
    target_id: str | None = None
    auth_mode: Literal["bearer", "none"] = "bearer"
    allowed_operations: list[Literal["models", "embedding", "chat"]]
