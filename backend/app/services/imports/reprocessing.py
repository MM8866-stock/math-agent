"""管理员受控创建重新处理任务。"""

from datetime import datetime, timezone
import uuid

from sqlalchemy import select

from app.models import (
    AuditEvent,
    File,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    ProcessingArtifact,
)
from app.services.imports.embedding_snapshot import freeze_embedding_binding_snapshot
from app.services.imports.llm_question_split import require_active_split_model
from app.services.imports.artifact_versions import (
    MINERU_ARTIFACT_VERSION,
    STANDARD_PDF_ARTIFACT_VERSION,
)
from app.utils.errors import BusinessError, ErrorCode


async def create_reprocess_job(
    db,
    *,
    job_id,
    mode,
    identity,
    source_job_id=None,
    markdown_artifact_id=None,
):
    if identity.role.value != "admin":
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "Only administrators may reprocess imports")
    artifact_job_id = source_job_id or job_id
    parent, artifact_job = await _lock_reprocess_jobs(
        db,
        parent_job_id=job_id,
        artifact_job_id=artifact_job_id,
    )
    if parent is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    paper = await db.scalar(select(Paper).where(Paper.id == parent.paper_id).with_for_update())
    if paper is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Paper not found")
    if parent.status not in {
        ImportJobStatus.succeeded,
        ImportJobStatus.failed,
        ImportJobStatus.cancelled,
    }:
        raise BusinessError(ErrorCode.IDEMPOTENCY_CONFLICT, "Import job is not terminal")
    if mode not in {"reparse", "resplit"}:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Unsupported reprocess mode")
    if artifact_job is None or artifact_job.paper_id != paper.id:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Selected artifacts must belong to this paper",
        )
    standard = await _artifact(db, parent.id, "standard_pdf")
    if mode == "reparse" and standard is None:
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "Validated standard PDF is required")
    rerender_zjw = (
        mode == "reparse"
        and paper.source_provider == "zjw"
        and not _has_complete_zjw_render_assets(standard)
    )
    source_html = None
    if rerender_zjw:
        source_html = await _artifact(db, parent.id, "source_html")
        if source_html is None:
            raise BusinessError(
                ErrorCode.TASK_NOT_RETRYABLE,
                "修复公式需要有效的组卷网页面缓存，请重新导入",
            )
    markdown = content = raw = None
    if mode == "resplit":
        markdown = await _artifact(
            db,
            artifact_job.id,
            "mineru_markdown",
            artifact_id=markdown_artifact_id,
        )
        if markdown is not None:
            content = await _artifact(
                db,
                artifact_job.id,
                "mineru_content_list",
                artifact_version=markdown.artifact_version,
            )
            raw = await _artifact(
                db,
                artifact_job.id,
                "mineru_raw_json",
                artifact_version_prefix=f"{markdown.artifact_version}:",
            )
        if markdown is None or content is None or raw is None:
            raise BusinessError(
                ErrorCode.TASK_NOT_RETRYABLE,
                "Validated MinerU artifacts are required",
            )
        if paper.source_provider == "zjw":
            # 组卷网旧 OCR 产物可能来自公式缺失的 v1 PDF；重新包装后切题会再次产生
            # 脏候选题，因此必须能证明来源标准 PDF 是完整的 v2 渲染产物。
            await _require_complete_zjw_mineru_provenance(db, markdown)
    snapshot = await freeze_embedding_binding_snapshot(db)
    await require_active_split_model(db)
    inputs = {"embedding_binding_snapshot": snapshot, "reprocess_mode": mode}
    states = {}
    if mode == "resplit":
        states["mineru"] = {
            "status": "succeeded",
            "progress": 1.0,
            "artifact_version": MINERU_ARTIFACT_VERSION,
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "error": None,
        }
    child = ImportJob(
        batch_id=parent.batch_id,
        paper_id=parent.paper_id,
        job_type=ImportJobType.reparse if mode == "reparse" else ImportJobType.resplit,
        parent_job_id=parent.id,
        status=ImportJobStatus.queued,
        current_stage=(
            ImportJobStage.preparing_pdf
            if rerender_zjw
            else ImportJobStage.mineru if mode == "reparse" else ImportJobStage.splitting
        ),
        stage_inputs=inputs,
        stage_states=states,
        stage_outputs={},
    )
    db.add(child)
    await db.flush()
    if mode == "reparse":
        if rerender_zjw:
            copied_source = _copy_artifact(
                child.id,
                source_html,
                artifact_version=STANDARD_PDF_ARTIFACT_VERSION,
            )
            db.add(copied_source)
            await db.flush()
            inputs["render_upgrade_source_html_artifact_id"] = str(copied_source.id)
        else:
            copied_standard = _copy_artifact(
                child.id,
                standard,
                artifact_version=STANDARD_PDF_ARTIFACT_VERSION,
            )
            db.add(copied_standard)
            await db.flush()
            inputs["standard_file_id"] = str(copied_standard.file_id)
    else:
        copied_markdown = _copy_artifact(
            child.id, markdown, artifact_version=MINERU_ARTIFACT_VERSION
        )
        copied_content = _copy_artifact(
            child.id, content, artifact_version=MINERU_ARTIFACT_VERSION
        )
        copied_raw = _copy_artifact(
            child.id, raw, artifact_version=f"{MINERU_ARTIFACT_VERSION}:raw"
        )
        db.add_all([copied_markdown, copied_content, copied_raw])
        source_base_version = markdown.artifact_version
        images = (
            await db.scalars(
                select(ProcessingArtifact).where(
                    ProcessingArtifact.import_job_id == artifact_job.id,
                    ProcessingArtifact.artifact_type == "mineru_image",
                    ProcessingArtifact.artifact_version.like(f"{source_base_version}:%"),
                )
            )
        ).all()
        for index, image in enumerate(images, start=1):
            db.add(
                _copy_artifact(
                    child.id,
                    image,
                    artifact_version=f"{MINERU_ARTIFACT_VERSION}:image:{index}",
                )
            )
        await db.flush()
        source = {
            "source_job_id": str(artifact_job.id),
            **_artifact_reference("source_markdown", markdown),
            **_artifact_reference("source_content_list", content),
            **_artifact_reference("source_raw_json", raw),
            **_artifact_reference("copied_markdown", copied_markdown),
            **_artifact_reference("copied_content_list", copied_content),
            **_artifact_reference("copied_raw_json", copied_raw),
        }
        inputs.update(
            {
                "source_job_id": str(artifact_job.id),
                "source_mineru_artifact_version": markdown.artifact_version,
                "resplit_source": source,
                "mineru_markdown_artifact_id": str(copied_markdown.id),
                "mineru_content_list_artifact_id": str(copied_content.id),
                "mineru_raw_json_artifact_id": str(copied_raw.id),
            }
        )
    child.stage_inputs = dict(inputs)
    audit_evidence = {
        "mode": mode,
        "parent_job_id": str(parent.id),
        "rerender_zjw_formula_assets": rerender_zjw,
    }
    if mode == "resplit":
        audit_evidence.update(
            {
                "source_job_id": str(artifact_job.id),
                "source_mineru_artifact_version": markdown.artifact_version,
            }
        )
    db.add(
        AuditEvent(
            entity_type="import_job",
            entity_id=child.id,
            action="import.reprocess_created",
            actor_user_id=identity.user_id,
            actor_role=identity.role.value,
            import_job_id=child.id,
            paper_id=child.paper_id,
            evidence=audit_evidence,
        )
    )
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


