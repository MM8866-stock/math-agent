"""Database-serialized execution of ZJW manifests (never controls discovery)."""

import uuid
from datetime import datetime, timezone

from sqlalchemy import select, update

from app.models import (
    ImportBatch,
    ImportBatchDiscoveryStatus,
    ImportBatchExecutionStatus as Execution,
    ImportBatchItem,
    ImportBatchItemStatus as ItemStatus,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
)
from app.services.audit import append_audit_event
from app.services.imports.ai_review_config import uses_solution_locator
from app.services.imports.batch_config_refresh import item_execution_payload
from app.services.imports.recognition import (
    PIPELINE_ZJW_QUESTION, locating_pending_error, pipeline_version,
    require_zjw_solution_locator, retired_recognition_error,
)
from app.services.imports.submission import (
    build_zjw_stage_inputs,
    zjw_paper_blocks_admission,
)
from app.services.settings.binding_references import lock_owner_configuration
from app.utils.errors import BusinessError, ErrorCode
from app.services.imports.worker_leases import restore_import_trace
from app.utils.tracing import ensure_entity_trace, trace_context

def _now():
    return datetime.now(timezone.utc)


def _batch_execution_error(inputs) -> str | None:
    """批次条目从头执行，已退役模型快照或定位协议须用新批次。"""
    retired = retired_recognition_error(inputs)
    if retired:
        return retired
    try:
        resolved = pipeline_version(inputs)
    except BusinessError:
        return None
    first_stage = "extracting_questions" if resolved == PIPELINE_ZJW_QUESTION else "preparing_pdf"
    return locating_pending_error(inputs, first_stage)


def _check_solution_resume(job, item, stage_inputs):
    from app.services.imports.ai_review_recovery import recovery_pipeline_state

    if (job.status != ImportJobStatus.failed or job.paper_id != item.paper_id or job.batch_id != item.batch_id
            or job.job_type != ImportJobType.initial_import or job.stage_inputs != stage_inputs
            or not uses_solution_locator(stage_inputs)):
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "原解析任务或冻结配置已变化，未重新上传")
    if recovery_pipeline_state(job) is not None:
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "AI 重审仍需继续处理，请从原任务重试")
    if job.current_stage == ImportJobStage.extracting_questions:
        require_zjw_solution_locator(stage_inputs)


def _pause(batch, item):
    if batch.execution_status == Execution.running:
        batch.execution_status = Execution.paused
        batch.paused_at = _now()
        batch.execution_error = {
            "item_id": str(item.id),
            "job_id": str(item.job_id) if item.job_id else None,
            "error_code": item.error_code,
            "message": (item.error_detail or {}).get("message", item.error_code),
        }


def advance_batch(session, batch_id: uuid.UUID) -> uuid.UUID | None:
    # Discovery also takes configuration locks before its batch and Paper.
    # Taking a new Paper lock before the embedding binding would invert that order.
    lock_owner_configuration(
        session, owner_type="import_batch", owner_id=batch_id,
        extra_purposes=["question_embedding"],
    )
    batch = session.get(
        ImportBatch, batch_id, with_for_update=True, populate_existing=True
    )
    if batch is None:
        session.commit()
        return None
    trace_id = restore_import_trace(session, batch)
    with trace_context(trace_id):
        return _advance_locked_batch(session, batch_id, batch)


