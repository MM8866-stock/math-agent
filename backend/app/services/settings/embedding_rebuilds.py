"""题目向量全量重建与绑定原子切换。"""

import json
import hashlib
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import and_, delete, func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError

from app.api.dependencies import Identity, UserRole
from app.clients.embedding_constants import EMBEDDING_DIMENSION
from app.models import (
    AuditEvent,
    EmbeddingRebuildJob,
    EmbeddingRebuildStatus,
    ModelBinding,
    ModelBindingStatus,
    ModelPurposeControl,
    ModelPurposeOperation,
    ModelProvider,
    ModelProviderRevision,
    Question,
    QuestionEmbedding,
)
from app.services.questions.embedding_text import (
    build_embedding_text,
    embedding_content_hash,
)
from app.services.settings.binding_references import (
    acquire_reference,
    invalidate_and_release_owner,
    refresh_reference_for_retry,
    release_owner_reference,
)
from app.services.settings.rebuild_outbox import (
    enqueue_rebuild_outbox,
    requeue_rebuild_outbox,
)
from app.utils.errors import BusinessError, ErrorCode

MAX_FINAL_CATCH_UP_ROUNDS = 5


def activate_embedding_request(db, binding_id: uuid.UUID, *, body, actor: Identity) -> dict:
    from app.config import settings

    _require_admin(actor)
    binding = db.get(ModelBinding, binding_id)
    if binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    control = db.scalar(select(ModelPurposeControl).where(
        ModelPurposeControl.purpose == binding.purpose,
    ).with_for_update().execution_options(populate_existing=True))
    if control is None:
        raise BusinessError(ErrorCode.CONFIG_UNAVAILABLE, "Model purpose control is missing")
    key = body.idempotency_key
    request_hash = hashlib.sha256(json.dumps(
        {"binding_id": str(binding_id), **body.model_dump(mode="json")}, sort_keys=True,
    ).encode()).hexdigest()
    if key is not None:
        if not settings.MODEL_HUB_ENABLED:
            raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "Model hub writes are not enabled")
        operation = db.scalar(select(ModelPurposeOperation).where(
            ModelPurposeOperation.purpose == binding.purpose,
            ModelPurposeOperation.actor_id == actor.user_id,
            ModelPurposeOperation.operation == "activate_embedding",
            ModelPurposeOperation.idempotency_key == key,
        ))
        if operation is not None:
            if operation.request_hash != request_hash:
                raise BusinessError(ErrorCode.IDEMPOTENCY_CONFLICT, "Idempotency key conflict")
            return dict(operation.result)
        if (control.generation != body.expected_generation
            or control.active_binding_id != body.expected_active_binding_id):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "Purpose generation conflict")
    rebuild = create_embedding_rebuild(
        db, binding_id, expected_version=body.version, actor=actor, commit=False,
    )
    result = {
        "binding_id": str(binding_id), "activated": rebuild is None,
        "rebuild": serialize_rebuild(rebuild) if rebuild is not None else None,
        "generation": control.generation, "mode": control.mode,
    }
    if key is not None:
        db.add(ModelPurposeOperation(
            purpose=binding.purpose, actor_id=actor.user_id,
            operation="activate_embedding", idempotency_key=key,
            request_hash=request_hash, result=json.loads(json.dumps(result, default=str)),
        ))
    db.flush()
    return result


