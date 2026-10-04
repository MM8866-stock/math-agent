"""冻结明确选择的 LLM 导入任务配置，且永不把密钥写进任务状态。"""

from __future__ import annotations

import copy
import uuid
from dataclasses import dataclass
from typing import Literal, Mapping

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import ModelBinding, ModelBindingStatus, ModelProvider, ModelProviderRevision
from app.models.model_binding_fallback import ModelBindingFallback
from app.models.import_job import ImportJob
from app.models.model_purpose_control import ModelPurposeControl
from app.schemas.model_hub import (
    LLM_ANALYZER_PURPOSE,
    LLM_AUDITOR_OUTPUT_SCHEMA_VERSION,
    LLM_AUDITOR_PROMPT_VERSION,
    LLM_AUDITOR_PURPOSE,
    LlmAnalyzerParameters,
    LlmAuditorParameters,
)
from app.services.settings.binding_references import acquire_snapshot_reference
from app.services.settings.purpose_controls import check_admission, resolve_purpose
from app.utils.errors import BusinessError, ErrorCode


LLM_PURPOSES = frozenset({LLM_ANALYZER_PURPOSE, LLM_AUDITOR_PURPOSE})
LLM_SNAPSHOT_KEY = "llm_binding_snapshot"


def _uuid(value: object, field: str) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except (TypeError, ValueError):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, f"Invalid LLM snapshot {field}") from None


