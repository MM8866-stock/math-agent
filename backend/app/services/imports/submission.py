"""本地 PDF 导入批次、试卷、任务与产物的事务提交。"""

import asyncio
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from urllib.parse import urlsplit

from fastapi import UploadFile
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity
from app.models import (
    File,
    ImportBatch,
    ImportBatchDiscoveryStatus,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    ProcessingArtifact,
)
from app.schemas.imports import FileImportResponse
from app.services.audit import append_audit_event
from app.services.imports.files import (
    StoredUpload,
    promote_stored_upload,
    remove_stored_upload,
    save_pdf_upload,
)
from app.services.imports.zjw_discovery import (
    DiscoveryResult,
    DiscoveryStatus,
    DiscoveredPaper,
    FetchHtml,
    Sleeper,
    discover_zjw_urls,
)
from app.utils.errors import BusinessError, ErrorCode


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


async def _create_duplicate_submission(
    db: AsyncSession,
    *,
    upload: StoredUpload,
    metadata: LocalPdfMetadata,
    paper: Paper,
    identity: Identity,
) -> FileImportResponse:
    paper_title = _derive_title(upload.original_filename, metadata.paper_title)
    batch = ImportBatch(
        created_by=identity.user_id,
        source="local_upload",
        input_payload=_batch_payload(upload, metadata, paper_title),
        discovery_status=ImportBatchDiscoveryStatus.completed,
        discovered_count=1,
        duplicate_skipped_count=1,
    )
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
        stage_inputs={},
        stage_outputs={
            "duplicate_of_paper_id": str(paper.id),
            "duplicate_of_job_id": str(existing_job.id) if existing_job else None,
        },
    )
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
        paper_title=paper.paper_title,
        job_status=skip_job.status,
        polling_url=f"/api/v1/import-jobs/{skip_job.id}",
    )


