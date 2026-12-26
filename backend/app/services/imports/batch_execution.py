"""Database-serialized execution of ZJW manifests (never controls discovery)."""

from copy import deepcopy
import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select, update

from app.clients.retry_policy import MODEL_UPSTREAM_UNAVAILABLE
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
    PaperQuestion,
)
from app.services.audit import append_audit_event
from app.services.imports.ai_review_config import uses_solution_locator
from app.services.imports.batch_config_refresh import REFRESHES_KEY, item_execution_payload
from app.services.imports.batch_preflight import assert_preflight, run_preflight
from app.services.imports.execution_config import CONFIG_KEYS, incomplete_reason, refresh_chat_model_snapshots
from app.services.imports.recognition import (
    PIPELINE_ZJW_QUESTION, locating_pending_error, pipeline_version,
    require_zjw_solution_locator, retired_recognition_error,
)
from app.services.imports.submission import (
    ZjwBatchPolicy,
    acquire_zjw_paper,
    build_zjw_stage_inputs,
    zjw_batch_grade,
    zjw_batch_subject,
    zjw_paper_blocks_admission,
)
from app.services.imports.zjw_discovery import DiscoveredPaper
from app.services.subjects import (
    SHANGHAI_REGION,
    find_shanghai_region_conflict,
    find_source_grade_conflict,
    is_shanghai_rollout_subject,
    normalize_shanghai_high_school_stage,
    same_subject,
    shanghai_rollout_label,
)
from app.services.settings.binding_references import lock_owner_configuration
from app.services.zjw.url_rules import extract_source_external_id, require_detail_url
from app.utils.errors import BusinessError, ErrorCode
from app.services.imports.worker_leases import restore_import_trace
from app.services.imports.zjw_admission import (
    admit_zjw_import,
    get_zjw_import_max_concurrency,
)
from app.utils.tracing import ensure_entity_trace, trace_context

_NON_RETRYABLE_CONFLICT_CODES = frozenset({
    "PAPER_SUBJECT_CONFLICT",
    "ZJW_SOURCE_GRADE_CONFLICT",
    "ZJW_SOURCE_REGION_CONFLICT",
})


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


def _can_resume_item_job_in_place(job, item, stage_inputs) -> bool:
    """判定失败的清单任务是否与条目及冻结配置一致，可直接原地重试而不另建记录。"""
    from app.services.imports.ai_review_recovery import recovery_pipeline_state

    return (
        job.status == ImportJobStatus.failed
        and job.paper_id == item.paper_id
        and job.batch_id == item.batch_id
        and job.job_type == ImportJobType.initial_import
        and job.stage_inputs == stage_inputs
        and recovery_pipeline_state(job) is None
    )


def _check_in_place_resume(job, item, stage_inputs) -> None:
    if not _can_resume_item_job_in_place(job, item, stage_inputs):
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "原任务或冻结配置已变化，请刷新后重试")
    if job.current_stage == ImportJobStage.extracting_questions:
        require_zjw_solution_locator(stage_inputs)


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


# 来源或服务级故障，以及原因未知的内部错误：后面的条目大概率同样失败，继续只会扩大损失
# （费用、限流、登录封禁），未知错误也不能被当成偶发而跳过，必须暂停批次。
# 其余失败只与这一份试卷有关（模型对某题超时、个别图片取不到、内容与批次范围冲突等），记录后继续下一份。
PAUSING_FAILURES = frozenset({
    "IMPORT_STAGE_UNEXPECTED",
    "PIPELINE_STAGE_UNSUPPORTED",
    "BATCH_ITEM_ORPHANED",
    "BATCH_ITEM_UNEXPECTED_JOB_STATUS",
    "ZJW_SOURCE_RESTRICTED",
    "ZJW_RATE_LIMITED",
    "ZJW_COOKIE_UNAVAILABLE",
    "ZJW_SOURCE_PAUSED",
    MODEL_UPSTREAM_UNAVAILABLE,
    "MODEL_NOT_CONFIGURED",
    "RECOGNITION_MODEL_UNAVAILABLE",
    "MINERU_NOT_CONFIGURED",
    "MINERU_TOKEN_EXPIRED",
    "ZJW_MINERU_CONFIG_INVALID",
    "IMPORT_RECOGNITION_RETIRED",
    "EMBEDDING_DATABASE_UNAVAILABLE",
    "EMBEDDING_SNAPSHOT_MISSING",
})
# 同一错误码连续失败这么多个条目，视为系统性故障而非偶发，仍暂停批次。
ITEM_FAILURE_STREAK_LIMIT = 3
_EXECUTED = (ItemStatus.awaiting_review, ItemStatus.failed)


