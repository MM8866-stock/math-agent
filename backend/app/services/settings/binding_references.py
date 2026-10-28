"""绑定引用登记、检索租约与旧向量清理。"""

from __future__ import annotations

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.api.dependencies import Identity, UserRole
from app.models.model_binding import ModelBinding, ModelBindingStatus
from app.models.model_binding_reference import ModelBindingReference
from app.models.model_purpose_control import ModelPurposeControl
from app.models.model_provider_revision import ModelProviderRevision
from app.models.import_job import ImportJob
from app.models.import_batch import ImportBatch
from app.models.embedding_rebuild_job import EmbeddingRebuildJob
from app.models.question_embedding import QuestionEmbedding
from app.utils.errors import BusinessError, ErrorCode

VECTOR_AVAILABLE = "available"
VECTOR_CLEANING = "cleaning"
VECTOR_CLEANED = "cleaned"
CLEANUP_BATCH_SIZE = 1000
RETENTION = timedelta(days=7)
PERSISTENT_OWNERS = {"import_job", "import_batch", "rebuild"}
_IMPORT_SNAPSHOT_KEYS = ("embedding_binding_snapshot", "llm_binding_snapshot")


def utcnow() -> datetime:
    """返回当前 UTC 时间。"""
    return datetime.now(timezone.utc)


@dataclass(frozen=True)
class ReferenceHandle:
    """绑定引用句柄：引用 ID、绑定、提供方版本、执行令牌与过期时间。"""
    id: uuid.UUID
    binding_id: uuid.UUID
    provider_revision_id: uuid.UUID
    execution_token: uuid.UUID
    expires_at: datetime | None


def _require_admin(actor: Identity) -> None:
    if actor.role is not UserRole.admin:
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "Administrator role required")


