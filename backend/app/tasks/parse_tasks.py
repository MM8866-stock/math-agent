"""仅以 job_id 驱动的 Celery 导入入口及持久状态对账。"""

from collections.abc import Callable
from datetime import datetime, timedelta, timezone
import logging
import uuid

from celery.signals import worker_ready
from sqlalchemy import select

from app.database import SyncSessionLocal
from app.models import ImportJob, ImportJobStatus
from app.services.imports.recognition import PIPELINE_ZJW_QUESTION
from app.tasks.celery_app import celery_app
from app.tasks.import_pipeline.dispatcher import run_import_job
from app.services.imports.worker_leases import restore_import_trace
from app.utils.tracing import normalize_trace_id, trace_context


logger = logging.getLogger(__name__)
IMPORT_DISPATCH_RECONCILE_AGE_SECONDS = 60
IMPORT_DISPATCH_RECONCILE_LIMIT = 100
_TERMINAL_JOB_STATUSES = (
    ImportJobStatus.succeeded,
    ImportJobStatus.failed,
    ImportJobStatus.cancelled,
    ImportJobStatus.skipped_duplicate,
)


@celery_app.task(name="app.tasks.dispatch_import_job")
def dispatch_import_job(job_id: str):
    """跑一个阶段。只有调度器返回 True 才立刻排下一次，避免单个任务跑完整条链。"""
    with SyncSessionLocal() as session:
        from app.models import ImportBatchItem, ImportBatchItemStatus, ImportJobType

        # Serialize admission with job deletion/state changes. Historical batches and
        # explicit reprocessing retain their existing dispatcher behavior.
        parsed_id = uuid.UUID(job_id)
        job = session.get(ImportJob, parsed_id, with_for_update=True)
        trace_id = restore_import_trace(session, job) if job else parsed_id.hex
        with trace_context(trace_id):
            manifest_job = (
                job is not None
                and job.job_type == ImportJobType.initial_import
                and job.batch_id is not None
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
            recovery_admitted = (
                manifest_job and recovery is not None
                and job.status in (ImportJobStatus.queued, ImportJobStatus.running)
                and session.scalar(select(ImportBatchItem.id).where(
                    ImportBatchItem.batch_id == job.batch_id,
                    ImportBatchItem.job_id == job.id,
                    ImportBatchItem.paper_id == job.paper_id,
                    ImportBatchItem.status.in_((ImportBatchItemStatus.failed, ImportBatchItemStatus.awaiting_review)),
                )) is not None
            )
            marker = (job.stage_states or {}).get("ai_review_recovery") if job is not None else None
            handoff = marker.get("recrop_handoff") if isinstance(marker, dict) else None
            try:
                handoff_item_id = uuid.UUID(handoff["manifest_item_id"]) if isinstance(handoff, dict) else None
            except (KeyError, TypeError, ValueError, AttributeError):
                handoff_item_id = None
            handoff_active = isinstance(handoff, dict) and handoff.get("status") == "active"
            if (
                handoff_active
                and job.status in (ImportJobStatus.queued, ImportJobStatus.running)
                and not job.cancel_requested
            ):
                from app.services.imports.ai_review_recovery import assert_recrop_handoff_current_sync
                from app.services.imports.stages.prepare_pdf import ImportStageSuperseded
                try:
                    assert_recrop_handoff_current_sync(session, job)
                except ImportStageSuperseded:
                    # 来源已被后续操作取代，不修改后继状态，也不反复派发旧阶段。
                    session.commit()
                    return
            handoff_admitted = (
                manifest_job and handoff_active and handoff_item_id is not None
                and marker.get("manifest_item_id") == str(handoff_item_id)
                and job.status in (ImportJobStatus.queued, ImportJobStatus.running)
                and job.current_stage is not None and job.current_stage.value in
                    {"extracting_questions", "embedding", "deduplicating", "routing"}
                and session.scalar(select(ImportBatchItem.id).where(
                    ImportBatchItem.batch_id == job.batch_id,
                    ImportBatchItem.job_id == job.id,
                    ImportBatchItem.paper_id == job.paper_id,
                    ImportBatchItem.status.in_((ImportBatchItemStatus.failed, ImportBatchItemStatus.awaiting_review)),
                    ImportBatchItem.id == handoff_item_id,
                )) is not None
            )
            admitted = recovery_admitted or handoff_admitted or not manifest_job or (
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
            review_only = isinstance(marker, dict) and marker.get("mode") == "current_model_review_only"
            if review_only and not marker.get("pipeline_finished_at"):
                # 重复投递包括操作结束后的迟到消息，都不能进入原下游管线。
                active = (marker.get("status") in {"pending", "running"}
                          and job.status in (ImportJobStatus.queued, ImportJobStatus.running))
                session.commit()
                if active:
                    from app.services.imports.ai_review import run_ai_review
                    from app.services.imports.ai_review_recovery import stop_review_only
                    from app.services.imports.stages.prepare_pdf import ImportStageSuperseded
                    operation_id = marker.get("operation_id")
                    try:
                        if admitted and not job.cancel_requested:
                            run_ai_review(session, parsed_id)
                        else:
                            stop_review_only(session, parsed_id, operation_id, reason="manifest_changed", invalid_only=True)
                    except ImportStageSuperseded:
                        # 其他存活执行者可能持有租约；只有取消或来源失效才能结束本操作。
                        session.rollback()
                        current = session.get(ImportJob, parsed_id, with_for_update=True, populate_existing=True)
                        from app.services.imports.ai_review_recovery import assert_recovery_current_sync
                        try:
                            if current is not None:
                                assert_recovery_current_sync(session, current)
                        except ImportStageSuperseded:
                            stop_review_only(session, parsed_id, operation_id, reason="recovery_stale", invalid_only=True)
                        else:
                            session.rollback()
                    except Exception:
                        logger.error("review-only recovery failed for job %s", job_id)
                        stop_review_only(session, parsed_id, operation_id, reason="execution_failed")
                return
            if (
                review_only
                and not handoff_active
                and job.status in (ImportJobStatus.succeeded, ImportJobStatus.failed)
            ):
                session.commit()
                return
            # 重裁已结束的迟到消息只同步结果，不能把 failed 主流程当成重试重新执行。
            was_terminal = job is not None and job.status in _TERMINAL_JOB_STATUSES
            handoff_terminal = handoff_active and was_terminal
            queue_next = run_import_job(session, parsed_id) if admitted and not handoff_terminal else False
            from app.services.imports.batch_execution import sync_item_from_job

            job = session.get(ImportJob, parsed_id, with_for_update=True, populate_existing=True)
            is_zjw_terminal = False
            if job is not None:
                restore_import_trace(session, job)
                is_zjw_terminal = (
                    (job.stage_inputs or {}).get("pipeline_version") == PIPELINE_ZJW_QUESTION
                    and job.status in _TERMINAL_JOB_STATUSES
                )
            batch_id, should_advance = (
                sync_item_from_job(session, job) if job else (None, False)
            )
            if job is not None and job.status in _TERMINAL_JOB_STATUSES:
                from app.services.imports.ai_review_recovery import finish_recrop_handoff
                finish_recrop_handoff(job)
            batch_trace = None
            if batch_id is not None:
                from app.models import ImportBatch
                batch = session.get(ImportBatch, batch_id)
                batch_trace = normalize_trace_id(batch.trace_id) if batch else batch_id.hex
            slot_released_now = is_zjw_terminal and (
                batch_id is not None or (admitted and not was_terminal)
            )
            own_batch_has_pending = False
            if should_advance and batch_id is not None:
                from app.models import (
                    ImportBatchItem as OwnPendingItem,
                    ImportBatchItemStatus as OwnPendingStatus,
                )

                own_batch_has_pending = (
                    session.scalar(
                        select(OwnPendingItem.id)
                        .where(
                            OwnPendingItem.batch_id == batch_id,
                            OwnPendingItem.status.in_(
                                (OwnPendingStatus.queued, OwnPendingStatus.discovered)
                            ),
                        )
                        .limit(1)
                    )
                    is not None
                )
            advance_own_batch = should_advance
            next_batch_to_advance: tuple[uuid.UUID, str] | None = None
            next_queued_job_to_dispatch: tuple[uuid.UUID, str] | None = None
            if slot_released_now:
                from app.services.imports.zjw_admission import find_waiting_zjw_batches
                from app.services.zjw import source_gate

                if source_gate.paused():
                    if own_batch_has_pending:
                        advance_own_batch = False
                else:
                    session.flush()
                    if own_batch_has_pending:
                        waiting = find_waiting_zjw_batches(session, limit=1)
                        if waiting:
                            winner_batch_id, winner_trace_id = waiting[0]
                            if winner_batch_id != batch_id:
                                advance_own_batch = False
                                next_batch_to_advance = (winner_batch_id, winner_trace_id)
                        else:
                            advance_own_batch = False
                    else:
                        waiting = find_waiting_zjw_batches(
                            session, limit=1, exclude_batch_id=batch_id
                        )
                        if waiting:
                            next_batch_to_advance = waiting[0]
                    if (
                        not (advance_own_batch and own_batch_has_pending)
                        and next_batch_to_advance is None
                    ):
                        from app.models import (
                            ImportBatchItem as PendingItem,
                            ImportBatchItemStatus as PendingItemStatus,
                        )

                        ready_queued_stmt = (
                            select(ImportJob.id, ImportJob.trace_id)
                            .where(
                                ImportJob.id != parsed_id,
                                ImportJob.status == ImportJobStatus.queued,
                                ImportJob.stage_inputs["pipeline_version"].astext == PIPELINE_ZJW_QUESTION,
                                (
                                    ImportJob.batch_id.is_(None)
                                    | select(PendingItem.id)
                                    .where(
                                        PendingItem.job_id == ImportJob.id,
                                        PendingItem.status == PendingItemStatus.running,
                                    )
                                    .exists()
                                ),
                            )
                            .order_by(ImportJob.created_at, ImportJob.id)
                            .limit(1)
                        )
                        qrow = session.execute(ready_queued_stmt).first()
                        if qrow is not None:
                            next_queued_job_to_dispatch = (
                                qrow[0],
                                normalize_trace_id(qrow[1]) or qrow[0].hex,
                            )
            session.commit()
            if advance_own_batch:
                from app.tasks.batch_tasks import try_advance_batch

                with trace_context(batch_trace or batch_id.hex):
                    try_advance_batch(batch_id)
            if next_batch_to_advance is not None:
                from app.tasks.batch_tasks import try_advance_batch

                with trace_context(next_batch_to_advance[1]):
                    try_advance_batch(next_batch_to_advance[0])
            elif next_queued_job_to_dispatch is not None:
                with trace_context(next_queued_job_to_dispatch[1]):
                    try_dispatch_import_job(next_queued_job_to_dispatch[0])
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
        return job.cancel_requested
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
