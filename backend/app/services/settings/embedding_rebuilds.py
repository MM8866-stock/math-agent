"""题目向量全量重建与绑定原子切换。"""

import json
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import delete, func, select
from sqlalchemy.dialects.postgresql import insert

from app.api.dependencies import Identity, UserRole
from app.models import (
    AuditEvent,
    EmbeddingRebuildJob,
    EmbeddingRebuildStatus,
    ModelBinding,
    ModelBindingStatus,
    Question,
    QuestionEmbedding,
)
from app.services.questions.embedding_text import (
    build_embedding_text,
    embedding_content_hash,
)
from app.utils.errors import BusinessError, ErrorCode


def create_embedding_rebuild(
    db,
    binding_id: uuid.UUID,
    *,
    expected_version: int,
    actor: Identity,
):
    _require_admin(actor)
    new_binding = db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == binding_id)
        .with_for_update()
    )
    if new_binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    if new_binding.config_version != expected_version:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Model binding version conflict")
    if new_binding.status is not ModelBindingStatus.ready:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Model binding is not ready")
    old_binding = db.scalar(
        select(ModelBinding)
        .where(
            ModelBinding.purpose == new_binding.purpose,
            ModelBinding.status == ModelBindingStatus.active,
            ModelBinding.id != new_binding.id,
        )
        .with_for_update()
    )
    total = db.scalar(select(func.count(Question.id))) or 0
    if total == 0:
        if old_binding is not None:
            old_binding.status = ModelBindingStatus.retired
            old_binding.updated_by = actor.user_id
            db.flush()
        new_binding.status = ModelBindingStatus.active
        new_binding.effective_at = datetime.now(timezone.utc)
        new_binding.updated_by = actor.user_id
        db.add(
            _audit(
                new_binding.id,
                "model_binding.activated",
                actor,
                evidence={"question_count": 0},
                binding=new_binding,
            )
        )
        db.commit()
        return None
    if old_binding is None:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Active embedding binding not found")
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
    db.commit()
    return rebuild


def run_embedding_rebuild(db, rebuild_id: uuid.UUID, *, embed):
    rebuild = db.scalar(
        select(EmbeddingRebuildJob)
        .where(EmbeddingRebuildJob.id == rebuild_id)
        .with_for_update()
    )
    if rebuild is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding rebuild not found")
    old_binding = db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == rebuild.old_binding_id)
        .with_for_update()
    )
    new_binding = db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == rebuild.new_binding_id)
        .with_for_update()
    )
    if old_binding is None or new_binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding binding not found")
    version = _embedding_version(new_binding)
    if rebuild.cancel_requested:
        _cancel(db, rebuild, new_binding, version)
        return rebuild
    if rebuild.status is EmbeddingRebuildStatus.completed:
        return rebuild
    rebuild.status = EmbeddingRebuildStatus.running
    rebuild.started_at = rebuild.started_at or datetime.now(timezone.utc)
    new_binding.status = ModelBindingStatus.rebuilding
    db.commit()
    question_ids = _target_question_ids(db, rebuild)
    failures = []
    for question_id in question_ids:
        db.expire_all()
        rebuild = db.get(EmbeddingRebuildJob, rebuild_id)
        if rebuild.cancel_requested:
            new_binding = db.get(ModelBinding, rebuild.new_binding_id)
            _cancel(db, rebuild, new_binding, version)
            return rebuild
        question = db.get(Question, question_id)
        if question is None:
            continue
        try:
            vector = embed(question)
            if len(vector) != 1024:
                raise ValueError("embedding vector dimension is invalid")
            _upsert_question_embedding(db, question, new_binding, vector)
            rebuild.processed_count += 1
            rebuild.progress = Decimal(rebuild.processed_count) / Decimal(
                rebuild.total_count
            )
            db.commit()
        except Exception:
            db.rollback()
            failures.append(str(question_id))
    rebuild = db.scalar(
        select(EmbeddingRebuildJob)
        .where(EmbeddingRebuildJob.id == rebuild_id)
        .with_for_update()
    )
    new_binding = db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == rebuild.new_binding_id)
        .with_for_update()
    )
    if failures:
        rebuild.status = EmbeddingRebuildStatus.failed
        rebuild.failed_count = len(failures)
        rebuild.current_error = json.dumps(
            {"failed_question_ids": failures},
            ensure_ascii=False,
        )
        new_binding.status = ModelBindingStatus.failed
        db.commit()
        return rebuild
    vector_count = db.scalar(
        select(func.count(QuestionEmbedding.id)).where(
            QuestionEmbedding.question_id.is_not(None),
            QuestionEmbedding.embedding_version == version,
        )
    )
    question_count = db.scalar(select(func.count(Question.id))) or 0
    if vector_count != question_count:
        rebuild.status = EmbeddingRebuildStatus.failed
        rebuild.failed_count = question_count - (vector_count or 0)
        rebuild.current_error = "embedding vector count mismatch"
        new_binding.status = ModelBindingStatus.failed
        db.commit()
        return rebuild
    rebuild.status = EmbeddingRebuildStatus.ready_to_switch
    db.flush()
    old_binding = db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == rebuild.old_binding_id)
        .with_for_update()
    )
    new_binding = db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == rebuild.new_binding_id)
        .with_for_update()
    )
    if old_binding.status is not ModelBindingStatus.active:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Active binding changed")
    old_binding.status = ModelBindingStatus.retired
    db.flush()
    new_binding.status = ModelBindingStatus.active
    new_binding.effective_at = datetime.now(timezone.utc)
    rebuild.status = EmbeddingRebuildStatus.completed
    rebuild.failed_count = 0
    rebuild.progress = Decimal("1")
    rebuild.completed_at = datetime.now(timezone.utc)
    rebuild.current_error = None
    db.add(
        AuditEvent(
            entity_type="embedding_rebuild_job",
            entity_id=rebuild.id,
            action="embedding_rebuild.completed",
            actor_role="system",
            embedding_model=new_binding.model_name,
            embedding_version=version,
            evidence={"question_count": question_count},
        )
    )
    db.commit()
    return rebuild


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
    rebuild = db.scalar(
        select(EmbeddingRebuildJob)
        .where(EmbeddingRebuildJob.id == rebuild_id)
        .with_for_update()
    )
    if rebuild is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding rebuild not found")
    if rebuild.status is not EmbeddingRebuildStatus.failed:
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "Embedding rebuild is not failed")
    binding = db.get(ModelBinding, rebuild.new_binding_id)
    binding.status = ModelBindingStatus.rebuilding
    rebuild.status = EmbeddingRebuildStatus.queued
    rebuild.cancel_requested = False
    rebuild.retry_count += 1
    db.commit()
    return rebuild