def create_embedding_rebuild(
    db,
    binding_id: uuid.UUID,
    *,
    expected_version: int,
    actor: Identity,
    commit: bool = True,
):
    _require_admin(actor)
    peeked = db.get(ModelBinding, binding_id)
    if peeked is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    control = db.scalar(
        select(ModelPurposeControl)
        .where(ModelPurposeControl.purpose == peeked.purpose)
        .with_for_update()
    )
    if control is None:
        raise BusinessError(ErrorCode.CONFIG_UNAVAILABLE, "Model purpose control is missing")
    new_binding = db.scalar(
        select(ModelBinding).where(ModelBinding.id == binding_id).with_for_update()
    )
    if new_binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    if new_binding.config_version != expected_version:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT, "Model binding version conflict"
        )
    if new_binding.status is not ModelBindingStatus.ready:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Model binding is not ready")
    from app.services.settings.purpose_controls import require_matching_binding_test

    require_matching_binding_test(db, new_binding)
    provider = db.get(ModelProvider, new_binding.provider_id, populate_existing=True)
    revision = db.get(ModelProviderRevision, new_binding.provider_revision_id, populate_existing=True)
    if (not new_binding.is_enabled or provider is None or not provider.is_enabled
        or revision is None or revision.revoked_at is not None
        or new_binding.vector_storage_state != "available"):
        raise BusinessError(ErrorCode.CONFIG_DISABLED, "Model binding or provider revision is unavailable")
    old_binding = db.scalar(
        select(ModelBinding)
        .where(
            ModelBinding.purpose == new_binding.purpose,
            ModelBinding.status == ModelBindingStatus.active,
            ModelBinding.id != new_binding.id,
        )
        .with_for_update()
    )
    db.execute(text("LOCK TABLE questions IN SHARE MODE"))
    total = db.scalar(select(func.count(Question.id))) or 0
    if total == 0:
        if old_binding is not None:
            old_binding.status = ModelBindingStatus.retired
            old_binding.retired_at = datetime.now(timezone.utc)
            old_binding.updated_by = actor.user_id
            db.flush()
        new_binding.status = ModelBindingStatus.active
        new_binding.effective_at = datetime.now(timezone.utc)
        new_binding.updated_by = actor.user_id
        if control is not None:
            control.mode = "managed"
            control.active_binding_id = new_binding.id
            control.generation = control.generation + 1
            control.updated_by = actor.user_id
        db.add(
            _audit(
                new_binding.id,
                "model_binding.activated",
                actor,
                evidence={"question_count": 0},
                binding=new_binding,
            )
        )
        db.flush()
        if commit:
            db.commit()
        return None
    if old_binding is None:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT, "Active embedding binding not found"
        )
    existing = db.scalar(
        select(EmbeddingRebuildJob).where(
            EmbeddingRebuildJob.new_binding_id == new_binding.id,
            EmbeddingRebuildJob.status.in_(
                [
                    EmbeddingRebuildStatus.queued,
                    EmbeddingRebuildStatus.running,
                    EmbeddingRebuildStatus.ready_to_switch,
                ]
            ),
        )
    )
    if existing is not None:
        return existing
    rebuild = EmbeddingRebuildJob(
        old_binding_id=old_binding.id,
        new_binding_id=new_binding.id,
        status=EmbeddingRebuildStatus.queued,
        total_count=total,
        created_by=actor.user_id,
    )
    new_binding.status = ModelBindingStatus.rebuilding
    new_binding.updated_by = actor.user_id
    db.add_all(
        [
            rebuild,
            _audit(
                new_binding.id,
                "embedding_rebuild.created",
                actor,
                evidence={"question_count": total},
                binding=new_binding,
            ),
        ]
    )
    db.flush()
    acquire_reference(
        db,
        binding_id=new_binding.id,
        provider_revision_id=new_binding.provider_revision_id,
        owner_type="rebuild",
        owner_id=rebuild.id,
        execution_token=uuid.uuid4(),
        expires_at=None,
    )
    enqueue_rebuild_outbox(db, rebuild_id=rebuild.id)
    db.flush()
    if commit:
        db.commit()
    return rebuild


def run_embedding_rebuild(db, rebuild_id: uuid.UUID, *, embed=None, embed_many=None):
    if embed is None and embed_many is None:
        raise ValueError("an embedding callback is required")
    lock_key = _rebuild_lock_key(rebuild_id)
    bind = db.get_bind()
    lock_connection = (bind.engine if isinstance(bind, Connection) else bind).connect()
    acquired = False
    try:
        try:
            acquired = bool(
                lock_connection.scalar(select(func.pg_try_advisory_lock(lock_key)))
            )
            lock_connection.commit()
        except Exception:
            lock_connection.rollback()
            raise
        db.rollback()
        db.expire_all()
        if not acquired:
            return db.get(EmbeddingRebuildJob, rebuild_id)
        return _run_embedding_rebuild(
            db,
            rebuild_id,
            embed=embed,
            embed_many=embed_many,
        )
    finally:
        db.rollback()
        try:
            if acquired:
                try:
                    unlocked = bool(
                        lock_connection.scalar(
                            select(func.pg_advisory_unlock(lock_key))
                        )
                    )
                    if not unlocked:
                        raise RuntimeError(
                            "embedding rebuild advisory lock was not held"
                        )
                    lock_connection.commit()
                except Exception:
                    lock_connection.invalidate()
                    lock_connection.rollback()
            elif lock_connection.in_transaction():
                lock_connection.rollback()
        finally:
            lock_connection.close()


