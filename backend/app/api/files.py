"""File upload, query, retry, and delete endpoints."""

import uuid
from typing import Optional

from fastapi import APIRouter, Depends, File as FastAPIFile, Form, Request, UploadFile
import sqlalchemy
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_async_session
from app.models.file import File as FileModel, FileType, LicenseType, ParseStatus
from app.models.processing_task import ProcessingTask, TaskStatus, TaskType
from app.models.question_draft import QuestionDraft
from app.schemas.file import (
    FileInfo,
    FilePagesResponse,
    FileRetryRequest,
    FileUploadResponse,
    PageInfo,
    RetryResponse,
)
from app.utils.errors import BusinessError, ErrorCode
from app.utils.security import sanitize_filename, validate_file
from app.utils.storage import save_upload

router = APIRouter(prefix="/files", tags=["files"])


@router.post("/upload", response_model=FileUploadResponse, status_code=202)
async def upload_file(
    request: Request,
    file: UploadFile = FastAPIFile(...),
    subject: Optional[str] = Form(None),
    stage: Optional[str] = Form(None),
    grade: Optional[str] = Form(None),
    source_name: Optional[str] = Form(None),
    source_year: Optional[int] = Form(None),
    source_region: Optional[str] = Form(None),
    license_type: Optional[str] = Form(None),
    db: AsyncSession = Depends(get_async_session),
):
    """Upload a file and trigger async parsing."""
    # Read file content
    file_bytes = await file.read()
    original_name = sanitize_filename(file.filename or "unnamed")

    # Validate
    ext = validate_file(file_bytes, original_name)

    # Determine file type
    ext_no_dot = ext.lstrip(".")
    try:
        ft = FileType(ext_no_dot)
    except ValueError:
        raise BusinessError(ErrorCode.UNSUPPORTED_FORMAT, f"Unsupported type: {ext}")

    license_enum = None
    if license_type:
        try:
            license_enum = LicenseType(license_type)
        except ValueError:
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR,
                f"Unsupported license_type: {license_type}",
            )

    # Save to disk
    storage_path = save_upload(file_bytes, original_name)

    # Generate IDs
    tenant_id = uuid.UUID("00000000-0000-0000-0000-000000000001")  # MVP placeholder
    user_id = uuid.UUID("00000000-0000-0000-0000-000000000001")  # MVP placeholder

    # Create File record
    file_record = FileModel(
        tenant_id=tenant_id,
        user_id=user_id,
        filename=original_name,
        file_type=ft,
        storage_path=str(storage_path),
        subject=subject,
        stage=stage,
        grade=grade,
        parse_status=ParseStatus.uploaded,
        source_name=source_name,
        source_year=source_year,
        source_region=source_region,
        license_type=license_enum,
    )
    db.add(file_record)
    await db.flush()

    # Create ProcessingTask record
    task = ProcessingTask(
        tenant_id=tenant_id,
        user_id=user_id,
        file_id=file_record.id,
        task_type=TaskType.parse_file,
        status=TaskStatus.queued,
    )
    db.add(task)
    await db.flush()

    task_id = task.id
    file_id = file_record.id
    
    # Trigger Celery task (or thread for E2E)
    try:
        await db.commit()
        import os
        from app.tasks.parse_tasks import parse_file_pipeline
        
        if os.environ.get("E2E_TEST"):
            import asyncio
            # Run in a separate thread to avoid blocking the API loop and allow its own nested loop
            asyncio.create_task(asyncio.to_thread(parse_file_pipeline, str(file_id), str(task_id)))
        else:
            celery_result = parse_file_pipeline.delay(str(file_id), str(task_id))
            # safely update celery_task_id without triggering lazy load on task
            await db.execute(
                sqlalchemy.update(ProcessingTask)
                .where(ProcessingTask.id == task_id)
                .values(celery_task_id=celery_result.id)
            )
            await db.commit()
    except Exception:
        # If Celery is not available, task stays queued
        pass

    return FileUploadResponse(
        file_id=file_id,
        task_id=task_id,
        parse_status="uploaded",
        polling_url=f"/api/v1/tasks/{task_id}",
    )


