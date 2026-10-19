"""仅以 job_id 驱动的 Celery 导入入口及持久状态对账。"""

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
import logging
import uuid

from celery.signals import worker_ready
from sqlalchemy import select

from app.database import SyncSessionLocal
from app.models import ImportJob, ImportJobStatus
from app.tasks.celery_app import celery_app
from app.tasks.import_pipeline.dispatcher import run_import_job
from app.services.imports.worker_leases import restore_import_trace
from app.utils.tracing import normalize_trace_id, trace_context


logger = logging.getLogger(__name__)
IMPORT_DISPATCH_RECONCILE_AGE_SECONDS = 60
IMPORT_DISPATCH_RECONCILE_LIMIT = 100


@celery_app.task(name="app.tasks.dispatch_import_job")
def dispatch_import_job(job_id: str):
    """跑一个阶段。只有调度器返回 True 才立刻排下一次，避免单个任务跑完整条链。"""
    with SyncSessionLocal() as session:
        from app.models import ImportBatchItem, ImportBatchItemStatus, ImportJobType

        # Serialize admission with job deletion/state changes. Historical batches and
        # explicit reprocessing retain their existing dispatcher behavior.
        job = session.get(ImportJob, uuid.UUID(job_id), with_for_update=True)
        trace_id = restore_import_trace(session, job) if job else uuid.UUID(job_id).hex
        with trace_context(trace_id):
            manifest_job = (
                job is not None
                and job.job_type == ImportJobType.initial_import
                and session.scalar(
                    select(ImportBatchItem.id)
                    .where(ImportBatchItem.batch_id == job.batch_id)
                    .limit(1)
                )
                is not None
            )
            # 显式审核恢复复用当前 manifest job，但不把已完成/failed 的 item 改回
            # running（该状态参与整批串行调度）。原管线 guard 再锁 paper 校验当前性。
            from app.services.imports.ai_review_recovery import recovery_pipeline_state

            recovery = recovery_pipeline_state(job) if job is not None else None
            recovery_admitted = bool(
                manifest_job and recovery is not None
                and job.status in (ImportJobStatus.queued, ImportJobStatus.running)
                and session.scalar(select(ImportBatchItem.id).where(
                    ImportBatchItem.batch_id == job.batch_id,
                    ImportBatchItem.job_id == job.id,
                    ImportBatchItem.paper_id == job.paper_id,
                    ImportBatchItem.status.in_((ImportBatchItemStatus.failed, ImportBatchItemStatus.awaiting_review)),
                )) is not None
            )
            admitted = recovery_admitted or not manifest_job or (
                job.status in (ImportJobStatus.queued, ImportJobStatus.running)
                and session.scalar(
                    select(ImportBatchItem.id).where(
                        ImportBatchItem.batch_id == job.batch_id,
                        ImportBatchItem.job_id == job.id,
                        ImportBatchItem.status == ImportBatchItemStatus.running,
                    )
                )
                is not None
            )
            queue_next = run_import_job(session, uuid.UUID(job_id)) if admitted else False
            from app.services.imports.batch_execution import sync_item_from_job

            job = session.get(ImportJob, uuid.UUID(job_id), populate_existing=True)
            if job is not None:
                restore_import_trace(session, job)
            batch_id, should_advance = (
                sync_item_from_job(session, job) if job else (None, False)
            )
            batch_trace = None
            if batch_id is not None:
                from app.models import ImportBatch
                batch = session.get(ImportBatch, batch_id)
                batch_trace = normalize_trace_id(batch.trace_id) if batch else batch_id.hex
            session.commit()
            if should_advance:
                from app.tasks.batch_tasks import try_advance_batch

                with trace_context(batch_trace or batch_id.hex):
                    try_advance_batch(batch_id)
            if queue_next:
                try_dispatch_import_job(job_id)


