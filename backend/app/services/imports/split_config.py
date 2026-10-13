"""Explicit split authorization and secret-free, immutable task/batch selection."""

from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal, Mapping

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select

from app.api.dependencies import Identity, UserRole
from app.config import settings
from app.models import ImportBatch, ModelBinding, ModelProvider, ModelProviderRevision, ModelPurposeControl
from app.models.model_binding_fallback import ModelBindingFallback
from app.schemas.imports import SplitSelectionRequest
from app.services.imports.llm_snapshot import LlmBindingSnapshot, select_llm_snapshot
from app.services.settings.binding_references import acquire_snapshot_reference, lock_snapshot_scopes
from app.services.settings.llm_bindings import require_matching_llm_binding_test
from app.services.settings.purpose_controls import check_snapshot_admission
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

    def to_inputs(self) -> dict:
        """把切题配置与 LLM 快照组装为任务 stage_inputs。"""
        state = {"split_config": self.to_state()}
        if self.llm_snapshot:
            state["llm_binding_snapshot"] = self.llm_snapshot.to_stage_state()
        return state


def _unavailable() -> BusinessError:
    return BusinessError(ErrorCode.LLM_SPLIT_UNAVAILABLE,
        "Managed production split configuration is unavailable", details={"retryable": False})


def validate_split_request(request: SplitSelectionRequest, identity: Identity) -> None:
    """校验切题选择请求：规则策略不得授权 LLM，LLM 策略要求管理员与成本确认。"""
    if request.split_strategy == "rule":
        if request.llm_cost_acknowledged or request.expected_analyzer_generation is not None:
            raise BusinessError(ErrorCode.SPLIT_NOT_ALLOWED, "Rule selection cannot authorize an LLM")
        return
    if identity.role is not UserRole.admin:
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "Only administrators may authorize LLM splitting")
    if not request.llm_cost_acknowledged or request.expected_analyzer_generation is None:
        raise BusinessError(ErrorCode.SPLIT_NOT_ALLOWED, "LLM selection requires cost confirmation and generation")


def _frozen_limits(snapshot: LlmBindingSnapshot) -> SplitLimits:
    parameters = [snapshot.parameters]
    if snapshot.fallback:
        parameters.append(snapshot.fallback.parameters)
    return SplitLimits(
        output_tokens=int(snapshot.parameters["max_tokens"]),
        window_deadline_ms=min(60_000, *(int(p["timeout_seconds"]) * 1000 for p in parameters)),
        job_units=settings.LLM_SPLIT_JOB_UNITS, batch_units=settings.LLM_SPLIT_BATCH_UNITS,
        actor_daily_units=settings.LLM_SPLIT_ACTOR_DAILY_UNITS,
        global_daily_units=settings.LLM_SPLIT_GLOBAL_DAILY_UNITS,
        job_runtime_ms=settings.LLM_SPLIT_JOB_RUNTIME_MS,
    )


async def resolve_split_config(db, request: SplitSelectionRequest, identity: Identity) -> SplitConfig:
    """校验请求后解析切题配置，LLM 策略需锁定快照并核对分析器代次。"""
    validate_split_request(request, identity)
    if request.split_strategy == "rule":
        return SplitConfig()
    if not settings.LLM_IMPORT_SPLIT_ENABLED:
        raise _unavailable()

    def resolve(session):
        lock_snapshot_scopes(session, [], extra_purposes=["llm_analyzer"])
        control = session.get(ModelPurposeControl, "llm_analyzer", populate_existing=True)
        if control is None or control.mode != "managed" or control.active_binding_id is None:
            raise _unavailable()
        if control.generation != request.expected_analyzer_generation:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "Analyzer generation changed")
        try:
            snapshot = select_llm_snapshot(session, "llm_analyzer")
            if not isinstance(snapshot, LlmBindingSnapshot):
                raise _unavailable()
            binding = session.get(ModelBinding, snapshot.binding_id)
            fallback = session.scalar(select(ModelBindingFallback).where(ModelBindingFallback.binding_id == snapshot.binding_id))
            require_matching_llm_binding_test(session, binding, fallback)
        except BusinessError as error:
            if error.code is ErrorCode.CONFIG_UNAVAILABLE:
                raise
            raise _unavailable() from None
        return SplitConfig(strategy="llm", llm_snapshot=snapshot, limits=_frozen_limits(snapshot),
                           authorized_by=identity.user_id, authorized_at=datetime.now(timezone.utc))

    return await db.run_sync(resolve)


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


