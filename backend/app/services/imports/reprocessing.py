"""管理员受控创建重新处理任务。"""

from collections.abc import Mapping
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
from app.services.imports.recognition import (
    MODE_VISION,
    PIPELINE_LEGACY,
    PIPELINE_MINERU_REGION,
    PIPELINE_REGION,
    PIPELINE_ZJW_QUESTION,
    RECOGNITION_MODES,
    evaluation_enabled,
    freeze_region_selection,
    pipeline_version,
    recognition_fields,
    source_edition_fields,
)
from app.services.imports.artifact_versions import (
    MINERU_ARTIFACT_VERSION,
    STANDARD_PDF_ARTIFACT_VERSION,
)
from app.utils.errors import BusinessError, ErrorCode


def reprocess_plan(
    parent_inputs: Mapping[str, object] | None,
    requested: str | None,
    mode: str,
) -> dict[str, object]:
    """决定重新处理沿用的流水线。不读取当前模型，也不改历史任务。"""

    parent_version = pipeline_version(parent_inputs)
    if parent_version == PIPELINE_ZJW_QUESTION or requested == PIPELINE_ZJW_QUESTION:
        if parent_version != PIPELINE_ZJW_QUESTION or requested not in {None, PIPELINE_ZJW_QUESTION} or mode != "reparse":
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "组卷网逐题任务只支持原流水线重新取材识别")
        return {"pipeline_version": PIPELINE_ZJW_QUESTION, "copy_parent_snapshot": False, "freeze_new": True}
    if requested is None:
        if parent_version == PIPELINE_MINERU_REGION:
            effective = PIPELINE_MINERU_REGION
            copy_parent = True
            freeze_new = False
        else:
            # 未点名时保持原重新处理阶段，不把 region-v1 或 legacy 静默升到新流程。
            effective = PIPELINE_LEGACY
            copy_parent = False
            freeze_new = False
    else:
        effective = pipeline_version({"pipeline_version": requested or "invalid"})
        if effective == PIPELINE_MINERU_REGION:
            # 只有 requested 为 None 才沿用父快照。显式点名时即使版本相同也重新冻结，
            # 否则已更改的 MinerU / 视觉绑定无法通过重新处理生效。开关由冻结函数把关。
            copy_parent = False
            freeze_new = True
        elif effective == PIPELINE_REGION:
            copy_parent = parent_version == PIPELINE_REGION
            freeze_new = not copy_parent
        else:
            copy_parent = False
            freeze_new = False
    if effective == PIPELINE_MINERU_REGION and mode == "resplit":
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "新版导入不能通过 Markdown 重新切题，请显式重新解析",
        )
    if effective == PIPELINE_REGION and mode == "resplit":
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "区域流程不支持 Markdown 重新切题",
        )
    return {
        "pipeline_version": effective,
        "copy_parent_snapshot": copy_parent,
        "freeze_new": freeze_new,
    }



