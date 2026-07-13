"""ImportJob 取消与重试控制。"""

from sqlalchemy import select

from app.models import AuditEvent, ImportBatch, ImportJob, ImportJobStatus
from app.utils.errors import BusinessError, ErrorCode


async def cancel_job(db, *, job_id, identity):
    job = await db.scalar(select(ImportJob).where(ImportJob.id == job_id).with_for_update())
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    batch = await db.get(ImportBatch, job.batch_id)
    if identity.role.value != "admin" and (batch is None or batch.created_by != identity.user_id):
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "Only administrators may cancel this import")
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
    batch = await db.get(ImportBatch, job.batch_id)
    if identity.role.value != "admin" and (batch is None or batch.created_by != identity.user_id):
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "Only the creator may retry this import")
    job.status = ImportJobStatus.queued
    job.cancel_requested = False
    job.retry_count += 1
    job.finished_at = None
    db.add(AuditEvent(entity_type="import_job", entity_id=job.id, action="import.retry_requested", actor_user_id=identity.user_id, actor_role=identity.role.value, import_job_id=job.id, paper_id=job.paper_id))
    await db.commit()
    return job
