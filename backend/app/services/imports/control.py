"""ImportJob 取消与重试控制。"""

from copy import deepcopy
from types import SimpleNamespace
from datetime import datetime, timezone
import re
import uuid

from sqlalchemy import select

from app.models import (
    AuditEvent,
    ImportBatch,
    ImportBatchExecutionStatus,
    ImportBatchItem,
    ImportBatchItemStatus,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
)
from app.services.imports.ai_review_contract import canonical_hash
from app.services.imports.execution_config import refresh_chat_model_snapshots
from app.services.imports.recognition import PIPELINE_MINERU_REGION, locating_pending_error, retired_recognition_error
from app.services.imports.status_contracts import TERMINAL_IMPORT_JOB_STATUSES
from app.services.imports.job_ownership import job_creator_id
from app.utils.errors import BusinessError, ErrorCode
from app.services.imports.worker_leases import restore_import_trace
from app.utils.tracing import trace_context



async def cancel_job(db, *, job_id, identity):
    """终态任务原样返回。正在等区域审核的任务立即取消；其余运行中任务只记下取消请求，留到阶段边界生效。"""
    job = await db.scalar(select(ImportJob).where(ImportJob.id == job_id).with_for_update())
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    await _assert_control_permission(db, job, identity)
    if job.status in TERMINAL_IMPORT_JOB_STATUSES:
        return job
    trace_id = await db.run_sync(lambda sync: restore_import_trace(sync, job))
    with trace_context(trace_id):
        if job.status is ImportJobStatus.awaiting_region_review:
            job.cancel_requested = True
            job.status = ImportJobStatus.cancelled
            job.finished_at = datetime.now(timezone.utc)
            db.add(AuditEvent(entity_type="import_job", entity_id=job.id, action="import.cancelled", actor_user_id=identity.user_id, actor_role=identity.role.value, import_job_id=job.id, paper_id=job.paper_id))
            await db.commit()
            return job
        job.cancel_requested = True
        db.add(AuditEvent(entity_type="import_job", entity_id=job.id, action="import.cancel_requested", actor_user_id=identity.user_id, actor_role=identity.role.value, import_job_id=job.id, paper_id=job.paper_id))
        await db.commit()
        return job


async def retry_job(db, *, job_id, identity):
    """只重试失败任务，并重新排队。分流已成功时不再重跑候选发布。"""
    job = await db.scalar(select(ImportJob).where(ImportJob.id == job_id).with_for_update()
                          .execution_options(populate_existing=True))
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    if job.status is not ImportJobStatus.failed:
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "Only failed import jobs may be retried")
    await _assert_control_permission(db, job, identity)
    # 已取消批次的清单不可重试；解绑不能将历史失败项变成可直接排队的普通任务。
    if pre_error := _pre_manifest_retry_error(job):
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, pre_error)
    # Also reject superseded attempts whose item now points to a newer job.
    if job.job_type is ImportJobType.initial_import and job.batch_id is not None and await db.scalar(select(ImportBatchItem.id).where(ImportBatchItem.batch_id == job.batch_id).limit(1)):
        from app.services.imports.ai_review_recovery import assert_recovery_current_sync, recovery_pipeline_state
        from app.services.imports.stages.prepare_pdf import ImportStageSuperseded

        # 显式重审的下游失败只续原 job；常规 manifest retry 仍用原端点新建任务。
        # 先在 failed 状态原子验证，再排队；不清逐题账本、不换 operation/配置。
        if recovery_pipeline_state(job) is None:
            raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "Use the batch item retry endpoint for manifest jobs")
        try:
            await db.run_sync(lambda sync: assert_recovery_current_sync(sync, job, allow_failed=True))
        except ImportStageSuperseded as exc:
            raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "AI review recovery no longer belongs to the current result") from exc
    # 普通重试从当前阶段续跑：仍需重新定位而冻结的是已退役定位协议时，排队前拒绝；
    # 定位已完成后的下游续跑不受父版本影响。
    retired = locating_pending_error(job.stage_inputs, job.current_stage.value if job.current_stage else None)
    if retired:
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, retired)
    # 只有显式重试主识别失败阶段才开启新一轮逐题预算；配置与累计调用保持不变。
    # 其他阶段（包括 AI 审核恢复）仍保留原 operation 的剩余预算。
    trace_id = await db.run_sync(lambda sync: restore_import_trace(sync, job))
    with trace_context(trace_id):
        from app.services.imports.ai_review_recovery import RECOVERY_STATE, recovery_pipeline_state

        ai_review_done = ((job.stage_states or {}).get("ai_review") or {}).get("status") == "succeeded"
        in_recovery = recovery_pipeline_state(job) is not None
        updated_inputs, refreshed_models = await refresh_chat_model_snapshots(
            db, job.stage_inputs, include_ai_review=not (ai_review_done or in_recovery)
        )
        if refreshed_models:
            job.stage_inputs = updated_inputs
            if in_recovery:
                states = deepcopy(job.stage_states or {})
                marker = states.get(RECOVERY_STATE)
                if isinstance(marker, dict):
                    marker["input_fingerprint"] = canonical_hash(job.stage_inputs)
                    job.stage_states = states
        from app.services.imports.ai_review import reset_failed_ai_review_for_retry

        budget_reset = _reset_failed_extract_budget(job)
        ai_review_reset = reset_failed_ai_review_for_retry(job) if not in_recovery else None
        evidence = {**dict(budget_reset or {}), **dict(ai_review_reset or {})}
        if refreshed_models:
            evidence["refreshed_models"] = refreshed_models
        job.status = ImportJobStatus.queued
        job.cancel_requested = False
        job.retry_count += 1
        job.finished_at = None
        job.celery_task_id = None
        job.error_code = None
        job.error_detail = None
        db.add(AuditEvent(entity_type="import_job", entity_id=job.id, action="import.retry_requested", actor_user_id=identity.user_id, actor_role=identity.role.value, import_job_id=job.id, paper_id=job.paper_id, evidence=evidence or None))
        from app.services.imports.deletion import prune_superseded_failed_jobs_sync

        await db.run_sync(
            lambda sync: prune_superseded_failed_jobs_sync(
                sync,
                paper_id=job.paper_id,
                keep_job_id=job.id,
                supersede_batch_items=False,
                delete_empty_batches=False,
                skip_locked_jobs=True,
            )
        )
        await db.commit()
        return job