def _advance_locked_batch(session, batch_id: uuid.UUID, batch: ImportBatch) -> uuid.UUID | None:
    if (
        batch.source != "zjw"
        or batch.execution_status != Execution.running
    ):
        session.commit()
        return None
    base = select(ImportBatchItem).where(ImportBatchItem.batch_id == batch_id)
    if session.scalar(base.where(ImportBatchItem.status == ItemStatus.running)):
        session.commit()
        return None
    queued = (
        base.where(ImportBatchItem.status == ItemStatus.queued)
        .order_by(ImportBatchItem.source_order)
        .limit(1)
    )
    item = session.scalar(queued)
    if item is None:
        session.execute(
            update(ImportBatchItem)
            .where(
                ImportBatchItem.batch_id == batch_id,
                ImportBatchItem.status == ItemStatus.discovered,
            )
            .values(status=ItemStatus.queued, version=ImportBatchItem.version + 1)
        )
        item = session.scalar(queued)
    if item is None:
        batch.execution_status = Execution.completed
        batch.completed_at = _now()
        session.commit()
        return None
    # Same order as discovery/controls: own batch/item, then Paper. Admission
    # reads other jobs/items without locking them, never acquiring another batch.
    paper = (
        session.get(Paper, item.paper_id, with_for_update=True, populate_existing=True)
        if item.paper_id else None
    )
    if paper is None:
        item.status = ItemStatus.failed
        item.error_code = "BATCH_ITEM_ORPHANED"
        _pause(batch, item)
        session.commit()
        return None
    if zjw_paper_blocks_admission(session, paper.id, exclude_item_id=item.id):
        # Old persisted retries may predate Paper-level admission. Consume the
        # duplicate safely; beat can continue the next item, with no second job.
        item.status = ItemStatus.duplicate
        item.error_code = item.error_detail = item.job_id = None
        session.commit()
        return None
    try:
        payload = item_execution_payload(batch.input_payload or {}, item.id)
        snapshot = payload.get("embedding_binding_snapshot")
        if not isinstance(snapshot, dict):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "批次缺少冻结向量配置，请显式创建当前配置的新批次")
        from app.services.settings.binding_references import lock_snapshot_scopes

        # 只在选中具体条目后检查其历史快照，失效只暂停该条目而非阻塞有效条目。
        lock_snapshot_scopes(session, [snapshot])
        if reason := _batch_execution_error(payload):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, reason)
        stage_inputs = build_zjw_stage_inputs(
            payload,
            paper=item,
            snapshot=snapshot,
            source_request_policy=payload.get("source_request_policy"),
        )
        resolved = pipeline_version(payload)
        if item.job_id is not None:
            # 重试清单仍占用唯一串行名额。按 job→batch 锁序收尾的事务不能在此被反向等待。
            job = session.scalar(select(ImportJob).where(ImportJob.id == item.job_id)
                                 .with_for_update(skip_locked=True).execution_options(populate_existing=True))
            if job is None:
                session.rollback()
                return None
            _check_solution_resume(job, item, stage_inputs)
            job.retry_count += 1
            job.status = ImportJobStatus.queued
            job.cancel_requested = False
            job.finished_at = job.celery_task_id = job.error_code = job.error_detail = None
        else:
            require_zjw_solution_locator(stage_inputs)
            job = ImportJob(
                batch_id=batch_id,
                paper_id=paper.id,
                job_type=ImportJobType.initial_import,
                source_url=item.source_url,
                status=ImportJobStatus.queued,
                current_stage=ImportJobStage.extracting_questions
                if resolved == PIPELINE_ZJW_QUESTION
                else ImportJobStage.preparing_pdf,
                stage_inputs=stage_inputs,
                stage_states={},
                stage_outputs={},
            )
    except BusinessError as exc:
        item.status = ItemStatus.failed
        item.error_code = (
            exc.code.value if hasattr(exc.code, "value") else str(exc.code)
        )
        item.error_detail = {"message": exc.message}
        _pause(batch, item)
        session.commit()
        return None
    ensure_entity_trace(job, inherited_trace_id=batch.trace_id)
    session.add(job)
    session.flush()
    paper.created_by_job_id = job.id
    result = session.execute(
        update(ImportBatchItem)
        .where(
            ImportBatchItem.id == item.id, ImportBatchItem.status == ItemStatus.queued
        )
        .values(
            status=ItemStatus.running,
            job_id=job.id,
            updated_at=_now(),
            version=ImportBatchItem.version + 1,
        )
    )
    if result.rowcount != 1:
        session.rollback()
        return None
    job_id = job.id
    session.commit()
    return job_id


