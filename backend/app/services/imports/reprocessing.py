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
from app.services.imports.recognition import (
    PIPELINE_MINERU_REGION,
    PIPELINE_REGION,
    PIPELINE_ZJW_QUESTION,
    RETIRED_REGION_LOCATING_MESSAGE,
    SOURCE_EDITIONS,
    evaluation_enabled,
    pipeline_version,
)
from app.services.imports.artifact_versions import (
    MINERU_ARTIFACT_VERSION,
    STANDARD_PDF_ARTIFACT_VERSION,
)
from app.utils.errors import BusinessError, ErrorCode
from app.utils.tracing import ensure_entity_trace, trace_context


def reprocess_plan(
    parent_inputs: Mapping[str, object] | None,
    requested: str | None,
    mode: str,
    *,
    source_provider: str | None = None,
) -> dict[str, object]:
    """显式选择新版时核对真实来源；未选择仍允许继承原流水线。"""

    parent_version = pipeline_version(parent_inputs)
    effective = parent_version if requested is None else pipeline_version({"pipeline_version": requested or "invalid"})
    if requested in {PIPELINE_MINERU_REGION, PIPELINE_ZJW_QUESTION} and source_provider is not None:
        expected = {"local_upload": PIPELINE_MINERU_REGION, "zjw": PIPELINE_ZJW_QUESTION}.get(source_provider)
        if requested != expected:
            message = (
                "组卷网来源不能切换为 PDF AI 流程；请显式选择组卷网逐题新版流程"
                if source_provider == "zjw"
                else "所选新版流程与原试卷来源不符；本地 PDF 请选整卷定位流程"
            )
            raise BusinessError(ErrorCode.VALIDATION_ERROR, message)
    if parent_version == PIPELINE_ZJW_QUESTION and effective != PIPELINE_ZJW_QUESTION:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "组卷网逐题任务只支持原流水线重新取材识别")
    if effective == PIPELINE_ZJW_QUESTION:
        if mode != "reparse":
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "组卷网逐题任务只支持重新取材识别，不复用 Markdown")
        # 无来源参数的历史直接调用仍可规划原逐题路线，但不能凭 URL 猜测来源并跨流水线升级。
        if parent_version != PIPELINE_ZJW_QUESTION and source_provider != "zjw":
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "切换逐题流程需要确认组卷网来源；请重新导入")
        if source_provider is not None:
            if source_provider != "zjw":
                raise BusinessError(ErrorCode.VALIDATION_ERROR, "逐题流程与原试卷来源不符；请重新导入")
            _zjw_reprocess_source(parent_inputs)
        return {"pipeline_version": PIPELINE_ZJW_QUESTION}
    if effective == PIPELINE_MINERU_REGION and mode == "resplit":
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "新版导入不能通过 Markdown 重新切题，请显式重新解析或重新定位（relocate）",
        )
    if mode == "relocate" and effective != PIPELINE_MINERU_REGION:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "仅 MinerU 整卷定位流程支持复用版面重新定位（relocate）",
        )
    if effective == PIPELINE_REGION and mode == "resplit":
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "区域流程不支持 Markdown 重新切题",
        )
    if effective == PIPELINE_REGION:
        # 重新解析必然重新定位；沿用旧区域流水线（含 current）不会悄悄换成 MinerU，须显式选新流程。
        raise BusinessError(ErrorCode.VALIDATION_ERROR, RETIRED_REGION_LOCATING_MESSAGE)
    return {"pipeline_version": effective}


def _zjw_reprocess_source(parent_inputs: Mapping[str, object] | None) -> str:
    """重新取材只能使用父任务明确记录的版本与有效详情 URL，不推断或补默认。"""

    from app.services.zjw.url_rules import require_detail_url, UnsupportedSourceUrl

    inputs = parent_inputs or {}
    edition = inputs.get("source_edition")
    if not isinstance(edition, str) or edition not in SOURCE_EDITIONS:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "原任务缺少明确原卷版本，请新建组卷网逐题导入并选择学生版或解析版")
    source = inputs.get("source_url")
    if not isinstance(source, str) or not source.strip():
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "原任务缺少有效组卷网来源地址，请新建导入")
    try:
        return require_detail_url(source).normalized_url
    except (UnsupportedSourceUrl, ValueError):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "原任务组卷网来源地址无效，请新建导入") from None


