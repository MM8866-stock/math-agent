"""共享题库导入提交接口。"""

import uuid
from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile, Query
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity, UserRole, get_current_identity, require_admin
from app.database import get_async_session
from app.models import ImportBatch, ImportBatchDiscoveryStatus, ImportBatchItem, ImportBatchItemStatus, ImportJob
from app.services.imports.batch_execution import start_batch_execution, resume_batch_execution, cancel_batch_execution, retry_batch_item
from app.tasks.batch_tasks import try_advance_batch
from app.schemas.imports import FileImportResponse
from app.services.audit import append_audit_event
from app.services.imports.submission import (
    LocalPdfMetadata,
    ZjwBatchPolicy,
    create_zjw_batch,
    submit_local_pdf,
)
from app.tasks.discovery_tasks import (
    ZjwDiscoveryDispatcher,
    get_zjw_discovery_dispatcher,
)
from app.services.zjw.url_rules import contains_sensitive_query
from app.utils.errors import BusinessError, ErrorCode
from app.services.imports.control import cancel_job, retry_job
from app.services.imports.deletion import delete_import, delete_job_result
from app.services.imports.queries import get_import_job, list_import_jobs
from app.services.imports.reprocessing import create_reprocess_job
from app.tasks.parse_tasks import dispatch_import_job, try_dispatch_import_job

router = APIRouter(prefix="/imports", tags=["imports"])
result_router = APIRouter(prefix="/import-jobs", tags=["imports"])


class ZjwBatchRequest(BaseModel):
    """Mixed detail/list URL discovery request.

    新批次默认不限制列表页数与新试卷数量；可选正整数预算保持旧客户端兼容。
    访问等待区间仍为 10 至 20 秒，未知字段一律拒绝。
    """

    model_config = {"extra": "forbid"}

    urls: str | list[str]
    subject: str = Field(default="math", max_length=64)
    auto_paginate: bool = True
    max_pages: int | None = Field(default=None, ge=1)
    max_new_papers: int | None = Field(default=None, ge=1)
    request_interval_min_seconds: int = Field(default=10, ge=10, le=20)
    request_interval_max_seconds: int = Field(default=20, ge=10, le=20)
    recognition_mode: str | None = None
    pipeline_version: str | None = Field(default=None, max_length=64)
    review_mode: Literal["manual", "automatic"] = "manual"
    source_edition: Literal["student", "annotated"] | None = None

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
        if not value.strip():
            raise ValueError("subject must not be empty")
        return value

    @model_validator(mode="after")
    def validate_request_interval(self) -> "ZjwBatchRequest":
        if self.request_interval_min_seconds > self.request_interval_max_seconds:
            raise ValueError(
                "request_interval_min_seconds must not exceed "
                "request_interval_max_seconds"
            )
        return self


class ZjwBatchItemDto(BaseModel):
    model_config = {"from_attributes": True}
    id: uuid.UUID
    source_order: int
    source_url: str
    paper_title: str | None
    paper_id: uuid.UUID | None
    job_id: uuid.UUID | None
    status: str
    error_code: str | None
    error_detail: dict | None
    updated_at: datetime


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
    dispatch_pending: bool = False
    execution_status: str = "idle"
    started_at: datetime | None = None
    paused_at: datetime | None = None
    completed_at: datetime | None = None
    execution_error: dict | None = None
    counts: dict[str, int] = Field(default_factory=dict)
    items: list[ZjwBatchItemDto] = Field(default_factory=list)
    items_truncated: bool = False
    current_item: ZjwBatchItemDto | None = None


class ReprocessRequest(BaseModel):
    mode: str
    source_job_id: uuid.UUID | None = None
    markdown_artifact_id: uuid.UUID | None = None
    pipeline_version: str | None = None

