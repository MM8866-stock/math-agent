"""ImportJob 取消与重试控制。"""

from app.models import (
    AuditEvent,
    ImportBatch,
    ImportJobStatus,
    ImportJobType,
)
from app.services.settings.binding_references import (
    acquire_snapshot_reference,
    invalidate_and_release_owner,
    lock_import_job_scope,
    refresh_owner_references_for_retry,
)
from app.services.imports.split_config import restore_split_config
from app.utils.errors import BusinessError, ErrorCode


async def cancel_job(db, *, job_id, identity):
    job = await db.run_sync(lambda session: lock_import_job_scope(session, job_id))
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    await _assert_control_permission(db, job, identity)
    if job.status in {ImportJobStatus.succeeded, ImportJobStatus.failed, ImportJobStatus.cancelled, ImportJobStatus.skipped_duplicate}:
        return job
    job.cancel_requested = True
    db.add(AuditEvent(entity_type="import_job", entity_id=job.id, action="import.cancel_requested", actor_user_id=identity.user_id, actor_role=identity.role.value, import_job_id=job.id, paper_id=job.paper_id))
    job_id = job.id

    def _invalidate(session) -> None:
        invalidate_and_release_owner(
            session,
            owner_type="import_job",
            owner_id=job_id,
            reason="cancelled",
        )

    await db.run_sync(_invalidate)
    await db.commit()
    return job


async def retry_job(db, *, job_id, identity):
    job = await db.run_sync(lambda session: lock_import_job_scope(session, job_id))
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    if job.status is not ImportJobStatus.failed:
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "Only failed import jobs may be retried")
    await _assert_control_permission(db, job, identity)
    inputs = dict(job.stage_inputs or {})
    config = restore_split_config(inputs)  # retry cannot reinterpret malformed explicit LLM state as rule
    if config.strategy == "llm" and (job.error_detail or {}).get("retryable") is False:
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "This split requires explicit reprocessing authorization")
    job_id = job.id
    actor = identity

    def _refresh(session) -> None:
        try:
            refresh_owner_references_for_retry(
                session,
                owner_type="import_job",
                owner_id=job_id,
                actor=actor,
            )
        except BusinessError as exc:
            if exc.code is not ErrorCode.RESOURCE_NOT_FOUND:
                raise
            snapshots = [
                snapshot
                for key in ("embedding_binding_snapshot", "llm_binding_snapshot")
                if _snapshot_has_reference_keys(snapshot := inputs.get(key))
            ]
            # 没有冻结快照的任务不依赖任何模型版本，无需登记引用。
            for snapshot in snapshots:
                acquire_snapshot_reference(
                    session,
                    snapshot=snapshot,
                    owner_type="import_job",
                    owner_id=job_id,
                )

    await db.run_sync(_refresh)
    job.status = ImportJobStatus.queued
    job.cancel_requested = False
    job.retry_count += 1
    job.finished_at = None
    job.celery_task_id = None
    db.add(AuditEvent(entity_type="import_job", entity_id=job.id, action="import.retry_requested", actor_user_id=identity.user_id, actor_role=identity.role.value, import_job_id=job.id, paper_id=job.paper_id))
    await db.commit()
    return job


def _snapshot_has_reference_keys(snapshot) -> bool:
    return (
        isinstance(snapshot, dict)
        and bool(snapshot.get("binding_id"))
        and bool(snapshot.get("provider_revision_id"))
    )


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