def _string(value: object, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise BusinessError(ErrorCode.VALIDATION_ERROR, f"Invalid LLM snapshot {field}")
    return value


def _integer(value: object, field: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, f"Invalid LLM snapshot {field}")
    return value


def _safe_parameters(value: object) -> dict[str, object]:
    if not isinstance(value, dict):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid LLM binding parameters")

    def reject_sensitive_keys(item: object) -> None:
        if isinstance(item, dict):
            for key, nested in item.items():
                if not isinstance(key, str):
                    raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid LLM binding parameters")
                lowered = key.lower()
                if any(
                    token in lowered
                    for token in (
                        "api_key",
                        "secret",
                        "ciphertext",
                        "password",
                        "url",
                        "endpoint",
                    )
                ):
                    raise BusinessError(ErrorCode.VALIDATION_ERROR, "LLM snapshot parameters contain sensitive data")
                reject_sensitive_keys(nested)
        elif isinstance(item, list):
            for nested in item:
                reject_sensitive_keys(nested)

    reject_sensitive_keys(value)
    return copy.deepcopy(value)


def _expected_versions(purpose: str) -> tuple[str, str]:
    if purpose == LLM_ANALYZER_PURPOSE:
        from app.llm.prompts import (
            MODEL_HUB_SPLIT_PROMPT_VERSION,
            SPLIT_OUTPUT_SCHEMA_VERSION,
        )

        return MODEL_HUB_SPLIT_PROMPT_VERSION, SPLIT_OUTPUT_SCHEMA_VERSION
    if purpose == LLM_AUDITOR_PURPOSE:
        return LLM_AUDITOR_PROMPT_VERSION, LLM_AUDITOR_OUTPUT_SCHEMA_VERSION
    raise BusinessError(ErrorCode.VALIDATION_ERROR, "Unsupported LLM purpose")


def _validated_parameters(
    purpose: str,
    value: object,
) -> dict[str, object]:
    parameters = _safe_parameters(value)
    expected_prompt, expected_schema = _expected_versions(purpose)
    prompt_version = parameters.pop("prompt_version", None)
    output_schema_version = parameters.pop("output_schema_version", None)
    if prompt_version != expected_prompt or output_schema_version != expected_schema:
        raise BusinessError(
            ErrorCode.MODEL_NOT_CONFIGURED,
            "LLM binding prompt or output schema is invalid",
        )
    model_type = (
        LlmAnalyzerParameters
        if purpose == LLM_ANALYZER_PURPOSE
        else LlmAuditorParameters
    )
    try:
        return model_type.model_validate(parameters).model_dump(mode="json")
    except ValidationError:
        raise BusinessError(
            ErrorCode.MODEL_NOT_CONFIGURED,
            "LLM binding parameters are invalid",
        ) from None


@dataclass(frozen=True)
class LegacyLlmSelection:
    """Explicit legacy selection; it is never durable task-snapshot state."""

    purpose: Literal["llm_analyzer", "llm_auditor"]
    mode: Literal["legacy"] = "legacy"


@dataclass(frozen=True)
class LlmFallbackSnapshot:
    """LLM 备用模型的冻结快照，用于阶段状态持久化。"""
    provider_revision_id: uuid.UUID
    provider_revision_version: int
    model: str
    parameters: dict[str, object]
    prompt_version: str
    output_schema_version: str

    def to_stage_state(self) -> dict[str, object]:
        """把备用模型快照序列化为可写入阶段状态的字典。"""
        return {
            "provider_revision_id": str(self.provider_revision_id),
            "provider_revision_version": self.provider_revision_version,
            "model": self.model,
            "parameters": copy.deepcopy(self.parameters),
            "prompt_version": self.prompt_version,
            "output_schema_version": self.output_schema_version,
        }

    @classmethod
    def from_stage_state(cls, state: Mapping[str, object]) -> "LlmFallbackSnapshot":
        """从阶段状态字典还原备用模型快照并做字段校验。"""
        return cls(
            provider_revision_id=_uuid(state.get("provider_revision_id"), "fallback.provider_revision_id"),
            provider_revision_version=_integer(state.get("provider_revision_version"), "fallback.provider_revision_version"),
            model=_string(state.get("model"), "fallback.model"),
            parameters=_safe_parameters(state.get("parameters")),
            prompt_version=_string(state.get("prompt_version"), "fallback.prompt_version"),
            output_schema_version=_string(state.get("output_schema_version"), "fallback.output_schema_version"),
        )


@dataclass(frozen=True)
class LlmBindingSnapshot:
    """A durable execution selection.  Provider URLs and credentials stay in DB only."""

    purpose: Literal["llm_analyzer", "llm_auditor"]
    binding_id: uuid.UUID
    config_version: int
    provider_revision_id: uuid.UUID
    provider_revision_version: int
    model: str
    parameters: dict[str, object]
    prompt_version: str
    output_schema_version: str
    fallback: LlmFallbackSnapshot | None = None

    @classmethod
    def from_models(
        cls,
        binding: ModelBinding,
        provider_revision: ModelProviderRevision,
        fallback: ModelBindingFallback | None = None,
        fallback_revision: ModelProviderRevision | None = None,
    ) -> "LlmBindingSnapshot":
        """由绑定与提供方版本记录构建 LLM 快照，校验用途、启用状态与备用配置。"""
        if binding.purpose not in LLM_PURPOSES:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "Binding is not an LLM binding")
        if binding.status is not ModelBindingStatus.active or not binding.is_enabled:
            raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "LLM binding is not active")
        if (
            provider_revision.provider_id != binding.provider_id
            or provider_revision.id != binding.provider_revision_id
        ):
            raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "LLM provider revision is unavailable")
        parameters = _validated_parameters(binding.purpose, binding.parameters)
        prompt_version, output_schema_version = _expected_versions(binding.purpose)
        snapshot_fallback = None
        if fallback is not None:
            if (
                binding.purpose != LLM_ANALYZER_PURPOSE
                or fallback_revision is None
                or fallback_revision.id != fallback.provider_revision_id
            ):
                raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "LLM fallback is invalid")
            try:
                fallback_parameters = LlmAnalyzerParameters.model_validate(
                    _safe_parameters(fallback.parameters)
                ).model_dump(mode="json")
            except ValidationError:
                raise BusinessError(
                    ErrorCode.MODEL_NOT_CONFIGURED,
                    "LLM fallback parameters are invalid",
                ) from None
            expected_prompt, expected_schema = _expected_versions(
                LLM_ANALYZER_PURPOSE
            )
            if (
                fallback.prompt_version != expected_prompt
                or fallback.output_schema_version != expected_schema
            ):
                raise BusinessError(
                    ErrorCode.MODEL_NOT_CONFIGURED,
                    "LLM fallback prompt or output schema is invalid",
                )
            snapshot_fallback = LlmFallbackSnapshot(
                provider_revision_id=fallback.provider_revision_id,
                provider_revision_version=fallback_revision.provider_version,
                model=_string(fallback.model_name, "fallback.model"),
                parameters=fallback_parameters,
                prompt_version=fallback.prompt_version,
                output_schema_version=fallback.output_schema_version,
            )
        return cls(
            purpose=binding.purpose,
            binding_id=binding.id,
            config_version=_integer(binding.config_version, "config_version"),
            provider_revision_id=provider_revision.id,
            provider_revision_version=_integer(
                provider_revision.provider_version, "provider_revision_version"
            ),
            model=_string(binding.model_name, "model"),
            parameters=parameters,
            prompt_version=prompt_version,
            output_schema_version=output_schema_version,
            fallback=snapshot_fallback,
        )

    def to_stage_state(self) -> dict[str, object]:
        """把 LLM 快照（含备用模型）序列化为阶段状态字典。"""
        state: dict[str, object] = {
            "purpose": self.purpose,
            "binding_id": str(self.binding_id),
            "config_version": self.config_version,
            "provider_revision_id": str(self.provider_revision_id),
            "provider_revision_version": self.provider_revision_version,
            "model": self.model,
            "parameters": copy.deepcopy(self.parameters),
            "prompt_version": self.prompt_version,
            "output_schema_version": self.output_schema_version,
        }
        if self.fallback is not None:
            state["fallback"] = self.fallback.to_stage_state()
        return state

    @classmethod
    def from_stage_state(cls, state: Mapping[str, object]) -> "LlmBindingSnapshot":
        """从阶段状态字典还原 LLM 快照，并校验用途与备用模型配置。"""
        purpose = state.get("purpose")
        if purpose not in LLM_PURPOSES:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid LLM snapshot purpose")
        fallback_state = state.get("fallback")
        if fallback_state is not None and not isinstance(fallback_state, Mapping):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid LLM snapshot fallback")
        fallback = _fallback_from_stage_state(purpose, fallback_state)
        return cls(
            purpose=purpose,
            binding_id=_uuid(state.get("binding_id"), "binding_id"),
            config_version=_integer(state.get("config_version"), "config_version"),
            provider_revision_id=_uuid(state.get("provider_revision_id"), "provider_revision_id"),
            provider_revision_version=_integer(
                state.get("provider_revision_version"), "provider_revision_version"
            ),
            model=_string(state.get("model"), "model"),
            parameters=_parameters_from_stage_state(purpose, state),
            prompt_version=_stage_prompt_version(purpose, state),
            output_schema_version=_stage_output_schema_version(purpose, state),
            fallback=fallback,
        )