@router.get("")
async def list_jobs(
    status: str | None = None,
    source: str | None = None,
    title: str | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    result = await list_import_jobs(db, identity=identity, status=status, source=source, title=title, page=page, page_size=page_size)
    return {**result, "page": page, "page_size": page_size}


@router.get("/recognition-options")
async def get_recognition_options(
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """新建导入时先说明每条逐题识别路径是否可用。"""

    from app.services.imports.recognition import describe_recognition_options

    return await describe_recognition_options(db, user_id=identity.user_id)


@router.get("/batches")
async def list_batches(page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100), identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session)):
    filters = [ImportBatch.source == "zjw"]
    if identity.role is not UserRole.admin:
        filters.append(ImportBatch.created_by == identity.user_id)
    total = await db.scalar(select(func.count()).select_from(ImportBatch).where(*filters))
    batches = await db.scalars(select(ImportBatch).where(*filters).order_by(ImportBatch.created_at.desc(), ImportBatch.id.desc()).offset((page - 1) * page_size).limit(page_size))
    items = []
    for batch in batches:
        response = await _batch_manifest(db, batch)
        items.append({**response.model_dump(include={"batch_id", "status", "execution_status", "discovered", "new", "skipped", "restricted", "counts", "reason"}), "created_at": batch.created_at})
    return {"items": items, "total": total, "page": page, "page_size": page_size}


@router.get("/{job_id}")
async def import_job_detail(job_id: uuid.UUID, identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session)):
    return await get_import_job(db, job_id, identity=identity)


@router.post("/{job_id}/cancel")
async def cancel_import_job(job_id: uuid.UUID, identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session)):
    job = await cancel_job(db, job_id=job_id, identity=identity)
    return await get_import_job(db, job.id, identity=identity)


@router.post("/{job_id}/retry", status_code=202)
async def retry_import_job(job_id: uuid.UUID, identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session)):
    job = await retry_job(db, job_id=job_id, identity=identity)
    try_dispatch_import_job(job.id, dispatcher=dispatch_import_job.delay)
    return await get_import_job(db, job.id, identity=identity)


@router.post("/{job_id}/reprocess", status_code=202)
async def reprocess_import_job(job_id: uuid.UUID, body: ReprocessRequest, identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session)):
    job = await create_reprocess_job(db, job_id=job_id, mode=body.mode, identity=identity, source_job_id=body.source_job_id, markdown_artifact_id=body.markdown_artifact_id, pipeline_version=body.pipeline_version)
    try_dispatch_import_job(job.id, dispatcher=dispatch_import_job.delay)
    return await get_import_job(db, job.id, identity=identity)


@router.delete("/{job_id}")
async def delete_import_job(
    job_id: uuid.UUID,
    identity: Identity = Depends(require_admin),
    db: AsyncSession = Depends(get_async_session),
):
    summary = await delete_import(db, job_id, actor=identity)
    return summary.to_dict()


@result_router.delete("/{job_id}/result")
async def delete_import_job_result(
    job_id: uuid.UUID,
    identity: Identity = Depends(require_admin),
    db: AsyncSession = Depends(get_async_session),
):
    summary = await delete_job_result(db, job_id, actor=identity)
    return summary.to_dict()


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
    recognition_mode: str | None = Form(None),
    pipeline_version: str | None = Form(None, max_length=64),
    review_mode: Literal["manual", "automatic"] = Form("manual"),
    source_edition: Literal["student", "annotated"] | None = Form(None),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
) -> FileImportResponse:
    """普通登录用户提交本地 PDF，并为新试卷启动后续 Celery 管线。"""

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
            recognition_mode=recognition_mode,
            pipeline_version=pipeline_version,
            review_mode=review_mode,
            source_edition=source_edition,
        )
    except BusinessError:
        raise
    except Exception as exc:
        await db.rollback()
        raise BusinessError(
            ErrorCode.INTERNAL_ERROR,
            "File import could not be created",
        ) from exc
    if not result.duplicate:
        try_dispatch_import_job(result.job_id, dispatcher=dispatch_import_job.delay)
    response.status_code = 200 if result.duplicate else 202
    return result


