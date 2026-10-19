"""题目向量全量重建与绑定原子切换。"""

import json
import uuid
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import and_, delete, func, inspect, or_, select, text, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import Connection
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm.attributes import set_committed_value

from app.api.dependencies import Identity, UserRole
from app.clients.embedding_constants import EMBEDDING_DIMENSION
from app.models import (
    AuditEvent,
    EmbeddingRebuildJob,
    EmbeddingRebuildStatus,
    ImportJob,
    ImportJobStatus,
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
from app.utils.tracing import ensure_entity_trace, normalize_trace_id, trace_context

MAX_FINAL_CATCH_UP_ROUNDS = 5


def ensure_rebuild_trace(rebuild) -> str:
    """历史任务确定性补值，保留 updated_at；由调用方原事务提交。"""
    trace_id = normalize_trace_id(getattr(rebuild, "trace_id", None))
    if trace_id is None:
        trace_id = uuid.UUID(str(rebuild.id)).hex
        state = inspect(rebuild, raiseerr=False)
        if state is not None and state.persistent and state.session is not None:
            table = state.mapper.local_table
            # Keep a trace-only restore from invoking ORM/onupdate bookkeeping.
            # Reuse the caller's session without adding locks or commits.
            set_committed_value(rebuild, "trace_id", trace_id)
            state.session.execute(
                update(table)
                .where(table.c.id == rebuild.id)
                .values(trace_id=trace_id, updated_at=table.c.updated_at)
            )
        else:
            # Transient entities and lightweight service fakes have no stored row.
            rebuild.trace_id = trace_id
    return trace_id


def create_embedding_rebuild(
    db,
    binding_id: uuid.UUID,
    *,
    expected_version: int,
    actor: Identity,
):
    """管理员创建向量重建任务：校验绑定版本与状态并登记 outbox 事件。"""
    _require_admin(actor)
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
        ensure_rebuild_trace(existing)
        return existing
    rebuild = EmbeddingRebuildJob(
        old_binding_id=old_binding.id,
        new_binding_id=new_binding.id,
        status=EmbeddingRebuildStatus.queued,
        total_count=total,
        created_by=actor.user_id,
    )
    ensure_entity_trace(rebuild)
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


def run_embedding_rebuild(db, rebuild_id: uuid.UUID, *, embed=None, embed_many=None):
    """在咨询锁保护下执行向量重建，已有实例运行时直接返回当前状态。"""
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
    with trace_context(ensure_rebuild_trace(rebuild), stage="embedding_rebuild"):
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
            _cancel(db, rebuild, new_binding)
            return rebuild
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
                new_binding = db.get(ModelBinding, rebuild.new_binding_id)
                _cancel(db, rebuild, new_binding)
                return rebuild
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
            _cancel(db, rebuild, new_binding)
            return rebuild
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
    """管理员请求取消向量重建，已结束的任务直接返回。"""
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
    ensure_rebuild_trace(rebuild)
    rebuild.cancel_requested = True
    db.add(
        AuditEvent(
            entity_type="embedding_rebuild_job",
            entity_id=rebuild.id,
            action="embedding_rebuild.cancel_requested",
            trace_id=ensure_rebuild_trace(rebuild),
            actor_user_id=actor.user_id,
            actor_role=actor.role.value,
        )
    )
    db.commit()
    return rebuild


def retry_embedding_rebuild(db, rebuild_id: uuid.UUID, *, actor: Identity):
    """管理员重试失败的向量重建，重置状态并累加重试次数。"""
    _require_admin(actor)
    rebuild = db.scalar(
        select(EmbeddingRebuildJob)
        .where(EmbeddingRebuildJob.id == rebuild_id)
        .with_for_update()
    )
    if rebuild is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding rebuild not found")
    binding = db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == rebuild.new_binding_id)
        .with_for_update()
    )
    old_binding = db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == rebuild.old_binding_id)
        .with_for_update()
    )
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
    ensure_rebuild_trace(rebuild)
    binding.status = ModelBindingStatus.rebuilding
    rebuild.status = EmbeddingRebuildStatus.queued
    rebuild.cancel_requested = False
    rebuild.retry_count += 1
    db.commit()
    return rebuild


def cleanup_binding_vectors(db, binding_id: uuid.UUID, *, actor: Identity):
    """管理员删除已退役绑定的向量，返回删除条数。"""
    _require_admin(actor)
    binding = db.scalar(
        select(ModelBinding).where(ModelBinding.id == binding_id).with_for_update()
    )
    if binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    if binding.status is not ModelBindingStatus.retired:
        raise BusinessError(
            ErrorCode.RESOURCE_IN_USE, "Binding vectors are still active"
        )
    referenced_job = db.scalar(
        select(ImportJob.id)
        .where(
            ImportJob.status.in_(
                [
                    ImportJobStatus.queued,
                    ImportJobStatus.running,
                ]
            ),
            ImportJob.stage_inputs["embedding_binding_snapshot"]["binding_id"].astext
            == str(binding.id),
        )
        .limit(1)
    )
    if referenced_job is not None:
        raise BusinessError(
            ErrorCode.RESOURCE_IN_USE,
            "Binding vectors are still referenced by an import job",
        )
    version = _embedding_version(binding)
    deleted = db.execute(
        delete(QuestionEmbedding).where(
            QuestionEmbedding.embedding_version == version,
        )
    ).rowcount
    db.commit()
    return deleted or 0


def rebuild_status(db, rebuild_id: uuid.UUID):
    """读取向量重建任务的当前状态。"""
    rebuild = db.get(EmbeddingRebuildJob, rebuild_id)
    if rebuild is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Embedding rebuild not found")
    return serialize_rebuild(rebuild)


def recoverable_embedding_rebuild_ids(db, *, limit: int = 100) -> list[uuid.UUID]:
    """列出可恢复执行的重建任务 ID（排队、运行中或取消失败）。"""
    return list(
        db.scalars(
            select(EmbeddingRebuildJob.id)
            .where(
                or_(
                    EmbeddingRebuildJob.status.in_(
                        [
                            EmbeddingRebuildStatus.queued,
                            EmbeddingRebuildStatus.running,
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
    """把重建任务序列化为接口返回结构。"""
    return {
        "id": rebuild.id,
        "trace_id": normalize_trace_id(getattr(rebuild, "trace_id", None)),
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
    db.commit()


def embedding_text(question):
    """返回正式题用于向量化的文本。"""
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
        db.rollback()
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
    db.execute(text("LOCK TABLE questions IN SHARE MODE"))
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