def _parameters_from_stage_state(
    purpose: Literal["llm_analyzer", "llm_auditor"],
    state: Mapping[str, object],
) -> dict[str, object]:
    prompt_version, output_schema_version = _expected_versions(purpose)
    parameters = _safe_parameters(state.get("parameters"))
    parameters["prompt_version"] = prompt_version
    parameters["output_schema_version"] = output_schema_version
    return _validated_parameters(purpose, parameters)


def _fallback_from_stage_state(
    purpose: Literal["llm_analyzer", "llm_auditor"],
    state: Mapping[str, object] | None,
) -> LlmFallbackSnapshot | None:
    if state is None:
        return None
    if purpose != LLM_ANALYZER_PURPOSE:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Auditor snapshot cannot have fallback")
    fallback = LlmFallbackSnapshot.from_stage_state(state)
    expected_prompt, expected_schema = _expected_versions(LLM_ANALYZER_PURPOSE)
    if (
        fallback.prompt_version != expected_prompt
        or fallback.output_schema_version != expected_schema
    ):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid LLM fallback contract")
    try:
        parameters = LlmAnalyzerParameters.model_validate(fallback.parameters).model_dump(
            mode="json"
        )
    except ValidationError:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Invalid LLM fallback parameters",
        ) from None
    return LlmFallbackSnapshot(
        provider_revision_id=fallback.provider_revision_id,
        provider_revision_version=fallback.provider_revision_version,
        model=fallback.model,
        parameters=parameters,
        prompt_version=fallback.prompt_version,
        output_schema_version=fallback.output_schema_version,
    )


def _stage_prompt_version(
    purpose: Literal["llm_analyzer", "llm_auditor"],
    state: Mapping[str, object],
) -> str:
    expected, _schema = _expected_versions(purpose)
    if _string(state.get("prompt_version"), "prompt_version") != expected:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid LLM snapshot prompt_version")
    return expected


def _stage_output_schema_version(
    purpose: Literal["llm_analyzer", "llm_auditor"],
    state: Mapping[str, object],
) -> str:
    _prompt, expected = _expected_versions(purpose)
    if _string(state.get("output_schema_version"), "output_schema_version") != expected:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Invalid LLM snapshot output_schema_version",
        )
    return expected