@router.post("/zjw-batches", response_model=ZjwBatchResponse, status_code=202)
async def import_zjw_batch(
    request: ZjwBatchRequest,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
    dispatcher: ZjwDiscoveryDispatcher = Depends(get_zjw_discovery_dispatcher),
) -> ZjwBatchResponse:
    """Commit a pending batch, then dispatch background discovery."""

    try:
        raw_lines = request.urls.splitlines() if isinstance(request.urls, str) else request.urls
        if any(contains_sensitive_query(line) for line in raw_lines):
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR,
                "URL query contains forbidden credential fields",
            )
        batch = await create_zjw_batch(
            db,
            urls=request.urls,
            raw_subject=request.subject,
            normalized_subject=request.subject.strip(),
            auto_paginate=request.auto_paginate,
            identity=identity,
            policy=ZjwBatchPolicy(
                max_pages=request.max_pages,
                max_new_papers=request.max_new_papers,
                request_interval_min_seconds=request.request_interval_min_seconds,
                request_interval_max_seconds=request.request_interval_max_seconds,
            ),
            recognition_mode=request.recognition_mode,
            pipeline_version=request.pipeline_version,
            review_mode=request.review_mode,
            source_edition=request.source_edition,
        )
        dispatch_pending = False
        try:
            await dispatcher.dispatch(batch.id)
        except Exception:
            dispatch_pending = True
            await append_audit_event(
                db,
                entity_type="import_batch",
                entity_id=batch.id,
                action="import.zjw_dispatch_failed",
                actor=identity,
                evidence={"retryable": True},
            )
            await db.commit()
    except BusinessError:
        raise
    except Exception as exc:
        await db.rollback()
        raise BusinessError(
            ErrorCode.INTERNAL_ERROR,
            "ZJW discovery batch could not be created",
        ) from exc
    return _zjw_batch_response(batch, dispatch_pending=dispatch_pending)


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
    return await _batch_manifest(db, batch)


@router.post("/batches/{batch_id}/cancel-discovery", response_model=ZjwBatchResponse)
async def cancel_import_discovery(
    batch_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
) -> ZjwBatchResponse:
    """Request cancellation as the batch creator or an administrator."""

    row = (
        await db.execute(
            select(ImportBatch.created_by, ImportBatch.discovery_status).where(
                ImportBatch.id == batch_id
            )
        )
    ).one_or_none()
    if row is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import batch not found")
    if identity.role is not UserRole.admin and row.created_by != identity.user_id:
        raise BusinessError(
            ErrorCode.PERMISSION_DENIED,
            "Only the batch creator or an administrator may cancel discovery",
        )
    active_statuses = {
        ImportBatchDiscoveryStatus.pending,
        ImportBatchDiscoveryStatus.running,
        ImportBatchDiscoveryStatus.paused,
    }
    if row.discovery_status not in active_statuses:
        raise BusinessError(
            ErrorCode.IDEMPOTENCY_CONFLICT,
            f"Discovery is already terminal: {row.discovery_status.value}",
        )
    now = datetime.now(timezone.utc)
    if row.discovery_status is ImportBatchDiscoveryStatus.paused:
        batch = await db.scalar(
            update(ImportBatch)
            .where(
                ImportBatch.id == batch_id,
                ImportBatch.discovery_status == ImportBatchDiscoveryStatus.paused,
            )
            .values(
                cancel_requested=True,
                discovery_status=ImportBatchDiscoveryStatus.cancelled,
                discovery_run_token=None,
                discovery_lease_expires_at=None,
                error_summary={
                    "reason": "cancel_requested",
                    "cancelled_at": now.isoformat(),
                },
                updated_at=now,
                version=ImportBatch.version + 1,
            )
            .returning(ImportBatch)
        )
        if batch is not None:
            await append_audit_event(
                db,
                entity_type="import_batch",
                entity_id=batch_id,
                action="import.zjw_discovery_cancelled",
                actor=identity,
                reason="cancel_requested",
                evidence={"previous_status": "paused", "completed_at": now},
            )
    else:
        batch = await db.scalar(
            update(ImportBatch)
            .where(
                ImportBatch.id == batch_id,
                ImportBatch.discovery_status.in_({
                    ImportBatchDiscoveryStatus.pending,
                    ImportBatchDiscoveryStatus.running,
                }),
            )
            .values(
                cancel_requested=True,
                updated_at=now,
                version=ImportBatch.version + 1,
            )
            .returning(ImportBatch)
        )
    if batch is None:
        current_status = await db.scalar(
            select(ImportBatch.discovery_status).where(ImportBatch.id == batch_id)
        )
        raise BusinessError(
            ErrorCode.IDEMPOTENCY_CONFLICT,
            f"Discovery is already terminal: {current_status.value}",
        )
    await db.commit()
    return await _batch_manifest(db, batch)


