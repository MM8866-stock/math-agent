"""文件上传、导入批次、重试、暂停、取消和归档接口。"""

import logging
import uuid
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, File as FastAPIFile, Form, Query, Request, UploadFile
import sqlalchemy
from sqlalchemy import select, func
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_async_session
from app.models.file import File as FileModel, FileType, LicenseType, ParseStatus
from app.models.import_batch import ImportBatch
from app.models.processing_task import ProcessingTask, TaskStatus, TaskType
from app.models.question import Question
from app.schemas.file import (
    FileBulkActionItemResult,
    FileBulkActionRequest,
    FileBulkActionResponse,
    FileInfo,
    FilePatchRequest,
    FilePagesResponse,
    FileRetryRequest,
    FileUploadResponse,
    ImportBatchSummary,
    PageInfo,
    RetryResponse,
)
from app.schemas.common import PaginatedResponse
from app.services.files.constants import (
    DEFAULT_TENANT_ID,
    DEFAULT_USER_ID,
    FINAL_PARSE_STATUSES,
)
from app.services.files.import_batches import get_or_create_import_batch as _get_or_create_import_batch
from app.services.files.import_control import (
    bulk_result as _bulk_result,
    cancel_file_import as _cancel_file_import,
    create_retry_task as _create_retry_task,
    mark_dispatch_failed as _mark_dispatch_failed,
    pause_file_import as _pause_file_import,
    resolve_bulk_files as _resolve_bulk_files,
)
from app.services.files.serializers import (
    build_file_info as _build_file_info,
    build_import_batch_summary,
)
from app.services.files.stage_state import stage_template as _stage_template
from app.services.files.storage import (
    cleanup_file_artifacts as _cleanup_file_artifacts,
    safe_remove_path as _safe_remove_path,
    save_upload_stream as _save_upload_stream,
)
from app.utils.errors import BusinessError, ErrorCode
from app.utils.security import (
    sanitize_filename,
)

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
    db: AsyncSession = Depends(get_async_session),
):
    """上传文件并触发异步导入流水线。

    参数:
    request: FastAPI 请求对象，保留给后续鉴权和上下文扩展。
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
    db: 异步数据库会话。

    返回:
    文件编号、任务编号、轮询地址和批次信息。

    异常:
    BusinessError: 文件校验失败、格式不支持或任务投递失败。
    """
    original_name = sanitize_filename(file.filename or "unnamed")

    # 边保存边校验大小和文件头，避免超大文件占满内存。
    storage_path, ext, content_hash = await _save_upload_stream(file, original_name)

    # 文件类型以校验后的扩展名为准，避免仅信任原始文件名。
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

    tenant_id = DEFAULT_TENANT_ID  # 当前版本暂用固定租户，后续接入真实登录态。
    user_id = DEFAULT_USER_ID  # 当前版本暂用固定用户，后续接入真实登录态。
    import_batch = await _get_or_create_import_batch(
        db,
        tenant_id=tenant_id,
        user_id=user_id,
        batch_id=batch_id,
        batch_name=batch_name,
    )

    duplicate_result = await db.execute(
        select(FileModel).where(
            FileModel.tenant_id == tenant_id,
            FileModel.content_hash == content_hash,
            FileModel.parse_status.in_(
                [ParseStatus.archived, ParseStatus.published, ParseStatus.review_pending]
            ),
        ).order_by(FileModel.updated_at.desc())
    )
    duplicate_file = duplicate_result.scalars().first()
    if duplicate_file is not None:
        # 对已经完成审核/入库/归档的同内容文件直接复用历史结果。
        # 返回一个“已成功”的任务记录，让前端轮询逻辑不用为去重分支写特殊流程。
        _safe_remove_path(storage_path)
        duplicate_file_id = duplicate_file.id
        duplicate_status = duplicate_file.parse_status.value
        duplicate_batch_name = None
        if duplicate_file.import_batch_id:
            duplicate_batch = await db.get(ImportBatch, duplicate_file.import_batch_id)
            duplicate_batch_name = duplicate_batch.name if duplicate_batch else None
        task = ProcessingTask(
            tenant_id=tenant_id,
            user_id=user_id,
            file_id=duplicate_file_id,
            task_type=TaskType.parse_file,
            status=TaskStatus.succeeded,
            progress=1.0,
            started_at=datetime.now(timezone.utc),
            finished_at=datetime.now(timezone.utc),
        )
        db.add(task)
        await db.flush()
        task_id = task.id
        await db.commit()
        return FileUploadResponse(
            file_id=duplicate_file_id,
            task_id=task_id,
            parse_status=duplicate_status,
            polling_url=f"/api/v1/tasks/{task_id}",
            batch_id=duplicate_file.import_batch_id,
            batch_name=duplicate_batch_name,
        )

    # 创建文件主记录，后续 OCR、草稿和任务都从这个编号串起来。
    file_record = FileModel(
        tenant_id=tenant_id,
        user_id=user_id,
        import_batch_id=import_batch.id if import_batch else None,
        filename=original_name,
        file_type=ft,
        storage_path=str(storage_path),
        content_hash=content_hash,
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

    # 创建总调度任务记录，让前端可以立即拿 task_id 轮询。
    task = ProcessingTask(
        tenant_id=tenant_id,
        user_id=user_id,
        file_id=file_record.id,
        task_type=TaskType.parse_file,
        status=TaskStatus.queued,
        retry_from="mineru",
        target_step="mineru",
        stages=_stage_template(),
    )
    db.add(task)
    await db.flush()

    task_id = task.id
    file_id = file_record.id
    
    # 投递 Celery 调度器；端到端测试环境用线程模拟，保证接口行为一致。
    try:
        await db.commit()
        import os
        from app.tasks.parse_tasks import dispatch_import_pipeline, parse_file_pipeline
        
        if os.environ.get("E2E_TEST"):
            # 端到端测试没有真实后台任务进程，用后台线程模拟完整流水线，保持 API 行为一致。
            import asyncio
            # 解析流水线内部会开自己的事件循环，放在线程里避免阻塞接口循环。
            asyncio.create_task(asyncio.to_thread(parse_file_pipeline, str(file_id), str(task_id)))
        else:
            celery_result = dispatch_import_pipeline.delay(str(file_id), str(task_id))
            # 用 update 写入 Celery 编号，避免提交后访问 ORM 属性触发懒加载。
            await db.execute(
                sqlalchemy.update(ProcessingTask)
                .where(ProcessingTask.id == task_id)
                .values(celery_task_id=celery_result.id)
            )
            await db.commit()
    except Exception as exc:
        message = "解析任务投递失败，请确认 Redis/Celery Worker 可用。"
        logger.exception("Failed to dispatch parse task %s for file %s", task_id, file_id)
        await _mark_dispatch_failed(db, file_id=file_id, task_id=task_id, message=message)
        raise BusinessError(ErrorCode.OCR_SERVICE_UNAVAILABLE, message) from exc

    return FileUploadResponse(
        file_id=file_id,
        task_id=task_id,
        parse_status="uploaded",
        polling_url=f"/api/v1/tasks/{task_id}",
        batch_id=import_batch.id if import_batch else None,
        batch_name=import_batch.name if import_batch else None,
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
    query = select(FileModel)
    if q:
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        query = query.where(FileModel.filename.ilike(f"%{escaped}%", escape="\\"))
    if subject:
        query = query.where(FileModel.subject == subject)
    if batch_id:
        query = query.where(FileModel.import_batch_id == batch_id)
    if status:
        statuses = [item.strip() for item in status.split(",") if item.strip()]
        if statuses:
            valid_statuses = {status.value for status in ParseStatus}
            invalid = [item for item in statuses if item not in valid_statuses]
            if invalid:
                raise BusinessError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Unsupported parse_status: {', '.join(invalid)}",
                )
            query = query.where(FileModel.parse_status.in_(statuses))

    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    query = query.order_by(FileModel.updated_at.desc(), FileModel.created_at.desc())
    query = query.offset((page - 1) * page_size).limit(page_size)
    result = await db.execute(query)
    items = [await _build_file_info(db, file_rec) for file_rec in result.scalars().all()]
    return PaginatedResponse(total=total or 0, page=page, page_size=page_size, items=items)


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
    result = await db.execute(
        select(ImportBatch)
        .where(
            ImportBatch.tenant_id == DEFAULT_TENANT_ID,
            ImportBatch.user_id == DEFAULT_USER_ID,
        )
        .order_by(ImportBatch.updated_at.desc(), ImportBatch.created_at.desc())
        .limit(page_size)
    )
    batches = list(result.scalars())
    summaries: list[ImportBatchSummary] = []
    for batch in batches:
        summaries.append(await build_import_batch_summary(db, batch))
    return summaries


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
    batch = await db.get(ImportBatch, batch_id)
    if not batch:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, f"Import batch {batch_id} not found")

    query = select(FileModel).where(FileModel.import_batch_id == batch_id)
    total = await db.scalar(select(func.count()).select_from(query.subquery()))
    result = await db.execute(
        query.order_by(FileModel.updated_at.desc(), FileModel.created_at.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    items = [await _build_file_info(db, file_rec) for file_rec in result.scalars().all()]
    return PaginatedResponse(total=total or 0, page=page, page_size=page_size, items=items)


@router.post("/bulk/retry", response_model=FileBulkActionResponse, status_code=202)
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
    files = await _resolve_bulk_files(db, body)
    results: list[FileBulkActionItemResult] = []
    for file_rec in files:
        try:
            task = await _create_retry_task(
                db,
                file_rec,
                retry_from_raw=body.retry_from,
                target_step_raw=body.target_step,
            )
            results.append(_bulk_result(file_rec, ok=True, task_id=task.id))
        except BusinessError as exc:
            results.append(_bulk_result(file_rec, ok=False, message=exc.message))

    success_count = sum(1 for item in results if item.ok)
    return FileBulkActionResponse(
        total=len(results),
        success_count=success_count,
        failed_count=len(results) - success_count,
        items=results,
    )


@router.post("/bulk/pause", response_model=FileBulkActionResponse)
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
    files = await _resolve_bulk_files(db, body)
    results: list[FileBulkActionItemResult] = []
    for file_rec in files:
        try:
            await _pause_file_import(db, file_rec)
            results.append(_bulk_result(file_rec, ok=True))
        except BusinessError as exc:
            results.append(_bulk_result(file_rec, ok=False, message=exc.message))

    await db.commit()
    success_count = sum(1 for item in results if item.ok)
    return FileBulkActionResponse(
        total=len(results),
        success_count=success_count,
        failed_count=len(results) - success_count,
        items=results,
    )


@router.post("/bulk/cancel", response_model=FileBulkActionResponse)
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
    files = await _resolve_bulk_files(db, body)
    results: list[FileBulkActionItemResult] = []
    for file_rec in files:
        try:
            await _cancel_file_import(db, file_rec)
            results.append(_bulk_result(file_rec, ok=True))
        except BusinessError as exc:
            results.append(_bulk_result(file_rec, ok=False, message=exc.message))

    await db.commit()
    success_count = sum(1 for item in results if item.ok)
    return FileBulkActionResponse(
        total=len(results),
        success_count=success_count,
        failed_count=len(results) - success_count,
        items=results,
    )


@router.post("/clear-all", status_code=204)
async def clear_all_files(
    db: AsyncSession = Depends(get_async_session),
):
    """取消所有未结束导入并清理未发布产物。

    参数:
    db: 异步数据库会话。

    说明:
    已经产生正式题目的文件会被跳过，避免破坏题库审计链。
    """
    result = await db.execute(
        select(FileModel).where(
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
    result = await db.execute(select(FileModel).where(FileModel.id == file_id))
    file_rec = result.scalar_one_or_none()
    if not file_rec:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, f"File {file_id} not found")
    return await _build_file_info(db, file_rec)


@router.patch("/{file_id}", response_model=FileInfo)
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
    result = await db.execute(select(FileModel).where(FileModel.id == file_id))
    file_rec = result.scalar_one_or_none()
    if not file_rec:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, f"File {file_id} not found")

    if body.parse_status is not None:
        try:
            file_rec.parse_status = ParseStatus(body.parse_status)
        except ValueError:
            allowed = ", ".join(status.value for status in ParseStatus)
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR,
                f"Unsupported parse_status: {body.parse_status}. Allowed: {allowed}",
            )

    if body.license_type is not None:
        if body.license_type == "":
            file_rec.license_type = None
        else:
            try:
                file_rec.license_type = LicenseType(body.license_type)
            except ValueError:
                allowed = ", ".join(item.value for item in LicenseType)
                raise BusinessError(
                    ErrorCode.VALIDATION_ERROR,
                    f"Unsupported license_type: {body.license_type}. Allowed: {allowed}",
                )

    for field_name in (
        "subject",
        "stage",
        "grade",
        "source_name",
        "source_year",
        "source_region",
        "error_code",
        "error_message",
    ):
        value = getattr(body, field_name)
        if value is not None:
            setattr(file_rec, field_name, value)

    if body.parse_status is not None and file_rec.parse_status != ParseStatus.failed:
        file_rec.error_code = None
        file_rec.error_message = None
    elif file_rec.parse_status == ParseStatus.failed and file_rec.error_message:
        file_rec.error_code = file_rec.error_code or "MANUAL_STATUS"

    await db.commit()
    return await get_file(file_id, db)


@router.post("/{file_id}/archive")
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
    file_rec = await db.get(FileModel, file_id)
    if not file_rec:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "File not found")

    file_rec.parse_status = ParseStatus.archived
    await db.commit()

    return {"file_id": str(file_id), "parse_status": "archived"}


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


@router.post("/{file_id}/pause", response_model=FileInfo)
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


@router.delete("/{file_id}", status_code=204)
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

