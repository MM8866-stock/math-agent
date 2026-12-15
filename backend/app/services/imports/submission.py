"""本地 PDF 导入批次、试卷、任务与产物的事务提交。"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Literal
from urllib.parse import urlsplit

from fastapi import UploadFile
from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.api.dependencies import Identity
from app.models import (
    File,
    ImportBatch,
    ImportBatchDiscoveryStatus,
    ImportBatchItem,
    ImportBatchItemStatus,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    PaperQuestion,
    ProcessingArtifact,
)
from app.schemas.imports import FileImportResponse
from app.services.audit import append_audit_event
from app.services.imports.artifact_versions import STANDARD_PDF_ARTIFACT_VERSION
from app.services.imports.manifest_reservations import zjw_item_blocks_admission_clause
from app.services.imports.query_contracts import active_import_job_clause
from app.services.imports.files import (
    StoredUpload,
    promote_stored_upload,
    remove_stored_upload,
    save_pdf_upload,
)
from app.services.imports.recognition import (
    PIPELINE_MINERU_REGION,
    PIPELINE_ZJW_QUESTION,
    REVIEW_MODES,
    freeze_region_selection,
    ZJW_WHOLE_PAPER_DEPRECATION,
    recognition_fields,
)

from app.services.imports.metadata_analysis import NAMESPACE as METADATA_NAMESPACE, freeze_metadata_analysis
from app.services.imports.zjw_discovery import DiscoveredPaper
from app.utils.errors import BusinessError, ErrorCode
from app.utils.tracing import ensure_entity_trace, trace_context


@dataclass(frozen=True)
class LocalPdfMetadata:
    """允许随本地 PDF 一起写入试卷结构的字段。"""

    paper_title: str | None = None
    subject: str = "math"
    stage: str | None = None
    grade: str | None = None
    semester: str | None = None
    exam_year: int | None = None
    region: str | None = None
    exam_type: str | None = None


def _derive_title(filename: str, override: str | None) -> str:
    if override is not None and override.strip():
        return override.strip()
    if filename.lower().endswith(".pdf"):
        return filename[:-4]
    return filename


def _batch_payload(
    upload: StoredUpload,
    metadata: LocalPdfMetadata,
    paper_title: str,
) -> dict:
    return {
        "original_filename": upload.original_filename,
        "paper_title": paper_title,
        "subject": metadata.subject,
        "stage": metadata.stage,
        "grade": metadata.grade,
        "semester": metadata.semester,
        "exam_year": metadata.exam_year,
        "region": metadata.region,
        "exam_type": metadata.exam_type,
        "content_hash": upload.sha256,
        "size_bytes": upload.size_bytes,
    }


async def _find_existing_paper(
    db: AsyncSession,
    content_hash: str,
) -> Paper | None:
    return await db.scalar(
        select(Paper).where(
            Paper.source_provider == "local_upload",
            Paper.content_hash == content_hash,
        )
    )


async def _existing_job(db: AsyncSession, paper_id: uuid.UUID) -> ImportJob | None:
    return await db.scalar(
        select(ImportJob)
        .where(ImportJob.paper_id == paper_id)
        .order_by(ImportJob.created_at, ImportJob.id)
        .limit(1)
    )


def _duplicate_stage_inputs(
    existing_job: ImportJob | None,
    selection: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """重复跳过任务保留父任务冻结的审核方式；父任务没有快照时用本次选择。

    旧任务和旧批次不带审核方式，界面按缺省人工门禁展示；这里不伪造模式。
    """

    inputs = (existing_job.stage_inputs or {}) if existing_job is not None else {}
    snapshot = inputs.get("embedding_binding_snapshot")
    review_mode = inputs.get("review_mode")
    if review_mode not in REVIEW_MODES:
        review_mode = (selection or {}).get("review_mode")
    result: dict[str, object] = {}
    if isinstance(snapshot, Mapping):
        result["embedding_binding_snapshot"] = dict(snapshot)
    if review_mode in REVIEW_MODES:
        result["review_mode"] = review_mode
    edition = inputs.get("source_edition") or (selection or {}).get("source_edition")
    if edition in {"student", "annotated"}:
        result["source_edition"] = edition
    return result


async def _create_duplicate_submission(
    db: AsyncSession,
    *,
    upload: StoredUpload,
    metadata: LocalPdfMetadata,
    paper: Paper,
    identity: Identity,
    selection: Mapping[str, object] | None = None,
) -> FileImportResponse:
    paper = await _lock_existing_paper(db, paper.id)
    paper_title = _derive_title(upload.original_filename, metadata.paper_title)
    batch = ImportBatch(
        created_by=identity.user_id,
        source="local_upload",
        input_payload=_batch_payload(upload, metadata, paper_title),
        discovery_status=ImportBatchDiscoveryStatus.completed,
        discovered_count=1,
        duplicate_skipped_count=1,
    )
    with trace_context(ensure_entity_trace(batch)):
        db.add(batch)
        await db.flush()
        existing_job = await _existing_job(db, paper.id)
        skip_job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.skipped_duplicate,
            current_stage=None,
            stage_states={},
            stage_inputs=_duplicate_stage_inputs(existing_job, selection),
            stage_outputs={
                "duplicate_of_paper_id": str(paper.id),
                "duplicate_of_job_id": str(existing_job.id) if existing_job else None,
            },
        )
        ensure_entity_trace(skip_job, inherited_trace_id=batch.trace_id)
        db.add(skip_job)
        await db.flush()
        await append_audit_event(
            db,
            entity_type="import_batch",
            entity_id=batch.id,
            action="import.duplicate_skipped",
            actor=identity,
            changes={"content_hash": paper.content_hash},
            evidence={"existing_paper_id": str(paper.id)},
            context={"paper_id": paper.id, "import_job_id": skip_job.id},
        )
        return FileImportResponse(
            duplicate=True,
            batch_id=batch.id,
            paper_id=paper.id,
            job_id=skip_job.id,
            trace_id=skip_job.trace_id,
            paper_title=paper.paper_title,
            job_status=skip_job.status,
            polling_url=f"/api/v1/imports/{skip_job.id}",
        )


async def persist_local_pdf_submission(
    db: AsyncSession,
    *,
    upload: StoredUpload,
    metadata: LocalPdfMetadata,
    identity: Identity,
    selection: dict | None = None,
) -> FileImportResponse:
    """写入一次全新的本地 PDF 导入，不处理重复冲突。"""

    if not selection:
        selection = await freeze_region_selection(db, None, version="legacy_markdown")
    snapshot = selection["embedding_binding_snapshot"]
    paper_title = _derive_title(upload.original_filename, metadata.paper_title)
    batch = ImportBatch(
        created_by=identity.user_id,
        source="local_upload",
        input_payload={**_batch_payload(upload, metadata, paper_title), **selection},
        discovery_status=ImportBatchDiscoveryStatus.completed,
        discovered_count=1,
        created_count=1,
    )
    with trace_context(ensure_entity_trace(batch)):
        file_rec = File(
            storage_key=upload.storage_key,
            original_filename=upload.original_filename,
            mime_type=upload.mime_type,
            size_bytes=upload.size_bytes,
            sha256=upload.sha256,
            file_type="standard_pdf",
        )
        paper = Paper(
            paper_title=paper_title,
            source_provider="local_upload",
            original_filename=upload.original_filename,
            content_hash=upload.sha256,
            subject=metadata.subject,
            stage=metadata.stage,
            grade=metadata.grade,
            semester=metadata.semester,
            exam_year=metadata.exam_year,
            region=metadata.region,
            exam_type=metadata.exam_type,
        )
        db.add_all([batch, file_rec, paper])
        await db.flush()
        paper.standard_file_id = file_rec.id
        job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.queued,
            current_stage=ImportJobStage.preparing_pdf,
            stage_states={},
            stage_inputs={
                "standard_file_id": str(file_rec.id),
                "embedding_binding_snapshot": snapshot,
                **selection,
            },
            stage_outputs={},
        )
        ensure_entity_trace(job, inherited_trace_id=batch.trace_id)
        db.add(job)
        await db.flush()
        paper.created_by_job_id = job.id
        db.add(
            ProcessingArtifact(
                import_job_id=job.id,
                file_id=file_rec.id,
                stage=ImportJobStage.preparing_pdf,
                artifact_type="standard_pdf",
                artifact_version=STANDARD_PDF_ARTIFACT_VERSION,
                checksum=upload.sha256,
                artifact_metadata={"size_bytes": upload.size_bytes},
            )
        )
        await append_audit_event(
            db,
            entity_type="import_batch",
            entity_id=batch.id,
            action="import.created",
            actor=identity,
            changes={"content_hash": upload.sha256},
            evidence={"file_id": str(file_rec.id)},
            context={"paper_id": paper.id, "import_job_id": job.id},
        )
        await db.flush()
        return FileImportResponse(
            duplicate=False,
            batch_id=batch.id,
            paper_id=paper.id,
            job_id=job.id,
            trace_id=job.trace_id,
            paper_title=paper.paper_title,
            job_status=job.status,
            polling_url=f"/api/v1/imports/{job.id}",
        )


async def _paper_has_results(db: AsyncSession, paper: Paper) -> bool:
    """试卷是否已有入库题目、可用结果或正在执行的任务。"""

    linked = await db.scalar(
        select(func.count()).select_from(PaperQuestion).where(PaperQuestion.paper_id == paper.id)
    )
    if linked:
        return True
    active = await db.scalar(
        select(func.count())
        .select_from(ImportJob)
        .where(
            ImportJob.paper_id == paper.id,
            active_import_job_clause(),
        )
    )
    if active:
        return True
    if paper.current_result_job_id is None:
        return False
    job = await db.get(ImportJob, paper.current_result_job_id)
    return job is not None and job.status is not ImportJobStatus.result_deleted


async def reimport_into_existing_paper(
    db: AsyncSession,
    *,
    upload: StoredUpload,
    metadata: LocalPdfMetadata,
    identity: Identity,
    paper: Paper,
    selection: dict | None = None,
) -> FileImportResponse:
    """在已有空试卷上重开一次导入，避免删了任务后同一文件再也导不进来。"""

    paper = await _lock_existing_paper(db, paper.id)
    if not selection:
        selection = await freeze_region_selection(db, None, version="legacy_markdown")
    snapshot = selection["embedding_binding_snapshot"]
    paper_title = paper.paper_title or _derive_title(upload.original_filename, metadata.paper_title)
    batch = ImportBatch(
        created_by=identity.user_id,
        source="local_upload",
        input_payload={**_batch_payload(upload, metadata, paper_title), **selection},
        discovery_status=ImportBatchDiscoveryStatus.completed,
        discovered_count=1,
        created_count=1,
    )
    with trace_context(ensure_entity_trace(batch)):
        file_rec = File(
            storage_key=upload.storage_key,
            original_filename=upload.original_filename,
            mime_type=upload.mime_type,
            size_bytes=upload.size_bytes,
            sha256=upload.sha256,
            file_type="standard_pdf",
        )
        db.add_all([batch, file_rec])
        await db.flush()
        job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.queued,
            current_stage=ImportJobStage.preparing_pdf,
            stage_states={},
            stage_inputs={
                "standard_file_id": str(file_rec.id),
                "embedding_binding_snapshot": snapshot,
                **selection,
            },
            stage_outputs={},
        )
        ensure_entity_trace(job, inherited_trace_id=batch.trace_id)
        db.add(job)
        await db.flush()
        paper.standard_file_id = file_rec.id
        paper.created_by_job_id = paper.created_by_job_id or job.id
        db.add(
            ProcessingArtifact(
                import_job_id=job.id,
                file_id=file_rec.id,
                stage=ImportJobStage.preparing_pdf,
                artifact_type="standard_pdf",
                artifact_version=STANDARD_PDF_ARTIFACT_VERSION,
                checksum=upload.sha256,
                artifact_metadata={"size_bytes": upload.size_bytes},
            )
        )
        await append_audit_event(
            db,
            entity_type="import_batch",
            entity_id=batch.id,
            action="import.reimported_empty_paper",
            actor=identity,
            changes={"content_hash": upload.sha256},
            evidence={"file_id": str(file_rec.id), "paper_id": str(paper.id)},
            context={"paper_id": paper.id, "import_job_id": job.id},
        )
        await db.flush()
        return FileImportResponse(
            duplicate=False,
            batch_id=batch.id,
            paper_id=paper.id,
            job_id=job.id,
            trace_id=job.trace_id,
            paper_title=paper.paper_title,
            job_status=job.status,
            polling_url=f"/api/v1/imports/{job.id}",
        )


async def _discard_duplicate_staging(upload: StoredUpload) -> None:
    try:
        await remove_stored_upload(upload)
    except Exception as exc:
        raise BusinessError(
            ErrorCode.STORAGE_CLEANUP_FAILED,
            "Duplicate upload staging file could not be removed",
        ) from exc


async def _commit_duplicate(
    db: AsyncSession,
    *,
    upload: StoredUpload,
    metadata: LocalPdfMetadata,
    paper: Paper,
    identity: Identity,
    selection: Mapping[str, object] | None = None,
) -> FileImportResponse:
    await _discard_duplicate_staging(upload)
    try:
        result = await _create_duplicate_submission(
            db,
            upload=upload,
            metadata=metadata,
            paper=paper,
            identity=identity,
            selection=selection,
        )
        await db.commit()
        return result
    except Exception:
        await db.rollback()
        raise


async def submit_local_pdf(
    db: AsyncSession,
    *,
    file: UploadFile,
    metadata: LocalPdfMetadata,
    identity: Identity,
    recognition_mode: str | None = None,
    pipeline_version: str | None = None,
    review_mode: str | None = None,
    source_edition: str | None = None,
    metadata_course_scope: str | None = None,
) -> FileImportResponse:
    """以 staging 文件协调去重、数据库事务和最终资产发布。"""

    if pipeline_version == PIPELINE_ZJW_QUESTION:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "逐题组卷网流程只接受组卷网链接")
    selection = await freeze_region_selection(
        db, recognition_mode, version=pipeline_version, review_mode=review_mode,
        source_edition=source_edition,
    )
    selection[METADATA_NAMESPACE] = await freeze_metadata_analysis(db, metadata_course_scope)
    upload = await save_pdf_upload(file)
    existing = await _find_existing_paper(db, upload.sha256)
    if existing is not None:
        if await _paper_has_results(db, existing):
            return await _commit_duplicate(
                db,
                upload=upload,
                metadata=metadata,
                paper=existing,
                identity=identity,
                selection=selection,
            )
        # 试卷还在但没有任何题目或结果（例如只删了导入任务）：允许重新导入，不当作重复。
        try:
            result = await reimport_into_existing_paper(
                db,
                upload=upload,
                metadata=metadata,
                identity=identity,
                paper=existing,
                selection=selection,
            )
            await promote_stored_upload(upload)
            await db.commit()
            return result
        except BusinessError:
            await db.rollback()
            await remove_stored_upload(upload)
            raise
        except Exception:
            await db.rollback()
            await remove_stored_upload(upload)
            raise

    try:
        result = await persist_local_pdf_submission(
            db,
            upload=upload,
            metadata=metadata,
            identity=identity,
            selection=selection,
        )
        await promote_stored_upload(upload)
        await db.commit()
        return result
    except IntegrityError:
        await db.rollback()
        existing = await _find_existing_paper(db, upload.sha256)
        if existing is None:
            await remove_stored_upload(upload)
            raise
        return await _commit_duplicate(
            db,
            upload=upload,
            metadata=metadata,
            paper=existing,
            identity=identity,
            selection=selection,
        )
    except BusinessError as exc:
        await db.rollback()
        if exc.code is not ErrorCode.STORAGE_CLEANUP_FAILED:
            await remove_stored_upload(upload)
        raise
    except Exception:
        await db.rollback()
        await remove_stored_upload(upload)
        raise


# 页数与新卷数不再默认设预算；历史 batch 的正整数快照仍按原上限执行。
_V1_INTERVAL_MIN_SECONDS = 10
_V1_INTERVAL_MAX_SECONDS = 20


@dataclass(frozen=True)
class ZjwBatchPolicy:
    """冻结到 batch 快照的采集策略；None 表示不限制页数或新卷数。"""

    max_pages: int | None = None
    max_new_papers: int | None = None
    request_interval_min_seconds: int = 10
    request_interval_max_seconds: int = 20

    def __post_init__(self) -> None:
        for name, limit in (("max_pages", self.max_pages), ("max_new_papers", self.max_new_papers)):
            if limit is not None and (type(limit) is not int or limit < 1):
                raise ValueError(f"{name} must be positive or None")
        for seconds in (
            self.request_interval_min_seconds,
            self.request_interval_max_seconds,
        ):
            if not (_V1_INTERVAL_MIN_SECONDS <= seconds <= _V1_INTERVAL_MAX_SECONDS):
                raise ValueError("request interval is out of the V1 accepted range")
        if self.request_interval_min_seconds > self.request_interval_max_seconds:
            raise ValueError("request interval min must not exceed max")

    def payload_limits(self) -> dict[str, int | None]:
        """返回批次页数与新增试卷上限的字典。"""
        return {"max_pages": self.max_pages, "max_new_papers": self.max_new_papers}

    def payload_source_request_policy(self) -> dict[str, int]:
        """返回卷网请求间隔区间的字典。"""
        return {
            "min_seconds": self.request_interval_min_seconds,
            "max_seconds": self.request_interval_max_seconds,
        }


def restore_zjw_batch_policy(input_payload: Mapping[str, object]) -> ZjwBatchPolicy:
    """从不可变 batch 快照恢复策略；缺失策略仍拒绝自动恢复。

    历史批次的正整数预算继续生效，新批次的 null 表示沿下一页采集直到自然结束。
    """

    limits = input_payload.get("limits")
    source_request_policy = input_payload.get("source_request_policy")
    if not isinstance(limits, Mapping) or not isinstance(source_request_policy, Mapping):
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "ZJW batch snapshot is missing the required bounded policy",
        )
    try:
        return ZjwBatchPolicy(
            max_pages=limits["max_pages"],
            max_new_papers=limits["max_new_papers"],
            request_interval_min_seconds=int(source_request_policy["min_seconds"]),
            request_interval_max_seconds=int(source_request_policy["max_seconds"]),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "ZJW batch snapshot policy is invalid",
        ) from exc


@dataclass(frozen=True)
class ZjwPersistenceSummary:
    """一次发现批次的清单持久化结果，不创建或派发识别任务。"""

    created_count: int
    skipped_count: int
    already_recorded_count: int
    created_item_ids: tuple[uuid.UUID, ...]


def zjw_batch_subject(payload: Mapping[str, object]) -> str:
    """首次发现和清单补建沿用同一学科口径。"""
    return str(payload.get("normalized_subject") or str(payload.get("subject") or "math").strip() or "math")


async def create_zjw_batch(
    db: AsyncSession,
    *,
    urls: str | Sequence[str],
    raw_subject: str,
    normalized_subject: str,
    auto_paginate: bool,
    identity: Identity,
    policy: ZjwBatchPolicy | None = None,
    recognition_mode: str | None = None,
    pipeline_version: str | None = None,
    review_mode: str | None = None,
    source_edition: str | None = None,
    metadata_course_scope: str | None = None,
) -> ImportBatch:
    """组卷网新建以逐题 LLM 为默认流程。"""

    policy = policy or ZjwBatchPolicy()
    # 仅新建来源入口沿用已部署的解析版默认；历史读取和重处理不得补版本。
    source_edition = "annotated" if source_edition is None else source_edition
    if pipeline_version == PIPELINE_MINERU_REGION:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, ZJW_WHOLE_PAPER_DEPRECATION)
    selection = await freeze_region_selection(
        db, recognition_mode,
        version=PIPELINE_ZJW_QUESTION if pipeline_version is None else pipeline_version,
        review_mode=review_mode, source_edition=source_edition,
    )
    selection[METADATA_NAMESPACE] = await freeze_metadata_analysis(db, metadata_course_scope)
    if selection.get("pipeline_version") == PIPELINE_ZJW_QUESTION:
        if selection.get("source_edition") == "annotated":
            from app.services.zjw.question_cookie import load_cookie_jar, ZjwCookieError

            try:
                load_cookie_jar(identity.user_id)
            except ZjwCookieError as exc:
                raise BusinessError(ErrorCode.VALIDATION_ERROR, exc.reason) from None
    payload_urls = urls if isinstance(urls, str) else list(urls)
    limits = policy.payload_limits()
    source_request_policy = policy.payload_source_request_policy()
    batch = ImportBatch(
        created_by=identity.user_id,
        source="zjw",
        input_payload={
            "urls": payload_urls,
            "subject": raw_subject,
            "auto_paginate": auto_paginate,
            "limits": limits,
            "source_request_policy": source_request_policy,
            **selection,
        },
        discovery_status=ImportBatchDiscoveryStatus.pending,
    )
    with trace_context(ensure_entity_trace(batch)):
        db.add(batch)
        await db.flush()
        await append_audit_event(
            db,
            entity_type="import_batch",
            entity_id=batch.id,
            action="import.zjw_batch_created",
            actor=identity,
            changes={
                "source": "zjw",
                "normalized_subject": normalized_subject,
                "auto_paginate": auto_paginate,
            },
            evidence={
                "limits": limits,
                "source_request_policy": source_request_policy,
            },
        )
        await db.commit()
        return batch


async def persist_zjw_discovered_papers(
    db: AsyncSession,
    *,
    batch_id: uuid.UUID,
    papers: Sequence[DiscoveredPaper],
    normalized_subject: str,
    identity: Identity | None,
    max_new_papers: int | None = None,
    source_request_policy: Mapping[str, int] | None = None,
) -> ZjwPersistenceSummary:
    """Persist one discovered detail batch idempotently in the caller transaction.

    预算按“新建试卷”计，重复只计入 skipped / already_recorded，不消耗新试卷预算；
    达到 max_new_papers 后不再创建，交由调用方停止翻页。
    """

    created = 0
    skipped = 0
    already_recorded = 0
    created_item_ids: list[uuid.UUID] = []
    base_order = await db.scalar(select(func.coalesce(func.max(ImportBatchItem.source_order), 0)).where(ImportBatchItem.batch_id == batch_id))
    for paper in papers:
        base_order += 1
        allow_create = max_new_papers is None or created < max_new_papers
        outcome, item_id = await _persist_zjw_paper(
            db,
            batch_id=batch_id,
            paper=paper,
            subject=normalized_subject,
            identity=identity,
            allow_create=allow_create,
            source_request_policy=source_request_policy,
            source_order=base_order,
        )
        if outcome == "created":
            created += 1
            if item_id is not None:
                created_item_ids.append(item_id)
        elif outcome == "skipped":
            skipped += 1
        elif outcome == "budget_exhausted":
            # 预算已满，后续 paper 只能是重复或同样超预算，直接停止本批。
            break
        else:
            already_recorded += 1
    return ZjwPersistenceSummary(
        created_count=created,
        skipped_count=skipped,
        already_recorded_count=already_recorded,
        created_item_ids=tuple(created_item_ids),
    )


async def _persist_zjw_paper(
    db: AsyncSession,
    *,
    batch_id: uuid.UUID,
    paper: DiscoveredPaper,
    source_order: int,
    subject: str,
    identity: Identity | None,
    allow_create: bool = True,
    source_request_policy: Mapping[str, int] | None = None,
) -> tuple[
    Literal["created", "skipped", "already_recorded", "budget_exhausted"],
    uuid.UUID | None,
]:
    recorded = await db.scalar(
        select(ImportBatchItem.id).where(
            ImportBatchItem.batch_id == batch_id,
            ImportBatchItem.source_url == paper.source_url,
        )
    )
    if recorded is not None:
        return "already_recorded", None

    existing, created = await acquire_zjw_paper(db, paper, subject=subject, allow_create=allow_create)
    if existing is not None and not created:
        refresh_zjw_source_title(existing, paper)
        if await _zjw_paper_blocks_recollection(db, existing):
            await _create_zjw_item(
                db, batch_id=batch_id, paper=paper, existing=existing,
                source_order=source_order, status=ImportBatchItemStatus.duplicate, identity=identity,
            )
            return "skipped", None
    if existing is None or not allow_create:
        return "budget_exhausted", None
    item = await _create_zjw_item(
        db, batch_id=batch_id, paper=paper, existing=existing,
        source_order=source_order, status=ImportBatchItemStatus.discovered,
    )
    return "created", item.id


async def acquire_zjw_paper(
    db: AsyncSession, paper: DiscoveredPaper, *, subject: str, allow_create: bool,
) -> tuple[Paper | None, bool]:
    """清单发现与显式恢复共用：返回已锁定的来源卷及是否新建，调用方在同一事务检查准入。"""
    existing = await _find_existing_zjw_paper(db, paper)
    if existing is not None:
        return await _lock_existing_paper(db, existing.id), False
    if not allow_create:
        return None, False
    fallback_title = _safe_zjw_title(paper)
    new_paper = Paper(
        paper_title=paper.source_title or fallback_title,
        source_provider="zjw",
        source_external_id=paper.source_external_id,
        source_url=paper.source_url,
        canonical_url=paper.canonical_url,
        source_title=paper.source_title if paper.source_title != fallback_title else None,
        subject=subject,
    )
    try:
        async with db.begin_nested():
            db.add(new_paper)
            await db.flush()
    except IntegrityError:
        # A competing discovery transaction may have just recorded this source.
        existing = await _find_existing_zjw_paper(db, paper)
        if existing is None:
            raise
        return await _lock_existing_paper(db, existing.id), False
    return new_paper, True


def build_zjw_stage_inputs(
    payload: Mapping[str, object], *, paper: DiscoveredPaper | ImportBatchItem,
    snapshot: dict, source_request_policy: Mapping[str, int] | None,
) -> dict[str, object]:
    stage_inputs: dict[str, object] = {
        "source_url": paper.source_url,
        "canonical_url": paper.canonical_url,
        "embedding_binding_snapshot": snapshot,
        **recognition_fields(payload),
    }
    if source_request_policy is not None:
        stage_inputs["source_request_policy"] = {
            "min_seconds": int(source_request_policy["min_seconds"]),
            "max_seconds": int(source_request_policy["max_seconds"]),
        }
    return stage_inputs


_ZJW_NON_BLOCKING_JOB_STATUSES = (
    ImportJobStatus.failed,
    ImportJobStatus.skipped_duplicate,
)


def zjw_paper_blocks_admission(session, paper_id, *, exclude_item_id=None) -> bool:
    """Caller holds Paper lock; query other histories/items without locking them.

    Discovery, retry and job creation share this admission rule. Do not acquire
    another batch/item or an existing job lock here: controls lock their own
    batch/item before Paper, and worker completion locks jobs independently.
    """
    other_history = session.scalar(
        select(ImportJob.id).where(
            ImportJob.paper_id == paper_id,
            ImportJob.status.notin_(_ZJW_NON_BLOCKING_JOB_STATUSES),
        ).limit(1)
    )
    if other_history is not None:
        return True
    pending = select(ImportBatchItem.id).where(
        ImportBatchItem.paper_id == paper_id,
        zjw_item_blocks_admission_clause(),
    )
    if exclude_item_id is not None:
        pending = pending.where(ImportBatchItem.id != exclude_item_id)
    return session.scalar(pending.limit(1)) is not None


async def _zjw_paper_blocks_recollection(db: AsyncSession, paper: Paper) -> bool:
    return await db.run_sync(lambda session: zjw_paper_blocks_admission(session, paper.id))


async def _find_existing_zjw_paper(
    db: AsyncSession,
    paper: DiscoveredPaper,
) -> Paper | None:
    identities = [Paper.canonical_url == paper.canonical_url]
    if paper.source_external_id:
        identities.append(Paper.source_external_id == paper.source_external_id)
    return await db.scalar(
        select(Paper)
        .where(Paper.source_provider == "zjw", or_(*identities))
        .order_by(Paper.created_at, Paper.id)
        .limit(1)
    )


async def _create_zjw_item(
    db: AsyncSession, *, batch_id: uuid.UUID, paper: DiscoveredPaper,
    existing: Paper, source_order: int, status: ImportBatchItemStatus,
    identity: Identity | None = None,
) -> ImportBatchItem:
    item = ImportBatchItem(
        batch_id=batch_id, source_order=source_order, source_url=paper.source_url,
        canonical_url=paper.canonical_url, source_external_id=paper.source_external_id,
        paper_title=paper.source_title or existing.paper_title, paper_id=existing.id,
        status=status,
    )
    db.add(item)
    await db.flush()
    if status == ImportBatchItemStatus.duplicate:
        await append_audit_event(db, entity_type="import_batch", entity_id=batch_id,
                                 action="import.duplicate_skipped", actor=identity,
                                 evidence={"source_external_id": paper.source_external_id,
                                           "canonical_url": paper.canonical_url,
                                           "existing_paper_id": str(existing.id)},
                                 context={"paper_id": existing.id})
    return item


async def _lock_existing_paper(db: AsyncSession, paper_id: uuid.UUID) -> Paper:
    paper = await db.scalar(
        select(Paper)
        .where(Paper.id == paper_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if paper is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Paper not found")
    return paper


_HISTORICAL_BADGE_TITLES = frozenset({"高考真题", "一模", "模拟预测", "三模"})


def zjw_fallback_title(source_external_id: str | None, url: str | None) -> str:
    """生成组卷网无标题占位名称，作为各阶段统一的兜底口径。"""
    if source_external_id:
        return f"组卷网试卷 {source_external_id}"
    stem = urlsplit(url or "").path.rsplit("/", 1)[-1]
    return f"组卷网试卷 {stem[:128]}"


def _apply_paper_source_title(
    paper: Paper,
    source_title: str | None,
    *,
    fallback_url: str | None = None,
) -> tuple[bool, str | None, str] | None:
    fallback_title = zjw_fallback_title(
        paper.source_external_id,
        paper.canonical_url or paper.source_url or fallback_url,
    )
    normalized = source_title.strip()[:512] if isinstance(source_title, str) else ""
    # These exact values are historical badge artifacts, not source titles.
    # A missing heading/fallback must never downgrade a known title.
    if not normalized or normalized in _HISTORICAL_BADGE_TITLES or normalized == fallback_title:
        return None
    previous_source_title = paper.source_title
    follows_source = not (paper.paper_title or "").strip() or paper.paper_title in (
        previous_source_title,
        fallback_title,
    )
    changed = False
    if follows_source and paper.paper_title != normalized:
        paper.paper_title = normalized
        changed = True
    if paper.source_title != normalized:
        paper.source_title = normalized
        changed = True
    return changed, previous_source_title, fallback_title


def apply_zjw_source_title(
    session: Session,
    paper: Paper,
    source_title: str | None,
    *,
    fallback_url: str | None = None,
) -> bool:
    """回写组卷网真实来源标题，并同步跟随来源的试卷与批次项名称。"""
    applied = _apply_paper_source_title(paper, source_title, fallback_url=fallback_url)
    if applied is None:
        return False
    changed, previous_source_title, fallback_title = applied
    items = session.scalars(
        select(ImportBatchItem).where(ImportBatchItem.paper_id == paper.id)
    ).all()
    for item in items:
        item_title = (item.paper_title or "").strip()
        if not item_title or item.paper_title in (previous_source_title, fallback_title):
            if item.paper_title != paper.paper_title:
                item.paper_title = paper.paper_title
                changed = True
    return changed


def refresh_zjw_source_title(existing: Paper, paper: DiscoveredPaper) -> None:
    """更新真实来源标题；仅跟随来源的默认标题同步，不覆盖独立人工命名。"""
    _apply_paper_source_title(existing, paper.source_title, fallback_url=paper.canonical_url)


def _safe_zjw_title(paper: DiscoveredPaper) -> str:
    return zjw_fallback_title(paper.source_external_id, paper.canonical_url)
