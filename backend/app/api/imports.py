"""共享题库导入提交接口。"""

import uuid
from datetime import datetime
from typing import Literal

from fastapi import APIRouter, Depends, File, Form, Response, UploadFile, Query
from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity, get_current_identity, require_admin
from app.database import (get_async_session, get_source_material_session, finish_source_material_read, source_material_context)
from app.models import ImportBatch, ImportJob
from app.services.imports.batch_execution import start_batch_execution, resume_batch_execution, cancel_batch_execution, retry_batch_item
from app.services.imports.batch_preflight import run_preflight
from app.tasks.batch_tasks import try_advance_batch
from app.schemas.imports import FileImportResponse
from app.schemas.execution_config import ExecutionConfigSummary, ReprocessConfigPreview
from app.services.audit import append_audit_event
from app.services.imports.batches import (
    batch_manifest,
    batch_view,
    delete_cancelled_batch,
    list_batches,
    request_discovery_cancel,
    visible_batch,
)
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
from app.services.zjw import source_gate
from app.services.zjw.url_rules import contains_sensitive_query
from app.services.subjects import (
    SHANGHAI_HIGH_SCHOOL_GRADES,
    is_shanghai_rollout_subject,
    normalize_subject_code,
    shanghai_rollout_label,
    shanghai_rollout_subject_code,
)
from app.utils.errors import BusinessError, ErrorCode
from app.services.imports.control import cancel_job, retry_job
from app.services.imports.ai_review_recovery import recover_with_current_model, retry_ai_review
from app.services.imports.deletion import delete_import, delete_job_result
from app.services.imports.queries import get_import_job, get_workbench_counts, list_import_jobs
from app.services.imports.reprocessing import create_reprocess_job
from app.tasks.parse_tasks import dispatch_import_job, try_dispatch_import_job
from app.utils.tracing import normalize_trace_id, trace_context

router = APIRouter(prefix="/imports", tags=["imports"])
result_router = APIRouter(prefix="/import-jobs", tags=["imports"])


def _dispatch_job(job_id: uuid.UUID, trace_id: str | None) -> bool:
    with trace_context(normalize_trace_id(trace_id) or job_id.hex):
        return try_dispatch_import_job(job_id, dispatcher=dispatch_import_job.delay)


class ZjwBatchRequest(BaseModel):
    """Mixed detail/list URL discovery request.

    新批次默认不限制列表页数与新试卷数量；可选正整数预算保持旧客户端兼容。
    访问等待区间仍为 10 至 20 秒，未知字段一律拒绝。
    """

    model_config = {"extra": "forbid"}

    urls: str | list[str]
    subject: str = Field(default="math", max_length=64)
    grade: str | None = Field(default=None, max_length=64)
    auto_paginate: bool = True
    max_pages: int | None = Field(default=None, ge=1)
    max_new_papers: int | None = Field(default=None, ge=1)
    request_interval_min_seconds: int = Field(default=10, ge=10, le=20)
    request_interval_max_seconds: int = Field(default=20, ge=10, le=20)
    recognition_mode: str | None = None
    pipeline_version: str | None = Field(default=None, max_length=64)
    review_mode: Literal["manual", "automatic"] | None = None
    source_edition: Literal["student", "annotated"] | None = None
    metadata_course_scope: Literal["hs_required", "hs_required_plus_selective"] | None = None

    @field_validator("urls")
    @classmethod
    def validate_urls(cls, value: str | list[str]) -> str | list[str]:
        """urls 允许单行/多行字符串或列表，但至少要有一项，否则报错。"""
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
        """学科不允许纯空白，否则报错。"""
        if not value.strip():
            raise ValueError("subject must not be empty")
        return value

    @field_validator("grade")
    @classmethod
    def validate_grade(cls, value: str | None) -> str | None:
        """可选批次年级不允许纯空白，传入时去首尾空白。"""
        if value is None:
            return None
        stripped = value.strip()
        if not stripped:
            raise ValueError("grade must not be empty")
        return stripped

    @model_validator(mode="after")
    def validate_request_interval(self) -> "ZjwBatchRequest":
        """校验访问等待区间与上海高中英语/物理批次约束。"""
        if self.request_interval_min_seconds > self.request_interval_max_seconds:
            raise ValueError(
                "request_interval_min_seconds must not exceed "
                "request_interval_max_seconds"
            )
        if is_shanghai_rollout_subject(self.subject):
            label = shanghai_rollout_label(self.subject)
            if self.grade not in SHANGHAI_HIGH_SCHOOL_GRADES:
                raise ValueError(f"{label}批次必须指定高一、高二或高三年级")
            if self.metadata_course_scope is not None:
                raise ValueError(f"{label}批次暂不支持数学知识点与难度课程范围")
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
    trace_id: str | None = None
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


