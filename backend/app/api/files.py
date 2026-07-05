"""文件上传、导入批次、重试、暂停、取消和归档接口。"""

import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, File as FastAPIFile, Form, Query, Request, UploadFile
import sqlalchemy
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity, get_current_identity
from app.database import get_async_session
from app.models.file import File as FileModel, ParseStatus
from app.models.processing_task import ProcessingTask, TaskStatus
from app.models.question import Question
from app.schemas.file import (
    FileBulkActionRequest,
    FileBulkActionResponse,
    FileInfo,
    FilePatchRequest,
    FilePagesResponse,
    FileRetryRequest,
    FileUploadResponse,
    ImportBatchSummary,
    RetryResponse,
)
from app.schemas.common import PaginatedResponse
from app.services.files.constants import FINAL_PARSE_STATUSES
from app.services.files.import_control import (
    cancel_file_import as _cancel_file_import,
    cancel_files_bulk_action,
    create_retry_task as _create_retry_task,
    pause_file_import as _pause_file_import,
    pause_files_bulk_action,
    retry_files_bulk_action,
)
from app.services.files.queries import (
    archive_file_record,
    get_file_info_or_404,
    get_file_pages_response,
    get_import_batch_files_page,
    list_files_page,
    list_import_batch_summaries,
    patch_file_metadata,
)
from app.services.files.storage import cleanup_file_artifacts as _cleanup_file_artifacts
from app.services.files.upload import upload_file_and_dispatch
from app.utils.errors import BusinessError, ErrorCode

router = APIRouter(prefix="/files", tags=["files"])
logger = logging.getLogger(__name__)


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
    batch_id: Optional[uuid.UUID] = Form(None),
    batch_name: Optional[str] = Form(None),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """上传文件并触发异步导入流水线。

    参数:
    request: FastAPI 请求对象，保留给上下文扩展。
    file: 上传的 PDF、DOCX 或图片文件。
    subject: 文件所属学科。
    stage: 文件所属学段。
    grade: 文件所属年级。
    source_name: 资料来源名称。
    source_year: 资料年份。
    source_region: 资料地区。
    license_type: 资料授权类型。
    batch_id: 指定已有导入批次。
    batch_name: 指定或创建导入批次名称。
    identity: 从鉴权令牌解析出的租户和用户登录态。
    db: 异步数据库会话。

    返回:
    文件编号、任务编号、轮询地址和批次信息。

    异常:
    BusinessError: 文件校验失败、格式不支持或任务投递失败。
    """
    return await upload_file_and_dispatch(
        db,
        file=file,
        tenant_id=identity.tenant_id,
        user_id=identity.user_id,
        subject=subject,
        stage=stage,
        grade=grade,
        source_name=source_name,
        source_year=source_year,
        source_region=source_region,
        license_type=license_type,
        batch_id=batch_id,
        batch_name=batch_name,
    )


@router.get("", response_model=PaginatedResponse[FileInfo])
async def list_files(
    q: str | None = Query(None, description="Filename keyword"),
    status: str | None = Query(None, description="Comma-separated parse statuses"),
    subject: str | None = Query(None),
    batch_id: uuid.UUID | None = Query(None),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_async_session),
):
    """分页查询已导入文件，供档案和审核视图使用。

    参数:
    q: 文件名关键词。
    status: 逗号分隔的导入状态列表。
    subject: 学科筛选。
    batch_id: 导入批次筛选。
    page: 页码，从 1 开始。
    page_size: 每页数量。
    db: 异步数据库会话。

    返回:
    带分页信息的文件摘要列表。
    """
    return await list_files_page(
        db,
        q=q,
        status=status,
        subject=subject,
        batch_id=batch_id,
        page=page,
        page_size=page_size,
    )


@router.get("/batches", response_model=list[ImportBatchSummary])
async def list_import_batches(
    page_size: int = Query(50, ge=1, le=100),
    db: AsyncSession = Depends(get_async_session),
):
    """查询最近导入批次及各状态数量。

    参数:
    page_size: 最多返回的批次数量。
    db: 异步数据库会话。

    返回:
    批次名称、描述、更新时间和各类文件状态计数。
    """
    return await list_import_batch_summaries(db, page_size=page_size)