@router.get("/{file_id}", response_model=FileInfo)
async def get_file(
    file_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """Query file parse status."""
    result = await db.execute(select(FileModel).where(FileModel.id == file_id))
    file_rec = result.scalar_one_or_none()
    if not file_rec:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, f"File {file_id} not found")

    # Count drafts
    count_result = await db.execute(
        select(func.count()).select_from(QuestionDraft).where(
            QuestionDraft.file_id == file_id
        )
    )
    draft_count = count_result.scalar() or 0

    low_conf_result = await db.execute(
        select(func.count()).select_from(QuestionDraft).where(
            QuestionDraft.file_id == file_id,
            QuestionDraft.confidence < 0.65,
        )
    )
    low_conf_count = low_conf_result.scalar() or 0

    error = None
    if file_rec.error_code:
        error = {"code": file_rec.error_code, "message": file_rec.error_message}

    return FileInfo(
        file_id=file_rec.id,
        filename=file_rec.filename,
        file_type=file_rec.file_type.value,
        subject=file_rec.subject,
        stage=file_rec.stage,
        grade=file_rec.grade,
        total_pages=file_rec.total_pages,
        parse_status=file_rec.parse_status.value,
        draft_count=draft_count,
        low_confidence_count=low_conf_count,
        error=error,
        created_at=file_rec.created_at,
        updated_at=file_rec.updated_at,
    )


@router.get("/{file_id}/pages", response_model=FilePagesResponse)
async def get_file_pages(
    file_id: uuid.UUID,
    page_no: Optional[int] = None,
    db: AsyncSession = Depends(get_async_session),
):
    """Query pages for a file."""
    from app.models.parsed_page import ParsedPage

    query = select(ParsedPage).where(ParsedPage.file_id == file_id)
    if page_no is not None:
        query = query.where(ParsedPage.page_no == page_no)
    query = query.order_by(ParsedPage.page_no)

    result = await db.execute(query)
    pages = result.scalars().all()

    return FilePagesResponse(
        file_id=file_id,
        total_pages=len(pages),
        pages=[
            PageInfo(
                page_no=p.page_no,
                page_image_url=p.page_image_path,
                markdown_url=p.markdown_path,
                json_url=p.json_path,
            )
            for p in pages
        ],
    )


@router.post("/{file_id}/retry", response_model=RetryResponse, status_code=202)
async def retry_file(
    file_id: uuid.UUID,
    body: FileRetryRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """Retry a failed file parsing."""
    result = await db.execute(select(FileModel).where(FileModel.id == file_id))
    file_rec = result.scalar_one_or_none()
    if not file_rec:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, f"File {file_id} not found")

    if file_rec.parse_status not in (ParseStatus.failed, ParseStatus.partially_failed):
        raise BusinessError(
            ErrorCode.TASK_NOT_RETRYABLE,
            f"File status '{file_rec.parse_status.value}' does not allow retry",
        )

    # Create new processing task
    task = ProcessingTask(
        tenant_id=file_rec.tenant_id,
        user_id=file_rec.user_id,
        file_id=file_id,
        task_type=TaskType.retry_file,
        status=TaskStatus.queued,
        retry_from=body.retry_from,
    )
    db.add(task)
    file_rec.parse_status = ParseStatus.uploaded
    await db.flush()

    # Trigger Celery
    try:
        from app.tasks.parse_tasks import parse_file_pipeline
        celery_result = parse_file_pipeline.delay(str(file_id), str(task.id))
        task.celery_task_id = celery_result.id
        await db.flush()
    except Exception:
        pass

    return RetryResponse(
        task_id=task.id,
        parse_status="uploaded",
        polling_url=f"/api/v1/tasks/{task.id}",
    )


@router.delete("/{file_id}", status_code=204)
async def delete_file(
    file_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """Soft-delete a file and mark drafts as deleted."""
    from app.models.question_draft import ReviewStatus

    result = await db.execute(select(FileModel).where(FileModel.id == file_id))
    file_rec = result.scalar_one_or_none()
    if not file_rec:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, f"File {file_id} not found")

    # Mark file as deleted (using failed status as soft-delete marker for MVP)
    file_rec.parse_status = ParseStatus.failed
    file_rec.error_code = "DELETED"
    file_rec.error_message = "Soft deleted by user"

    # Mark all non-terminal drafts as deleted
    drafts_result = await db.execute(
        select(QuestionDraft).where(
            QuestionDraft.file_id == file_id,
            QuestionDraft.review_status.notin_([
                ReviewStatus.published, ReviewStatus.deleted,
                ReviewStatus.split, ReviewStatus.merged,
            ]),
        )
    )
    for draft in drafts_result.scalars():
        draft.review_status = ReviewStatus.deleted