def _run_embedding_rebuild(db, rebuild_id: uuid.UUID, *, embed, embed_many):
    rebuild = db.scalar(
        select(EmbeddingRebuildJob)
        .where(EmbeddingRebuildJob.id == rebuild_id)
        .with_for_update()
    )
    if rebuild is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding rebuild not found")
    if rebuild.status in {
        EmbeddingRebuildStatus.completed,
        EmbeddingRebuildStatus.cancelled,
    }:
        return rebuild
    new_binding = db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == rebuild.new_binding_id)
        .with_for_update()
    )
    old_binding = db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == rebuild.old_binding_id)
        .with_for_update()
    )
    if old_binding is None or new_binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding binding not found")
    if rebuild.cancel_requested:
        db.rollback()
        return _finish_failed_or_cancelled(
            db,
            rebuild_id,
            failed_question_ids=[],
        )
    if rebuild.status is EmbeddingRebuildStatus.failed:
        return rebuild
    if not _rebuild_owns_binding(db, rebuild):
        rebuild.status = EmbeddingRebuildStatus.failed
        rebuild.failed_count = max(rebuild.failed_count, 1)
        rebuild.current_error = "embedding rebuild was superseded"
        db.commit()
        return rebuild
    if (
        old_binding.status is not ModelBindingStatus.active
        or new_binding.status is ModelBindingStatus.active
    ):
        rebuild.status = EmbeddingRebuildStatus.failed
        rebuild.failed_count = max(rebuild.failed_count, 1)
        rebuild.current_error = "active embedding binding changed"
        db.commit()
        return rebuild
    if rebuild.status is EmbeddingRebuildStatus.running:
        rebuild.processed_count = 0
        rebuild.progress = Decimal("0")
    rebuild.status = EmbeddingRebuildStatus.running
    rebuild.started_at = rebuild.started_at or datetime.now(timezone.utc)
    new_binding.status = ModelBindingStatus.rebuilding
    db.commit()
    question_ids = _target_question_ids(db, rebuild)
    minimum_total = rebuild.processed_count + len(question_ids)
    if rebuild.total_count < minimum_total:
        rebuild.total_count = minimum_total
        db.commit()
    window_size = _embedding_window_size(new_binding) if embed_many is not None else 1
    failures: list[str] = []
    for question_id_window in _chunks(question_ids, window_size):
        db.expire_all()
        rebuild = db.get(EmbeddingRebuildJob, rebuild_id)
        if rebuild.status in {
            EmbeddingRebuildStatus.completed,
            EmbeddingRebuildStatus.cancelled,
        }:
            return rebuild
        if rebuild.cancel_requested:
            db.rollback()
            return _finish_failed_or_cancelled(
                db,
                rebuild_id,
                failed_question_ids=[],
            )
        questions_by_id = {
            question.id: question
            for question in db.scalars(
                select(Question).where(Question.id.in_(question_id_window))
            ).all()
        }
        questions = [
            questions_by_id[question_id]
            for question_id in question_id_window
            if question_id in questions_by_id
        ]
        if not questions:
            continue
        # 断点续跑/重投递时跳过已按当前内容嵌入过的题目：命中
        # (embedding_version, content_hash) 的直接计入进度，不再重调 API，
        # 避免 worker 重启后把全库 token 重新花一遍。
        stored_hashes = dict(
            db.execute(
                select(
                    QuestionEmbedding.question_id,
                    QuestionEmbedding.content_hash,
                ).where(
                    QuestionEmbedding.question_id.in_(
                        [question.id for question in questions]
                    ),
                    QuestionEmbedding.embedding_version
                    == _embedding_version(new_binding),
                )
            ).all()
        )
        pending_questions = [
            question
            for question in questions
            if stored_hashes.get(question.id)
            != embedding_content_hash(_question_embedding_content(question))
        ]
        pending_question_ids = [question.id for question in pending_questions]
        try:
            if pending_questions:
                vectors = _embed_questions(
                    pending_questions,
                    embed=embed,
                    embed_many=embed_many,
                    cancel_requested=lambda: _rebuild_cancel_requested(db, rebuild_id),
                    heartbeat=lambda: _rebuild_heartbeat(db, rebuild_id),
                )
                for question, vector in zip(pending_questions, vectors, strict=True):
                    _upsert_question_embedding(db, question, new_binding, vector)
            rebuild.processed_count += len(questions)
            rebuild.progress = Decimal(rebuild.processed_count) / Decimal(
                rebuild.total_count
            )
            db.commit()
        except Exception as exc:
            db.rollback()
            if isinstance(exc, IntegrityError) and _deleted_question_ids(
                db, pending_question_ids
            ):
                db.commit()
                continue
            db.rollback()
            failures.extend(str(question_id) for question_id in pending_question_ids)
    rebuild = db.scalar(
        select(EmbeddingRebuildJob)
        .where(EmbeddingRebuildJob.id == rebuild_id)
        .with_for_update()
    )
    if rebuild.status in {
        EmbeddingRebuildStatus.completed,
        EmbeddingRebuildStatus.cancelled,
    }:
        return rebuild
    new_binding = db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == rebuild.new_binding_id)
        .with_for_update()
    )
    if rebuild.cancel_requested:
        db.rollback()
        return _finish_failed_or_cancelled(
            db,
            rebuild_id,
            failed_question_ids=[],
        )
    if failures:
        rebuild.status = EmbeddingRebuildStatus.failed
        rebuild.failed_count = len(failures)
        rebuild.current_error = json.dumps(
            {"failed_question_ids": failures},
            ensure_ascii=False,
        )
        if (
            _rebuild_owns_binding(db, rebuild)
            and new_binding.status is not ModelBindingStatus.active
        ):
            new_binding.status = ModelBindingStatus.failed
        db.commit()
        return rebuild
    db.commit()
    for _round in range(MAX_FINAL_CATCH_UP_ROUNDS):
        final_failures = _complete_current_question_set(
            db,
            rebuild_id=rebuild_id,
            binding_id=new_binding.id,
            embed=embed,
            embed_many=embed_many,
        )
        if final_failures:
            return _finish_failed_or_cancelled(
                db,
                rebuild_id,
                failed_question_ids=final_failures,
            )
        switched = _try_atomic_switch(db, rebuild_id)
        if switched is not None:
            return switched
    return _finish_failed_or_cancelled(
        db,
        rebuild_id,
        failed_question_ids=[],
        failure_reason="embedding rebuild could not reach a stable question set",
    )