def mark_item_finished(item, status) -> None:
    """条目进入执行终态。

    updated_at 默认取事务开始时间，并发收尾时与实际完成顺序不一致；调用方此时已持有批次锁，
    用语句执行时刻即为真实结束顺序，连续失败判断依赖它。
    """
    item.status = status
    item.updated_at = func.clock_timestamp()


def failure_scope(error_code: str | None) -> str:
    """失败范围：batch 暂停整批，item 只影响当前试卷。"""
    return "batch" if error_code in PAUSING_FAILURES else "item"


def _failure_pauses_batch(session, batch, item) -> bool:
    """暂停类失败，或同一错误码已连续失败到上限时暂停批次。"""
    if failure_scope(item.error_code) == "batch":
        return True
    recent = session.scalars(
        select(ImportBatchItem)
        # 只看真正执行过的结果；跳过的重复卷、受限与取消条目既不算成功也不打断连续失败。
        .where(ImportBatchItem.batch_id == batch.id, ImportBatchItem.status.in_(_EXECUTED))
        .order_by(ImportBatchItem.updated_at.desc(), ImportBatchItem.source_order.desc())
        .limit(ITEM_FAILURE_STREAK_LIMIT)
    ).all()
    return len(recent) == ITEM_FAILURE_STREAK_LIMIT and all(
        row.status == ItemStatus.failed and row.error_code == item.error_code for row in recent
    )


def _pause_if_systemic(session, batch, item) -> None:
    """试卷自身的准入冲突只标记该条目，除非构成来源级或连续同码失败。"""
    session.flush()
    if _failure_pauses_batch(session, batch, item):
        _pause(batch, item)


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
    max_concurrency = get_zjw_import_max_concurrency(session)
    running_count = int(
        session.scalar(
            select(func.count(ImportBatchItem.id)).where(
                ImportBatchItem.batch_id == batch_id,
                ImportBatchItem.status == ItemStatus.running,
            )
        )
        or 0
    )
    if running_count >= max_concurrency:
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
        if running_count == 0:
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
        mark_item_finished(item, ItemStatus.failed)
        item.error_code = "BATCH_ITEM_ORPHANED"
        _pause_if_systemic(session, batch, item)
        session.commit()
        return None
    batch_subject = zjw_batch_subject(batch.input_payload or {})
    if not same_subject(paper.subject, batch_subject):
        mark_item_finished(item, ItemStatus.failed)
        item.error_code = "PAPER_SUBJECT_CONFLICT"
        item.error_detail = {
            "message": f"试卷学科（{paper.subject}）与批次学科（{batch_subject}）不一致，已阻止执行",
            "existing_subject": paper.subject,
            "requested_subject": batch_subject,
            "retryable": False,
        }
        _pause_if_systemic(session, batch, item)
        session.commit()
        return None
    batch_grade = zjw_batch_grade(batch.input_payload or {})
    if batch_grade is not None:
        conflict_grade = find_source_grade_conflict(
            batch_grade,
            title=item.paper_title or paper.source_title or paper.paper_title,
            raw_grade=paper.source_raw_grade,
            existing_grade=paper.grade,
        )
        if conflict_grade is not None:
            mark_item_finished(item, ItemStatus.failed)
            item.error_code = "ZJW_SOURCE_GRADE_CONFLICT"
            item.error_detail = {
                "message": f"试卷年级（{conflict_grade}）与批次指定年级（{batch_grade}）冲突，已阻止执行",
                "expected_grade": batch_grade,
                "source_grade": conflict_grade,
                "retryable": False,
            }
            _pause_if_systemic(session, batch, item)
            session.commit()
            return None
        if not paper.grade:
            paper.grade = batch_grade
    if is_shanghai_rollout_subject(batch_subject):
        conflict_region = (
            find_shanghai_region_conflict(
                title=item.paper_title,
                existing_region=paper.region,
            )
            or find_shanghai_region_conflict(
                title=paper.source_title or paper.paper_title,
            )
        )
        if conflict_region is None:
            prior_region_rejected = session.scalar(
                select(ImportJob.id)
                .where(
                    ImportJob.paper_id == paper.id,
                    ImportJob.error_code == "ZJW_SOURCE_REGION_CONFLICT",
                )
                .limit(1)
            )
            if prior_region_rejected is not None:
                conflict_region = "非上海地区"
        if conflict_region is not None:
            mark_item_finished(item, ItemStatus.failed)
            item.error_code = "ZJW_SOURCE_REGION_CONFLICT"
            item.error_detail = {
                "message": f"试卷地区（{conflict_region}）不在{shanghai_rollout_label(batch_subject)}收卷范围内，已阻止执行",
                "expected_region": SHANGHAI_REGION,
                "source_region": conflict_region,
                "retryable": False,
            }
            _pause_if_systemic(session, batch, item)
            session.commit()
            return None
        paper.stage = normalize_shanghai_high_school_stage(paper.stage, subject=batch_subject)
        if not paper.region:
            paper.region = SHANGHAI_REGION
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
        if not admit_zjw_import(session, stage_inputs):
            # 与同批或全库已有运行项共享全局并发上限，超限保持 queued 交给对账或终态唤醒推进。
            session.commit()
            return None
        if item.job_id is not None:
            # 重试清单仍占用唯一串行名额。按 job→batch 锁序收尾的事务不能在此被反向等待。
            job = session.scalar(select(ImportJob).where(ImportJob.id == item.job_id)
                                 .with_for_update(skip_locked=True).execution_options(populate_existing=True))
            if job is None:
                session.rollback()
                return None
            if uses_solution_locator(job.stage_inputs or {}):
                _check_solution_resume(job, item, stage_inputs)
            else:
                _check_in_place_resume(job, item, stage_inputs)
            from app.models import AuditEvent
            from app.services.imports.ai_review import reset_failed_ai_review_for_retry

            if ai_review_reset := reset_failed_ai_review_for_retry(job):
                session.add(AuditEvent(
                    entity_type="import_job",
                    entity_id=job.id,
                    action="import.ai_review_budget_reset",
                    actor_role="system",
                    import_job_id=job.id,
                    paper_id=job.paper_id,
                    evidence=ai_review_reset,
                ))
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
        mark_item_finished(item, ItemStatus.failed)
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
    from app.services.imports.deletion import prune_superseded_failed_jobs_sync

    prune_superseded_failed_jobs_sync(
        session,
        paper_id=paper.id,
        keep_job_id=job.id,
        supersede_batch_items=False,
        delete_empty_batches=False,
        skip_locked_jobs=True,
    )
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
                mark_item_finished(item, ItemStatus.awaiting_review)
                item.error_code, item.error_detail = None, None
            elif job.status == ImportJobStatus.failed:
                mark_item_finished(item, ItemStatus.failed)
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
    mark_item_finished(item, states[job.status])
    if job.status == ImportJobStatus.failed:
        item.error_code, item.error_detail = job.error_code, job.error_detail
        session.flush()
        if _failure_pauses_batch(session, batch, item):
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
    if batch.execution_status == Execution.idle:
        assert_preflight(await run_preflight(db, batch))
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
    if batch.execution_status == Execution.paused:
        assert_preflight(await run_preflight(db, batch))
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