def _artifact_reference(prefix, artifact):
    return {
        f"{prefix}_artifact_id": str(artifact.id),
        f"{prefix}_artifact_version": artifact.artifact_version,
        f"{prefix}_file_id": str(artifact.file_id),
        f"{prefix}_checksum": artifact.checksum,
    }


def _has_complete_zjw_render_assets(artifact: ProcessingArtifact | None) -> bool:
    if (
        artifact is None
        or artifact.artifact_version != STANDARD_PDF_ARTIFACT_VERSION
        or not isinstance(artifact.artifact_metadata, dict)
    ):
        return False
    assets = artifact.artifact_metadata.get("zjw_render_assets")
    return (
        isinstance(assets, dict)
        and assets.get("mode") == "data_uri"
        and assets.get("missing_count") == 0
        and isinstance(assets.get("inlined_count"), int)
        and assets["inlined_count"] >= 0
        and isinstance(assets.get("render_byte_size"), int)
        and assets["render_byte_size"] >= 0
        and isinstance(assets.get("assets"), list)
    )


async def _require_complete_zjw_mineru_provenance(db, markdown) -> None:
    """Require ZJW MinerU artifacts to prove a complete v2 standard PDF source.

    旧任务的 OCR 产物没有标准 PDF provenance，或指向公式缺失的 v1 PDF。这类产物
    即使重新切题也会产生乱码候选题，必须改走 reparse 重新渲染。子任务可以引用祖先
    任务上公式完整的 v2 PDF，因为复制的 Markdown 会保留原始来源引用。
    """

    metadata = (
        markdown.artifact_metadata
        if isinstance(markdown.artifact_metadata, dict)
        else {}
    )
    reference = metadata.get("standard_pdf")
    standard_id = None
    if isinstance(reference, dict):
        try:
            standard_id = uuid.UUID(str(reference["artifact_id"]))
        except (KeyError, TypeError, ValueError):
            standard_id = None
    if standard_id is None:
        raise BusinessError(
            ErrorCode.TASK_NOT_RETRYABLE,
            "组卷网旧 OCR 产物缺少标准 PDF 来源，请使用重新解析重新渲染公式",
        )
    standard = await db.get(ProcessingArtifact, standard_id)
    if (
        standard is None
        or standard.artifact_type != "standard_pdf"
        or not _has_complete_zjw_render_assets(standard)
    ):
        raise BusinessError(
            ErrorCode.TASK_NOT_RETRYABLE,
            "组卷网 OCR 产物来源的标准 PDF 缺少完整公式，请使用重新解析重新渲染",
        )
    if standard.import_job_id == markdown.import_job_id:
        return

    current_job_id = markdown.import_job_id
    visited_job_ids = {current_job_id}
    for _ in range(20):
        current_job = await db.get(ImportJob, current_job_id)
        if current_job is None or current_job.parent_job_id is None:
            break
        parent_job_id = current_job.parent_job_id
        if parent_job_id in visited_job_ids:
            break
        if parent_job_id == standard.import_job_id:
            return
        visited_job_ids.add(parent_job_id)
        current_job_id = parent_job_id

    raise BusinessError(
        ErrorCode.TASK_NOT_RETRYABLE,
        "组卷网 OCR 产物来源的标准 PDF 缺少完整公式，请使用重新解析重新渲染",
    )


async def _artifact(
    db,
    job_id,
    artifact_type,
    artifact_id=None,
    artifact_version=None,
    artifact_version_prefix=None,
):
    statement = select(ProcessingArtifact).where(
        ProcessingArtifact.import_job_id == job_id,
        ProcessingArtifact.artifact_type == artifact_type,
    )
    if artifact_id is not None:
        statement = statement.where(ProcessingArtifact.id == artifact_id)
    if artifact_version is not None:
        statement = statement.where(ProcessingArtifact.artifact_version == artifact_version)
    if artifact_version_prefix is not None:
        statement = statement.where(
            ProcessingArtifact.artifact_version.like(f"{artifact_version_prefix}%")
        )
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
