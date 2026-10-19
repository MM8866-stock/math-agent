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
    _pause,
)
from app.services.imports.worker_leases import restore_import_trace
from app.utils.tracing import normalize_trace_id, trace_context
from app.tasks.celery_app import celery_app
from app.tasks.parse_tasks import dispatch_import_job, try_dispatch_import_job

logger = logging.getLogger(__name__)


def try_advance_batch(batch_id, *, dispatcher=None, trace_id: str | None = None):
    with trace_context(trace_id):
        try:
            (dispatcher or advance_import_batch_task.delay)(str(batch_id))
            return True
        except Exception as exc:
            logger.warning("Batch dispatch failed (%s); reconciliation will retry", type(exc).__name__)
            return False


@celery_app.task(name="app.tasks.advance_import_batch")
def advance_import_batch_task(batch_id: str) -> None:
    with SyncSessionLocal() as session:
        # A read before advance does not take the batch lock ahead of config locks.
        batch = session.get(ImportBatch, uuid.UUID(batch_id))
        authority = normalize_trace_id(batch.trace_id) if batch else None
        with trace_context(authority or uuid.UUID(batch_id).hex):
            job_id = advance_batch(session, uuid.UUID(batch_id))
            if job_id:
                job = session.get(ImportJob, job_id)
                with trace_context(normalize_trace_id(job.trace_id) or job.id.hex):
                    try_dispatch_import_job(job_id, dispatcher=dispatch_import_job.delay)


def reconcile_import_batch_executions(session, *, dispatcher=None) -> dict[str, int]:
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
    ready = []
    for batch in batches:
        trace_id = restore_import_trace(session, batch)
        with trace_context(trace_id):
            # Rotate the bounded scan even when the current job has an active worker.
            batch.updated_at = datetime.now(timezone.utc)
            item = session.scalar(
                select(ImportBatchItem).where(
                    ImportBatchItem.batch_id == batch.id,
                    ImportBatchItem.status == ImportBatchItemStatus.running,
                )
            )
            if item is not None:
                job = session.get(ImportJob, item.job_id) if item.job_id else None
                if job is None:
                    item.status = ImportBatchItemStatus.failed
                    item.error_code = "BATCH_ITEM_ORPHANED"
                    _pause(batch, item)
                    continue
                # A read-only job reference must not introduce batch→job lock inversion.
                with trace_context(normalize_trace_id(job.trace_id) or job.id.hex):
                    _, advance = sync_item_from_job(session, job)
                if item.status == ImportBatchItemStatus.running and job.status not in (
                    ImportJobStatus.queued,
                    ImportJobStatus.running,
                    ImportJobStatus.awaiting_region_review,
                ):
                    item.status = ImportBatchItemStatus.failed
                    item.error_code = "BATCH_ITEM_UNEXPECTED_JOB_STATUS"
                    item.error_detail = {"message": f"Job is terminal: {job.status.value}"}
                    _pause(batch, item)
                if not advance:
                    continue
            ready.append((batch.id, trace_id))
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
        with trace_context(trace_id):
            dispatched += bool(try_advance_batch(batch_id, dispatcher=dispatcher))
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