async def create_reprocess_job(
    db,
    *,
    job_id,
    mode,
    identity,
    source_job_id=None,
    markdown_artifact_id=None,
    pipeline_version: str | None = None,
    configuration_mode: str = "inherit",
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
    if mode not in {"reparse", "resplit", "relocate"}:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Unsupported reprocess mode")
    plan = reprocess_plan(
        parent.stage_inputs, pipeline_version, mode, source_provider=paper.source_provider,
    )
    if configuration_mode not in {"inherit", "current"}:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "配置来源不受支持")
    from app.services.imports.execution_config import inherit_config, current_config
    ocr_token_kwargs = {"require_mineru_token": False} if mode == "relocate" else {}
    if configuration_mode == "inherit":
        selection = await inherit_config(
            db, parent.stage_inputs or {}, plan["pipeline_version"],
            requested_pipeline=pipeline_version, **ocr_token_kwargs,
        )
    else:
        selection = await current_config(
            db, parent.stage_inputs or {}, plan["pipeline_version"],
            requested_pipeline=pipeline_version, source_provider=paper.source_provider,
            **ocr_token_kwargs,
        )
    if artifact_job is None or artifact_job.paper_id != paper.id:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Selected artifacts must belong to this paper",
        )
    if plan["pipeline_version"] == PIPELINE_ZJW_QUESTION:
        if source_job_id is not None or markdown_artifact_id is not None:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "逐题重识别不复用历史识别材料")
        return await _create_zjw_reprocess(db, parent=parent, paper=paper, identity=identity, selection=selection)
    standard = await _artifact(db, parent.id, "standard_pdf")
    if mode in {"reparse", "relocate"} and standard is None:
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
    relocate_bundle = None
    if mode == "relocate":
        relocate_bundle = await _load_reusable_mineru_artifacts(
            db, artifact_job=artifact_job, standard=standard, selection=selection
        )
    elif mode == "resplit":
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
    inputs = {"reprocess_mode": mode, **selection}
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
        current_stage = (
            ImportJobStage.locating_questions
            if mode == "relocate"
            else ImportJobStage.preparing_pdf
            if rerender_zjw
            else ImportJobStage.mineru
        )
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
        stage_inputs=dict(inputs),
        stage_states=dict(states),
        stage_outputs={},
    )
    # Explicit reprocessing is a new execution, not an automatic batch child.
    with trace_context(ensure_entity_trace(child)):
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
        elif mode == "relocate":
            copied_standard = _copy_artifact(
                child.id,
                standard,
                artifact_version=STANDARD_PDF_ARTIFACT_VERSION,
            )
            copied_markdown = _copy_artifact(
                child.id,
                relocate_bundle["markdown"],
                artifact_version=relocate_bundle["markdown"].artifact_version,
            )
            copied_content = _copy_artifact(
                child.id,
                relocate_bundle["content_list"],
                artifact_version=relocate_bundle["content_list"].artifact_version,
            )
            copied_raws = [
                _copy_artifact(child.id, item, artifact_version=item.artifact_version)
                for item in relocate_bundle["raw_json"]
            ]
            copied_images = [
                _copy_artifact(child.id, item, artifact_version=item.artifact_version)
                for item in relocate_bundle["images"]
            ]
            db.add_all([copied_standard, copied_markdown, copied_content, *copied_raws, *copied_images])
            await db.flush()
            inputs["standard_file_id"] = str(copied_standard.file_id)
            inputs["source_job_id"] = str(artifact_job.id)
            new_artifact_ids = {
                "markdown": str(copied_markdown.id),
                "content_list": str(copied_content.id),
                "raw_json": [str(item.id) for item in copied_raws],
                "images": [str(item.id) for item in copied_images],
            }
            now_iso = datetime.now(timezone.utc).isoformat()
            states["preparing_pdf"] = {
                "status": "succeeded",
                "progress": 1.0,
                "artifact_id": str(copied_standard.id),
                "artifact_version": copied_standard.artifact_version,
                "file_id": str(copied_standard.file_id),
                "checksum": copied_standard.checksum,
                "reused_from_job_id": str(parent.id),
                "finished_at": now_iso,
                "error": None,
            }
            states["mineru"] = {
                "status": "succeeded",
                "progress": 1.0,
                "artifact_version": MINERU_ARTIFACT_VERSION,
                "standard_pdf_artifact_id": str(copied_standard.id),
                "standard_pdf_artifact_version": copied_standard.artifact_version,
                "standard_pdf_file_id": str(copied_standard.file_id),
                "standard_pdf_checksum": copied_standard.checksum,
                "mineru_fingerprint": relocate_bundle["fingerprint"],
                "batch_id": relocate_bundle["batch_id"],
                "quality": relocate_bundle["quality"],
                "reused_from_job_id": str(artifact_job.id),
                "artifact_ids": new_artifact_ids,
                "finished_at": now_iso,
                "error": None,
            }
            child.stage_states = dict(states)
            child.stage_outputs = {
                "preparing_pdf": {
                    "artifact_id": str(copied_standard.id),
                    "file_id": str(copied_standard.file_id),
                    "artifact_version": copied_standard.artifact_version,
                    "checksum": copied_standard.checksum,
                },
                "mineru": new_artifact_ids,
            }
            from decimal import Decimal
            child.progress = Decimal("0.3000")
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
            "configuration_mode": configuration_mode,
            "rerender_zjw_formula_assets": rerender_zjw,
        }
        if mode == "relocate":
            audit_evidence.update(
                {
                    "source_job_id": str(artifact_job.id),
                    "reused_mineru_from_job_id": str(artifact_job.id),
                    "mineru_fingerprint": relocate_bundle["fingerprint"],
                }
            )
        elif mode == "resplit":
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