class BatchConfigRefreshPreview(BaseModel):
    version: int
    eligible_count: int
    include_failed: bool = False
    failed_count: int = 0
    original: ExecutionConfigSummary
    current: ExecutionConfigSummary | None
    current_error: str | None
    confirmation_token: str | None


class BatchConfigRefreshRequest(BaseModel):
    model_config = {"extra": "forbid"}
    version: int = Field(ge=1)
    confirmation_token: str = Field(pattern=r"^[0-9a-f]{64}$")
    include_failed: bool = False


class ReprocessRequest(BaseModel):
    """重处理请求：指定模式，可选引用源任务、Markdown 产物与流水线版本。"""
    mode: str
    source_job_id: uuid.UUID | None = None
    markdown_artifact_id: uuid.UUID | None = None
    pipeline_version: str | None = None
    configuration_mode: Literal["inherit", "current"] = "current"

@router.get("")
async def list_jobs(
    status: str | None = None,
    source: str | None = None,
    title: str | None = None,
    completion: Literal["other", "completed"] | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """按来源、完成分组、状态与标题分页返回导入任务列表。"""
    result = await list_import_jobs(
        db, identity=identity, status=status, source=source, title=title,
        completion=completion, page=page, page_size=page_size,
    )
    return {**result, "page": page, "page_size": page_size}


@router.get("/workbench-counts")
async def workbench_counts(
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """返回当前登录用户可见的全局导入待处理与待审核试卷计数。"""
    return await get_workbench_counts(db, identity=identity)


@router.get("/recognition-options")
async def get_recognition_options(
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """新建导入时先说明每条逐题识别路径是否可用。"""

    from app.services.imports.recognition import describe_recognition_options

    return await describe_recognition_options(db, user_id=identity.user_id)


@router.get("/batches")
async def list_import_batches(
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """分页列出组卷网采集批次；非管理员只看自己创建的批次。"""

    return await list_batches(db, identity=identity, page=page, page_size=page_size)


class ZjwGateRequest(BaseModel):
    model_config = {"extra": "forbid"}

    revision: str = Field(min_length=1, max_length=128)


def _zjw_gate_status(*, change: ZjwGateRequest | None = None, desired: bool = False) -> source_gate.GateStatus:
    try:
        if change is None:
            return source_gate.status()
        return source_gate.set_paused(desired=desired, revision=change.revision)
    except source_gate.GateConflict as exc:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, str(exc)) from exc
    except (OSError, ValueError) as exc:
        raise BusinessError(ErrorCode.INTERNAL_ERROR, "无法访问组卷网采集状态，请联系管理员") from exc


@router.get("/zjw-source-gate", dependencies=[Depends(get_current_identity)])
def get_zjw_source_gate(response: Response) -> source_gate.GateStatus:
    response.headers["Cache-Control"] = "no-store"
    return _zjw_gate_status()


@router.post("/zjw-source-gate/pause", dependencies=[Depends(require_admin)])
def pause_zjw_source_gate(body: ZjwGateRequest) -> source_gate.GateStatus:
    return _zjw_gate_status(change=body, desired=True)


@router.post("/zjw-source-gate/resume", dependencies=[Depends(require_admin)])
def resume_zjw_source_gate(body: ZjwGateRequest) -> source_gate.GateStatus:
    return _zjw_gate_status(change=body, desired=False)


@router.get("/{job_id}")
async def import_job_detail(job_id: uuid.UUID, identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session)):
    """返回单个导入任务的详情。"""
    return await get_import_job(db, job_id, identity=identity)


@router.post("/{job_id}/cancel")
async def cancel_import_job(job_id: uuid.UUID, identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session)):
    """请求取消导入任务，并返回取消后的任务详情。"""
    job = await cancel_job(db, job_id=job_id, identity=identity)
    return await get_import_job(db, job.id, identity=identity)


@router.post("/{job_id}/retry", status_code=202)
async def retry_import_job(job_id: uuid.UUID, identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session)):
    """重试导入任务并投递 Celery 执行，返回任务详情。"""
    job = await retry_job(db, job_id=job_id, identity=identity)
    _dispatch_job(job.id, getattr(job, "trace_id", None))
    return await get_import_job(db, job.id, identity=identity)


