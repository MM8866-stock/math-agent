"""本地 PDF 导入批次、试卷、任务与产物的事务提交。"""

import uuid
from dataclasses import dataclass

from fastapi import UploadFile
from sqlalchemy import select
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
from app.services.imports.files import StoredUpload, remove_stored_upload, save_pdf_upload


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


async def _existing_job(db: AsyncSession, paper_id: uuid.UUID) -> ImportJob | None:
    return await db.scalar(
        select(ImportJob)
        .where(ImportJob.paper_id == paper_id)
        .order_by(ImportJob.created_at, ImportJob.id)
        .limit(1)
    )


async def _create_duplicate_result(
    db: AsyncSession,
    *,
    batch: ImportBatch,
    paper: Paper,
    identity: Identity,
) -> FileImportResponse:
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
    batch.discovery_status = ImportBatchDiscoveryStatus.completed
    batch.discovered_count = 1
    batch.duplicate_skipped_count = 1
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
        existing_batch_id=existing_job.batch_id if existing_job else None,
        existing_job_id=existing_job.id if existing_job else None,
    )


async def persist_local_pdf_submission(
    db: AsyncSession,
    *,
    upload: StoredUpload,
    metadata: LocalPdfMetadata,
    identity: Identity,
) -> FileImportResponse:
    """在当前事务写入本次批次及新建或重复跳过结果。"""

    paper_title = _derive_title(upload.original_filename, metadata.paper_title)
    batch = ImportBatch(
        created_by=identity.user_id,
        source="local_upload",
        input_payload=_batch_payload(upload, metadata, paper_title),
        discovery_status=ImportBatchDiscoveryStatus.pending,
    )
    db.add(batch)
    await db.flush()

    existing = await db.scalar(
        select(Paper).where(
            Paper.source_provider == "local_upload",
            Paper.content_hash == upload.sha256,
        )
    )
    if existing is not None:
        return await _create_duplicate_result(
            db,
            batch=batch,
            paper=existing,
            identity=identity,
        )

    try:
        async with db.begin_nested():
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
            db.add_all([file_rec, paper])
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
            artifact = ProcessingArtifact(
                import_job_id=job.id,
                file_id=file_rec.id,
                stage=ImportJobStage.preparing_pdf,
                artifact_type="standard_pdf",
                artifact_version="1",
                checksum=upload.sha256,
                artifact_metadata={"size_bytes": upload.size_bytes},
            )
            batch.discovery_status = ImportBatchDiscoveryStatus.completed
            batch.discovered_count = 1
            batch.created_count = 1
            db.add(artifact)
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
    except IntegrityError:
        existing = await db.scalar(
            select(Paper).where(
                Paper.source_provider == "local_upload",
                Paper.content_hash == upload.sha256,
            )
        )
        if existing is None:
            raise
        return await _create_duplicate_result(
            db,
            batch=batch,
            paper=existing,
            identity=identity,
        )

    return FileImportResponse(
        duplicate=False,
        batch_id=batch.id,
        paper_id=paper.id,
        job_id=job.id,
        paper_title=paper.paper_title,
        job_status=job.status,
        polling_url=f"/api/v1/import-jobs/{job.id}",
    )


async def submit_local_pdf(
    db: AsyncSession,
    *,
    file: UploadFile,
    metadata: LocalPdfMetadata,
    identity: Identity,
) -> FileImportResponse:
    """保存上传并保证失败或重复时清除未引用物理文件。"""

    upload = await save_pdf_upload(file)
    try:
        result = await persist_local_pdf_submission(
            db,
            upload=upload,
            metadata=metadata,
            identity=identity,
        )
        await db.commit()
    except Exception:
        await db.rollback()
        remove_stored_upload(upload)
        raise
    if result.duplicate:
        remove_stored_upload(upload)
    return result
