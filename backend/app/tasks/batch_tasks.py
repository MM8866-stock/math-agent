"""Best-effort delivery backed by periodic database reconciliation."""

import logging
import uuid
from datetime import datetime, timezone

from celery.signals import worker_ready
from sqlalchemy import select

from app.database import SyncSessionLocal
from app.models import (
    ImportBatch,
    ImportBatchExecutionStatus,
    ImportBatchItem,
    ImportBatchItemStatus,
    ImportJob,
    ImportJobStatus,
)
from app.services.imports.batch_execution import (
    advance_batch,
    sync_item_from_job,
    mark_item_finished,
    _pause,
)
from app.services.imports.zjw_admission import (
    ZJW_IMPORT_MAX_ALLOWED_CONCURRENCY,
    find_waiting_zjw_batches,
    get_zjw_import_max_concurrency,
    has_free_zjw_import_slot,
)
from app.services.imports.worker_leases import restore_import_trace
from app.utils.tracing import normalize_trace_id, trace_context
from app.tasks.celery_app import celery_app
from app.tasks.parse_tasks import try_dispatch_import_job

logger = logging.getLogger(__name__)


def try_advance_batch(batch_id, *, dispatcher=None, trace_id: str | None = None) -> bool:
    with trace_context(trace_id):
        try:
            (dispatcher or advance_import_batch_task.delay)(str(batch_id))
            return True
        except Exception as exc:
            logger.warning("Batch dispatch failed (%s); reconciliation will retry", type(exc).__name__)
            return False


@celery_app.task(name="app.tasks.advance_import_batch")
def advance_import_batch_task(batch_id: str) -> None:
    parsed_id = uuid.UUID(batch_id)
    for _ in range(ZJW_IMPORT_MAX_ALLOWED_CONCURRENCY):
        next_to_wake: tuple[uuid.UUID, str] | None = None
        should_continue = False
        with SyncSessionLocal() as session:
            # A read before advance does not take the batch lock ahead of config locks.
            batch = session.get(ImportBatch, parsed_id)
            authority = normalize_trace_id(batch.trace_id) if batch else None
            with trace_context(authority or parsed_id.hex):
                job_id = advance_batch(session, parsed_id)
                if job_id is None:
                    break
                job = session.get(ImportJob, job_id)
                if job is None:
                    break
                with trace_context(normalize_trace_id(job.trace_id) or job.id.hex):
                    try_dispatch_import_job(job_id)
                if has_free_zjw_import_slot(session):
                    waiting = find_waiting_zjw_batches(session, limit=1)
                    if waiting:
                        next_batch_id, next_trace_id = waiting[0]
                        if next_batch_id == parsed_id:
                            should_continue = True
                        else:
                            next_to_wake = (next_batch_id, next_trace_id)
        if next_to_wake is not None:
            try_advance_batch(next_to_wake[0], trace_id=next_to_wake[1])
            break
        if not should_continue:
            break