class AiReviewRetryRequest(BaseModel):
    """技术失败显式重审；操作标识用于跨终态幂等，不接收配置覆盖。"""

    model_config = {"extra": "forbid"}
    operation_id: uuid.UUID


@router.post("/{job_id}/ai-review/retry", status_code=202)
async def retry_import_ai_review(
    job_id: uuid.UUID,
    body: AiReviewRetryRequest,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """只恢复未人工触碰的技术失败，复用原审核模型与持久导入调度。"""
    job, dispatch = await retry_ai_review(
        db, job_id=job_id, operation_id=body.operation_id, identity=identity,
    )
    if dispatch:
        _dispatch_job(job.id, getattr(job, "trace_id", None))
    return await get_import_job(db, job.id, identity=identity)


@router.post("/{job_id}/ai-review/recover-current-model", status_code=202)
async def recover_import_ai_review_current_model(
    job_id: uuid.UUID,
    body: AiReviewRetryRequest,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """使用当前独立审核模型，仅重审旧模型不可用或调用失败且未人工处理的候选。"""
    job, dispatch = await recover_with_current_model(db, job_id=job_id, operation_id=body.operation_id, identity=identity)
    if dispatch:
        _dispatch_job(job.id, getattr(job, "trace_id", None))
    return await get_import_job(db, job.id, identity=identity)


@router.post("/{job_id}/reprocess", status_code=202)
async def reprocess_import_job(job_id: uuid.UUID, body: ReprocessRequest, identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session)):
    """按指定模式创建重处理任务并投递执行，返回新任务详情。"""
    from app.models import Paper
    from app.services.subjects import same_subject

    job = await create_reprocess_job(db, job_id=job_id, mode=body.mode, identity=identity, source_job_id=body.source_job_id, markdown_artifact_id=body.markdown_artifact_id, pipeline_version=body.pipeline_version, configuration_mode=body.configuration_mode)
    paper = await db.get(Paper, job.paper_id)
    if paper is not None:
        recorded_subject = (job.stage_inputs or {}).get("subject")
        if recorded_subject is not None and not same_subject(paper.subject, recorded_subject):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "重处理任务冻结学科与原卷学科不一致")
        rollout_subject = shanghai_rollout_subject_code(paper.subject)
        if rollout_subject is not None and recorded_subject != rollout_subject:
            job.stage_inputs = {**(job.stage_inputs or {}), "subject": rollout_subject}
            await db.commit()
    _dispatch_job(job.id, getattr(job, "trace_id", None))
    return await get_import_job(db, job.id, identity=identity)


@router.delete("/{job_id}")
async def delete_import_job(
    job_id: uuid.UUID,
    identity: Identity = Depends(require_admin),
    db: AsyncSession = Depends(get_async_session),
):
    """管理员删除导入任务及其结果，返回删除汇总。"""
    summary = await delete_import(db, job_id, actor=identity)
    return summary.to_dict()


@result_router.delete("/{job_id}/result")
async def delete_import_job_result(
    job_id: uuid.UUID,
    identity: Identity = Depends(require_admin),
    db: AsyncSession = Depends(get_async_session),
):
    """管理员只删除任务结果、保留任务记录，返回删除汇总。"""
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
    review_mode: Literal["manual", "automatic"] | None = Form(None),
    source_edition: Literal["student", "annotated"] | None = Form(None),
    metadata_course_scope: Literal["hs_required", "hs_required_plus_selective"] | None = Form(None),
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
            metadata_course_scope=metadata_course_scope,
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
        _dispatch_job(result.job_id, result.trace_id)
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
            normalized_subject=normalize_subject_code(request.subject),
            grade=request.grade,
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
            metadata_course_scope=request.metadata_course_scope,
        )
        dispatch_pending = False
        try:
            with trace_context(normalize_trace_id(getattr(batch, "trace_id", None)) or batch.id.hex):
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
    return ZjwBatchResponse(**batch_view(batch, dispatch_pending=dispatch_pending))


@router.get("/batches/{batch_id}", response_model=ZjwBatchResponse)
async def get_import_batch(
    batch_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
) -> ZjwBatchResponse:
    """Return one batch visible to its creator or an administrator."""

    return await _batch_manifest(db, await visible_batch(db, batch_id, identity=identity))


