"""绑定引用登记、检索租约与旧向量清理。"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.api.dependencies import Identity, UserRole
from app.models.model_binding import ModelBinding, ModelBindingStatus
from app.models.model_binding_reference import ModelBindingReference
from app.models.model_purpose_control import ModelPurposeControl
from app.models.question_embedding import QuestionEmbedding
from app.utils.errors import BusinessError, ErrorCode

VECTOR_AVAILABLE = "available"
VECTOR_CLEANING = "cleaning"
VECTOR_CLEANED = "cleaned"
CLEANUP_BATCH_SIZE = 1000
RETENTION = timedelta(days=7)
PERSISTENT_OWNERS = {"import_job", "import_batch", "rebuild"}


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class ReferenceHandle:
    id: uuid.UUID
    binding_id: uuid.UUID
    provider_revision_id: uuid.UUID
    execution_token: uuid.UUID
    expires_at: datetime | None


def _require_admin(actor: Identity) -> None:
    if actor.role is not UserRole.admin:
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "Administrator role required")


def _lock_purpose(db: Session, purpose: str) -> ModelPurposeControl | None:
    return db.scalar(
        select(ModelPurposeControl)
        .where(ModelPurposeControl.purpose == purpose)
        .with_for_update()
    )


def _lock_binding(db: Session, binding_id: uuid.UUID) -> ModelBinding:
    binding = db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == binding_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    return binding


def _expired(reference: ModelBindingReference, now: datetime) -> bool:
    return reference.expires_at is not None and reference.expires_at <= now


def _blocking_reference(db: Session, binding_id: uuid.UUID, now: datetime) -> bool:
    references = db.scalars(
        select(ModelBindingReference).where(
            ModelBindingReference.binding_id == binding_id,
            ModelBindingReference.released_at.is_(None),
        )
    ).all()
    for reference in references:
        if reference.owner_type == "search":
            if not _expired(reference, now):
                return True
            continue
        if reference.owner_type in PERSISTENT_OWNERS:
            return True
        return True
    return False


def find_owner_reference(
    db: Session,
    *,
    owner_type: str,
    owner_id: uuid.UUID,
) -> ModelBindingReference | None:
    return db.scalar(
        select(ModelBindingReference).where(
            ModelBindingReference.owner_type == owner_type,
            ModelBindingReference.owner_id == owner_id,
        ).execution_options(populate_existing=True)
    )


def acquire_snapshot_reference(
    db: Session,
    *,
    snapshot: dict[str, object],
    owner_type: str,
    owner_id: uuid.UUID,
    execution_token: uuid.UUID | None = None,
) -> ReferenceHandle:
    return acquire_reference(
        db,
        binding_id=uuid.UUID(str(snapshot["binding_id"])),
        provider_revision_id=uuid.UUID(str(snapshot["provider_revision_id"])),
        owner_type=owner_type,
        owner_id=owner_id,
        execution_token=execution_token or uuid.uuid4(),
        expires_at=None,
    )


def invalidate_and_release_owner(
    db: Session,
    *,
    owner_type: str,
    owner_id: uuid.UUID,
    reason: str,
) -> None:
    reference = find_owner_reference(db, owner_type=owner_type, owner_id=owner_id)
    if reference is None or reference.released_at is not None:
        return
    token = uuid.uuid4()
    reference.execution_token = token
    db.flush()
    release_reference(db, reference.id, token, reason)


def release_owner_reference(
    db: Session,
    *,
    owner_type: str,
    owner_id: uuid.UUID,
    reason: str,
) -> None:
    reference = find_owner_reference(db, owner_type=owner_type, owner_id=owner_id)
    if reference is None or reference.released_at is not None:
        return
    release_reference(db, reference.id, reference.execution_token, reason)


def guard_owner_write(
    db: Session,
    *,
    owner_type: str,
    owner_id: uuid.UUID,
) -> ReferenceHandle | None:
    reference = find_owner_reference(db, owner_type=owner_type, owner_id=owner_id)
    if reference is None:
        return None
    return check_reference(db, reference.id, reference.execution_token)


def acquire_reference(
    db: Session,
    *,
    binding_id: uuid.UUID,
    provider_revision_id: uuid.UUID,
    owner_type: str,
    owner_id: uuid.UUID,
    execution_token: uuid.UUID,
    expires_at: datetime | None,
) -> ReferenceHandle:
    peeked = db.get(ModelBinding, binding_id)
    if peeked is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    _lock_purpose(db, peeked.purpose)
    binding = _lock_binding(db, binding_id)
    if getattr(binding, "vector_storage_state", VECTOR_AVAILABLE) != VECTOR_AVAILABLE:
        raise BusinessError(
            ErrorCode.SNAPSHOT_EXPIRED,
            "Original embedding namespace has been cleaned",
            details={"retryable": False},
        )
    if owner_type not in {"import_job", "import_batch", "rebuild", "search"}:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Unsupported reference owner")
    if owner_type == "search" and expires_at is None:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Search references require expires_at")
    if owner_type != "search" and expires_at is not None:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Persistent references cannot expire")
    existing = db.scalar(
        select(ModelBindingReference).where(
            ModelBindingReference.binding_id == binding_id,
            ModelBindingReference.owner_type == owner_type,
            ModelBindingReference.owner_id == owner_id,
        )
    )
    if existing is not None:
        if existing.released_at is not None:
            existing.released_at = None
            existing.release_reason = None
        existing.execution_token = execution_token
        existing.expires_at = expires_at
        existing.provider_revision_id = provider_revision_id
        db.flush()
        return ReferenceHandle(
            id=existing.id,
            binding_id=existing.binding_id,
            provider_revision_id=existing.provider_revision_id,
            execution_token=existing.execution_token,
            expires_at=existing.expires_at,
        )
    reference = ModelBindingReference(
        binding_id=binding.id,
        provider_revision_id=provider_revision_id,
        owner_type=owner_type,
        owner_id=owner_id,
        execution_token=execution_token,
        expires_at=expires_at,
    )
    db.add(reference)
    db.flush()
    return ReferenceHandle(
        id=reference.id,
        binding_id=reference.binding_id,
        provider_revision_id=reference.provider_revision_id,
        execution_token=reference.execution_token,
        expires_at=reference.expires_at,
    )


def check_reference(
    db: Session,
    reference_id: uuid.UUID,
    execution_token: uuid.UUID,
) -> ReferenceHandle:
    reference = db.get(ModelBindingReference, reference_id, populate_existing=True)
    if reference is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Binding reference not found")
    now = utcnow()
    if (
        reference.released_at is not None
        or reference.execution_token != execution_token
        or _expired(reference, now)
    ):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Binding reference is no longer valid")
    binding = db.get(ModelBinding, reference.binding_id, populate_existing=True)
    if binding is None or getattr(binding, "vector_storage_state", VECTOR_AVAILABLE) != VECTOR_AVAILABLE:
        raise BusinessError(
            ErrorCode.SNAPSHOT_EXPIRED,
            "Original embedding namespace has been cleaned",
            details={"retryable": False},
        )
    return ReferenceHandle(
        id=reference.id,
        binding_id=reference.binding_id,
        provider_revision_id=reference.provider_revision_id,
        execution_token=reference.execution_token,
        expires_at=reference.expires_at,
    )


def rotate_execution_token(
    db: Session,
    reference_id: uuid.UUID,
    *,
    actor: Identity,
) -> uuid.UUID:
    reference = db.get(ModelBindingReference, reference_id)
    if reference is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Binding reference not found")
    token = uuid.uuid4()
    reference.execution_token = token
    db.flush()
    return token


def release_reference(
    db: Session,
    reference_id: uuid.UUID,
    execution_token: uuid.UUID,
    reason: str,
) -> None:
    reference = db.get(ModelBindingReference, reference_id)
    if reference is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Binding reference not found")
    if reference.execution_token != execution_token:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Binding reference token mismatch")
    reference.released_at = utcnow()
    reference.release_reason = reason
    db.flush()


def refresh_reference_for_retry(
    db: Session,
    *,
    owner_type: str,
    owner_id: uuid.UUID,
    actor: Identity,
) -> uuid.UUID:
    reference = db.scalar(
        select(ModelBindingReference).where(
            ModelBindingReference.owner_type == owner_type,
            ModelBindingReference.owner_id == owner_id,
            ModelBindingReference.released_at.is_(None),
        )
    )
    if reference is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Binding reference not found")
    peeked = db.get(ModelBinding, reference.binding_id)
    _lock_purpose(db, peeked.purpose if peeked is not None else "question_embedding")
    binding = _lock_binding(db, reference.binding_id)
    if getattr(binding, "vector_storage_state", VECTOR_AVAILABLE) != VECTOR_AVAILABLE:
        raise BusinessError(
            ErrorCode.SNAPSHOT_EXPIRED,
            "Original embedding namespace has been cleaned",
            details={"retryable": False},
        )
    token = uuid.uuid4()
    reference.execution_token = token
    db.flush()
    return token


def begin_cleanup(db: Session, binding_id: uuid.UUID, *, actor: Identity) -> None:
    _require_admin(actor)
    peeked = db.get(ModelBinding, binding_id)
    if peeked is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    _lock_purpose(db, peeked.purpose)
    binding = _lock_binding(db, binding_id)
    if binding.status is not ModelBindingStatus.retired:
        raise BusinessError(ErrorCode.RESOURCE_IN_USE, "Binding vectors are still active")
    if binding.purpose != "question_embedding" and not binding.purpose.startswith("question_embedding"):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Only embedding bindings can be cleaned")
    now = utcnow()
    retired_at = getattr(binding, "retired_at", None)
    if retired_at is None or retired_at > now - RETENTION:
        raise BusinessError(ErrorCode.RESOURCE_IN_USE, "Binding is still inside the retention window")
    protected = getattr(binding, "rollback_protected_until", None)
    if protected is not None and protected > now:
        raise BusinessError(ErrorCode.RESOURCE_IN_USE, "Binding is still inside the rollback window")
    state = getattr(binding, "vector_storage_state", VECTOR_AVAILABLE)
    if state == VECTOR_CLEANED:
        return
    if state != VECTOR_CLEANING:
        if _blocking_reference(db, binding.id, now):
            raise BusinessError(
                ErrorCode.RESOURCE_IN_USE,
                "Binding vectors are still referenced",
            )
        binding.vector_storage_state = VECTOR_CLEANING
        binding.cleanup_started_at = now
        db.flush()


def resume_cleanup(db: Session, binding_id: uuid.UUID, *, actor: Identity) -> int:
    _require_admin(actor)
    peeked = db.get(ModelBinding, binding_id)
    if peeked is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    _lock_purpose(db, peeked.purpose)
    binding = _lock_binding(db, binding_id)
    state = getattr(binding, "vector_storage_state", VECTOR_AVAILABLE)
    if state == VECTOR_CLEANED:
        return 0
    if state != VECTOR_CLEANING:
        raise BusinessError(ErrorCode.RESOURCE_IN_USE, "Binding cleanup has not started")
    version = binding.embedding_version
    deleted_total = 0
    while True:
        ids = list(
            db.scalars(
                select(QuestionEmbedding.id)
                .where(QuestionEmbedding.embedding_version == version)
                .limit(CLEANUP_BATCH_SIZE)
            ).all()
        )
        if not ids:
            break
        deleted_total += db.execute(
            delete(QuestionEmbedding).where(QuestionEmbedding.id.in_(ids))
        ).rowcount or 0
        db.flush()
    binding.vector_storage_state = VECTOR_CLEANED
    binding.cleaned_at = utcnow()
    db.flush()
    return deleted_total