@router.get("/batches/{batch_id}", response_model=PaginatedResponse[FileInfo])
async def get_import_batch_files(
    batch_id: uuid.UUID,
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    db: AsyncSession = Depends(get_async_session),
):
    """分页查询某个导入批次下的文件。

    参数:
    batch_id: 导入批次编号。
    page: 页码，从 1 开始。
    page_size: 每页数量。
    db: 异步数据库会话。

    返回:
    带分页信息的批次文件列表。

    异常:
    BusinessError: 批次不存在。
    """
    return await get_import_batch_files_page(
        db,
        batch_id=batch_id,
        page=page,
        page_size=page_size,
    )


@router.post(
    "/bulk/retry",
    response_model=FileBulkActionResponse,
    status_code=202,
    dependencies=[Depends(get_current_identity)],
)
async def retry_files_bulk(
    body: FileBulkActionRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """批量重试指定文件或整个批次。

    参数:
    body: 批量操作请求，包含文件列表或批次编号以及重试起点。
    db: 异步数据库会话。

    返回:
    每个文件的重试结果和汇总数量。
    """
    return await retry_files_bulk_action(db, body)


@router.post(
    "/bulk/pause",
    response_model=FileBulkActionResponse,
    dependencies=[Depends(get_current_identity)],
)
async def pause_files_bulk(
    body: FileBulkActionRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """批量暂停正在运行的导入任务并保留产物。

    参数:
    body: 批量操作请求，包含文件列表或批次编号。
    db: 异步数据库会话。

    返回:
    每个文件的暂停结果和汇总数量。
    """
    return await pause_files_bulk_action(db, body)


@router.post(
    "/bulk/cancel",
    response_model=FileBulkActionResponse,
    dependencies=[Depends(get_current_identity)],
)
async def cancel_files_bulk(
    body: FileBulkActionRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """批量取消导入并删除未发布的临时产物。

    参数:
    body: 批量操作请求，包含文件列表或批次编号。
    db: 异步数据库会话。

    返回:
    每个文件的取消结果和汇总数量。
    """
    return await cancel_files_bulk_action(db, body)


@router.post("/clear-all", status_code=204)
async def clear_all_files(
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    """取消当前租户所有未结束导入并清理未发布产物。

    参数:
    identity: 从鉴权令牌解析出的登录态，用于把清理范围限定在本租户。
    db: 异步数据库会话。

    说明:
    已经产生正式题目的文件会被跳过，避免破坏题库审计链。
    """
    # 只清当前租户的进行中导入，避免匿名/越权触发全库删盘。
    result = await db.execute(
        select(FileModel).where(
            FileModel.tenant_id == identity.tenant_id,
            FileModel.parse_status.notin_(FINAL_PARSE_STATUSES),
            sqlalchemy.or_(FileModel.error_code != "CANCELED", FileModel.error_code.is_(None))
        )
    )
    files = list(result.scalars())

    for file_rec in files:
        # 已有正式题的文件不能从导入侧直接清理。
        published_count = await db.scalar(
            select(func.count()).select_from(Question).where(Question.source_file_id == file_rec.id)
        )
        if published_count:
            continue

        # 先撤销活跃任务，再清理文件和数据库中间产物。
        task_result = await db.execute(
            select(ProcessingTask).where(
                ProcessingTask.file_id == file_rec.id,
                ProcessingTask.status.in_([TaskStatus.queued, TaskStatus.running]),
            )
        )
        active_tasks = list(task_result.scalars())
        for task in active_tasks:
            task.status = TaskStatus.canceled
            task.error_code = "CANCELED"
            task.error_message = "用户取消导入"
            task.finished_at = datetime.now(timezone.utc)
            if task.celery_task_id:
                try:
                    from app.tasks.celery_app import celery_app
                    celery_app.control.revoke(task.celery_task_id, terminate=True)
                except Exception:
                    pass

        # 清理临时产物后，把文件标记为用户取消。
        await _cleanup_file_artifacts(db, file_rec)
        file_rec.parse_status = ParseStatus.failed
        file_rec.error_code = "CANCELED"
        file_rec.error_message = "用户取消导入，临时文件已清理"
        file_rec.failed_pages = None
        file_rec.total_pages = None

    await db.commit()


@router.get("/{file_id}", response_model=FileInfo)
async def get_file(
    file_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """查询单个文件的导入状态。

    参数:
    file_id: 文件编号。
    db: 异步数据库会话。

    返回:
    文件摘要、质量提示和最新任务状态。

    异常:
    BusinessError: 文件不存在。
    """
    return await get_file_info_or_404(db, file_id)


@router.patch(
    "/{file_id}",
    response_model=FileInfo,
    dependencies=[Depends(get_current_identity)],
)
async def patch_file(
    file_id: uuid.UUID,
    body: FilePatchRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """人工修正文件元数据或导入状态。

    参数:
    file_id: 文件编号。
    body: 文件元数据修正请求。
    db: 异步数据库会话。

    返回:
    修正后的文件信息。

    异常:
    BusinessError: 文件不存在或枚举值不合法。
    """
    return await patch_file_metadata(db, file_id=file_id, body=body)


@router.post("/{file_id}/archive", dependencies=[Depends(get_current_identity)])
async def archive_file(
    file_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """归档文件并从主列表隐藏。

    参数:
    file_id: 文件编号。
    db: 异步数据库会话。

    返回:
    文件编号和归档后的状态。

    异常:
    BusinessError: 文件不存在。
    """
    return await archive_file_record(db, file_id)


@router.get("/{file_id}/pages", response_model=FilePagesResponse)
async def get_file_pages(
    file_id: uuid.UUID,
    page_no: Optional[int] = None,
    db: AsyncSession = Depends(get_async_session),
):
    """查询文件的解析页面列表。

    参数:
    file_id: 文件编号。
    page_no: 可选的指定页码。
    db: 异步数据库会话。

    返回:
    页面总数和每页的图片、Markdown、JSON 产物地址。
    """
    return await get_file_pages_response(db, file_id=file_id, page_no=page_no)


@router.post(
    "/{file_id}/retry",
    response_model=RetryResponse,
    status_code=202,
    dependencies=[Depends(get_current_identity)],
)
async def retry_file(
    file_id: uuid.UUID,
    body: FileRetryRequest,
    db: AsyncSession = Depends(get_async_session),
):
    """重试单个文件的导入流水线。

    参数:
    file_id: 文件编号。
    body: 重试起点和目标阶段请求。
    db: 异步数据库会话。

    返回:
    新任务编号、文件状态和轮询地址。

    异常:
    BusinessError: 文件不存在或状态不可重试。
    """
    result = await db.execute(select(FileModel).where(FileModel.id == file_id))
    file_rec = result.scalar_one_or_none()
    if not file_rec:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, f"File {file_id} not found")

    task = await _create_retry_task(
        db,
        file_rec,
        retry_from_raw=body.retry_from,
        target_step_raw=body.target_step,
    )

    return RetryResponse(
        task_id=task.id,
        parse_status="uploaded",
        polling_url=f"/api/v1/tasks/{task.id}",
    )


@router.post(
    "/{file_id}/pause",
    response_model=FileInfo,
    dependencies=[Depends(get_current_identity)],
)
async def pause_file_stage(
    file_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """暂停单个文件当前阶段并保留已完成产物。

    参数:
    file_id: 文件编号。
    db: 异步数据库会话。

    返回:
    暂停后的文件信息。
    """
    file_rec = await db.get(FileModel, file_id)
    if not file_rec:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, f"File {file_id} not found")

    await _pause_file_import(db, file_rec)
    await db.commit()
    return await get_file(file_id, db)


@router.delete(
    "/{file_id}",
    status_code=204,
    dependencies=[Depends(get_current_identity)],
)
async def delete_file(
    file_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """取消单个文件导入并删除临时产物。

    参数:
    file_id: 文件编号。
    db: 异步数据库会话。

    异常:
    BusinessError: 文件不存在或已经产生正式题目。
    """
    result = await db.execute(select(FileModel).where(FileModel.id == file_id))
    file_rec = result.scalar_one_or_none()
    if not file_rec:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, f"File {file_id} not found")

    await _cancel_file_import(db, file_rec)
    await db.commit()