@router.post("/batches/{batch_id}/cancel-discovery", response_model=ZjwBatchResponse)
async def cancel_import_discovery(
    batch_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
) -> ZjwBatchResponse:
    """Request cancellation as the batch creator or an administrator."""

    return await _batch_manifest(db, await request_discovery_cancel(db, batch_id, identity=identity))


async def _batch_manifest(db, batch) -> ZjwBatchResponse:
    """批次清单的唯一实现放在 services，HTTP 与 RPC 共用，避免两端字段分叉。"""

    return ZjwBatchResponse(**await batch_manifest(db, batch))


@router.get("/batches/{batch_id}/execution-config-refresh", response_model=BatchConfigRefreshPreview)
async def preview_batch_execution_config(
    batch_id: uuid.UUID, include_failed: bool = False,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    from app.services.imports.batch_config_refresh import preview_batch_config_refresh

    return await preview_batch_config_refresh(
        db, batch_id=batch_id, identity=identity, include_failed=include_failed,
    )


@router.post("/batches/{batch_id}/execution-config-refresh", response_model=ZjwBatchResponse)
async def refresh_batch_execution_config(
    batch_id: uuid.UUID, payload: BatchConfigRefreshRequest,
    identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session),
):
    from app.services.imports.batch_config_refresh import refresh_batch_execution_config as refresh

    batch = await refresh(db, batch_id=batch_id, identity=identity,
                          version=payload.version, confirmation_token=payload.confirmation_token,
                          include_failed=payload.include_failed)
    return await _batch_manifest(db, batch)


@router.get("/batches/{batch_id}/preflight")
async def preflight_import_batch(
    batch_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
) -> dict:
    """只读返回开跑前检查结果；启动与恢复接口会按同一份检查拒绝，fail 项即阻止。"""
    batch = await visible_batch(db, batch_id, identity=identity)
    checks = await run_preflight(db, batch)
    return {
        "passed": all(check.status != "fail" for check in checks),
        "checks": [{"key": c.key, "status": c.status, "message": c.message} for c in checks],
    }


@router.post("/batches/{batch_id}/start", response_model=ZjwBatchResponse, status_code=202)
async def start_import_batch(batch_id: uuid.UUID, identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session)):
    batch = await start_batch_execution(db, batch_id=batch_id, identity=identity)
    with trace_context(normalize_trace_id(getattr(batch, "trace_id", None)) or batch.id.hex):
        try_advance_batch(batch.id)
    return await _batch_manifest(db, batch)


@router.post("/batches/{batch_id}/resume", response_model=ZjwBatchResponse, status_code=202)
async def resume_import_batch(batch_id: uuid.UUID, identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session)):
    batch = await resume_batch_execution(db, batch_id=batch_id, identity=identity)
    with trace_context(normalize_trace_id(getattr(batch, "trace_id", None)) or batch.id.hex):
        try_advance_batch(batch.id)
    return await _batch_manifest(db, batch)


@router.post("/batches/{batch_id}/cancel-execution", response_model=ZjwBatchResponse)
async def cancel_import_batch_execution(batch_id: uuid.UUID, identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session)):
    batch = await cancel_batch_execution(db, batch_id=batch_id, identity=identity)
    return await _batch_manifest(db, batch)