def _lock_purpose(db: Session, purpose: str) -> ModelPurposeControl:
    control = db.scalar(
        select(ModelPurposeControl)
        .where(ModelPurposeControl.purpose == purpose)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if control is None:
        raise BusinessError(ErrorCode.CONFIG_UNAVAILABLE, "Model purpose control is missing")
    return control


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


def lock_snapshot_scopes(
    db: Session,
    snapshots: Sequence[Mapping[str, object]],
    *,
    extra_purposes: Sequence[str] = (),
    allow_missing_batch_snapshots: bool = False,
) -> None:
    """Lock every purpose before any binding, then let callers lock owners.

    Mixed embedding/LLM jobs must not derive purpose order from random binding
    UUIDs. New selections can include their active binding under the same locks.
    """

    binding_ids: set[uuid.UUID] = set()
    for snapshot in snapshots:
        if not isinstance(snapshot, dict) or not snapshot.get("binding_id"):
            continue
        try:
            binding_id = uuid.UUID(str(snapshot["binding_id"]))
        except (ValueError, TypeError):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid binding snapshot") from None
        binding_ids.add(binding_id)
    purposes = set(extra_purposes)
    for binding_id in binding_ids:
        purpose = db.scalar(select(ModelBinding.purpose).where(ModelBinding.id == binding_id))
        if purpose is None:
            if allow_missing_batch_snapshots:
                continue
            raise BusinessError(ErrorCode.SNAPSHOT_EXPIRED, "Task snapshot binding is missing", details={"retryable": False})
        purposes.add(purpose)
    for purpose in sorted(purposes):
        control = _lock_purpose(db, purpose)
        if purpose in extra_purposes and control.active_binding_id is not None:
            binding_ids.add(control.active_binding_id)
    for binding_id in sorted(binding_ids):
        try:
            _lock_binding(db, binding_id)
        except BusinessError as exc:
            if not (allow_missing_batch_snapshots and exc.code == ErrorCode.RESOURCE_NOT_FOUND):
                raise


def lock_owner_configuration(
    db: Session, *, owner_type: str, owner_id: uuid.UUID,
    extra_purposes: Sequence[str] = (),
) -> None:
    """加锁占用方（任务或批次）涉及的全部绑定快照范围，避免并发改配置。"""
    model = ImportJob if owner_type == "import_job" else ImportBatch
    column = ImportJob.stage_inputs if owner_type == "import_job" else ImportBatch.input_payload
    inputs = db.scalar(select(column).where(model.id == owner_id)) or {}
    snapshots = list(_import_snapshots(inputs))
    refs = db.scalars(select(ModelBindingReference.binding_id).where(
        ModelBindingReference.owner_type == owner_type,
        ModelBindingReference.owner_id == owner_id,
    ))
    snapshots.extend({"binding_id": str(binding_id)} for binding_id in refs)
    lock_snapshot_scopes(db, snapshots, extra_purposes=extra_purposes,
                         allow_missing_batch_snapshots=owner_type == "import_batch")


def lock_import_job_scope(db: Session, job_id: uuid.UUID) -> ImportJob | None:
    """加锁导入任务及其快照范围，返回加行锁的任务。"""
    lock_owner_configuration(db, owner_type="import_job", owner_id=job_id)
    return db.get(ImportJob, job_id, with_for_update=True, populate_existing=True)


def _owner(db: Session, owner_type: str, owner_id: uuid.UUID):
    model = {"import_job": ImportJob, "import_batch": ImportBatch, "rebuild": EmbeddingRebuildJob}.get(owner_type)
    return db.get(model, owner_id, with_for_update=True, populate_existing=True) if model else None


def _validate_owner(db: Session, binding: ModelBinding, revision_id: uuid.UUID, owner_type: str, owner_id: uuid.UUID) -> None:
    revision = db.get(ModelProviderRevision, revision_id, populate_existing=True)
    if revision is None or revision.provider_id != binding.provider_id:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Reference revision does not belong to binding provider")
    if owner_type == "search":
        return
    owner = _owner(db, owner_type, owner_id)
    if owner is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Reference owner not found")
    if owner_type == "rebuild":
        matches = owner.new_binding_id == binding.id and revision_id == binding.provider_revision_id
    else:
        inputs = owner.stage_inputs if owner_type == "import_job" else owner.input_payload
        snapshot = _snapshot_for_binding(inputs or {}, binding.id)
        matches = (snapshot.get("binding_id") == str(binding.id)
                   and snapshot.get("provider_revision_id") == str(revision_id))
    if not matches:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Reference does not match owner snapshot")
    if owner_type in {"import_job", "rebuild"} and owner.status.value in {"cancelled", "succeeded", "completed", "skipped_duplicate"}:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Reference owner is terminal")


def _snapshot_for_binding(inputs: dict, binding_id: uuid.UUID) -> dict:
    """Find the task/batch snapshot that actually names ``binding_id``.

    A job can carry both its legacy embedding snapshot and an explicit LLM split
    snapshot.  References must validate against the matching one; assuming the
    embedding key would make the LLM reference either impossible to create or,
    worse, validate against the wrong provider revision.
    """

    for snapshot in _import_snapshots(inputs):
        if snapshot.get("binding_id") == str(binding_id):
            return snapshot
    return {}


def _import_snapshots(inputs: dict):
    """包含显式分配给尚未开始清单项的快照，锁序不能只覆盖原批次配置。"""
    for key in _IMPORT_SNAPSHOT_KEYS:
        if isinstance(inputs.get(key), dict):
            yield inputs[key]
    registry = inputs.get("pending_execution_configs") or {}
    snapshots = registry.get("snapshots", {})
    # 被后续刷新替代、已无条目引用的修订仅是历史，不应阻塞实际配置。
    for revision in set(registry.get("items", {}).values()):
        selection = snapshots.get(revision)
        if isinstance(selection, dict):
            for key in _IMPORT_SNAPSHOT_KEYS:
                if isinstance(selection.get(key), dict):
                    yield selection[key]


def _lock_reference(db: Session, reference_id: uuid.UUID) -> ModelBindingReference:
    scope = db.execute(select(
        ModelBindingReference.binding_id, ModelBindingReference.owner_type,
        ModelBindingReference.owner_id, ModelBinding.purpose,
    ).join(ModelBinding, ModelBinding.id == ModelBindingReference.binding_id)
      .where(ModelBindingReference.id == reference_id)).one_or_none()
    if scope is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Binding reference not found")
    _lock_purpose(db, scope.purpose)
    _lock_binding(db, scope.binding_id)
    _owner(db, scope.owner_type, scope.owner_id)
    return db.get(ModelBindingReference, reference_id, with_for_update=True, populate_existing=True)


def _check_owner_actor(db: Session, reference: ModelBindingReference, actor: Identity) -> None:
    if actor.role is UserRole.admin:
        return
    owner = _owner(db, reference.owner_type, reference.owner_id)
    if reference.owner_type == "import_job" and owner is not None:
        owner = db.get(ImportBatch, owner.batch_id)
    if owner is None or getattr(owner, "created_by", None) != actor.user_id:
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "Reference owner permission required")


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
    binding_id: uuid.UUID | None = None,
) -> ModelBindingReference | None:
    """查询占用方的绑定引用（可按绑定过滤），返回最早创建的一条。"""
    statement = select(ModelBindingReference).where(
        ModelBindingReference.owner_type == owner_type,
        ModelBindingReference.owner_id == owner_id,
    )
    if binding_id is not None:
        statement = statement.where(ModelBindingReference.binding_id == binding_id)
    return db.scalar(
        statement.order_by(ModelBindingReference.created_at, ModelBindingReference.id)
        .execution_options(populate_existing=True)
    )


