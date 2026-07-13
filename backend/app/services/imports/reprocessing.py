"""管理员受控创建重新处理任务。"""

from sqlalchemy import select

from app.models import AuditEvent, File, ImportJob, ImportJobStage, ImportJobStatus, ImportJobType, ProcessingArtifact
from app.services.imports.embedding_snapshot import freeze_embedding_binding_snapshot
from app.utils.errors import BusinessError, ErrorCode


async def create_reprocess_job(db, *, job_id, mode, identity, source_job_id=None, markdown_artifact_id=None):
    if identity.role.value != "admin":
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "Only administrators may reprocess imports")
    parent = await db.scalar(select(ImportJob).where(ImportJob.id == job_id).with_for_update())
    if parent is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    if parent.status not in {ImportJobStatus.succeeded, ImportJobStatus.failed, ImportJobStatus.cancelled}:
        raise BusinessError(ErrorCode.IDEMPOTENCY_CONFLICT, "Import job is not terminal")
    if mode not in {"reparse", "resplit"}:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Unsupported reprocess mode")
    artifact_job_id = source_job_id or parent.id
    artifact_job = await db.scalar(select(ImportJob).where(ImportJob.id == artifact_job_id).with_for_update())
    if artifact_job is None or artifact_job.paper_id != parent.paper_id:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Selected artifacts must belong to this paper")
    standard = await _artifact(db, parent.id, "standard_pdf")
    if mode == "reparse" and standard is None:
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "Validated standard PDF is required")
    markdown = content = None
    if mode == "resplit":
        markdown = await _artifact(db, artifact_job.id, "mineru_markdown", markdown_artifact_id)
        content = await _artifact(db, artifact_job.id, "mineru_content_list")
        if markdown is None or content is None:
            raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "Validated Markdown and content-list artifacts are required")
    snapshot = await freeze_embedding_binding_snapshot(db)
    inputs = {"embedding_binding_snapshot": snapshot, "reprocess_mode": mode}
    if standard is not None:
        inputs["standard_file_id"] = str(standard.file_id)
    if markdown is not None:
        inputs["mineru_markdown_artifact_id"] = str(markdown.id)
        inputs["mineru_content_list_artifact_id"] = str(content.id)
    child = ImportJob(batch_id=parent.batch_id, paper_id=parent.paper_id, job_type=ImportJobType.reparse if mode == "reparse" else ImportJobType.resplit, parent_job_id=parent.id, status=ImportJobStatus.queued, current_stage=ImportJobStage.mineru if mode == "reparse" else ImportJobStage.splitting, stage_inputs=inputs, stage_states={}, stage_outputs={})
    db.add(child)
    await db.flush()
    db.add(AuditEvent(entity_type="import_job", entity_id=child.id, action="import.reprocess_created", actor_user_id=identity.user_id, actor_role=identity.role.value, import_job_id=child.id, paper_id=child.paper_id, evidence={"mode": mode, "parent_job_id": str(parent.id)}))
    await db.commit()
    return child


async def _artifact(db, job_id, artifact_type, artifact_id=None):
    statement = select(ProcessingArtifact).where(ProcessingArtifact.import_job_id == job_id, ProcessingArtifact.artifact_type == artifact_type)
    if artifact_id is not None:
        statement = statement.where(ProcessingArtifact.id == artifact_id)
    artifact = await db.scalar(statement.order_by(ProcessingArtifact.created_at.desc()).limit(1))
    if artifact is None or not artifact.checksum or await db.get(File, artifact.file_id) is None:
        return None
    return artifact