@router.delete("/batches/{batch_id}")
async def delete_import_batch(
    batch_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """删除已取消的组卷网采集批次（创建者或管理员可调用）。"""
    return await delete_cancelled_batch(db, batch_id, identity=identity)


@router.post("/batch-items/{item_id}/retry", response_model=ZjwBatchResponse, status_code=202)
async def retry_import_batch_item(
    item_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
    rebuild_missing: bool = False,
    acknowledged_failure_at: datetime | None = None,
    expected_job_id: uuid.UUID | None = None,
):
    """普通重试不重建已删除的试卷。显式补建将从头处理，可能产生模型费用。"""
    item = await retry_batch_item(
        db,
        item_id=item_id,
        identity=identity,
        rebuild_missing=rebuild_missing,
        acknowledged_failure_at=acknowledged_failure_at,
        expected_job_id=expected_job_id,
    )
    batch = await db.get(ImportBatch, item.batch_id)
    with trace_context(normalize_trace_id(getattr(batch, "trace_id", None)) or item.batch_id.hex):
        try_advance_batch(item.batch_id)
    return await _batch_manifest(db, batch)


class RegionManifestUpdate(BaseModel):
    """区域清单整体保存请求：带期望修订号与完整 manifest。"""
    model_config = {"extra": "forbid"}
    expected_revision: int = Field(ge=1)
    manifest: dict


class RegionConfirmRequest(BaseModel):
    """区域确认请求：带期望修订号、已接受警告、证据哈希与确认方式。"""
    model_config = {"extra": "forbid"}
    expected_revision: int = Field(ge=1)
    # 最多 80 个题目警告 + 400 个内容块诊断，仍限制单次确认资源。
    accepted_warnings: list[str] = Field(default_factory=list, max_length=480)
    evidence_hash: str | None = None
    page_reviewed: bool | list[int] | None = None
    accepted_warning_reasons: dict | list | None = None
    bundle_hashes: dict[str, str] | None = None
    confirmation_mode: Literal["individual", "bulk"] = "individual"


class RegionRecoverRequest(BaseModel):
    """Explicit, source-bound takeover; never dispatches or spends model budget."""
    model_config = {"extra": "forbid"}
    operation_id: uuid.UUID
    expected_source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    expected_revision: int | None = Field(default=None, ge=1)
    expected_evidence_hash: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")


@router.post("/{job_id}/regions/recover")
async def recover_import_regions(
    job_id: uuid.UUID,
    body: RegionRecoverRequest,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    from app.services.imports.crop_recovery import recover
    return await db.run_sync(lambda sync: recover(sync, job_id, identity, **body.model_dump()))


class RegionReopenRequest(BaseModel):
    """重新打开区域审核的请求，只带期望修订号。"""
    model_config = {"extra": "forbid"}
    expected_revision: int = Field(ge=1)


@router.get("/{job_id}/regions")
async def get_import_regions(
    job_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """返回该任务当前的区域清单与修订号。"""
    from app.services.imports.region_review import region_detail

    return await db.run_sync(lambda sync: region_detail(sync, job_id, identity))


@router.get("/{job_id}/pages/{page_no}/preview")
async def get_import_page_preview(
    job_id: uuid.UUID,
    page_no: int,
    source_sha256: str | None = Query(default=None, min_length=64, max_length=64),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_source_material_session),
):
    """返回指定页的原图 PNG，可用源文件摘要做一致性校验。"""
    from app.services.imports.region_review import page_preview

    content = await db.run_sync(
        lambda sync: page_preview(sync, job_id, page_no, identity, source_sha256=source_sha256)
    )
    response = Response(content=bytes(content), media_type="image/png")
    del content
    await finish_source_material_read(db, job_id=job_id, identity=identity)
    return response


@router.get("/{job_id}/regions/{question_key}/preview")
async def get_question_crop_preview(
    job_id: uuid.UUID,
    question_key: str,
    part: int = Query(0, ge=0),
    revision: int | None = Query(default=None, ge=1),
    bundle_hash: str | None = Query(default=None, min_length=64, max_length=64),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_source_material_session),
):
    """返回某题某个裁剪分块的预览 PNG，可用修订号与包哈希校验。"""
    from app.services.imports.region_review import question_preview

    content = await db.run_sync(
        lambda sync: question_preview(
            sync, job_id, question_key, part, identity, revision=revision, bundle_hash=bundle_hash,
        )
    )
    response = Response(content=bytes(content), media_type="image/png")
    del content
    await finish_source_material_read(db, job_id=job_id, identity=identity)
    return response


@router.put("/{job_id}/regions")
async def update_import_regions(
    job_id: uuid.UUID,
    body: RegionManifestUpdate,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """按期望修订号整体保存区域清单，修订号不一致时报冲突。"""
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
    """确认区域审核结果；若返回已派发则继续投递导入任务。"""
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
        job = await db.get(ImportJob, job_id)
        _dispatch_job(job_id, getattr(job, "trace_id", None))
    return result


@router.post("/{job_id}/regions/reopen")
async def reopen_import_regions(
    job_id: uuid.UUID,
    body: RegionReopenRequest,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """把已确认的区域审核重新打开，允许再次编辑。"""
    from app.services.imports.region_review import reopen_regions

    return await db.run_sync(lambda sync: reopen_regions(sync, job_id, body.expected_revision, identity))


@router.get("/{job_id}/bundles/{question_key}/pdf")
async def get_bundle_pdf(
    job_id: uuid.UUID,
    question_key: str,
    bundle_hash: str = Query(min_length=64, max_length=64),
    revision: int | None = Query(default=None, ge=1),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_source_material_session),
):
    """返回该题来源包的 PDF，需带包哈希与可选修订号。"""
    from app.services.imports.region_review import bundle_pdf

    content = await db.run_sync(
        lambda sync: bundle_pdf(sync, job_id, question_key, identity, bundle_hash=bundle_hash, revision=revision, context=source_material_context(db))
    )
    response = Response(content=bytes(content), media_type="application/pdf")
    del content
    await finish_source_material_read(db, job_id=job_id, identity=identity)
    return response


@router.get("/{job_id}/bundles/{question_key}/images/{part_id}")
async def get_bundle_image(
    job_id: uuid.UUID,
    question_key: str,
    part_id: str,
    bundle_hash: str = Query(min_length=64, max_length=64),
    revision: int | None = Query(default=None, ge=1),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_source_material_session),
):
    """返回来源包中某个图片分块的 PNG。"""
    from app.services.imports.region_review import bundle_image

    content = await db.run_sync(
        lambda sync: bundle_image(
            sync, job_id, question_key, part_id, identity, bundle_hash=bundle_hash, revision=revision, context=source_material_context(db),
        )
    )
    response = Response(content=bytes(content), media_type="image/png")
    del content
    await finish_source_material_read(db, job_id=job_id, identity=identity)
    return response


@router.get("/{job_id}/bundles/{question_key}/figures/{figure_id}")
async def get_bundle_figure(
    job_id: uuid.UUID,
    question_key: str,
    figure_id: str,
    bundle_hash: str = Query(min_length=64, max_length=64),
    revision: int | None = Query(default=None, ge=1),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_source_material_session),
):
    """返回来源包中某张配图，媒体类型按内容魔数判断。"""
    return await _figure_response(db, job_id, question_key, figure_id, identity, bundle_hash, revision)