def _owner_references(
    db: Session,
    *,
    owner_type: str,
    owner_id: uuid.UUID,
    binding_id: uuid.UUID | None = None,
    active_only: bool = False,
) -> list[ModelBindingReference]:
    statement = select(ModelBindingReference).where(
        ModelBindingReference.owner_type == owner_type,
        ModelBindingReference.owner_id == owner_id,
    )
    if binding_id is not None:
        statement = statement.where(ModelBindingReference.binding_id == binding_id)
    if active_only:
        statement = statement.where(ModelBindingReference.released_at.is_(None))
    return list(
        db.scalars(
            statement.order_by(ModelBindingReference.created_at, ModelBindingReference.id)
        )
    )


def acquire_snapshot_reference(
    db: Session,
    *,
    snapshot: dict[str, object],
    owner_type: str,
    owner_id: uuid.UUID,
    execution_token: uuid.UUID | None = None,
) -> ReferenceHandle:
    """按快照获取绑定引用，用于固定任务使用的模型配置。"""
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
    """作废并释放占用方的全部有效引用，逐个换令牌后再释放。"""
    if owner_type in {"import_job", "import_batch"}:
        lock_owner_configuration(db, owner_type=owner_type, owner_id=owner_id)
    for reference in _owner_references(
        db,
        owner_type=owner_type,
        owner_id=owner_id,
        active_only=True,
    ):
        reference = _lock_reference(db, reference.id)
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
    """释放占用方的全部有效绑定引用。"""
    if owner_type in {"import_job", "import_batch"}:
        lock_owner_configuration(db, owner_type=owner_type, owner_id=owner_id)
    for reference in _owner_references(
        db,
        owner_type=owner_type,
        owner_id=owner_id,
        active_only=True,
    ):
        reference = _lock_reference(db, reference.id)
        release_reference(db, reference.id, reference.execution_token, reason)