def _reset_failed_extract_budget(job) -> dict | None:
    """仅供已持行锁且通过全部重试准入的用户操作调用；不参与 worker 恢复。"""
    inputs, states = job.stage_inputs, job.stage_states
    if (job.current_stage is not ImportJobStage.extracting_questions
            or not isinstance(inputs, dict) or inputs.get("pipeline_version") != PIPELINE_MINERU_REGION
            or "reuse_policy" in inputs or "reuse_extraction_version" in inputs
            or not isinstance(states, dict)):
        return None
    state = states.get("extracting_questions")
    if not isinstance(state, dict) or state.get("status") != "failed":
        return None
    questions = state.get("questions")
    if not isinstance(questions, dict):
        return None
    updated_questions = dict(questions)
    resets = []
    for key, question in questions.items():
        if (not isinstance(key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", key)
                or not isinstance(question, dict) or question.get("status") != "failed"):
            continue
        used = question.get("attempt_count")
        # bool、负数和异常计数都不修复；0 本就有完整预算，无需记一次清零。
        if type(used) is not int or used <= 0:
            continue
        evidence = {"question_key": key, "previous_attempt_count": used, "attempt_count": 0}
        for field in ("input_fingerprint", "bundle_hash"):
            value = question.get(field)
            # 只复制摘要白名单，不把错误消息、原始输出或任意字符串带入审计。
            evidence[field] = value if isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) else None
        revision = question.get("region_revision")
        if type(revision) is int and revision >= 0:
            evidence["region_revision"] = revision
        resets.append(evidence)
        updated_questions[key] = {**question, "attempt_count": 0}
    if not resets:
        return None
    # 不删除 token：显式换代使迟到响应失效；下次 claim 会再生成本轮执行 token。
    job.stage_states = {**states, "extracting_questions": {
        **state, "questions": updated_questions, "attempt_token": str(uuid.uuid4()),
        "attempt_owner": None, "attempt_expires_at": None,
    }}
    # 历史放 append-only 审计，不放会被 reserve/fail 覆盖的逐题 namespace。
    return {"extract_budget_reset": {
        "stage": "extracting_questions", "pipeline_version": PIPELINE_MINERU_REGION,
        "retry_count": job.retry_count + 1, "questions": resets,
    }}


def _pre_manifest_retry_error(job) -> str | None:
    if job.job_type is ImportJobType.initial_import and job.batch_id is None:
        return "Detached batch jobs cannot resume the import pipeline"
    if retired := retired_recognition_error(job.stage_inputs):
        return retired
    marker = (job.stage_states or {}).get("ai_review_recovery")
    if (isinstance(marker, dict) and marker.get("mode") == "current_model_review_only"
            and not marker.get("pipeline_finished_at")):
        return "Review-only recovery cannot resume the import pipeline"
    return None