async def _create_zjw_reprocess(db, *, parent, paper, identity, selection):
    """新子任务完整重新取材，不动父候选、人工内容或正式 current。"""
    if paper.source_provider != "zjw":
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "逐题流程与原试卷来源不符，请新建导入")
    source = _zjw_reprocess_source(parent.stage_inputs)
    inputs = {**selection, "source_url": source, "reprocess_mode": "reparse"}
    policy = (parent.stage_inputs or {}).get("source_request_policy")
    if isinstance(policy, dict):
        inputs["source_request_policy"] = dict(policy)
    child = ImportJob(batch_id=parent.batch_id, paper_id=parent.paper_id,
                      job_type=ImportJobType.reparse, parent_job_id=parent.id,
                      status=ImportJobStatus.queued, current_stage=ImportJobStage.extracting_questions,
                      stage_inputs=inputs, stage_states={}, stage_outputs={})
    # Explicit reprocessing is a new execution, not an automatic batch child.
    with trace_context(ensure_entity_trace(child)):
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


async def _load_reusable_mineru_artifacts(db, *, artifact_job, standard, selection) -> dict:
    """严格校验源任务 MinerU 产物与当前标准 PDF/解析配置指纹一致后才允许 relocate 复用。"""
    from app.services.imports.mineru_snapshot import mineru_fingerprint, require_mineru_snapshot

    not_reusable = "原任务缺少与当前配置匹配的已验证 MinerU 产物，请使用重新解析（reparse）"
    mineru_state = (artifact_job.stage_states or {}).get("mineru")
    if not isinstance(mineru_state, dict) or mineru_state.get("status") != "succeeded":
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, not_reusable)
    try:
        snapshot = require_mineru_snapshot(selection.get("mineru_config"))
        expected_fp = mineru_fingerprint(standard.checksum, snapshot)
    except BusinessError:
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, not_reusable) from None
    if (
        mineru_state.get("standard_pdf_checksum") != standard.checksum
        or mineru_state.get("mineru_fingerprint") != expected_fp
    ):
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, not_reusable)
    artifact_ids = mineru_state.get("artifact_ids")
    if not isinstance(artifact_ids, dict):
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, not_reusable)

    async def load_one(raw_id: object, artifact_type: str) -> ProcessingArtifact:
        try:
            parsed = uuid.UUID(str(raw_id))
        except (TypeError, ValueError):
            raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, not_reusable) from None
        art = await _artifact(db, artifact_job.id, artifact_type, artifact_id=parsed)
        if art is None:
            raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, not_reusable)
        return art

    markdown = await load_one(artifact_ids.get("markdown"), "mineru_markdown")
    content_list = await load_one(artifact_ids.get("content_list"), "mineru_content_list")
    raw_ids = artifact_ids.get("raw_json")
    if not isinstance(raw_ids, list) or not raw_ids:
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, not_reusable)
    raw_json = [await load_one(item, "mineru_raw_json") for item in raw_ids]
    if not any(
        isinstance(item.artifact_metadata, dict) and item.artifact_metadata.get("relative_path") == "layout.json"
        for item in raw_json
    ):
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, not_reusable)
    image_ids = artifact_ids.get("images") or []
    if not isinstance(image_ids, list):
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, not_reusable)
    images = [await load_one(item, "mineru_image") for item in image_ids]
    return {
        "markdown": markdown,
        "content_list": content_list,
        "raw_json": raw_json,
        "images": images,
        "fingerprint": expected_fp,
        "batch_id": mineru_state.get("batch_id"),
        "quality": mineru_state.get("quality"),
    }