def reconcile_import_batch_executions(session, *, dispatcher=None) -> dict[str, int]:
    max_concurrency = get_zjw_import_max_concurrency(session)
    batches = list(
        session.scalars(
            select(ImportBatch)
            .where(
                ImportBatch.source == "zjw",
                ImportBatch.execution_status == ImportBatchExecutionStatus.running,
            )
            .order_by(ImportBatch.updated_at, ImportBatch.id)
            .limit(50)
            .with_for_update(skip_locked=True)
        )
    )
    ready_to_complete: list[tuple[uuid.UUID, str]] = []
    ready_pending_ids: list[uuid.UUID] = []
    for batch in batches:
        trace_id = restore_import_trace(session, batch)
        with trace_context(trace_id):
            # Rotate the bounded scan even when the current jobs have active workers.
            batch.updated_at = datetime.now(timezone.utc)
            items = list(
                session.scalars(
                    select(ImportBatchItem)
                    .where(
                        ImportBatchItem.batch_id == batch.id,
                        ImportBatchItem.status == ImportBatchItemStatus.running,
                    )
                    .order_by(ImportBatchItem.source_order)
                )
            )
            active_running = 0
            for item in items:
                job = session.get(ImportJob, item.job_id) if item.job_id else None
                if job is None:
                    mark_item_finished(item, ImportBatchItemStatus.failed)
                    item.error_code = "BATCH_ITEM_ORPHANED"
                    _pause(batch, item)
                    continue
                # A read-only job reference must not introduce batch→job lock inversion.
                with trace_context(normalize_trace_id(job.trace_id) or job.id.hex):
                    sync_item_from_job(session, job)
                if item.status == ImportBatchItemStatus.running and job.status not in (
                    ImportJobStatus.queued,
                    ImportJobStatus.running,
                    ImportJobStatus.awaiting_region_review,
                ):
                    mark_item_finished(item, ImportBatchItemStatus.failed)
                    item.error_code = "BATCH_ITEM_UNEXPECTED_JOB_STATUS"
                    item.error_detail = {"message": f"Job is terminal: {job.status.value}"}
                    _pause(batch, item)
                if item.status == ImportBatchItemStatus.running:
                    active_running += 1
            if batch.execution_status != ImportBatchExecutionStatus.running:
                continue
            has_pending = (
                session.scalar(
                    select(ImportBatchItem.id)
                    .where(
                        ImportBatchItem.batch_id == batch.id,
                        ImportBatchItem.status.in_(
                            (ImportBatchItemStatus.queued, ImportBatchItemStatus.discovered)
                        ),
                    )
                    .limit(1)
                )
                is not None
            )
            if active_running == 0 and not has_pending:
                ready_to_complete.append((batch.id, trace_id))
            elif active_running < max_concurrency and has_pending:
                ready_pending_ids.append(batch.id)
    session.flush()
    ordered_pending = (
        find_waiting_zjw_batches(
            session,
            limit=len(ready_pending_ids),
            batch_ids=ready_pending_ids,
        )
        if ready_pending_ids
        else []
    )
    ready = [*ready_to_complete, *ordered_pending]
    session.commit()
    # Recover a crash between cancellation's two commits. No batch locks here.
    cancelled_jobs = list(
        session.scalars(
            select(ImportJob)
            .where(
                ImportJob.id.in_(
                    select(ImportBatchItem.job_id)
                    .join(ImportBatch, ImportBatch.id == ImportBatchItem.batch_id)
                    .where(
                        ImportBatch.execution_status
                        == ImportBatchExecutionStatus.cancelled,
                        ImportBatchItem.status == ImportBatchItemStatus.running,
                    )
                ),
            )
            .with_for_update(skip_locked=True)
        )
    )
    ended = []
    for job in cancelled_jobs:
        trace_id = restore_import_trace(session, job)
        with trace_context(trace_id):
            job.cancel_requested = True
            if job.status == ImportJobStatus.awaiting_region_review:
                job.status = ImportJobStatus.cancelled
                job.finished_at = datetime.now(timezone.utc)
            ended.append(job.id)
    session.commit()
    for job_id in ended:
        job = session.get(ImportJob, job_id)
        if job:
            with trace_context(normalize_trace_id(job.trace_id) or job.id.hex):
                sync_item_from_job(session, job)
    session.commit()
    dispatched = 0
    for batch_id, trace_id in ready:
        dispatched += try_advance_batch(batch_id, dispatcher=dispatcher, trace_id=trace_id)
    return {
        "scanned": len(batches),
        "dispatched": dispatched,
        "failed": len(ready) - dispatched,
    }


@celery_app.task(name="app.tasks.reconcile_import_batch_executions")
def reconcile_import_batch_executions_task() -> dict[str, int]:
    with SyncSessionLocal() as session:
        return reconcile_import_batch_executions(session)


@worker_ready.connect
def _reconcile_import_batches_on_worker_ready(**kwargs) -> None:
    reconcile_import_batch_executions_task.delay()