def _select_active_llm_snapshot(
    db: Session,
    purpose: str,
) -> LlmBindingSnapshot | LegacyLlmSelection:
    if purpose not in LLM_PURPOSES:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Unsupported LLM purpose")
    selection = resolve_purpose(db, purpose)
    if selection.mode == "legacy":
        # A legacy environment configuration has no immutable provider revision or
        # A2 reference, so it must never become a persistent task snapshot.
        return LegacyLlmSelection(purpose=purpose)
    if selection.mode != "managed":
        raise BusinessError(ErrorCode.CONFIG_DISABLED, "LLM purpose is disabled")
    control = db.scalar(
        select(ModelPurposeControl)
        .where(ModelPurposeControl.purpose == purpose)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if control is None:
        raise BusinessError(ErrorCode.CONFIG_UNAVAILABLE, "Model purpose control is missing")
    check_admission(db, selection)
    binding = db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == selection.binding_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if binding is None:
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "Managed LLM binding is unavailable")
    provider = db.scalar(
        select(ModelProvider)
        .where(ModelProvider.id == binding.provider_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    revision = db.get(ModelProviderRevision, binding.provider_revision_id, populate_existing=True)
    if (
        provider is None
        or not provider.is_enabled
        or revision is None
        or revision.revoked_at is not None
    ):
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "Managed LLM provider is unavailable")
    fallback = db.scalar(
        select(ModelBindingFallback)
        .where(ModelBindingFallback.binding_id == binding.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    fallback_revision = (
        db.get(ModelProviderRevision, fallback.provider_revision_id, populate_existing=True)
        if fallback is not None
        else None
    )
    fallback_provider = (
        db.get(ModelProvider, fallback_revision.provider_id, populate_existing=True)
        if fallback_revision is not None
        else None
    )
    if fallback is not None and (
        fallback_revision is None
        or fallback_provider is None
        or not fallback_provider.is_enabled
        or fallback_revision.revoked_at is not None
    ):
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "Managed LLM fallback is unavailable")
    return LlmBindingSnapshot.from_models(binding, revision, fallback, fallback_revision)


def select_llm_snapshot(
    db: Session,
    purpose: str,
) -> LlmBindingSnapshot | LegacyLlmSelection:
    """Resolve either a managed immutable binding or the explicit legacy mode."""

    return _select_active_llm_snapshot(db, purpose)


def _explicitly_requires_llm(inputs: Mapping[str, object], purpose: str) -> bool:
    split_config = inputs.get("split_config")
    if purpose == LLM_ANALYZER_PURPOSE:
        if inputs.get("split_strategy") == "llm":
            return True
        if isinstance(split_config, Mapping) and split_config.get("strategy") == "llm":
            return True
    requested = inputs.get("llm_task_purposes")
    return isinstance(requested, list) and purpose in requested


def _saved_snapshot_for_purpose(
    value: object,
    *,
    purpose: str,
) -> LlmBindingSnapshot:
    if not isinstance(value, Mapping):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid saved LLM snapshot")
    snapshot = LlmBindingSnapshot.from_stage_state(value)
    if snapshot.purpose != purpose:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Saved LLM snapshot purpose does not match the requested task purpose",
        )
    return snapshot


def freeze_llm_snapshot(
    db: Session,
    job_id: uuid.UUID,
    purpose: str,
) -> LlmBindingSnapshot:
    """Atomically persist an explicit task's snapshot and its A2 reference.

    This function intentionally neither commits nor accepts a free-form provider
    configuration.  The caller's surrounding job-creation transaction owns both
    the new job and the reference.
    """

    job = db.get(ImportJob, job_id, populate_existing=True)
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    inputs = dict(job.stage_inputs or {})
    existing = inputs.get(LLM_SNAPSHOT_KEY)
    if existing is not None:
        return _saved_snapshot_for_purpose(existing, purpose=purpose)
    if not _explicitly_requires_llm(inputs, purpose):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "LLM snapshot requires an explicit LLM task")
    snapshot = _select_active_llm_snapshot(db, purpose)
    if isinstance(snapshot, LegacyLlmSelection):
        raise BusinessError(
            ErrorCode.MODEL_NOT_CONFIGURED,
            "Managed LLM binding is required for a persistent task snapshot",
        )
    job = db.get(ImportJob, job_id, with_for_update=True, populate_existing=True)
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    inputs = dict(job.stage_inputs or {})
    existing = inputs.get(LLM_SNAPSHOT_KEY)
    if existing is not None:
        return _saved_snapshot_for_purpose(existing, purpose=purpose)
    if not _explicitly_requires_llm(inputs, purpose):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "LLM snapshot requires an explicit LLM task")
    inputs[LLM_SNAPSHOT_KEY] = snapshot.to_stage_state()
    job.stage_inputs = inputs
    db.flush()
    acquire_snapshot_reference(
        db,
        snapshot=snapshot.to_stage_state(),
        owner_type="import_job",
        owner_id=job.id,
    )
    return snapshot