def _zjw_batch_response(
    batch: ImportBatch,
    *,
    dispatch_pending: bool = False,
) -> ZjwBatchResponse:
    reason = batch.error_summary.get("reason") if batch.error_summary else None
    return ZjwBatchResponse(
        execution_status=batch.execution_status.value,
        started_at=batch.started_at, paused_at=batch.paused_at, completed_at=batch.completed_at,
        execution_error=batch.execution_error,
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
        dispatch_pending=dispatch_pending,
    )


async def _batch_manifest(db, batch):
    response = _zjw_batch_response(batch)
    counts = await db.execute(select(ImportBatchItem.status, func.count()).where(ImportBatchItem.batch_id == batch.id).group_by(ImportBatchItem.status))
    response.counts = {status.value: count for status, count in counts}
    if not response.counts:
        mapping = {"succeeded": "awaiting_review", "skipped_duplicate": "skipped", "awaiting_region_review": "running"}
        jobs = await db.execute(select(ImportJob.status, func.count()).where(ImportJob.batch_id == batch.id).group_by(ImportJob.status))
        for status, count in jobs:
            key = mapping.get(status.value, status.value)
            response.counts[key] = response.counts.get(key, 0) + count
    items = list(await db.scalars(select(ImportBatchItem).where(ImportBatchItem.batch_id == batch.id).order_by(ImportBatchItem.source_order).limit(201)))
    response.items = [ZjwBatchItemDto.model_validate(item) for item in items[:200]]
    response.items_truncated = len(items) > 200
    current = await db.scalar(select(ImportBatchItem).where(ImportBatchItem.batch_id == batch.id, ImportBatchItem.status == ImportBatchItemStatus.running))
    if current is None and (batch.execution_error or {}).get("item_id"):
        try:
            failed_id = uuid.UUID(str(batch.execution_error["item_id"]))
        except (ValueError, TypeError):
            failed_id = None
        if failed_id is not None:
            current = await db.scalar(select(ImportBatchItem).where(
                ImportBatchItem.id == failed_id, ImportBatchItem.batch_id == batch.id,
                ImportBatchItem.status == ImportBatchItemStatus.failed,
            ))
    response.current_item = ZjwBatchItemDto.model_validate(current) if current else None
    return response


@router.post("/batches/{batch_id}/start", response_model=ZjwBatchResponse, status_code=202)
async def start_import_batch(batch_id: uuid.UUID, identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session)):
    batch = await start_batch_execution(db, batch_id=batch_id, identity=identity)
    try_advance_batch(batch.id)
    return await _batch_manifest(db, batch)


@router.post("/batches/{batch_id}/resume", response_model=ZjwBatchResponse, status_code=202)
async def resume_import_batch(batch_id: uuid.UUID, identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session)):
    batch = await resume_batch_execution(db, batch_id=batch_id, identity=identity)
    try_advance_batch(batch.id)
    return await _batch_manifest(db, batch)


@router.post("/batches/{batch_id}/cancel-execution", response_model=ZjwBatchResponse)
async def cancel_import_batch_execution(batch_id: uuid.UUID, identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session)):
    batch = await cancel_batch_execution(db, batch_id=batch_id, identity=identity)
    return await _batch_manifest(db, batch)