def cancel_embedding_rebuild(db, rebuild_id: uuid.UUID, *, actor: Identity):
    _require_admin(actor)
    rebuild = db.scalar(
        select(EmbeddingRebuildJob)
        .where(EmbeddingRebuildJob.id == rebuild_id)
        .with_for_update()
    )
    if rebuild is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding rebuild not found")
    if rebuild.status in {
        EmbeddingRebuildStatus.completed,
        EmbeddingRebuildStatus.cancelled,
    }:
        return rebuild
    rebuild.cancel_requested = True
    db.add(
        AuditEvent(
            entity_type="embedding_rebuild_job",
            entity_id=rebuild.id,
            action="embedding_rebuild.cancel_requested",
            actor_user_id=actor.user_id,
            actor_role=actor.role.value,
        )
    )
    db.commit()
    return rebuild


def retry_embedding_rebuild(db, rebuild_id: uuid.UUID, *, actor: Identity):
    _require_admin(actor)
    peeked = db.get(EmbeddingRebuildJob, rebuild_id)
    if peeked is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding rebuild not found")
    peeked_binding = db.get(ModelBinding, peeked.new_binding_id)
    if peeked_binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding binding not found")
    _control = db.scalar(
        select(ModelPurposeControl)
        .where(ModelPurposeControl.purpose == peeked_binding.purpose)
        .with_for_update()
    )
    if _control is None:
        raise BusinessError(
            ErrorCode.CONFIG_UNAVAILABLE,
            "Model purpose control is missing",
        )
    rebuild = db.scalar(
        select(EmbeddingRebuildJob)
        .where(EmbeddingRebuildJob.id == rebuild_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if rebuild is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding rebuild not found")
    locked_bindings = {}
    for binding_id in sorted({rebuild.new_binding_id, rebuild.old_binding_id}):
        locked_bindings[binding_id] = db.scalar(
            select(ModelBinding)
            .where(ModelBinding.id == binding_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    binding = locked_bindings.get(rebuild.new_binding_id)
    old_binding = locked_bindings.get(rebuild.old_binding_id)
    conflicting_job = db.scalar(
        select(EmbeddingRebuildJob.id)
        .where(
            EmbeddingRebuildJob.old_binding_id == rebuild.old_binding_id,
            EmbeddingRebuildJob.id != rebuild.id,
            EmbeddingRebuildJob.status.in_(
                [
                    EmbeddingRebuildStatus.queued,
                    EmbeddingRebuildStatus.running,
                    EmbeddingRebuildStatus.ready_to_switch,
                ]
            ),
        )
        .limit(1)
    )
    if (
        rebuild.status is not EmbeddingRebuildStatus.failed
        or binding is None
        or old_binding is None
        or not _rebuild_owns_binding(db, rebuild)
        or old_binding.status is not ModelBindingStatus.active
        or binding.status not in {ModelBindingStatus.failed, ModelBindingStatus.ready}
        or conflicting_job is not None
    ):
        raise BusinessError(
            ErrorCode.TASK_NOT_RETRYABLE,
            "Embedding rebuild is no longer retryable",
        )
    binding.status = ModelBindingStatus.rebuilding
    rebuild.status = EmbeddingRebuildStatus.queued
    rebuild.cancel_requested = False
    rebuild.retry_count += 1
    try:
        refresh_reference_for_retry(
            db,
            owner_type="rebuild",
            owner_id=rebuild.id,
            actor=actor,
        )
    except BusinessError as exc:
        if exc.code is not ErrorCode.RESOURCE_NOT_FOUND:
            raise
        acquire_reference(
            db,
            binding_id=binding.id,
            provider_revision_id=binding.provider_revision_id,
            owner_type="rebuild",
            owner_id=rebuild.id,
            execution_token=uuid.uuid4(),
            expires_at=None,
        )
    requeue_rebuild_outbox(db, rebuild_id=rebuild.id, force=True)
    db.commit()
    return rebuild


def cleanup_binding_vectors(db, binding_id: uuid.UUID, *, actor: Identity):
    from app.services.settings.binding_references import begin_cleanup, resume_cleanup

    begin_cleanup(db, binding_id, actor=actor)
    db.commit()
    deleted = 0
    while True:
        deleted += resume_cleanup(db, binding_id, actor=actor)
        finished = db.get(ModelBinding, binding_id).vector_storage_state == "cleaned"
        db.commit()
        if finished:
            return deleted


def rebuild_status(db, rebuild_id: uuid.UUID):
    rebuild = db.get(EmbeddingRebuildJob, rebuild_id)
    if rebuild is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding rebuild not found")
    return serialize_rebuild(rebuild)


def recoverable_embedding_rebuild_ids(db, *, limit: int = 100) -> list[uuid.UUID]:
    return list(
        db.scalars(
            select(EmbeddingRebuildJob.id)
            .where(
                or_(
                    EmbeddingRebuildJob.status.in_(
                        [
                            EmbeddingRebuildStatus.queued,
                            EmbeddingRebuildStatus.running,
                            EmbeddingRebuildStatus.ready_to_switch,
                        ]
                    ),
                    and_(
                        EmbeddingRebuildJob.status == EmbeddingRebuildStatus.failed,
                        EmbeddingRebuildJob.cancel_requested.is_(True),
                    ),
                )
            )
            .order_by(EmbeddingRebuildJob.created_at, EmbeddingRebuildJob.id)
            .limit(limit)
        ).all()
    )


def serialize_rebuild(rebuild):
    return {
        "id": rebuild.id,
        "old_binding_id": rebuild.old_binding_id,
        "new_binding_id": rebuild.new_binding_id,
        "status": rebuild.status.value,
        "total_count": rebuild.total_count,
        "processed_count": rebuild.processed_count,
        "failed_count": rebuild.failed_count,
        "progress": float(rebuild.progress),
        "current_error": rebuild.current_error,
        "cancel_requested": rebuild.cancel_requested,
        "retry_count": rebuild.retry_count,
        "started_at": rebuild.started_at,
        "completed_at": rebuild.completed_at,
    }


def _target_question_ids(db, rebuild):
    if rebuild.retry_count and rebuild.current_error:
        try:
            payload = json.loads(rebuild.current_error)
            return [uuid.UUID(value) for value in payload["failed_question_ids"]]
        except (KeyError, TypeError, ValueError, json.JSONDecodeError):
            pass
    return list(db.scalars(select(Question.id).order_by(Question.id)).all())


def _upsert_question_embedding(db, question, binding, vector):
    content = _question_embedding_content(question)
    statement = insert(QuestionEmbedding).values(
        question_id=question.id,
        embedding_model=binding.model_name,
        embedding_dimension=EMBEDDING_DIMENSION,
        output_dtype=binding.parameters["encoding_format"],
        embedding_version=_embedding_version(binding),
        content_hash=embedding_content_hash(content),
        embedding=vector,
    )
    db.execute(
        statement.on_conflict_do_update(
            index_elements=["question_id", "embedding_version"],
            index_where=QuestionEmbedding.question_id.is_not(None),
            set_={
                "embedding_model": statement.excluded.embedding_model,
                "embedding_dimension": statement.excluded.embedding_dimension,
                "output_dtype": statement.excluded.output_dtype,
                "content_hash": statement.excluded.content_hash,
                "embedding": statement.excluded.embedding,
            },
        )
    )


def _cancel(db, rebuild, new_binding):
    rebuild = db.scalar(
        select(EmbeddingRebuildJob)
        .where(EmbeddingRebuildJob.id == rebuild.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if rebuild.status in {
        EmbeddingRebuildStatus.completed,
        EmbeddingRebuildStatus.cancelled,
    }:
        return
    new_binding = db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == new_binding.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    version = _embedding_version(new_binding)
    owns_binding = _rebuild_owns_binding(db, rebuild)
    cleanup_statuses = {
        ModelBindingStatus.ready,
        ModelBindingStatus.rebuilding,
        ModelBindingStatus.switching,
        ModelBindingStatus.failed,
    }
    if owns_binding and new_binding.status in cleanup_statuses:
        db.execute(
            delete(QuestionEmbedding).where(
                QuestionEmbedding.question_id.is_not(None),
                QuestionEmbedding.embedding_version == version,
            )
        )
        new_binding.status = ModelBindingStatus.ready
    rebuild.status = EmbeddingRebuildStatus.cancelled
    rebuild.completed_at = datetime.now(timezone.utc)
    invalidate_and_release_owner(
        db,
        owner_type="rebuild",
        owner_id=rebuild.id,
        reason="cancelled",
    )
    db.commit()


def embedding_text(question):
    return build_embedding_text(_question_embedding_content(question))


def _embedding_version(binding):
    version = binding.embedding_version
    if not isinstance(version, str) or not version:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Embedding version is invalid")
    return version


def _complete_current_question_set(
    db,
    *,
    rebuild_id,
    binding_id,
    embed,
    embed_many,
) -> list[str]:
    db.rollback()
    db.expire_all()
    rebuild = db.get(EmbeddingRebuildJob, rebuild_id)
    binding = db.get(ModelBinding, binding_id)
    if rebuild is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding rebuild not found")
    if binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding binding not found")
    if rebuild.status in {
        EmbeddingRebuildStatus.completed,
        EmbeddingRebuildStatus.cancelled,
    } or (
        rebuild.status is EmbeddingRebuildStatus.failed and not rebuild.cancel_requested
    ):
        db.rollback()
        return []
    questions = list(db.scalars(select(Question).order_by(Question.id)).all())
    version = _embedding_version(binding)
    stored_hashes = dict(
        db.execute(
            select(
                QuestionEmbedding.question_id,
                QuestionEmbedding.content_hash,
            ).where(
                QuestionEmbedding.question_id.is_not(None),
                QuestionEmbedding.embedding_version == version,
            )
        ).all()
    )
    present_ids = {
        question.id
        for question in questions
        if stored_hashes.get(question.id)
        == embedding_content_hash(_question_embedding_content(question))
    }
    missing_questions = [
        question for question in questions if question.id not in present_ids
    ]
    question_ids = {question.id for question in questions}
    rebuild.total_count = len(questions)
    rebuild.processed_count = len(present_ids & question_ids)
    rebuild.progress = (
        Decimal(rebuild.processed_count) / Decimal(rebuild.total_count)
        if rebuild.total_count
        else Decimal("1")
    )
    db.commit()
    failures: list[str] = []
    window_size = _embedding_window_size(binding) if embed_many is not None else 1
    for question_window in _chunks(
        missing_questions,
        window_size,
    ):
        window_question_ids = [question.id for question in question_window]
        state = db.execute(
            select(
                EmbeddingRebuildJob.status,
                EmbeddingRebuildJob.cancel_requested,
            ).where(EmbeddingRebuildJob.id == rebuild_id)
        ).one_or_none()
        db.commit()
        if state is None:
            raise BusinessError(
                ErrorCode.RESOURCE_NOT_FOUND, "Embedding rebuild not found"
            )
        if (
            state.status
            in {
                EmbeddingRebuildStatus.completed,
                EmbeddingRebuildStatus.cancelled,
            }
            or state.cancel_requested
            or state.status is EmbeddingRebuildStatus.failed
        ):
            break
        try:
            vectors = _embed_questions(
                question_window,
                embed=embed,
                embed_many=embed_many,
                cancel_requested=lambda: _rebuild_cancel_requested(db, rebuild_id),
                heartbeat=lambda: _rebuild_heartbeat(db, rebuild_id),
            )
            with db.begin_nested():
                for question, vector in zip(
                    question_window,
                    vectors,
                    strict=True,
                ):
                    _upsert_question_embedding(db, question, binding, vector)
            present_ids.update(window_question_ids)
            rebuild = db.get(EmbeddingRebuildJob, rebuild_id)
            rebuild.processed_count = len(present_ids & question_ids)
            rebuild.progress = (
                Decimal(rebuild.processed_count) / Decimal(rebuild.total_count)
                if rebuild.total_count
                else Decimal("1")
            )
            db.commit()
        except Exception as exc:
            db.rollback()
            if isinstance(exc, IntegrityError) and _deleted_question_ids(
                db, window_question_ids
            ):
                db.commit()
                continue
            db.rollback()
            failures.extend(str(question_id) for question_id in window_question_ids)
    return failures


def _finish_failed_or_cancelled(
    db,
    rebuild_id: uuid.UUID,
    *,
    failed_question_ids: list[str],
    failure_reason: str | None = None,
):
    db.rollback()
    db.expire_all()
    peeked = db.get(EmbeddingRebuildJob, rebuild_id)
    if peeked is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding rebuild not found")
    peeked_binding = db.get(ModelBinding, peeked.new_binding_id)
    if peeked_binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding binding not found")
    _control = db.scalar(
        select(ModelPurposeControl)
        .where(ModelPurposeControl.purpose == peeked_binding.purpose)
        .with_for_update()
    )
    if _control is None:
        raise BusinessError(
            ErrorCode.CONFIG_UNAVAILABLE,
            "Model purpose control is missing",
        )
    rebuild = db.scalar(
        select(EmbeddingRebuildJob)
        .where(EmbeddingRebuildJob.id == rebuild_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if rebuild is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding rebuild not found")
    if rebuild.status in {
        EmbeddingRebuildStatus.completed,
        EmbeddingRebuildStatus.cancelled,
    }:
        db.rollback()
        return rebuild
    new_binding = db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == rebuild.new_binding_id)
        .with_for_update()
    )
    if new_binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding binding not found")
    if rebuild.cancel_requested:
        _cancel(db, rebuild, new_binding)
        return rebuild
    if rebuild.status is EmbeddingRebuildStatus.failed:
        db.rollback()
        return rebuild
    rebuild.status = EmbeddingRebuildStatus.failed
    rebuild.failed_count = len(failed_question_ids)
    rebuild.current_error = failure_reason or json.dumps(
        {"failed_question_ids": failed_question_ids},
        ensure_ascii=False,
    )
    if (
        _rebuild_owns_binding(db, rebuild)
        and new_binding.status is not ModelBindingStatus.active
    ):
        new_binding.status = ModelBindingStatus.failed
    db.commit()
    return rebuild


def _try_atomic_switch(db, rebuild_id: uuid.UUID):
    db.rollback()
    db.expire_all()
    db.execute(text("SET LOCAL lock_timeout = '2s'"))
    db.execute(text("SET LOCAL statement_timeout = '5s'"))
    try:
        peeked = db.get(EmbeddingRebuildJob, rebuild_id)
        if peeked is None:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding rebuild not found")
        peeked_new = db.get(ModelBinding, peeked.new_binding_id)
        if peeked_new is None:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding binding not found")
        control = db.scalar(
            select(ModelPurposeControl)
            .where(ModelPurposeControl.purpose == peeked_new.purpose)
            .with_for_update()
        )
        if control is None:
            raise BusinessError(
                ErrorCode.CONFIG_UNAVAILABLE,
                "Model purpose control is missing",
            )
        rebuild = db.scalar(
            select(EmbeddingRebuildJob)
            .where(EmbeddingRebuildJob.id == rebuild_id)
            .with_for_update()
        )
    except Exception as exc:
        db.rollback()
        if _is_lock_or_statement_timeout(exc):
            return None
        raise
    if rebuild is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding rebuild not found")
    if rebuild.status in {
        EmbeddingRebuildStatus.completed,
        EmbeddingRebuildStatus.cancelled,
    }:
        db.rollback()
        return rebuild
    old_binding = None
    try:
        lock_ids = sorted({rebuild.new_binding_id, rebuild.old_binding_id})
        locked = {}
        for binding_id in lock_ids:
            locked[binding_id] = db.scalar(
                select(ModelBinding)
                .where(ModelBinding.id == binding_id)
                .with_for_update()
            )
        new_binding = locked.get(rebuild.new_binding_id)
        old_binding = locked.get(rebuild.old_binding_id)
        if old_binding is None or new_binding is None:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding binding not found")
        db.execute(text("LOCK TABLE questions IN SHARE MODE"))
    except Exception as exc:
        db.rollback()
        if _is_lock_or_statement_timeout(exc):
            return None
        raise
    if rebuild.cancel_requested:
        _cancel(db, rebuild, new_binding)
        return rebuild
    if rebuild.status is EmbeddingRebuildStatus.failed:
        db.rollback()
        return rebuild
    if not _rebuild_owns_binding(db, rebuild):
        rebuild.status = EmbeddingRebuildStatus.failed
        rebuild.failed_count = max(rebuild.failed_count, 1)
        rebuild.current_error = "embedding rebuild was superseded"
        db.commit()
        return rebuild

    questions = list(db.scalars(select(Question).order_by(Question.id)).all())
    version = _embedding_version(new_binding)
    stored_hashes = dict(
        db.execute(
            select(
                QuestionEmbedding.question_id,
                QuestionEmbedding.content_hash,
            ).where(
                QuestionEmbedding.question_id.is_not(None),
                QuestionEmbedding.embedding_version == version,
            )
        ).all()
    )
    present_ids = {
        question.id
        for question in questions
        if stored_hashes.get(question.id)
        == embedding_content_hash(_question_embedding_content(question))
    }
    question_ids = {question.id for question in questions}
    missing_ids = question_ids - present_ids
    rebuild.total_count = len(question_ids)
    rebuild.processed_count = len(present_ids)
    rebuild.progress = (
        Decimal(rebuild.processed_count) / Decimal(rebuild.total_count)
        if rebuild.total_count
        else Decimal("1")
    )
    if missing_ids:
        db.commit()
        return None
    if old_binding.status is not ModelBindingStatus.active:
        rebuild.status = EmbeddingRebuildStatus.failed
        rebuild.failed_count = max(rebuild.failed_count, 1)
        rebuild.current_error = "active embedding binding changed"
        if new_binding.status is not ModelBindingStatus.active:
            new_binding.status = ModelBindingStatus.failed
        db.commit()
        return rebuild

    rebuild.status = EmbeddingRebuildStatus.ready_to_switch
    db.flush()
    old_binding.status = ModelBindingStatus.retired
    old_binding.retired_at = datetime.now(timezone.utc)
    db.flush()
    new_binding.status = ModelBindingStatus.active
    new_binding.effective_at = datetime.now(timezone.utc)
    control.mode = "managed"
    control.active_binding_id = new_binding.id
    control.generation = control.generation + 1
    rebuild.status = EmbeddingRebuildStatus.completed
    rebuild.failed_count = 0
    rebuild.progress = Decimal("1")
    rebuild.completed_at = datetime.now(timezone.utc)
    rebuild.current_error = None
    release_owner_reference(
        db,
        owner_type="rebuild",
        owner_id=rebuild.id,
        reason="completed",
    )
    db.add(
        AuditEvent(
            entity_type="embedding_rebuild_job",
            entity_id=rebuild.id,
            action="embedding_rebuild.completed",
            actor_role="system",
            embedding_model=new_binding.model_name,
            embedding_version=version,
            evidence={"question_count": len(question_ids)},
        )
    )
    db.commit()
    return rebuild


def _rebuild_owns_binding(db, rebuild: EmbeddingRebuildJob) -> bool:
    latest_id = db.scalar(
        select(EmbeddingRebuildJob.id)
        .where(EmbeddingRebuildJob.new_binding_id == rebuild.new_binding_id)
        .order_by(
            EmbeddingRebuildJob.created_at.desc(),
            EmbeddingRebuildJob.id.desc(),
        )
        .limit(1)
    )
    return latest_id == rebuild.id


def _rebuild_lock_key(rebuild_id: uuid.UUID) -> int:
    return int.from_bytes(rebuild_id.bytes[:8], "big") & ((1 << 63) - 1)


def _embedding_window_size(binding: ModelBinding) -> int:
    parameters = dict(binding.parameters or {})
    batch_size = parameters.get("batch_size", 64)
    max_concurrency = parameters.get("max_concurrency", 1)
    if (
        isinstance(batch_size, bool)
        or not isinstance(batch_size, int)
        or not 1 <= batch_size <= 64
        or isinstance(max_concurrency, bool)
        or not isinstance(max_concurrency, int)
        or not 1 <= max_concurrency <= 8
    ):
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Embedding batch configuration is invalid",
        )
    return batch_size * max_concurrency


def _chunks(values, size: int):
    for offset in range(0, len(values), size):
        yield values[offset : offset + size]


def _embed_questions(
    questions,
    *,
    embed,
    embed_many,
    cancel_requested,
    heartbeat,
):
    if embed_many is not None:
        vectors = embed_many(
            questions,
            cancel_requested=cancel_requested,
            heartbeat=heartbeat,
        )
    else:
        vectors = [embed(question) for question in questions]
    if len(vectors) != len(questions):
        raise ValueError("embedding vector count is invalid")
    if any(len(vector) != EMBEDDING_DIMENSION for vector in vectors):
        raise ValueError("embedding vector dimension is invalid")
    return vectors


def _rebuild_cancel_requested(db, rebuild_id: uuid.UUID) -> bool:
    return bool(
        db.scalar(
            select(EmbeddingRebuildJob.cancel_requested).where(
                EmbeddingRebuildJob.id == rebuild_id
            )
        )
    )


def _rebuild_heartbeat(db, rebuild_id: uuid.UUID) -> bool:
    status = db.scalar(
        select(EmbeddingRebuildJob.status).where(EmbeddingRebuildJob.id == rebuild_id)
    )
    return status in {
        EmbeddingRebuildStatus.running,
        EmbeddingRebuildStatus.ready_to_switch,
    }


def _deleted_question_ids(db, question_ids) -> set[uuid.UUID]:
    if not question_ids:
        return set()
    existing = set(
        db.scalars(select(Question.id).where(Question.id.in_(question_ids))).all()
    )
    return set(question_ids) - existing


def _question_embedding_content(question) -> dict[str, object]:
    return {
        "question_type": question.question_type.value,
        "stem_text": question.stem_text,
        "options_json": question.options_json,
        "formulas": question.formulas,
    }


def _audit(entity_id, action, actor, *, evidence, binding):
    return AuditEvent(
        entity_type="model_binding",
        entity_id=entity_id,
        action=action,
        actor_user_id=actor.user_id,
        actor_role=actor.role.value,
        embedding_model=binding.model_name,
        embedding_version=_embedding_version(binding),
        evidence=evidence,
    )


def _require_admin(actor):
    if actor.role is not UserRole.admin:
        raise BusinessError(
            ErrorCode.PERMISSION_DENIED, "Administrator permission required"
        )


def _is_lock_or_statement_timeout(exc: BaseException) -> bool:
    current: BaseException | None = exc
    while current is not None:
        message = str(current).lower()
        if any(
            marker in message
            for marker in (
                "lock timeout",
                "lock_not_available",
                "canceling statement due to statement timeout",
                "querycanceled",
            )
        ):
            return True
        pgcode = getattr(current, "pgcode", None)
        if pgcode in {"55P03", "57014"}:
            return True
        current = current.__cause__ or current.__context__
    return False