def sync_item_from_job(session, job: ImportJob) -> tuple[uuid.UUID | None, bool]:
    states = {
        ImportJobStatus.succeeded: ItemStatus.awaiting_review,
        ImportJobStatus.failed: ItemStatus.failed,
        ImportJobStatus.cancelled: ItemStatus.cancelled,
        ImportJobStatus.skipped_duplicate: ItemStatus.skipped,
    }
    if job.status not in states or job.batch_id is None:
        return None, False
    # Same lock order as controls and reconciliation: batch, then item.
    batch = session.get(
        ImportBatch, job.batch_id, with_for_update=True, populate_existing=True
    )
    if batch is None:
        return None, False
    restore_import_trace(session, batch)
    recovery = (job.stage_states or {}).get("ai_review_recovery")
    if isinstance(recovery, dict) and recovery.get("operation_id"):
        # 只同步原 marker 明确绑定且仍属于本 job/paper 的未终结 item；
        # 不领取整批 running 名额，也绝不推进批次。继续沿用 batch→item 锁序。
        item = session.scalar(select(ImportBatchItem).where(
            ImportBatchItem.batch_id == job.batch_id,
            ImportBatchItem.job_id == job.id,
            ImportBatchItem.paper_id == job.paper_id,
        ).with_for_update())
        if (item is not None and str(item.id) == recovery.get("manifest_item_id")
                and item.status in {ItemStatus.failed, ItemStatus.awaiting_review}):
            if job.status == ImportJobStatus.succeeded:
                item.status = ItemStatus.awaiting_review
                item.error_code, item.error_detail = None, None
            elif job.status == ImportJobStatus.failed:
                item.status = ItemStatus.failed
                item.error_code, item.error_detail = job.error_code, job.error_detail
            elif job.status == ImportJobStatus.cancelled:
                item.status = ItemStatus.cancelled
            return batch.id, False
    item = session.scalar(
        select(ImportBatchItem)
        .where(
            ImportBatchItem.job_id == job.id,
            ImportBatchItem.status == ItemStatus.running,
        )
        .with_for_update()
    )
    if item is None:
        return None, False
    item.status = states[job.status]
    if job.status == ImportJobStatus.failed:
        item.error_code, item.error_detail = job.error_code, job.error_detail
        _pause(batch, item)
        return batch.id, False
    return batch.id, batch.execution_status == Execution.running


async def _batch(db, batch_id, identity):
    batch = await db.scalar(
        select(ImportBatch)
        .where(ImportBatch.id == batch_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if batch is None or batch.source != "zjw":
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "ZJW batch not found")
    if identity.role.value != "admin" and batch.created_by != identity.user_id:
        raise BusinessError(
            ErrorCode.PERMISSION_DENIED,
            "Only the owner or administrator may control this batch",
        )
    await db.run_sync(lambda sync: restore_import_trace(sync, batch))
    return batch


def _conflict(message):
    raise BusinessError(ErrorCode.IDEMPOTENCY_CONFLICT, message)


async def _audit(db, batch, identity, action, item=None):
    with trace_context(batch.trace_id):
        await append_audit_event(
            db,
            entity_type="import_batch_item" if item else "import_batch",
            entity_id=item.id if item else batch.id,
            actor=identity,
            action=action,
        )
        await db.commit()
        await db.refresh(item if item else batch)


async def _reject_retired_pending_items(db, batch) -> None:
    """发现或排队条目尚未创建任务，启动前校验其批次快照。"""
    payload = batch.input_payload or {}
    pending = await db.scalars(
        select(ImportBatchItem.id).where(
            ImportBatchItem.batch_id == batch.id,
            ImportBatchItem.status.in_((ItemStatus.discovered, ItemStatus.queued)),
        )
    )
    for item_id in pending:
        if item_reason := _batch_execution_error(item_execution_payload(payload, item_id)):
            raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, item_reason)


async def start_batch_execution(db, *, batch_id, identity) -> ImportBatch:
    batch = await _batch(db, batch_id, identity)
    if batch.discovery_status != ImportBatchDiscoveryStatus.completed:
        _conflict("Manifest is not ready; discovery must complete first")
    if batch.execution_status not in (Execution.idle, Execution.running):
        _conflict(
            "Use resume for paused batches; completed/cancelled batches cannot start"
        )
    await _reject_retired_pending_items(db, batch)
    await db.execute(
        update(ImportBatch)
        .where(
            ImportBatch.id == batch_id, ImportBatch.execution_status == Execution.idle
        )
        .values(
            execution_status=Execution.running,
            started_at=_now(),
            version=ImportBatch.version + 1,
        )
    )
    await db.execute(
        update(ImportBatchItem)
        .where(
            ImportBatchItem.batch_id == batch_id,
            ImportBatchItem.status == ItemStatus.discovered,
        )
        .values(status=ItemStatus.queued, version=ImportBatchItem.version + 1)
    )
    await _audit(db, batch, identity, "import.batch_execution_started")
    return batch


async def resume_batch_execution(db, *, batch_id, identity) -> ImportBatch:
    batch = await _batch(db, batch_id, identity)
    if batch.execution_status not in (Execution.paused, Execution.running):
        _conflict("Only paused batches can resume")
    await _reject_retired_pending_items(db, batch)
    await db.execute(
        update(ImportBatch)
        .where(
            ImportBatch.id == batch_id, ImportBatch.execution_status == Execution.paused
        )
        .values(
            execution_status=Execution.running,
            paused_at=None,
            execution_error=None,
            version=ImportBatch.version + 1,
        )
    )
    await _audit(db, batch, identity, "import.batch_execution_resumed")
    return batch