async def persist_local_pdf_submission(
    db: AsyncSession,
    *,
    upload: StoredUpload,
    metadata: LocalPdfMetadata,
    identity: Identity,
) -> FileImportResponse:
    """写入一次全新的本地 PDF 导入，不处理重复冲突。"""

    paper_title = _derive_title(upload.original_filename, metadata.paper_title)
    batch = ImportBatch(
        created_by=identity.user_id,
        source="local_upload",
        input_payload=_batch_payload(upload, metadata, paper_title),
        discovery_status=ImportBatchDiscoveryStatus.completed,
        discovered_count=1,
        created_count=1,
    )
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
        stage_inputs={"standard_file_id": str(file_rec.id)},
        stage_outputs={},
    )
    db.add(job)
    await db.flush()
    paper.created_by_job_id = job.id
    db.add(
        ProcessingArtifact(
            import_job_id=job.id,
            file_id=file_rec.id,
            stage=ImportJobStage.preparing_pdf,
            artifact_type="standard_pdf",
            artifact_version="1",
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
        paper_title=paper.paper_title,
        job_status=job.status,
        polling_url=f"/api/v1/import-jobs/{job.id}",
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
) -> FileImportResponse:
    await _discard_duplicate_staging(upload)
    try:
        result = await _create_duplicate_submission(
            db,
            upload=upload,
            metadata=metadata,
            paper=paper,
            identity=identity,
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
) -> FileImportResponse:
    """以 staging 文件协调去重、数据库事务和最终资产发布。"""

    upload = await save_pdf_upload(file)
    existing = await _find_existing_paper(db, upload.sha256)
    if existing is not None:
        return await _commit_duplicate(
            db,
            upload=upload,
            metadata=metadata,
            paper=existing,
            identity=identity,
        )

    try:
        result = await persist_local_pdf_submission(
            db,
            upload=upload,
            metadata=metadata,
            identity=identity,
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


async def create_zjw_batch(
    db: AsyncSession,
    *,
    urls: str | Sequence[str],
    subject: str,
    auto_paginate: bool,
    identity: Identity,
) -> ImportBatch:
    """Persist an immutable ZJW discovery request before collection starts."""

    payload_urls = urls if isinstance(urls, str) else list(urls)
    batch = ImportBatch(
        created_by=identity.user_id,
        source="zjw",
        input_payload={
            "urls": payload_urls,
            "subject": subject,
            "auto_paginate": auto_paginate,
        },
        discovery_status=ImportBatchDiscoveryStatus.pending,
    )
    db.add(batch)
    await db.flush()
    await append_audit_event(
        db,
        entity_type="import_batch",
        entity_id=batch.id,
        action="import.zjw_batch_created",
        actor=identity,
        changes={"source": "zjw", "subject": subject, "auto_paginate": auto_paginate},
    )
    await db.commit()
    return batch


async def run_zjw_batch_discovery(
    db: AsyncSession,
    *,
    batch: ImportBatch,
    fetch: FetchHtml,
    identity: Identity,
    sleeper: Sleeper = asyncio.sleep,
    random_wait: Callable[[], float] | None = None,
) -> ImportBatch:
    """Run one batch inline; callers may invoke the same function from a worker."""

    batch.discovery_status = ImportBatchDiscoveryStatus.running
    await db.commit()

    async def cancel_requested() -> bool:
        value = await db.scalar(
            select(ImportBatch.cancel_requested).where(ImportBatch.id == batch.id)
        )
        return bool(value)

    payload = batch.input_payload
    result = await discover_zjw_urls(
        payload["urls"],
        fetch=fetch,
        auto_paginate=bool(payload.get("auto_paginate", True)),
        sleeper=sleeper,
        random_wait=random_wait,
        cancel_requested=cancel_requested,
    )
    created_count = 0
    skipped_count = 0
    for paper in result.papers:
        created = await _persist_zjw_paper(
            db,
            batch=batch,
            paper=paper,
            subject=str(payload.get("subject") or "math"),
            identity=identity,
        )
        if created:
            created_count += 1
        else:
            skipped_count += 1

    _apply_discovery_result(
        batch,
        result,
        created_count=created_count,
        skipped_count=skipped_count,
    )
    if result.status is DiscoveryStatus.paused:
        await append_audit_event(
            db,
            entity_type="import_batch",
            entity_id=batch.id,
            action="import.zjw_discovery_paused",
            actor=identity,
            reason=result.reason,
            evidence={
                "pages_scanned": result.pages_scanned,
                "discovered_count": len(result.papers),
                "restricted_count": result.restricted_count,
            },
        )
    await db.commit()
    return batch


async def submit_zjw_batch(
    db: AsyncSession,
    *,
    urls: str | Sequence[str],
    subject: str,
    auto_paginate: bool,
    identity: Identity,
    fetch: FetchHtml,
) -> ImportBatch:
    """Create and synchronously discover one ZJW batch for the HTTP adapter."""

    batch = await create_zjw_batch(
        db,
        urls=urls,
        subject=subject,
        auto_paginate=auto_paginate,
        identity=identity,
    )
    return await run_zjw_batch_discovery(
        db,
        batch=batch,
        fetch=fetch,
        identity=identity,
    )


async def _persist_zjw_paper(
    db: AsyncSession,
    *,
    batch: ImportBatch,
    paper: DiscoveredPaper,
    subject: str,
    identity: Identity,
) -> bool:
    existing = await _find_existing_zjw_paper(db, paper)
    if existing is not None:
        await _create_zjw_skip_job(
            db,
            batch=batch,
            paper=paper,
            existing=existing,
            identity=identity,
        )
        return False

    new_paper = Paper(
        paper_title=paper.source_title or _safe_zjw_title(paper),
        source_provider="zjw",
        source_external_id=paper.source_external_id,
        source_url=paper.source_url,
        canonical_url=paper.canonical_url,
        source_title=paper.source_title,
        subject=subject,
    )
    try:
        async with db.begin_nested():
            db.add(new_paper)
            await db.flush()
    except IntegrityError:
        existing = await _find_existing_zjw_paper(db, paper)
        if existing is None:
            raise
        await _create_zjw_skip_job(
            db,
            batch=batch,
            paper=paper,
            existing=existing,
            identity=identity,
        )
        return False

    job = ImportJob(
        batch_id=batch.id,
        paper_id=new_paper.id,
        job_type=ImportJobType.initial_import,
        source_url=paper.source_url,
        discovered_from_url=paper.discovered_from_url,
        status=ImportJobStatus.queued,
        current_stage=ImportJobStage.preparing_pdf,
        stage_states={},
        stage_inputs={
            "source_url": paper.source_url,
            "canonical_url": paper.canonical_url,
        },
        stage_outputs={},
    )
    db.add(job)
    await db.flush()
    new_paper.created_by_job_id = job.id
    return True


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


async def _create_zjw_skip_job(
    db: AsyncSession,
    *,
    batch: ImportBatch,
    paper: DiscoveredPaper,
    existing: Paper,
    identity: Identity,
) -> ImportJob:
    job = ImportJob(
        batch_id=batch.id,
        paper_id=existing.id,
        job_type=ImportJobType.initial_import,
        source_url=paper.source_url,
        discovered_from_url=paper.discovered_from_url,
        status=ImportJobStatus.skipped_duplicate,
        current_stage=None,
        stage_states={},
        stage_inputs={},
        stage_outputs={
            "duplicate_of_paper_id": str(existing.id),
            "duplicate_match": "source_external_id"
            if paper.source_external_id == existing.source_external_id
            else "canonical_url",
        },
    )
    db.add(job)
    await db.flush()
    await append_audit_event(
        db,
        entity_type="import_batch",
        entity_id=batch.id,
        action="import.duplicate_skipped",
        actor=identity,
        evidence={
            "source_external_id": paper.source_external_id,
            "canonical_url": paper.canonical_url,
            "existing_paper_id": str(existing.id),
        },
        context={"paper_id": existing.id, "import_job_id": job.id},
    )
    return job


def _safe_zjw_title(paper: DiscoveredPaper) -> str:
    if paper.source_external_id:
        return f"组卷网试卷 {paper.source_external_id}"
    stem = urlsplit(paper.canonical_url).path.rsplit("/", 1)[-1]
    return f"组卷网试卷 {stem[:128]}"


def _apply_discovery_result(
    batch: ImportBatch,
    result: DiscoveryResult,
    *,
    created_count: int,
    skipped_count: int,
) -> None:
    status_map = {
        DiscoveryStatus.completed: ImportBatchDiscoveryStatus.completed,
        DiscoveryStatus.paused: ImportBatchDiscoveryStatus.paused,
        DiscoveryStatus.failed: ImportBatchDiscoveryStatus.failed,
        DiscoveryStatus.cancelled: ImportBatchDiscoveryStatus.cancelled,
    }
    batch.discovery_status = status_map[result.status]
    batch.pages_scanned = result.pages_scanned
    batch.discovered_count = len(result.papers)
    batch.created_count = created_count
    batch.duplicate_skipped_count = skipped_count
    batch.restricted_count = result.restricted_count
    batch.error_summary = {"reason": result.reason} if result.reason else None
