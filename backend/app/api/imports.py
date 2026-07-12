"""共享题库导入提交接口。"""

import uuid

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity, UserRole, get_current_identity
from app.database import get_async_session
from app.models import ImportBatch
from app.schemas.imports import FileImportResponse
from app.services.imports.submission import (
    LocalPdfMetadata,
    submit_local_pdf,
    submit_zjw_batch,
)
from app.services.zjw.collector import SafeHtmlFetcher, get_zjw_html_fetcher
from app.utils.errors import BusinessError, ErrorCode

router = APIRouter(prefix="/imports", tags=["imports"])


class ZjwBatchRequest(BaseModel):
    """Mixed detail/list URL discovery request."""

    urls: str | list[str]
    subject: str = Field(default="math", max_length=64)
    auto_paginate: bool = True

    @field_validator("urls")
    @classmethod
    def validate_urls(cls, value: str | list[str]) -> str | list[str]:
        if isinstance(value, str):
            if not value.splitlines():
                raise ValueError("urls must contain at least one line")
            return value
        if not value:
            raise ValueError("urls must contain at least one item")
        return value

    @field_validator("subject")
    @classmethod
    def validate_subject(cls, value: str) -> str:
        subject = value.strip()
        if not subject:
            raise ValueError("subject must not be empty")
        return subject


class ZjwBatchResponse(BaseModel):
    """Current ZJW discovery state and counters."""

    batch_id: uuid.UUID
    status: str
    scanned_pages: int
    discovered: int
    new: int
    skipped: int
    restricted: int
    reason: str | None
    cancel_requested: bool
    polling_url: str


@router.post("/file", response_model=FileImportResponse)
async def import_local_pdf(
    response: Response,
    file: UploadFile = File(...),
    paper_title: str | None = Form(None, max_length=512),
    subject: str = Form("math", max_length=64),
    stage: str | None = Form(None, max_length=64),
    grade: str | None = Form(None, max_length=64),
    semester: str | None = Form(None, max_length=64),
    exam_year: int | None = Form(None, ge=0, le=9999),
    region: str | None = Form(None, max_length=128),
    exam_type: str | None = Form(None, max_length=128),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
) -> FileImportResponse:
    """普通登录用户提交本地 PDF，不启动后续 Celery 管线。"""

    try:
        result = await submit_local_pdf(
            db,
            file=file,
            metadata=LocalPdfMetadata(
                paper_title=paper_title,
                subject=subject,
                stage=stage,
                grade=grade,
                semester=semester,
                exam_year=exam_year,
                region=region,
                exam_type=exam_type,
            ),
            identity=identity,
        )
    except BusinessError:
        raise
    except Exception as exc:
        await db.rollback()
        raise BusinessError(
            ErrorCode.INTERNAL_ERROR,
            "File import could not be created",
        ) from exc
    response.status_code = 200 if result.duplicate else 202
    return result


@router.post("/zjw-batches", response_model=ZjwBatchResponse, status_code=202)
async def import_zjw_batch(
    request: ZjwBatchRequest,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
    fetcher: SafeHtmlFetcher = Depends(get_zjw_html_fetcher),
) -> ZjwBatchResponse:
    """Create a ZJW batch and run discovery inline without starting PDF work."""

    try:
        batch = await submit_zjw_batch(
            db,
            urls=request.urls,
            subject=request.subject,
            auto_paginate=request.auto_paginate,
            identity=identity,
            fetch=fetcher,
        )
    except BusinessError:
        raise
    except Exception as exc:
        await db.rollback()
        raise BusinessError(
            ErrorCode.INTERNAL_ERROR,
            "ZJW discovery batch could not be created",
        ) from exc
    return _zjw_batch_response(batch)


@router.get("/batches/{batch_id}", response_model=ZjwBatchResponse)
async def get_import_batch(
    batch_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
) -> ZjwBatchResponse:
    """Return one batch visible to its creator or an administrator."""

    batch = await db.scalar(select(ImportBatch).where(ImportBatch.id == batch_id))
    if batch is None or (
        identity.role is not UserRole.admin and batch.created_by != identity.user_id
    ):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import batch not found")
    return _zjw_batch_response(batch)


@router.post("/batches/{batch_id}/cancel-discovery", response_model=ZjwBatchResponse)
async def cancel_import_discovery(
    batch_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
) -> ZjwBatchResponse:
    """Request cancellation as the batch creator or an administrator."""

    batch = await db.scalar(select(ImportBatch).where(ImportBatch.id == batch_id))
    if batch is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import batch not found")
    if identity.role is not UserRole.admin and batch.created_by != identity.user_id:
        raise BusinessError(
            ErrorCode.PERMISSION_DENIED,
            "Only the batch creator or an administrator may cancel discovery",
        )
    batch.cancel_requested = True
    await db.flush()
    return _zjw_batch_response(batch)


def _zjw_batch_response(batch: ImportBatch) -> ZjwBatchResponse:
    reason = batch.error_summary.get("reason") if batch.error_summary else None
    return ZjwBatchResponse(
        batch_id=batch.id,
        status=batch.discovery_status.value,
        scanned_pages=batch.pages_scanned,
        discovered=batch.discovered_count,
        new=batch.created_count,
        skipped=batch.duplicate_skipped_count,
        restricted=batch.restricted_count,
        reason=reason,
        cancel_requested=batch.cancel_requested,
        polling_url=f"/api/v1/imports/batches/{batch.id}",
    )
