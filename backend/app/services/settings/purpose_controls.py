"""用途控制、CAS 启用与显式配置来源。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.model_binding import ModelBinding, ModelBindingStatus
from app.models.model_provider import ModelProvider
from app.models.model_provider_revision import ModelProviderRevision
from app.models.model_purpose_control import ModelPurposeControl
from app.utils.errors import BusinessError, ErrorCode


@dataclass(frozen=True)
class PurposeSelection:
    """一次用途选择：用途、模式、代次与绑定信息。"""
    purpose: str
    mode: str
    generation: int
    binding_id: uuid.UUID | None
    provider_revision_id: uuid.UUID | None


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