def guard_owner_write(
    db: Session,
    *,
    owner_type: str,
    owner_id: uuid.UUID,
    execution_token: uuid.UUID,
    binding_id: uuid.UUID | None = None,
) -> ReferenceHandle:
    """校验占用方持有的引用与执行令牌仍然有效，否则抛错。"""
    reference = find_owner_reference(
        db,
        owner_type=owner_type,
        owner_id=owner_id,
        binding_id=binding_id,
    )
    if reference is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Binding reference not found")
    return check_reference(db, reference.id, execution_token)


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
    """创建或复用绑定引用，校验用途、向量命名空间、占用方类型与租约。"""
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
    if owner_type == "search" and not utcnow() < expires_at <= utcnow() + timedelta(seconds=60):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Search lease must expire within 60 seconds")
    _validate_owner(db, binding, provider_revision_id, owner_type, owner_id)
    existing = db.scalar(
        select(ModelBindingReference).where(
            ModelBindingReference.binding_id == binding_id,
            ModelBindingReference.owner_type == owner_type,
            ModelBindingReference.owner_id == owner_id,
        ).with_for_update().execution_options(populate_existing=True)
    )
    if existing is not None:
        if existing.released_at is not None:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "Released reference cannot be revived")
        if (existing.execution_token != execution_token
            or existing.provider_revision_id != provider_revision_id
            or existing.expires_at != expires_at):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "Reference already belongs to another execution")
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
    """校验引用未释放、未过期且令牌一致，返回引用句柄。"""
    reference = _lock_reference(db, reference_id)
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
    """为引用轮换执行令牌并返回新令牌。"""
    reference = _lock_reference(db, reference_id)
    _check_owner_actor(db, reference, actor)
    check_reference(db, reference.id, reference.execution_token)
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
    """释放引用：令牌不符抛冲突，已释放则直接返回。"""
    reference = _lock_reference(db, reference_id)
    if reference.execution_token != execution_token:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Binding reference token mismatch")
    if reference.released_at is not None:
        return
    reference.released_at = utcnow()
    reference.release_reason = reason
    db.flush()


def refresh_reference_for_retry(
    db: Session,
    *,
    owner_type: str,
    owner_id: uuid.UUID,
    actor: Identity,
    binding_id: uuid.UUID | None = None,
) -> uuid.UUID:
    """为重试刷新占用方的引用令牌，返回首个新令牌。"""
    tokens = refresh_owner_references_for_retry(
        db,
        owner_type=owner_type,
        owner_id=owner_id,
        actor=actor,
        binding_id=binding_id,
    )
    return tokens[0]


def refresh_owner_references_for_retry(
    db: Session,
    *,
    owner_type: str,
    owner_id: uuid.UUID,
    actor: Identity,
    binding_id: uuid.UUID | None = None,
) -> list[uuid.UUID]:
    """Rotate every active owner reference so mixed embedding/LLM jobs stay fenced."""

    references = _owner_references(
        db,
        owner_type=owner_type,
        owner_id=owner_id,
        binding_id=binding_id,
        active_only=True,
    )
    if not references:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Binding reference not found")
    tokens: list[uuid.UUID] = []
    for reference in references:
        reference = _lock_reference(db, reference.id)
        _check_owner_actor(db, reference, actor)
        binding = db.get(ModelBinding, reference.binding_id, populate_existing=True)
        if binding is None or getattr(binding, "vector_storage_state", VECTOR_AVAILABLE) != VECTOR_AVAILABLE:
            raise BusinessError(
                ErrorCode.SNAPSHOT_EXPIRED,
                "Original binding storage is unavailable",
                details={"retryable": False},
            )
        _validate_owner(
            db,
            binding,
            reference.provider_revision_id,
            owner_type,
            owner_id,
        )
        if reference.released_at is not None:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "Released reference cannot be retried")
        token = uuid.uuid4()
        reference.execution_token = token
        tokens.append(token)
    db.flush()
    return tokens


def begin_cleanup(db: Session, binding_id: uuid.UUID, *, actor: Identity) -> None:
    """管理员开始清理已退役绑定的向量，校验状态、用途与保留窗口。"""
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
    """继续清理绑定向量，返回删除条数；清理完毕则标记完成。"""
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
    ids = list(db.scalars(select(QuestionEmbedding.id).where(
        QuestionEmbedding.embedding_version == version,
    ).order_by(QuestionEmbedding.id).limit(CLEANUP_BATCH_SIZE)))
    deleted_total = db.execute(delete(QuestionEmbedding).where(QuestionEmbedding.id.in_(ids))).rowcount or 0
    remaining = db.scalar(select(QuestionEmbedding.id).where(
        QuestionEmbedding.embedding_version == version,
    ).limit(1))
    if remaining is None:
        binding.vector_storage_state = VECTOR_CLEANED
        binding.cleaned_at = utcnow()
    db.flush()
    return deleted_total
