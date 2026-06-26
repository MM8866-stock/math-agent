"""文件上传、去重和导入调度任务创建服务。"""

import asyncio
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Optional

import sqlalchemy
from fastapi import UploadFile
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.file import File as FileModel, FileType, LicenseType, ParseStatus
from app.models.import_batch import ImportBatch
from app.models.processing_task import ProcessingTask, TaskStatus, TaskType
from app.schemas.file import FileUploadResponse
from app.services.files.constants import DEFAULT_TENANT_ID, DEFAULT_USER_ID
from app.services.files.import_batches import get_or_create_import_batch
from app.services.files.import_control import mark_dispatch_failed
from app.services.files.stage_state import stage_template
from app.services.files.storage import safe_remove_path, save_upload_stream
from app.utils.errors import BusinessError, ErrorCode
from app.utils.security import sanitize_filename

logger = logging.getLogger(__name__)


async def upload_file_and_dispatch(
    db: AsyncSession,
    *,
    file: UploadFile,
    subject: Optional[str],
    stage: Optional[str],
    grade: Optional[str],
    source_name: Optional[str],
    source_year: Optional[int],
    source_region: Optional[str],
    license_type: Optional[str],
    batch_id: uuid.UUID | None,
    batch_name: str | None,
) -> FileUploadResponse:
    """上传文件并触发异步导入流水线。

    参数:
        db: 异步数据库会话。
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

    返回:
        文件编号、任务编号、轮询地址和批次信息。

    异常:
        BusinessError: 文件校验失败、格式不支持或任务投递失败。
    """

    original_name = sanitize_filename(file.filename or "unnamed")

    # 边保存边校验大小和文件头，避免超大文件占满内存。
    storage_path, ext, content_hash = await save_upload_stream(file, original_name)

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
    import_batch = await get_or_create_import_batch(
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
        safe_remove_path(storage_path)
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
        stages=stage_template(),
    )
    db.add(task)
    await db.flush()

    task_id = task.id
    file_id = file_record.id

    # 投递 Celery 调度器；端到端测试环境用线程模拟，保证接口行为一致。
    try:
        await db.commit()
        from app.tasks.parse_tasks import dispatch_import_pipeline, parse_file_pipeline

        if os.environ.get("E2E_TEST"):
            # 端到端测试没有真实后台任务进程，用后台线程模拟完整流水线，保持 API 行为一致。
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
        await mark_dispatch_failed(db, file_id=file_id, task_id=task_id, message=message)
        raise BusinessError(ErrorCode.OCR_SERVICE_UNAVAILABLE, message) from exc

    return FileUploadResponse(
        file_id=file_id,
        task_id=task_id,
        parse_status="uploaded",
        polling_url=f"/api/v1/tasks/{task_id}",
        batch_id=import_batch.id if import_batch else None,
        batch_name=import_batch.name if import_batch else None,
    )
