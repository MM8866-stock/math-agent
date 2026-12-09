"""用途控制、CAS 启用与显式配置来源。"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.api.dependencies import Identity, UserRole
from app.models.audit_event import AuditEvent
from app.models.model_binding import ModelBinding, ModelBindingStatus
from app.models.model_provider import ModelProvider
from app.models.model_provider_revision import ModelProviderRevision
from app.models.model_purpose_control import ModelPurposeControl
from app.models.model_purpose_operation import ModelPurposeOperation
from app.utils.errors import BusinessError, ErrorCode

_ACTIVATE_OPERATION = "activate"


@dataclass(frozen=True)
class PurposeSelection:
    """一次用途选择：用途、模式、代次与绑定信息。"""
    purpose: str
    mode: str
    generation: int
    binding_id: uuid.UUID | None
    provider_revision_id: uuid.UUID | None


def binding_config_hash(binding: ModelBinding) -> str:
    """计算绑定关键配置的哈希，用于校验测试是否针对当前配置。"""
    payload = {
        "binding_id": str(binding.id), "purpose": binding.purpose,
        "config_version": binding.config_version,
        "provider_revision_id": str(binding.provider_revision_id),
        "model_name": binding.model_name, "parameters": binding.parameters,
        "embedding_version": binding.embedding_version,
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def require_matching_binding_test(db: Session, binding: ModelBinding) -> None:
    """要求绑定存在针对当前配置的成功测试记录，否则抛版本冲突。"""
    evidence = db.scalar(
        select(AuditEvent.evidence).where(
            AuditEvent.entity_type == "model_binding",
            AuditEvent.entity_id == binding.id,
            AuditEvent.action == "model_binding.test_succeeded",
        ).order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc()).limit(1)
    )
    if not evidence or evidence.get("config_hash") != binding_config_hash(binding):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Binding requires a successful test of its current revision and configuration")


def _request_hash(
    binding_id: uuid.UUID,
    expected_generation: int,
    expected_active_binding_id: uuid.UUID | None,
    expected_config_version: int | None = None,
) -> str:
    payload: dict[str, object] = {
        "binding_id": str(binding_id),
        "expected_generation": expected_generation,
        "expected_active_binding_id": (
            None if expected_active_binding_id is None else str(expected_active_binding_id)
        ),
    }
    # Preserve replay compatibility for operations created before LLM bindings
    # added an explicit config-version compare; LLM CAS requests always provide
    # the field and therefore receive a stronger request identity.
    if expected_config_version is not None:
        payload["expected_config_version"] = expected_config_version
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def _load_control_or_unavailable(db: Session, purpose: str) -> ModelPurposeControl:
    try:
        control = db.scalar(
            select(ModelPurposeControl).where(ModelPurposeControl.purpose == purpose)
            .execution_options(populate_existing=True)
        )
    except (SQLAlchemyError, OSError) as exc:
        raise BusinessError(
            ErrorCode.CONFIG_UNAVAILABLE,
            "Model purpose configuration is unavailable",
        ) from exc
    if control is None:
        raise BusinessError(
            ErrorCode.CONFIG_UNAVAILABLE,
            "Model purpose control is missing",
        )
    return control


def resolve_purpose(db: Session, purpose: str) -> PurposeSelection:
    """按控制记录解析用途选择，禁用或托管绑定无效时抛错。"""
    control = _load_control_or_unavailable(db, purpose)
    if control.mode == "disabled":
        raise BusinessError(ErrorCode.CONFIG_DISABLED, "Model purpose is disabled")
    if control.mode == "managed":
        if control.active_binding_id is None:
            raise BusinessError(
                ErrorCode.CONFIG_UNAVAILABLE,
                "Managed purpose has no active binding",
            )
        binding = db.get(ModelBinding, control.active_binding_id)
        if binding is None or binding.status is not ModelBindingStatus.active:
            raise BusinessError(
                ErrorCode.CONFIG_UNAVAILABLE,
                "Managed purpose pointer is invalid",
            )
        return PurposeSelection(
            purpose=purpose,
            mode="managed",
            generation=control.generation,
            binding_id=binding.id,
            provider_revision_id=binding.provider_revision_id,
        )
    return PurposeSelection(
        purpose=purpose,
        mode="legacy",
        generation=control.generation,
        binding_id=None,
        provider_revision_id=None,
    )


def check_admission(db: Session, selection: PurposeSelection) -> PurposeSelection:
    """复核用途选择是否仍有效（模式、代次与绑定指针）。"""
    control = _load_control_or_unavailable(db, selection.purpose)
    if control.mode == "disabled":
        raise BusinessError(ErrorCode.CONFIG_DISABLED, "Model purpose is disabled")
    if control.generation != selection.generation or control.mode != selection.mode:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Purpose selection is stale")
    if selection.mode == "legacy":
        return selection
    binding, _revision = check_snapshot_admission(
        db, purpose=selection.purpose, binding_id=selection.binding_id,
        provider_revision_id=selection.provider_revision_id,
    )
    if (binding.status is not ModelBindingStatus.active
        or control.active_binding_id != binding.id
        or binding.provider_revision_id != selection.provider_revision_id):
        raise BusinessError(
            ErrorCode.CONFIG_UNAVAILABLE,
            "Managed purpose pointer is invalid",
        )
    return selection


def check_snapshot_admission(
    db: Session, *, purpose: str, binding_id: uuid.UUID,
    provider_revision_id: uuid.UUID,
) -> tuple[ModelBinding, ModelProviderRevision]:
    """旧任务保留原修订，但每次尝试仍检查主库的禁用/撤销状态。"""

    control = _load_control_or_unavailable(db, purpose)
    if control.mode == "disabled":
        raise BusinessError(ErrorCode.CONFIG_DISABLED, "Model purpose is disabled")
    try:
        binding = db.get(ModelBinding, binding_id, populate_existing=True)
        provider = db.get(ModelProvider, binding.provider_id, populate_existing=True) if binding else None
        revision = db.get(ModelProviderRevision, provider_revision_id, populate_existing=True)
    except (SQLAlchemyError, OSError):
        raise BusinessError(ErrorCode.CONFIG_UNAVAILABLE, "Model configuration is unavailable") from None
    if (binding is None or binding.purpose != purpose or not binding.is_enabled
        or provider is None or not provider.is_enabled
        or revision is None or revision.provider_id != binding.provider_id
        or revision.revoked_at is not None):
        raise BusinessError(ErrorCode.CONFIG_DISABLED, "Model binding, provider or revision is unavailable")
    if binding.vector_storage_state != "available":
        raise BusinessError(ErrorCode.SNAPSHOT_EXPIRED, "Model snapshot storage is unavailable", details={"retryable": False})
    return binding, revision


def _find_operation(
    db: Session,
    *,
    purpose: str,
    actor_id: uuid.UUID,
    idempotency_key: str,
) -> ModelPurposeOperation | None:
    return db.scalar(
        select(ModelPurposeOperation).where(
            ModelPurposeOperation.purpose == purpose,
            ModelPurposeOperation.actor_id == actor_id,
            ModelPurposeOperation.operation == _ACTIVATE_OPERATION,
            ModelPurposeOperation.idempotency_key == idempotency_key,
        )
    )


def activate_binding(
    db: Session,
    binding_id: uuid.UUID,
    *,
    expected_generation: int,
    expected_active_binding_id: uuid.UUID | None,
    actor: Identity,
    idempotency_key: str,
    expected_config_version: int | None = None,
    ready_validator: Callable[[Session, ModelBinding], None] | None = None,
) -> dict[str, object]:
    """管理员激活绑定：校验代次与提供方状态，幂等返回结果并写审计。"""
    if actor.role is not UserRole.admin:
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "Administrator role required")
    binding = db.get(ModelBinding, binding_id)
    if binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    request_hash = _request_hash(
        binding_id,
        expected_generation,
        expected_active_binding_id,
        expected_config_version,
    )
    existing = _find_operation(
        db,
        purpose=binding.purpose,
        actor_id=actor.user_id,
        idempotency_key=idempotency_key,
    )
    if existing is not None:
        if existing.request_hash != request_hash:
            raise BusinessError(
                ErrorCode.IDEMPOTENCY_CONFLICT,
                "Idempotency key was reused with a different activate request",
            )
        return dict(existing.result)

    control = db.scalar(
        select(ModelPurposeControl)
        .where(ModelPurposeControl.purpose == binding.purpose)
        .with_for_update()
    )
    if control is None:
        raise BusinessError(
            ErrorCode.CONFIG_UNAVAILABLE,
            "Model purpose control is missing",
        )
    existing = _find_operation(
        db,
        purpose=binding.purpose,
        actor_id=actor.user_id,
        idempotency_key=idempotency_key,
    )
    if existing is not None:
        if existing.request_hash != request_hash:
            raise BusinessError(
                ErrorCode.IDEMPOTENCY_CONFLICT,
                "Idempotency key was reused with a different activate request",
            )
        return dict(existing.result)
    if (
        control.generation != expected_generation
        or control.active_binding_id != expected_active_binding_id
    ):
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Purpose generation conflict",
            details={"current_generation": control.generation},
        )

    lock_ids = [binding.id]
    if control.active_binding_id is not None and control.active_binding_id != binding.id:
        lock_ids.append(control.active_binding_id)
    for locked_id in sorted(lock_ids):
        db.scalar(
            select(ModelBinding)
            .where(ModelBinding.id == locked_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    binding = db.get(ModelBinding, binding_id)
    if binding is None or binding.status is not ModelBindingStatus.ready:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Model binding is not ready")
    if (
        expected_config_version is not None
        and binding.config_version != expected_config_version
    ):
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model binding version conflict",
            details={"current_version": binding.config_version},
        )
    provider = db.scalar(
        select(ModelProvider)
        .where(ModelProvider.id == binding.provider_id)
        .with_for_update()
    )
    revision = db.get(ModelProviderRevision, binding.provider_revision_id)
    if provider is None or not provider.is_enabled:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Model provider is disabled")
    if revision is None or revision.revoked_at is not None:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Model provider revision is revoked")
    if not binding.is_enabled or binding.vector_storage_state != "available":
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Model binding is unavailable")
    require_matching_binding_test(db, binding)
    if ready_validator is not None:
        ready_validator(db, binding)

    if control.active_binding_id is not None and control.active_binding_id != binding.id:
        previous = db.get(ModelBinding, control.active_binding_id)
        if previous is not None:
            previous.status = ModelBindingStatus.retired
            previous.retired_at = datetime.now(timezone.utc)
            previous.updated_by = actor.user_id
            db.flush()
    binding.status = ModelBindingStatus.active
    binding.effective_at = datetime.now(timezone.utc)
    binding.updated_by = actor.user_id
    control.mode = "managed"
    control.active_binding_id = binding.id
    control.generation = control.generation + 1
    control.updated_by = actor.user_id
    result = {
        "binding_id": str(binding.id),
        "generation": control.generation,
        "active_binding_id": str(binding.id),
    }
    db.add(
        ModelPurposeOperation(
            purpose=binding.purpose,
            actor_id=actor.user_id,
            operation=_ACTIVATE_OPERATION,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            result=result,
        )
    )
    db.add(AuditEvent(
        entity_type="model_binding", entity_id=binding.id,
        action="model_binding.activated", actor_user_id=actor.user_id, actor_role=actor.role.value,
        evidence={"generation": control.generation, "provider_revision_id": str(revision.id)},
    ))
    db.flush()
    return result
