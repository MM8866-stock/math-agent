"""Read and serialize frozen split configuration."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from typing import Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.services.imports.llm_snapshot import LlmBindingSnapshot
from app.utils.errors import BusinessError, ErrorCode


class SplitLimits(BaseModel):
    """切题阶段的各类配额上限（token、窗口、题数、尝试次数与运行时长）。"""
    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)

    input_tokens: int = Field(default=8192, ge=1, le=8192)
    # 历史状态兼容字段；真实请求不以此裁限输出。
    output_tokens: int = Field(default=4096, ge=1, le=1_000_000)
    core_tokens: int = Field(default=5000, ge=1, le=5000)
    context_tokens: int = Field(default=1000, ge=0, le=1000)
    max_windows: int = Field(default=20, ge=1, le=20)
    max_questions: int = Field(default=500, ge=1, le=500)
    max_attempts: int = Field(default=3, ge=1, le=3)
    boundary_replans: int = Field(default=1, ge=0, le=1)
    window_deadline_ms: int = Field(default=60_000, ge=1, le=60_000)
    job_runtime_ms: int = Field(default=900_000, ge=1, le=900_000)
    job_units: int = Field(default=100_000, ge=1, le=100_000)
    batch_units: int = Field(default=300_000, ge=1, le=300_000)
    actor_daily_units: int = Field(default=500_000, ge=1, le=500_000)
    global_daily_units: int = Field(default=2_000_000, ge=1, le=2_000_000)


@dataclass(frozen=True)
class SplitConfig:
    """一次导入的切题配置：规则或 LLM 策略、快照、配额与授权信息。"""
    strategy: Literal["rule", "llm"] = "rule"
    llm_snapshot: LlmBindingSnapshot | None = None
    limits: SplitLimits | None = None
    authorized_by: uuid.UUID | None = None
    authorized_at: datetime | None = None
    source_unit_version: str = "source-unit-v1"
    chunker_version: str = "split-window-v1"

    def to_state(self) -> dict:
        """把切题配置序列化为任务状态字典，LLM 策略缺少授权信息时报错。"""
        if self.strategy == "rule":
            return {"strategy": "rule"}
        if not self.llm_snapshot or not self.limits or not self.authorized_by or not self.authorized_at:
            raise _unavailable()
        return {"strategy": "llm", "llm_snapshot": self.llm_snapshot.to_stage_state(),
                "source_unit_version": self.source_unit_version, "chunker_version": self.chunker_version,
                "limits": self.limits.model_dump(), "authorized_by": str(self.authorized_by),
                "authorized_at": self.authorized_at.isoformat()}


def _unavailable() -> BusinessError:
    return BusinessError(ErrorCode.LLM_SPLIT_UNAVAILABLE,
        "Managed production split configuration is unavailable", details={"retryable": False})


def restore_split_config(inputs: Mapping[str, object]) -> SplitConfig:
    """从任务输入还原切题配置，字段不合法时抛配置不可用。"""
    raw = inputs.get("split_config")
    if raw is None and inputs.get("split_strategy") != "llm":
        return SplitConfig()
    if raw == {"strategy": "rule"}:
        return SplitConfig()
    try:
        if not isinstance(raw, dict) or raw.get("strategy") != "llm":
            raise ValueError
        if set(raw) != {"strategy", "llm_snapshot", "limits", "authorized_by", "authorized_at", "source_unit_version", "chunker_version"}:
            raise ValueError
        if raw["source_unit_version"] != "source-unit-v1" or raw["chunker_version"] != "split-window-v1":
            raise ValueError
        snapshot = LlmBindingSnapshot.from_stage_state(raw["llm_snapshot"])
        if snapshot.purpose != "llm_analyzer" or inputs.get("llm_binding_snapshot") != raw["llm_snapshot"]:
            raise ValueError
        authorized_at = datetime.fromisoformat(raw["authorized_at"])
        if authorized_at.tzinfo is None:
            raise ValueError
        return SplitConfig(strategy="llm", llm_snapshot=snapshot, limits=SplitLimits.model_validate(raw["limits"]),
                           authorized_by=uuid.UUID(raw["authorized_by"]), authorized_at=authorized_at)
    except (ValueError, TypeError, KeyError, AttributeError, ValidationError, BusinessError):
        raise _unavailable() from None
