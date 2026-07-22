"""ImportJob 取消与重试控制。"""

from sqlalchemy import select

from app.models import (
    AuditEvent,
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
)
from app.utils.errors import BusinessError, ErrorCode


async def cancel_job(db, *, job_id, identity):
    job = await db.scalar(select(ImportJob).where(ImportJob.id == job_id).with_for_update())
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    await _assert_control_permission(db, job, identity)
    if job.status in {ImportJobStatus.succeeded, ImportJobStatus.failed, ImportJobStatus.cancelled, ImportJobStatus.skipped_duplicate}:
        return job
    job.cancel_requested = True
    db.add(AuditEvent(entity_type="import_job", entity_id=job.id, action="import.cancel_requested", actor_user_id=identity.user_id, actor_role=identity.role.value, import_job_id=job.id, paper_id=job.paper_id))
    await db.commit()
    return job


async def retry_job(db, *, job_id, identity):
    job = await db.scalar(select(ImportJob).where(ImportJob.id == job_id).with_for_update())
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    if job.status is not ImportJobStatus.failed:
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "Only failed import jobs may be retried")
    await _assert_control_permission(db, job, identity)
    job.status = ImportJobStatus.queued
    job.cancel_requested = False
    job.retry_count += 1
    job.finished_at = None
    job.celery_task_id = None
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