def _validate_restore_config(item, payload) -> None:
    """补建会重新发起付费调用，先按原条目的快照验证，不切换到当前配置。"""
    if pipeline_version(payload) != PIPELINE_ZJW_QUESTION:
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "仅支持从逐题导入清单补建试卷")
    if reason := incomplete_reason(payload):
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, reason)
    policy = payload.get("source_request_policy")
    try:
        ZjwBatchPolicy(
            request_interval_min_seconds=policy["min_seconds"],
            request_interval_max_seconds=policy["max_seconds"],
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "清单的采集等待策略不完整，不能补建试卷") from exc
    inputs = build_zjw_stage_inputs(
        payload, paper=item, snapshot=payload["embedding_binding_snapshot"], source_request_policy=policy,
    )
    require_zjw_solution_locator(inputs)


async def _restore_item_paper(db, batch, item, payload) -> tuple[Paper, bool]:
    """仅允许用户重试已失去任务和试卷的失败项，自动调度不得补建。"""
    if batch.discovery_status != ImportBatchDiscoveryStatus.completed or batch.execution_status == Execution.idle:
        _conflict("清单未完成发现或尚未开始处理，不能补建试卷")
    try:
        url = require_detail_url(item.source_url).normalized_url
    except ValueError:
        url = None
    if (not url or url != item.source_url or url != item.canonical_url
            or extract_source_external_id(url) != item.source_external_id):
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "清单试卷来源缺失或不一致，不能补建试卷")
    _validate_restore_config(item, payload)
    source = DiscoveredPaper(url, url, item.source_external_id, item.paper_title, None)
    batch_subject = zjw_batch_subject(payload)
    batch_grade = zjw_batch_grade(payload)
    # 标题冲突时只可复用已有详情页年级证据的试卷，不允许凭标题新建。
    pre_grade_conflict = find_source_grade_conflict(batch_grade, title=item.paper_title)
    if is_shanghai_rollout_subject(batch_subject):
        pre_region_conflict = find_shanghai_region_conflict(title=item.paper_title)
        if pre_region_conflict is not None:
            raise BusinessError(
                ErrorCode.TASK_NOT_RETRYABLE,
                f"来源地区（{pre_region_conflict}）不在{shanghai_rollout_label(batch_subject)}收卷范围内，不能补建试卷",
            )
    paper, created = await acquire_zjw_paper(
        db, source, subject=batch_subject, grade=batch_grade, allow_create=pre_grade_conflict is None,
    )
    if paper is None and pre_grade_conflict is not None:
        raise BusinessError(
            ErrorCode.TASK_NOT_RETRYABLE,
            f"来源年级（{pre_grade_conflict}）与批次指定年级（{batch_grade}）冲突，不能补建试卷",
        )
    if paper is None or paper.canonical_url != url or paper.source_external_id != item.source_external_id:
        _conflict("已存在来源标识不一致的试卷，不能补建")
    if not same_subject(paper.subject, batch_subject):
        raise BusinessError(
            ErrorCode.TASK_NOT_RETRYABLE,
            f"同来源试卷已按学科 {paper.subject} 记录，不能按 {batch_subject} 补建",
        )
    if batch_grade is not None:
        conflict_grade = (
            find_source_grade_conflict(
                batch_grade,
                title=item.paper_title,
                raw_grade=paper.source_raw_grade,
                existing_grade=paper.grade if not created else None,
            )
            or find_source_grade_conflict(
                batch_grade,
                title=paper.source_title or paper.paper_title,
                raw_grade=paper.source_raw_grade,
            )
        )
        if conflict_grade is not None:
            raise BusinessError(
                ErrorCode.TASK_NOT_RETRYABLE,
                f"来源年级（{conflict_grade}）与批次指定年级（{batch_grade}）冲突，不能补建试卷",
            )
    if is_shanghai_rollout_subject(batch_subject):
        conflict_region = (
            find_shanghai_region_conflict(
                title=item.paper_title,
                existing_region=paper.region if not created else None,
            )
            or find_shanghai_region_conflict(
                title=paper.source_title or paper.paper_title,
            )
        )
        if conflict_region is None and not created:
            prior_region_rejected = await db.scalar(
                select(ImportJob.id)
                .where(
                    ImportJob.paper_id == paper.id,
                    ImportJob.error_code == "ZJW_SOURCE_REGION_CONFLICT",
                )
                .limit(1)
            )
            if prior_region_rejected is not None:
                conflict_region = "非上海地区"
        if conflict_region is not None:
            raise BusinessError(
                ErrorCode.TASK_NOT_RETRYABLE,
                f"来源地区（{conflict_region}）不在{shanghai_rollout_label(batch_subject)}收卷范围内，不能补建试卷",
            )
    # 删除导入记录可保留正式题目，即使没有任务也不能把有题的卷当作空占位。
    if not created and (paper.current_result_job_id is not None or await db.scalar(
        select(PaperQuestion.id).where(PaperQuestion.paper_id == paper.id).limit(1)
    )):
        _conflict("同来源试卷已有正式结果，不能补建")
    if not created:
        if batch_grade is not None and not paper.grade:
            paper.grade = batch_grade
        if is_shanghai_rollout_subject(batch_subject):
            paper.stage = normalize_shanghai_high_school_stage(paper.stage, subject=batch_subject)
            if not paper.region:
                paper.region = SHANGHAI_REGION
    return paper, created