def _can_control_job(job, batch, identity) -> bool:
    if identity.role.value == "admin":
        return True
    if job.job_type is not ImportJobType.initial_import:
        return False
    return job_creator_id(job, batch) == identity.user_id


async def retry_projections_for_jobs(db, rows, *, identity) -> dict[uuid.UUID, tuple[str, dict | None]]:
    """无锁投影每个任务的重试动作与目标：('job'|'batch_item'|'none', target)。"""
    projections: dict[uuid.UUID, tuple[str, dict | None]] = {job.id: ("none", None) for job, _paper in rows}
    failed_jobs = [job for job, _paper in rows if job.status is ImportJobStatus.failed]
    if not failed_jobs:
        return projections

    batch_ids = {job.batch_id for job in failed_jobs if job.batch_id is not None}
    batches: dict[uuid.UUID, ImportBatch] = {}
    has_batch_items: set[uuid.UUID] = set()
    failed_items_by_batch: dict[uuid.UUID, dict[uuid.UUID, SimpleNamespace]] = {}
    if batch_ids:
        batches = {
            batch.id: batch
            for batch in (await db.scalars(select(ImportBatch).where(ImportBatch.id.in_(batch_ids)))).all()
        }
        item_rows = (
            await db.execute(
                select(
                    ImportBatchItem.batch_id,
                    ImportBatchItem.job_id,
                    ImportBatchItem.status,
                    ImportBatchItem.id,
                    ImportBatchItem.updated_at,
                    ImportBatchItem.error_code,
                    ImportBatchItem.error_detail,
                ).where(ImportBatchItem.batch_id.in_(batch_ids))
            )
        ).all()
        for batch_id, item_job_id, item_status, item_id, updated_at, error_code, error_detail in item_rows:
            has_batch_items.add(batch_id)
            if item_status == ImportBatchItemStatus.failed and item_job_id is not None:
                failed_items_by_batch.setdefault(batch_id, {})[item_job_id] = SimpleNamespace(
                    id=item_id,
                    batch_id=batch_id,
                    updated_at=updated_at,
                    error_code=error_code,
                    error_detail=error_detail,
                )

    from app.services.imports.ai_review_recovery import assert_recovery_current_sync, recovery_pipeline_state
    from app.services.imports.batch_execution import failure_requires_confirmation
    from app.services.imports.stages.prepare_pdf import ImportStageSuperseded

    for job in failed_jobs:
        batch = batches.get(job.batch_id) if job.batch_id is not None else None
        if not _can_control_job(job, batch, identity):
            continue
        if _pre_manifest_retry_error(job):
            continue
        if (
            job.job_type is ImportJobType.initial_import
            and job.batch_id is not None
            and job.batch_id in has_batch_items
        ):
            if recovery_pipeline_state(job) is None:
                item = failed_items_by_batch.get(job.batch_id, {}).get(job.id)
                if (
                    batch is not None
                    and batch.execution_status in (
                        ImportBatchExecutionStatus.running,
                        ImportBatchExecutionStatus.paused,
                        ImportBatchExecutionStatus.completed,
                    )
                    and item is not None
                ):
                    projections[job.id] = (
                        "batch_item",
                        {
                            "batch_id": item.batch_id,
                            "item_id": item.id,
                            "failure_at": item.updated_at.isoformat() if item.updated_at else None,
                            "requires_confirmation": failure_requires_confirmation(item),
                            "resumes_batch": batch.execution_status in (
                                ImportBatchExecutionStatus.paused,
                                ImportBatchExecutionStatus.completed,
                            ),
                        },
                    )
                continue
            try:
                await db.run_sync(
                    lambda sync, target=job: assert_recovery_current_sync(
                        sync, target, allow_failed=True, lock=False,
                    )
                )
            except ImportStageSuperseded:
                continue
        if locating_pending_error(job.stage_inputs, job.current_stage.value if job.current_stage else None):
            continue
        projections[job.id] = ("job", None)
    return projections


async def _assert_control_permission(db, job, identity):
    if identity.role.value == "admin":
        return
    if job.job_type is not ImportJobType.initial_import:
        raise BusinessError(
            ErrorCode.PERMISSION_DENIED,
            "Only administrators may control reprocessing jobs",
        )
    batch = await db.get(ImportBatch, job.batch_id) if job.batch_id is not None else None
    if not _can_control_job(job, batch, identity):
        raise BusinessError(
            ErrorCode.PERMISSION_DENIED,
            "Only the creator may control this import",
        )
