"""ImportJob 取消与重试控制。"""

from datetime import datetime, timezone

from sqlalchemy import select

from app.models import (
    AuditEvent,
    ImportBatchItem,
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
)
from app.services.imports.embedding_snapshot import (
    freeze_embedding_binding_snapshot,
    replace_embedding_binding_snapshot,
)
from app.utils.errors import BusinessError, ErrorCode

from app.services.imports.llm_question_split import require_active_split_model
from app.services.imports.recognition import (
    PIPELINE_MINERU_REGION,
    PIPELINE_ZJW_QUESTION,
    REGION_PIPELINES,
    evaluation_enabled,
    pipeline_version,
    refresh_region_selection,
    uses_legacy_markdown,
)


async def cancel_job(db, *, job_id, identity):
    """终态任务原样返回。正在等区域审核的任务立即取消；其余运行中任务只记下取消请求，留到阶段边界生效。"""
    job = await db.scalar(select(ImportJob).where(ImportJob.id == job_id).with_for_update())
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    await _assert_control_permission(db, job, identity)
    if job.status in {ImportJobStatus.succeeded, ImportJobStatus.failed, ImportJobStatus.cancelled, ImportJobStatus.skipped_duplicate}:
        return job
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
    job = await db.scalar(select(ImportJob).where(ImportJob.id == job_id).with_for_update())
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    if job.status is not ImportJobStatus.failed:
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "Only failed import jobs may be retried")
    await _assert_control_permission(db, job, identity)
    # Also reject superseded attempts whose item now points to a newer job.
    if job.job_type is ImportJobType.initial_import and await db.scalar(select(ImportBatchItem.id).where(ImportBatchItem.batch_id == job.batch_id).limit(1)):
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "Use the batch item retry endpoint for manifest jobs")
    # 分流已经提交时只需重试最终结果发布，不能再次发布候选题。
    # 实验任务创建时已冻结两路绑定：重试不刷新快照，也不改当前阶段。
    if not evaluation_enabled(job.stage_inputs) and (job.stage_states or {}).get("routing", {}).get("status") != "succeeded":
        version = pipeline_version(job.stage_inputs)
        if version in {*REGION_PIPELINES, PIPELINE_ZJW_QUESTION}:
            await refresh_region_selection(db, job)
        if version not in {PIPELINE_MINERU_REGION, PIPELINE_ZJW_QUESTION}:
            snapshot = await freeze_embedding_binding_snapshot(db)
            replace_embedding_binding_snapshot(job, snapshot)
        if uses_legacy_markdown(job.stage_inputs) and (job.stage_states or {}).get("splitting", {}).get("status") != "succeeded":
            await require_active_split_model(db)
        if uses_legacy_markdown(job.stage_inputs) and job.current_stage in {
            ImportJobStage.embedding,
            ImportJobStage.deduplicating,
            ImportJobStage.routing,
        }:
            job.current_stage = ImportJobStage.embedding
    job.status = ImportJobStatus.queued
    job.cancel_requested = False
    job.retry_count += 1
    job.finished_at = None
    job.celery_task_id = None
    job.error_code = None
    job.error_detail = None
    db.add(AuditEvent(entity_type="import_job", entity_id=job.id, action="import.retry_requested", actor_user_id=identity.user_id, actor_role=identity.role.value, import_job_id=job.id, paper_id=job.paper_id))
    await db.commit()
    return job


async def _assert_control_permission(db, job, identity):
    if identity.role.value == "admin":
        return
    if job.job_type is not ImportJobType.initial_import:
        raise BusinessError(
            ErrorCode.PERMISSION_DENIED,
            "Only administrators may control reprocessing jobs",
        )
    batch = await db.get(ImportBatch, job.batch_id)
    if batch is None or batch.created_by != identity.user_id:
        raise BusinessError(
            ErrorCode.PERMISSION_DENIED,
            "Only the creator may control this import",
        )
