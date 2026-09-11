"""管理员受控创建重新处理任务。"""

from datetime import datetime, timezone

from sqlalchemy import select

from app.models import AuditEvent, File, ImportJob, ImportJobStage, ImportJobStatus, ImportJobType, Paper, ProcessingArtifact
from app.services.imports.embedding_snapshot import (
    freeze_embedding_binding_snapshot,
    register_import_job_embedding_reference,
)
from app.schemas.imports import SplitSelectionRequest
from app.services.imports.split_config import register_split_reference, resolve_split_config
from app.services.settings.binding_references import lock_snapshot_scopes
from app.utils.errors import BusinessError, ErrorCode


async def create_reprocess_job(db, *, job_id, mode, identity, source_job_id=None, markdown_artifact_id=None, split_request=None):
    if identity.role.value != "admin":
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "Only administrators may reprocess imports")
    artifact_job_id = source_job_id or job_id
    if mode not in {"reparse", "resplit"}:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Unsupported reprocess mode")
    peeked = await db.get(ImportJob, job_id)
    if peeked is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    source = await db.get(ImportJob, artifact_job_id)
    snapshots = [
        item.stage_inputs[key]
        for item in (peeked, source) if item is not None
        for key in ("embedding_binding_snapshot", "llm_binding_snapshot")
        if isinstance((item.stage_inputs or {}).get(key), dict)
    ]
    split_request = split_request or SplitSelectionRequest()
    purposes = ["question_embedding"] + (["llm_analyzer"] if split_request.split_strategy == "llm" else [])
    await db.run_sync(lambda session: lock_snapshot_scopes(session, snapshots, extra_purposes=purposes))
    split_config = await resolve_split_config(db, split_request, identity)
    snapshot = await freeze_embedding_binding_snapshot(db)
    parent, artifact_job = await _lock_reprocess_jobs(
        db,
        parent_job_id=job_id,
        artifact_job_id=artifact_job_id,
    )
    if parent is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    paper = await db.scalar(
        select(Paper).where(Paper.id == parent.paper_id).with_for_update()
    )
    if paper is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Paper not found")
    if parent.status not in {ImportJobStatus.succeeded, ImportJobStatus.failed, ImportJobStatus.cancelled}:
        raise BusinessError(ErrorCode.IDEMPOTENCY_CONFLICT, "Import job is not terminal")
    if mode not in {"reparse", "resplit"}:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Unsupported reprocess mode")
    if artifact_job is None or artifact_job.paper_id != paper.id:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Selected artifacts must belong to this paper")
    standard = await _artifact(db, parent.id, "standard_pdf")
    if mode == "reparse" and standard is None:
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "Validated standard PDF is required")
    markdown = content = raw = None
    if mode == "resplit":
        markdown = await _artifact(db, artifact_job.id, "mineru_markdown", markdown_artifact_id)
        content = await _artifact(db, artifact_job.id, "mineru_content_list")
        raw = await _artifact(db, artifact_job.id, "mineru_raw_json")
        if markdown is None or content is None or raw is None:
            raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "Validated MinerU artifacts are required")
    inputs = {"embedding_binding_snapshot": snapshot, "reprocess_mode": mode, **split_config.to_inputs()}
    states = {}
    if mode == "resplit":
        states["mineru"] = {
            "status": "succeeded",
            "progress": 1.0,
            "artifact_version": "1",
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "error": None,
        }
    child = ImportJob(batch_id=parent.batch_id, paper_id=parent.paper_id, job_type=ImportJobType.reparse if mode == "reparse" else ImportJobType.resplit, parent_job_id=parent.id, status=ImportJobStatus.queued, current_stage=ImportJobStage.mineru if mode == "reparse" else ImportJobStage.splitting, stage_inputs=inputs, stage_states=states, stage_outputs={})
    db.add(child)
    await db.flush()
    await register_import_job_embedding_reference(db, child)
    await register_split_reference(db, child, split_config)
    if mode == "reparse":
        copied_standard = _copy_artifact(
            child.id,
            standard,
            artifact_version="1",
        )
        db.add(copied_standard)
        await db.flush()
        inputs["standard_file_id"] = str(copied_standard.file_id)
    else:
        copied_markdown = _copy_artifact(
            child.id,
            markdown,
            artifact_version="1",
        )
        copied_content = _copy_artifact(
            child.id,
            content,
            artifact_version="1",
        )
        copied_raw = _copy_artifact(
            child.id,
            raw,
            artifact_version="1:raw",
        )
        db.add_all([copied_markdown, copied_content, copied_raw])
        source_base_version = markdown.artifact_version
        images = (
            await db.scalars(
                select(ProcessingArtifact).where(
                    ProcessingArtifact.import_job_id == artifact_job.id,
                    ProcessingArtifact.artifact_type == "mineru_image",
                    ProcessingArtifact.artifact_version.like(
                        f"{source_base_version}:%"
                    ),
                )
            )
        ).all()
        for index, image in enumerate(images, start=1):
            db.add(
                _copy_artifact(
                    child.id,
                    image,
                    artifact_version=f"1:image:{index}",
                )
            )
        await db.flush()
        inputs.update(
            {
                "mineru_markdown_artifact_id": str(copied_markdown.id),
                "mineru_content_list_artifact_id": str(copied_content.id),
                "mineru_raw_json_artifact_id": str(copied_raw.id),
            }
        )
    child.stage_inputs = inputs
    db.add(AuditEvent(entity_type="import_job", entity_id=child.id, action="import.reprocess_created", actor_user_id=identity.user_id, actor_role=identity.role.value, import_job_id=child.id, paper_id=child.paper_id, evidence={"mode": mode, "parent_job_id": str(parent.id)}))
    await db.commit()
    return child


async def _lock_reprocess_jobs(db, *, parent_job_id, artifact_job_id):
    jobs = list(
        await db.scalars(
            select(ImportJob)
            .where(ImportJob.id.in_({parent_job_id, artifact_job_id}))
            .order_by(ImportJob.id)
            .with_for_update()
        )
    )
    jobs_by_id = {job.id: job for job in jobs}
    return jobs_by_id.get(parent_job_id), jobs_by_id.get(artifact_job_id)


def _copy_artifact(job_id, source, *, artifact_version):
    return ProcessingArtifact(
        import_job_id=job_id,
        file_id=source.file_id,
        stage=source.stage,
        artifact_type=source.artifact_type,
        artifact_version=artifact_version,
        checksum=source.checksum,
        artifact_metadata=source.artifact_metadata,
    )


async def _artifact(db, job_id, artifact_type, artifact_id=None):
    statement = select(ProcessingArtifact).where(ProcessingArtifact.import_job_id == job_id, ProcessingArtifact.artifact_type == artifact_type)
    if artifact_id is not None:
        statement = statement.where(ProcessingArtifact.id == artifact_id)
    artifact = await db.scalar(statement.order_by(ProcessingArtifact.created_at.desc()).limit(1))
    file_rec = await db.get(File, artifact.file_id) if artifact is not None else None
    if (
        artifact is None
        or file_rec is None
        or file_rec.size_bytes <= 0
        or artifact.checksum != file_rec.sha256
        or len(file_rec.sha256) != 64
    ):
        return None
    return artifact