async def create_reprocess_job(
    db,
    *,
    job_id,
    mode,
    identity,
    source_job_id=None,
    markdown_artifact_id=None,
    pipeline_version: str | None = None,
):
    """管理员按指定模式创建重跑任务，校验父任务状态与来源产物后返回子任务。"""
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
    # 识别对照任务只做评估：重新处理会把结果推进正式流水线，这里直接拒绝。
    if evaluation_enabled(parent.stage_inputs):
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "识别对照任务只做评估，不进入正式流水线；请新建导入",
        )
    if parent.status not in {
        ImportJobStatus.succeeded,
        ImportJobStatus.failed,
        ImportJobStatus.cancelled,
    }:
        raise BusinessError(ErrorCode.IDEMPOTENCY_CONFLICT, "Import job is not terminal")
    if mode not in {"reparse", "resplit"}:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Unsupported reprocess mode")
    plan = reprocess_plan(parent.stage_inputs, pipeline_version, mode)
    if artifact_job is None or artifact_job.paper_id != paper.id:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Selected artifacts must belong to this paper",
        )
    if plan["pipeline_version"] == PIPELINE_ZJW_QUESTION:
        if source_job_id is not None or markdown_artifact_id is not None:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "逐题重识别不复用历史识别材料")
        return await _create_zjw_reprocess(db, parent=parent, paper=paper, identity=identity)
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
    if plan["pipeline_version"] == PIPELINE_LEGACY:
        await require_active_split_model(db)
    if plan["copy_parent_snapshot"]:
        selection = recognition_fields(parent.stage_inputs)
    elif plan["freeze_new"] and plan["pipeline_version"] == PIPELINE_MINERU_REGION:
        selection = await freeze_region_selection(
            db, MODE_VISION, version=PIPELINE_MINERU_REGION,
            source_edition=(parent.stage_inputs or {}).get("source_edition"),
        )
    elif plan["freeze_new"]:
        mode_value = (parent.stage_inputs or {}).get("recognition_mode")
        if mode_value not in RECOGNITION_MODES:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "显式区域重新处理缺少识别路径")
        selection = await freeze_region_selection(
            db, str(mode_value), version=PIPELINE_REGION,
            source_edition=(parent.stage_inputs or {}).get("source_edition"),
        )
    else:
        selection = source_edition_fields((parent.stage_inputs or {}).get("source_edition"))
    inputs = {"embedding_binding_snapshot": snapshot, "reprocess_mode": mode, **selection}
    states = {}
    if mode == "resplit":
        states["mineru"] = {
            "status": "succeeded",
            "progress": 1.0,
            "artifact_version": MINERU_ARTIFACT_VERSION,
            "finished_at": datetime.now(timezone.utc).isoformat(),
            "error": None,
        }
    if plan["pipeline_version"] == PIPELINE_MINERU_REGION:
        current_stage = ImportJobStage.preparing_pdf if rerender_zjw else ImportJobStage.mineru
    elif plan["pipeline_version"] == PIPELINE_REGION:
        current_stage = ImportJobStage.preparing_pdf if rerender_zjw else ImportJobStage.locating_questions
    else:
        current_stage = (
            ImportJobStage.preparing_pdf
            if rerender_zjw
            else ImportJobStage.mineru if mode == "reparse" else ImportJobStage.splitting
        )
    child = ImportJob(
        batch_id=parent.batch_id,
        paper_id=parent.paper_id,
        job_type=ImportJobType.reparse if mode == "reparse" else ImportJobType.resplit,
        parent_job_id=parent.id,
        status=ImportJobStatus.queued,
        current_stage=current_stage,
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
            # 复用 PDF 也要写入子任务的准备产物引用，供定位和材料包核验。
            outputs = dict(child.stage_outputs or {})
            outputs["preparing_pdf"] = {
                "artifact_id": str(copied_standard.id),
                "file_id": str(copied_standard.file_id),
                "artifact_version": copied_standard.artifact_version,
                "checksum": copied_standard.checksum,
            }
            child.stage_outputs = outputs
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


async def _create_zjw_reprocess(db, *, parent, paper, identity):
    """新子任务完整重新取材，不动父候选、人工内容或正式 current。"""
    from app.services.zjw.url_rules import require_detail_url, UnsupportedSourceUrl

    source = (parent.stage_inputs or {}).get("source_url")
    if paper.source_provider != "zjw" or not isinstance(source, str):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "逐题重新识别缺少有效来源地址")
    try:
        source = require_detail_url(source).normalized_url
    except UnsupportedSourceUrl:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "逐题重新识别来源地址无效") from None
    selection = await freeze_region_selection(
        db, MODE_VISION, version=PIPELINE_ZJW_QUESTION,
        source_edition=(parent.stage_inputs or {}).get("source_edition"),
    )
    inputs = {**selection, "source_url": source, "reprocess_mode": "reparse",
              "embedding_binding_snapshot": await freeze_embedding_binding_snapshot(db)}
    policy = (parent.stage_inputs or {}).get("source_request_policy")
    if isinstance(policy, dict):
        inputs["source_request_policy"] = dict(policy)
    child = ImportJob(batch_id=parent.batch_id, paper_id=parent.paper_id,
                      job_type=ImportJobType.reparse, parent_job_id=parent.id,
                      status=ImportJobStatus.queued, current_stage=ImportJobStage.extracting_questions,
                      stage_inputs=inputs, stage_states={}, stage_outputs={})
    db.add(child)
    await db.flush()
    db.add(AuditEvent(entity_type="import_job", entity_id=child.id, action="import.reprocess_created",
                      actor_user_id=identity.user_id, actor_role=identity.role.value,
                      import_job_id=child.id, paper_id=paper.id,
                      evidence={"mode": "reparse", "parent_job_id": str(parent.id),
                                "pipeline_version": PIPELINE_ZJW_QUESTION, "fresh_materials": True}))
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