@router.get("/{job_id}/question-source-bundles/{question_key}/figures/{figure_id}")
async def get_confirmed_bundle_figure(
    job_id: uuid.UUID,
    question_key: str,
    figure_id: str,
    bundle_hash: str | None = Query(default=None, min_length=64, max_length=64),
    revision: int | None = Query(default=None, ge=1),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_source_material_session),
):
    """C1 写入的配图路径没有摘要。省略摘要时只读当前确认，带上则再核对摘要。"""

    return await _figure_response(db, job_id, question_key, figure_id, identity, bundle_hash, revision)


async def _figure_response(db, job_id, question_key, figure_id, identity, bundle_hash, revision):
    from app.services.imports.region_review import bundle_figure

    content = await db.run_sync(
        lambda sync: bundle_figure(
            sync, job_id, question_key, figure_id, identity, bundle_hash=bundle_hash, revision=revision, context=source_material_context(db),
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
    response = Response(content=bytes(content), media_type=media)
    del content
    await finish_source_material_read(db, job_id=job_id, identity=identity)
    return response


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
    """保存识别对照评价（只保留最新值），返回保存结果。"""
    from app.services.imports.recognition_eval import save_evaluation

    return await db.run_sync(
        lambda sync: save_evaluation(
            sync, job_id, question_key, body.verdict, body.note, identity
        )
    )


@router.get("/{job_id}/execution-config", response_model=ExecutionConfigSummary)
async def get_execution_config(job_id: uuid.UUID, identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session)):
    from app.models import ImportJob
    from app.services.imports.execution_config import execution_summary
    await get_import_job(db, job_id, identity=identity)
    job = await db.get(ImportJob, job_id)
    return execution_summary(job.stage_inputs)


@router.get("/{job_id}/reprocess-config", response_model=ReprocessConfigPreview)
async def get_reprocess_config(job_id: uuid.UUID, mode: Literal["reparse", "resplit", "relocate"] = "reparse", pipeline_version: str | None = None,
                               identity: Identity = Depends(require_admin), db: AsyncSession = Depends(get_async_session)):
    from app.models import ImportJob, Paper
    from app.services.imports.execution_config import reprocess_preview
    await get_import_job(db, job_id, identity=identity)
    job = await db.get(ImportJob, job_id)
    paper = await db.get(Paper, job.paper_id)
    if paper is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Paper not found")
    stage_inputs = dict(job.stage_inputs or {})
    rollout_subject = shanghai_rollout_subject_code(paper.subject)
    if rollout_subject is not None and "subject" not in stage_inputs:
        stage_inputs["subject"] = rollout_subject
    return await reprocess_preview(
        db, stage_inputs, mode=mode, pipeline_version=pipeline_version,
        source_provider=paper.source_provider,
    )