async def cancel_batch_execution(db, *, batch_id, identity) -> ImportBatch:
    batch = await _batch(db, batch_id, identity)
    if batch.execution_status == Execution.completed:
        _conflict("Completed batches cannot be cancelled")
    await db.execute(
        update(ImportBatch)
        .where(
            ImportBatch.id == batch_id,
            ImportBatch.execution_status.in_(
                (Execution.idle, Execution.running, Execution.paused)
            ),
        )
        .values(execution_status=Execution.cancelled, version=ImportBatch.version + 1)
    )
    await db.execute(
        update(ImportBatchItem)
        .where(
            ImportBatchItem.batch_id == batch_id,
            ImportBatchItem.status.in_((ItemStatus.discovered, ItemStatus.queued)),
        )
        .values(status=ItemStatus.cancelled, version=ImportBatchItem.version + 1)
    )
    # Release the batch lock before acquiring job locks (deletion locks job first).
    await _audit(db, batch, identity, "import.batch_execution_cancelled")
    await finish_batch_cancellation(db, batch_id)
    await db.refresh(batch)
    return batch


async def finish_batch_cancellation(db, batch_id):
    """Idempotent second phase; safe to replay after a process/broker failure."""
    jobs = list(
        await db.scalars(
            select(ImportJob)
            .where(
                ImportJob.id.in_(
                    select(ImportBatchItem.job_id).where(
                        ImportBatchItem.batch_id == batch_id,
                        ImportBatchItem.status == ItemStatus.running,
                    )
                ),
            )
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    )
    ended = []
    for job in jobs:
        trace_id = await db.run_sync(lambda sync: restore_import_trace(sync, job))
        with trace_context(trace_id):
            job.cancel_requested = True
            if job.status == ImportJobStatus.awaiting_region_review:
                job.status = ImportJobStatus.cancelled
                job.finished_at = _now()
            if job.status not in (ImportJobStatus.queued, ImportJobStatus.running):
                ended.append(job.id)
    await db.commit()  # no job lock is held while syncing the batch/item
    for job_id in ended:
        job = await db.get(ImportJob, job_id)
        if job is not None:
            with trace_context(job.trace_id or job.id.hex):
                await db.run_sync(lambda session: sync_item_from_job(session, job))
    await db.commit()


async def retry_batch_item(db, *, item_id, identity) -> ImportBatchItem:
    batch_id = await db.scalar(
        select(ImportBatchItem.batch_id).where(ImportBatchItem.id == item_id)
    )
    if batch_id is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Batch item not found")
    batch = await _batch(db, batch_id, identity)
    item = await db.scalar(
        select(ImportBatchItem)
        .where(ImportBatchItem.id == item_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if batch.execution_status == Execution.cancelled:
        _conflict("Cancelled batches cannot retry")
    if item.status != ItemStatus.failed:
        raise BusinessError(
            ErrorCode.TASK_NOT_RETRYABLE, "Only failed items may be retried"
        )
    payload = item_execution_payload(batch.input_payload or {}, item.id)
    if reason := _batch_execution_error(payload):
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, reason)
    paper = (
        await db.get(Paper, item.paper_id, with_for_update=True, populate_existing=True)
        if item.paper_id else None
    )
    if paper is not None and await db.run_sync(
        lambda session: zjw_paper_blocks_admission(session, paper.id, exclude_item_id=item.id)
    ):
        _conflict("Paper is already admitted by another item or has a valid import")
    # 外部回执和封存制品属于原任务。清空 job_id 会绕过已预占的上传预算。
    previous = await db.get(ImportJob, item.job_id) if item.job_id else None
    if previous is not None and uses_solution_locator(previous.stage_inputs or {}):
        expected = build_zjw_stage_inputs(
            payload, paper=item, snapshot=payload.get("embedding_binding_snapshot"),
            source_request_policy=payload.get("source_request_policy"),
        )
        _check_solution_resume(previous, item, expected)
    else:
        require_zjw_solution_locator(payload)
        item.job_id = None
    item.status, item.error_code, item.error_detail = ItemStatus.queued, None, None
    if batch.execution_status in (Execution.paused, Execution.completed):
        batch.execution_status = Execution.running
        batch.paused_at = batch.completed_at = batch.execution_error = None
    await _audit(db, batch, identity, "import.batch_item_retried", item)
    return item