def cleanup_binding_vectors(db, binding_id: uuid.UUID, *, actor: Identity):
    _require_admin(actor)
    binding = db.scalar(
        select(ModelBinding).where(ModelBinding.id == binding_id).with_for_update()
    )
    if binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    if binding.status is not ModelBindingStatus.retired:
        raise BusinessError(ErrorCode.RESOURCE_IN_USE, "Binding vectors are still active")
    version = _embedding_version(binding)
    deleted = db.execute(
        delete(QuestionEmbedding).where(
            QuestionEmbedding.question_id.is_not(None),
            QuestionEmbedding.embedding_version == version,
        )
    ).rowcount
    db.commit()
    return deleted or 0


def rebuild_status(db, rebuild_id: uuid.UUID):
    rebuild = db.get(EmbeddingRebuildJob, rebuild_id)
    if rebuild is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding rebuild not found")
    return serialize_rebuild(rebuild)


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
    content = {
        "question_type": question.question_type.value,
        "stem_text": question.stem_text,
        "options_json": question.options_json,
        "formulas": question.formulas,
    }
    statement = insert(QuestionEmbedding).values(
        question_id=question.id,
        embedding_model=binding.model_name,
        embedding_dimension=1024,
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


def _cancel(db, rebuild, new_binding, version):
    db.execute(
        delete(QuestionEmbedding).where(
            QuestionEmbedding.question_id.is_not(None),
            QuestionEmbedding.embedding_version == version,
        )
    )
    rebuild.status = EmbeddingRebuildStatus.cancelled
    rebuild.completed_at = datetime.now(timezone.utc)
    new_binding.status = ModelBindingStatus.ready
    db.commit()


def embedding_text(question):
    return build_embedding_text(
        {
            "question_type": question.question_type.value,
            "stem_text": question.stem_text,
            "options_json": question.options_json,
            "formulas": question.formulas,
        }
    )


def _embedding_version(binding):
    version = (binding.parameters or {}).get("vector_text_version")
    if not isinstance(version, str) or not version:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Embedding version is invalid")
    return version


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
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "Administrator permission required")
