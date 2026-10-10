"""脱敏执行配置与只读重处理预览的跨端合同。"""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class ExecutionConfigValue(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    key: str
    label: str
    value: str
    source: str


class ExecutionConfigSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    config_schema: Literal["execution-config-v1"] = Field(alias="schema")
    complete: bool
    source: Literal["recorded", "legacy"]
    values: list[ExecutionConfigValue]
    warnings: list[str]


class ReprocessConfigPreview(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    original: ExecutionConfigSummary
    current: ExecutionConfigSummary | None
    current_error: str | None
    can_inherit: bool
    inherit_reason: str | None
