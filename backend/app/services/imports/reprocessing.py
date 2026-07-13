"""管理员受控创建重新处理任务。"""

from sqlalchemy import select

from app.models import AuditEvent, ImportJob, ImportJobStage, ImportJobStatus, ImportJobType
from app.services.imports.embedding_snapshot import freeze_embedding_binding_snapshot
from app.utils.errors import BusinessError, ErrorCode


async def create_reprocess_job(db, *, job_id, mode, identity):
    if identity.role.value != "admin":
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "Only administrators may reprocess imports")
    parent = await db.scalar(select(ImportJob).where(ImportJob.id == job_id).with_for_update())
    if parent is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    if parent.status not in {ImportJobStatus.succeeded, ImportJobStatus.failed, ImportJobStatus.cancelled}:
        raise BusinessError(ErrorCode.IDEMPOTENCY_CONFLICT, "Import job is not terminal")
    if mode not in {"reparse", "resplit"}:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Unsupported reprocess mode")
    if mode == "resplit" and not (parent.stage_states or {}).get("mineru", {}).get("status") == "succeeded":
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "Validated MinerU artifacts are required")
    snapshot = await freeze_embedding_binding_snapshot(db)
    child = ImportJob(batch_id=parent.batch_id, paper_id=parent.paper_id, job_type=ImportJobType.reparse if mode == "reparse" else ImportJobType.resplit, parent_job_id=parent.id, status=ImportJobStatus.queued, current_stage=ImportJobStage.mineru if mode == "reparse" else ImportJobStage.splitting, stage_inputs={"embedding_binding_snapshot": snapshot, "reprocess_mode": mode}, stage_states={}, stage_outputs={})
    db.add(child)
    await db.flush()
    db.add(AuditEvent(entity_type="import_job", entity_id=child.id, action="import.reprocess_created", actor_user_id=identity.user_id, actor_role=identity.role.value, import_job_id=child.id, paper_id=child.paper_id, evidence={"mode": mode, "parent_job_id": str(parent.id)}))
    await db.commit()
    return child