def failure_requires_confirmation(item) -> bool:
    """判定失败条目重试前是否需要高风险失败核对（与 _require_failure_confirmation 同源）。"""
    detail = getattr(item, "error_detail", None)
    detail_dict = detail if isinstance(detail, dict) else {}
    return detail_dict.get("retryable") is False or getattr(item, "error_code", None) in {
        "ZJW_SOURCE_RESTRICTED",
        "ZJW_RATE_LIMITED",
        "ZJW_VISION_RESULT_UNKNOWN",
        "ZJW_COOKIE_UNAVAILABLE",
        *_NON_RETRYABLE_CONFLICT_CODES,
    }


def _require_failure_confirmation(item, acknowledged_failure_at: datetime | None):
    """仅确认刚看到的这一轮失败。旧脚本、过期页面都不能默默重置调用预算。"""
    if acknowledged_failure_at is not None and acknowledged_failure_at != item.updated_at:
        _conflict("失败记录已变化，请刷新后重新核对")
    if failure_requires_confirmation(item) and acknowledged_failure_at is None:
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "请先核对来源权限、失败原因及可能的模型费用，再确认本次重试")


async def retry_batch_item(
    db,
    *,
    item_id,
    identity,
    rebuild_missing: bool = False,
    acknowledged_failure_at: datetime | None = None,
    expected_job_id: uuid.UUID | None = None,
) -> ImportBatchItem:
    batch_id = await db.scalar(
        select(ImportBatchItem.batch_id).where(ImportBatchItem.id == item_id)
    )
    if batch_id is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Batch item not found")
    batch = await _batch(db, batch_id, identity)
    item = await db.scalar(
        select(ImportBatchItem)
        .where(ImportBatchItem.id == item_id, ImportBatchItem.batch_id == batch.id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if item is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Batch item not found")
    if batch.execution_status == Execution.cancelled:
        _conflict("Cancelled batches cannot retry")
    if batch.execution_status == Execution.idle:
        _conflict("批次尚未开始处理，不能重试条目")
    if item.status != ItemStatus.failed:
        raise BusinessError(
            ErrorCode.TASK_NOT_RETRYABLE, "Only failed items may be retried"
        )
    if item.error_code in _NON_RETRYABLE_CONFLICT_CODES:
        raise BusinessError(
            ErrorCode.TASK_NOT_RETRYABLE,
            "来源学科、年级或地区与当前批次范围冲突，不能重试",
        )
    if expected_job_id is not None and item.job_id != expected_job_id:
        _conflict("原任务关联已变化，请刷新后重试")
    if not rebuild_missing:
        _require_failure_confirmation(item, acknowledged_failure_at)
    # 页面读取后可能发生删除或补建，锁内重新核对用户确认的操作，不能互相降级。
    if rebuild_missing and (item.paper_id is not None or item.job_id is not None):
        _conflict("条目仍关联试卷或任务，不能重建，请刷新清单")
    if not rebuild_missing and item.paper_id is None:
        _conflict("原试卷已删除，请刷新清单后确认重建试卷")
    payload = item_execution_payload(batch.input_payload or {}, item.id)
    if reason := _batch_execution_error(payload):
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, reason)
    if batch.execution_status in (Execution.paused, Execution.completed):
        # 重试会让停下的批次重新运行，与启动、恢复使用同一套开跑前检查。
        assert_preflight(await run_preflight(db, batch))
    if rebuild_missing:
        paper, created = await _restore_item_paper(db, batch, item, payload)
    else:
        paper = await db.get(Paper, item.paper_id, with_for_update=True, populate_existing=True)
        if paper is None:
            _conflict("试卷关联已变化，请刷新清单")
        batch_subject = zjw_batch_subject(payload)
        if not same_subject(paper.subject, batch_subject):
            raise BusinessError(
                ErrorCode.TASK_NOT_RETRYABLE,
                f"试卷学科（{paper.subject}）与批次学科（{batch_subject}）不一致，不能重试",
            )
        batch_grade = zjw_batch_grade(payload)
        if batch_grade is not None:
            conflict_grade = (
                find_source_grade_conflict(
                    batch_grade,
                    title=item.paper_title,
                    raw_grade=paper.source_raw_grade,
                    existing_grade=paper.grade,
                )
                or find_source_grade_conflict(
                    batch_grade,
                    title=paper.source_title or paper.paper_title,
                    raw_grade=paper.source_raw_grade,
                )
            )
            if conflict_grade is not None:
                raise BusinessError(
                    ErrorCode.TASK_NOT_RETRYABLE,
                    f"来源年级（{conflict_grade}）与批次指定年级（{batch_grade}）冲突，不能重试",
                )
            if not paper.grade:
                paper.grade = batch_grade
        if is_shanghai_rollout_subject(batch_subject):
            conflict_region = (
                find_shanghai_region_conflict(
                    title=item.paper_title,
                    existing_region=paper.region,
                )
                or find_shanghai_region_conflict(
                    title=paper.source_title or paper.paper_title,
                )
            )
            if conflict_region is None:
                prior_region_rejected = await db.scalar(
                    select(ImportJob.id)
                    .where(
                        ImportJob.paper_id == paper.id,
                        ImportJob.error_code == "ZJW_SOURCE_REGION_CONFLICT",
                    )
                    .limit(1)
                )
                if prior_region_rejected is not None:
                    conflict_region = "非上海地区"
            if conflict_region is not None:
                raise BusinessError(
                    ErrorCode.TASK_NOT_RETRYABLE,
                    f"来源地区（{conflict_region}）不在{shanghai_rollout_label(batch_subject)}收卷范围内，不能重试",
                )
            paper.stage = normalize_shanghai_high_school_stage(paper.stage, subject=batch_subject)
            if not paper.region:
                paper.region = SHANGHAI_REGION
    if await db.run_sync(
        lambda session: zjw_paper_blocks_admission(session, paper.id, exclude_item_id=item.id)
    ):
        _conflict("Paper is already admitted by another item or has a valid import")
    # 外部回执和封存制品属于原任务。清空 job_id 会绕过已预占的上传预算。
    previous = (
        await db.scalar(
            select(ImportJob)
            .where(ImportJob.id == item.job_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        if item.job_id
        else None
    )
    if item.job_id is not None and previous is None:
        _conflict("原任务关联已变化，请刷新清单")
    if previous is not None and previous.error_code in _NON_RETRYABLE_CONFLICT_CODES:
        raise BusinessError(
            ErrorCode.TASK_NOT_RETRYABLE,
            "原任务因来源学科、年级或地区冲突终止，不能重试",
        )
    if not rebuild_missing and previous is not None:
        from app.services.imports.ai_review_recovery import recovery_pipeline_state

        if recovery_pipeline_state(previous) is not None:
            raise BusinessError(
                ErrorCode.TASK_NOT_RETRYABLE,
                "AI review recovery must resume on the original job",
            )
    previous_ai_review_done = (
        previous is not None
        and ((previous.stage_states or {}).get("ai_review") or {}).get("status") == "succeeded"
    )
    refreshed_payload, refreshed_models = await refresh_chat_model_snapshots(
        db, payload, include_ai_review=not previous_ai_review_done
    )
    if refreshed_models:
        payload = refreshed_payload
        batch_payload = deepcopy(batch.input_payload or {})
        registry = batch_payload.setdefault(REFRESHES_KEY, {"snapshots": {}, "items": {}})
        revision = f"retry:{item.id}:{uuid.uuid4().hex[:8]}"
        registry["snapshots"][revision] = {
            key: deepcopy(payload[key]) for key in CONFIG_KEYS if key in payload
        }
        registry["items"][str(item.id)] = revision
        batch.input_payload = batch_payload
    if rebuild_missing:
        item.paper_id = paper.id
        await append_audit_event(
            db, entity_type="import_batch_item", entity_id=item.id, actor=identity,
            action="import.batch_item_paper_restored", trace_id=batch.trace_id,
            context={"paper_id": paper.id},
            evidence={"previous_error_code": item.error_code, "created": created,
                      "source_external_id": item.source_external_id},
        )
    elif previous is not None:
        refreshed_prev, prev_refreshed_models = await refresh_chat_model_snapshots(
            db, previous.stage_inputs, include_ai_review=not previous_ai_review_done
        )
        if prev_refreshed_models:
            previous.stage_inputs = refreshed_prev
        expected = build_zjw_stage_inputs(
            payload, paper=item, snapshot=payload.get("embedding_binding_snapshot"),
            source_request_policy=payload.get("source_request_policy"),
        )
        if uses_solution_locator(previous.stage_inputs or {}):
            _check_solution_resume(previous, item, expected)
        else:
            require_zjw_solution_locator(expected)
            if not _can_resume_item_job_in_place(previous, item, expected):
                item.job_id = None
    else:
        require_zjw_solution_locator(payload)
        item.job_id = None
    if acknowledged_failure_at is not None:
        await append_audit_event(
            db, entity_type="import_batch_item", entity_id=item.id, actor=identity,
            action="import.batch_item_failure_acknowledged", trace_id=batch.trace_id,
            evidence={"failure_at": acknowledged_failure_at.isoformat(), "error_code": item.error_code,
                      "previous_retry_count": previous.retry_count if previous is not None else None},
        )
    item.status, item.error_code, item.error_detail = ItemStatus.queued, None, None
    if batch.execution_status in (Execution.paused, Execution.completed):
        batch.execution_status = Execution.running
        batch.paused_at = batch.completed_at = batch.execution_error = None
    await _audit(db, batch, identity, "import.batch_item_retried", item)
    return item