@router.post("/batch-items/{item_id}/retry", response_model=ZjwBatchResponse, status_code=202)
async def retry_import_batch_item(item_id: uuid.UUID, identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session)):
    item = await retry_batch_item(db, item_id=item_id, identity=identity)
    try_advance_batch(item.batch_id)
    return await _batch_manifest(db, await db.get(ImportBatch, item.batch_id))


class RegionManifestUpdate(BaseModel):
    model_config = {"extra": "forbid"}
    expected_revision: int = Field(ge=1)
    manifest: dict


class RegionConfirmRequest(BaseModel):
    model_config = {"extra": "forbid"}
    expected_revision: int = Field(ge=1)
    # 最多 80 个题目警告 + 400 个内容块诊断，仍限制单次确认资源。
    accepted_warnings: list[str] = Field(default_factory=list, max_length=480)
    evidence_hash: str | None = None
    page_reviewed: bool | list[int] | None = None
    accepted_warning_reasons: dict | list | None = None
    bundle_hashes: dict[str, str] | None = None
    confirmation_mode: Literal["individual", "bulk"] = "individual"


class RegionReopenRequest(BaseModel):
    model_config = {"extra": "forbid"}
    expected_revision: int = Field(ge=1)


@router.get("/{job_id}/regions")
async def get_import_regions(
    job_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    from app.services.imports.region_review import region_detail

    return await db.run_sync(lambda sync: region_detail(sync, job_id, identity))


@router.get("/{job_id}/pages/{page_no}/preview")
async def get_import_page_preview(
    job_id: uuid.UUID,
    page_no: int,
    source_sha256: str | None = Query(default=None, min_length=64, max_length=64),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    from app.services.imports.region_review import page_preview

    content = await db.run_sync(
        lambda sync: page_preview(sync, job_id, page_no, identity, source_sha256=source_sha256)
    )
    return Response(content=content, media_type="image/png")


@router.get("/{job_id}/regions/{question_key}/preview")
async def get_question_crop_preview(
    job_id: uuid.UUID,
    question_key: str,
    part: int = Query(0, ge=0),
    revision: int | None = Query(default=None, ge=1),
    bundle_hash: str | None = Query(default=None, min_length=64, max_length=64),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    from app.services.imports.region_review import question_preview

    content = await db.run_sync(
        lambda sync: question_preview(
            sync, job_id, question_key, part, identity, revision=revision, bundle_hash=bundle_hash,
        )
    )
    return Response(content=content, media_type="image/png")


@router.put("/{job_id}/regions")
async def update_import_regions(
    job_id: uuid.UUID,
    body: RegionManifestUpdate,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    from app.services.imports.region_review import save_regions

    return await db.run_sync(
        lambda sync: save_regions(sync, job_id, body.expected_revision, body.manifest, identity)
    )


@router.post("/{job_id}/regions/confirm")
async def confirm_import_regions(
    job_id: uuid.UUID,
    body: RegionConfirmRequest,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    from app.services.imports.region_review import confirm_regions

    result = await db.run_sync(
        lambda sync: confirm_regions(
            sync,
            job_id,
            body.expected_revision,
            body.accepted_warnings,
            identity,
            evidence_hash=body.evidence_hash,
            page_reviewed=body.page_reviewed,
            accepted_warning_reasons=body.accepted_warning_reasons,
            bundle_hashes=body.bundle_hashes,
            confirmation_mode=body.confirmation_mode,
        )
    )
    if result.get("dispatched"):
        try_dispatch_import_job(job_id, dispatcher=dispatch_import_job.delay)
    return result


@router.post("/{job_id}/regions/reopen")
async def reopen_import_regions(
    job_id: uuid.UUID,
    body: RegionReopenRequest,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    from app.services.imports.region_review import reopen_regions

    return await db.run_sync(lambda sync: reopen_regions(sync, job_id, body.expected_revision, identity))


@router.get("/{job_id}/bundles/{question_key}/pdf")
async def get_bundle_pdf(
    job_id: uuid.UUID,
    question_key: str,
    bundle_hash: str = Query(min_length=64, max_length=64),
    revision: int | None = Query(default=None, ge=1),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    from app.services.imports.region_review import bundle_pdf

    content = await db.run_sync(
        lambda sync: bundle_pdf(sync, job_id, question_key, identity, bundle_hash=bundle_hash, revision=revision)
    )
    return Response(content=content, media_type="application/pdf")


@router.get("/{job_id}/bundles/{question_key}/images/{part_id}")
async def get_bundle_image(
    job_id: uuid.UUID,
    question_key: str,
    part_id: str,
    bundle_hash: str = Query(min_length=64, max_length=64),
    revision: int | None = Query(default=None, ge=1),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    from app.services.imports.region_review import bundle_image

    content = await db.run_sync(
        lambda sync: bundle_image(
            sync, job_id, question_key, part_id, identity, bundle_hash=bundle_hash, revision=revision,
        )
    )
    return Response(content=content, media_type="image/png")


@router.get("/{job_id}/bundles/{question_key}/figures/{figure_id}")
async def get_bundle_figure(
    job_id: uuid.UUID,
    question_key: str,
    figure_id: str,
    bundle_hash: str = Query(min_length=64, max_length=64),
    revision: int | None = Query(default=None, ge=1),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    return await _figure_response(db, job_id, question_key, figure_id, identity, bundle_hash, revision)


@router.get("/{job_id}/question-source-bundles/{question_key}/figures/{figure_id}")
async def get_confirmed_bundle_figure(
    job_id: uuid.UUID,
    question_key: str,
    figure_id: str,
    bundle_hash: str | None = Query(default=None, min_length=64, max_length=64),
    revision: int | None = Query(default=None, ge=1),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """C1 写入的配图路径没有摘要。省略摘要时只读当前确认，带上则再核对摘要。"""

    return await _figure_response(db, job_id, question_key, figure_id, identity, bundle_hash, revision)


async def _figure_response(db, job_id, question_key, figure_id, identity, bundle_hash, revision):
    from app.services.imports.region_review import bundle_figure

    content = await db.run_sync(
        lambda sync: bundle_figure(
            sync, job_id, question_key, figure_id, identity, bundle_hash=bundle_hash, revision=revision,
        )
    )
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        media = "image/png"
    elif content.startswith(b"\xff\xd8\xff"):
        media = "image/jpeg"
    elif content.startswith(b"GIF8"):
        media = "image/gif"
    elif content.startswith(b"RIFF") and content[8:12] == b"WEBP":
        media = "image/webp"
    else:
        media = "application/octet-stream"
    return Response(content=content, media_type=media)


class RecognitionEvaluationVerdict(BaseModel):
    """识别对照的当前评价：只保留最新值，不做修订历史。"""

    model_config = {"extra": "forbid"}

    verdict: Literal["pending", "a_better", "b_better", "equal", "both_wrong"]
    note: str = Field(default="", max_length=500)


@router.get("/{job_id}/recognition-evaluation")
async def get_recognition_evaluation(
    job_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """识别对照实验：逐题原图、A/B 结果、耗时和当前评价。"""

    from app.services.imports.recognition_eval import evaluation_detail

    return await db.run_sync(lambda sync: evaluation_detail(sync, job_id, identity))


@router.get("/{job_id}/recognition-evaluation/{question_key}/assets/{asset_key}")
async def get_recognition_evaluation_asset(
    job_id: uuid.UUID,
    question_key: str,
    asset_key: str,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """对比页原图与 B 的原始 MinerU 配图；只读本题记录过的产物。"""

    from app.services.imports.recognition_eval import evaluation_asset

    content = await db.run_sync(
        lambda sync: evaluation_asset(sync, job_id, question_key, asset_key, identity)
    )
    return Response(content=content, media_type="image/png")


@router.put("/{job_id}/recognition-evaluation/{question_key}/evaluation")
async def save_recognition_evaluation(
    job_id: uuid.UUID,
    question_key: str,
    body: RecognitionEvaluationVerdict,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    from app.services.imports.recognition_eval import save_evaluation

    return await db.run_sync(
        lambda sync: save_evaluation(
            sync, job_id, question_key, body.verdict, body.note, identity
        )
    )