def try_dispatch_import_job(
    job_id: str | uuid.UUID,
    *,
    dispatcher: Callable[[str], object] | None = None,
    trace_id: str | None = None,
) -> bool:
    """尽力即时派发；失败由数据库状态对账恢复，调用方仍返回已提交结果。"""

    send = dispatcher or dispatch_import_job.delay
    # Keep injected dispatcher(str) compatible; Celery transport reads the context.
    with trace_context(trace_id):
        try:
            send(str(job_id))
        except Exception as exc:
            logger.warning("import job dispatch failed (%s); reconciliation will retry", type(exc).__name__)
            return False
        return True


def reconcile_import_jobs(
    db,
    *,
    dispatcher: Callable[[str], object] | None = None,
    now: datetime | None = None,
    minimum_age_seconds: int = IMPORT_DISPATCH_RECONCILE_AGE_SECONDS,
    limit: int = IMPORT_DISPATCH_RECONCILE_LIMIT,
) -> dict[str, int]:
    """重新派发长时间未推进且没有有效阶段租约的导入任务。"""

    from app.services.imports.worker_leases import recover_dead_leases

    recover_dead_leases(db, dispatcher=dispatcher)
    current_time = now or datetime.now(timezone.utc)
    cutoff = current_time - timedelta(seconds=minimum_age_seconds)
    jobs = list(
        db.scalars(
            select(ImportJob)
            .where(
                ImportJob.status.in_((ImportJobStatus.queued, ImportJobStatus.running)),
                ImportJob.updated_at <= cutoff,
            )
            .order_by(ImportJob.updated_at, ImportJob.id)
            .limit(limit)
            .with_for_update(skip_locked=True)
        ).all()
    )
    dispatched = 0
    skipped_active = 0
    failed = 0
    ready = []
    for job in jobs:
        trace_id = restore_import_trace(db, job)
        with trace_context(trace_id):
            if not _job_requires_dispatch(job, now=current_time):
                skipped_active += 1
                continue
            ready.append((job.id, trace_id))
    db.commit()
    for job_id, trace_id in ready:
        with trace_context(trace_id):
            if try_dispatch_import_job(job_id, dispatcher=dispatcher):
                dispatched += 1
            else:
                failed += 1
    return {
        "scanned": len(jobs),
        "dispatched": dispatched,
        "skipped_active": skipped_active,
        "failed": failed,
    }


def _job_requires_dispatch(job: ImportJob, *, now: datetime) -> bool:
    stage = job.current_stage.value if job.current_stage is not None else None
    review = (job.stage_states or {}).get("ai_review")
    if stage == "embedding" and isinstance(review, dict) and review.get("status") == "running":
        # 先前的 recover_dead_leases 只会释放本机已证实死亡的 owner；超时、
        # 无 owner 或异机 owner 都不是死亡证据，不反复派发同一次模型审核。
        return bool(job.cancel_requested)
    if job.status is ImportJobStatus.queued:
        return True
    state = dict((job.stage_states or {}).get(stage) or {}) if stage else {}
    if state.get("status") != "running":
        return True
    raw_expiry = state.get("attempt_expires_at")
    if not isinstance(raw_expiry, str):
        return True
    try:
        expiry = datetime.fromisoformat(raw_expiry)
    except ValueError:
        return True
    if expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    return expiry <= now


@celery_app.task(name="app.tasks.reconcile_import_jobs")
def reconcile_import_jobs_task() -> dict[str, int]:
    """对账长时间未推进、且没有有效阶段租约的导入任务。"""
    with SyncSessionLocal() as session:
        return reconcile_import_jobs(session)


@worker_ready.connect
def _reconcile_import_jobs_on_worker_ready(**kwargs) -> None:
    del kwargs
    from app.services.imports.worker_leases import recover_dead_leases

    try:
        with SyncSessionLocal() as session:
            recover_dead_leases(session)
    except Exception:
        logger.exception("worker startup lease recovery failed; periodic reconciliation will retry")
    try:
        reconcile_import_jobs_task.delay()
    except Exception:
        logger.exception("worker startup reconciliation dispatch failed; beat will retry")