async def register_split_reference(db, owner, config: SplitConfig, *, owner_type="import_job") -> None:
    """为 LLM 切题快照登记引用，避免配置在使用期间被清理。"""
    if config.llm_snapshot:
        await db.run_sync(lambda session: acquire_snapshot_reference(session,
            snapshot=config.llm_snapshot.to_stage_state(), owner_type=owner_type, owner_id=owner.id))


async def batch_split_config(db, batch_id: uuid.UUID) -> SplitConfig:
    """读取批次保存的输入并还原其切题配置。"""
    batch = await db.get(ImportBatch, batch_id)
    if batch is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import batch not found")
    return restore_split_config(batch.input_payload or {})


async def check_saved_split_admission(db, config: SplitConfig) -> None:
    """检查已保存的 LLM 切题快照准入状态与备用提供方是否仍可用。"""
    snapshot = config.llm_snapshot
    if snapshot is None:
        return
    await db.run_sync(lambda session: check_snapshot_admission(session,
        purpose="llm_analyzer", binding_id=snapshot.binding_id, provider_revision_id=snapshot.provider_revision_id))
    if snapshot.fallback:
        revision = await db.get(ModelProviderRevision, snapshot.fallback.provider_revision_id, populate_existing=True)
        provider = await db.get(ModelProvider, revision.provider_id, populate_existing=True) if revision else None
        if revision is None or revision.revoked_at is not None or provider is None or not provider.is_enabled:
            raise _unavailable()


def split_summary(inputs: Mapping[str, object], outputs: Mapping[str, object] | None = None) -> dict:
    """汇总切题策略、模型、配置版本与用量，供任务详情展示。"""
    config = restore_split_config(inputs)
    summary = {"split_strategy": config.strategy, "split_model": None,
               "split_config_version": None, "split_usage": None}
    if config.llm_snapshot and config.limits:
        summary.update(split_model=config.llm_snapshot.model, split_config_version=config.llm_snapshot.config_version,
            split_usage={"validated_windows": 0, "total_windows": 0, "consumed_units": 0,
                         "limit_units": config.limits.job_units, "runtime_ms": 0,
                         "runtime_limit_ms": config.limits.job_runtime_ms, "fallback_used": False})
        # B7 stores only these bounded metadata fields; never expose the full
        # stage inputs or a free-form model response through the summary.
        for key, value in ((outputs or {}).get("split_usage") or {}).items():
            if key in summary["split_usage"] and type(value) in {int, bool}:
                summary["split_usage"][key] = value
    return summary


async def split_options(db, identity: Identity) -> dict:
    """返回可选的切题策略（管理员才看到 LLM 选项）及分析器与配额信息。"""
    result = {"default_strategy": "rule", "strategies": [{"value": "rule", "available": True, "reason_code": None}],
              "analyzer": None, "limits": None}
    if identity.role is not UserRole.admin:
        return result
    option = {"value": "llm", "available": False, "reason_code": "LLM_SPLIT_UNAVAILABLE"}
    result["strategies"].append(option)
    control = await db.get(ModelPurposeControl, "llm_analyzer", populate_existing=True)
    try:
        config = await resolve_split_config(db, SplitSelectionRequest(split_strategy="llm",
            llm_cost_acknowledged=True, expected_analyzer_generation=control.generation if control else 0), identity)
    except BusinessError as error:
        if error.code is ErrorCode.CONFIG_UNAVAILABLE:
            raise
        return result
    snapshot = config.llm_snapshot
    binding = await db.get(ModelBinding, snapshot.binding_id)
    provider = await db.get(ModelProvider, binding.provider_id)
    fallback_revision = await db.get(ModelProviderRevision, snapshot.fallback.provider_revision_id) if snapshot.fallback else None
    fallback_provider = await db.get(ModelProvider, fallback_revision.provider_id) if fallback_revision else None
    option.update(available=True, reason_code=None)
    result["analyzer"] = {"model_name": snapshot.model, "config_version": snapshot.config_version,
        "generation": control.generation, "provider_name": provider.display_name,
        "fallback_provider_name": fallback_provider.display_name if fallback_provider else None,
        "fallback_model_name": snapshot.fallback.model if snapshot.fallback else None}
    result["limits"] = copy.deepcopy(config.limits.model_dump())
    return result
