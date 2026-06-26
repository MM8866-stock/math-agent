"""文件导入重试、暂停、取消和批量操作服务。"""

import logging
import uuid
from datetime import datetime, timezone

import sqlalchemy
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.models.file import File as FileModel, ParseStatus
from app.models.import_batch import ImportBatch
from app.models.processing_task import ProcessingTask, TaskStatus, TaskType
from app.models.question import Question
from app.schemas.file import (
    FileBulkActionItemResult,
    FileBulkActionRequest,
    FileBulkActionResponse,
)
from app.services.files.constants import RETRYABLE_PARSE_STATUSES
from app.services.files.stage_state import build_retry_stages, normalize_retry_from
from app.services.files.storage import cleanup_file_artifacts
from app.utils.errors import BusinessError, ErrorCode

logger = logging.getLogger(__name__)


async def mark_dispatch_failed(
    db: AsyncSession,
    *,
    file_id: uuid.UUID,
    task_id: uuid.UUID,
    message: str,
) -> None:
    """在 Celery 投递失败时同步标记任务和文件失败。

    参数:
        db: 异步数据库会话。
        file_id: 文件编号。
        task_id: 处理任务编号。
        message: 给前端展示的失败原因。
    """

    now = datetime.now(timezone.utc)
    await db.execute(
        sqlalchemy.update(ProcessingTask)
        .where(ProcessingTask.id == task_id)
        .values(
            status=TaskStatus.failed,
            error_code="TASK_DISPATCH_FAILED",
            error_message=message,
            finished_at=now,
        )
    )
    await db.execute(
        sqlalchemy.update(FileModel)
        .where(FileModel.id == file_id)
        .values(
            parse_status=ParseStatus.failed,
            error_code="TASK_DISPATCH_FAILED",
            error_message=message,
        )
    )
    await db.commit()


async def create_retry_task(
    db: AsyncSession,
    file_rec: FileModel,
    *,
    retry_from_raw: str | None,
    target_step_raw: str | None,
) -> ProcessingTask:
    """创建重试任务并投递导入调度器。

    参数:
        db: 异步数据库会话。
        file_rec: 要重试的文件记录。
        retry_from_raw: 前端传入的重试起点。
        target_step_raw: 前端传入的目标阶段。

    返回:
        已落库并完成投递的处理任务。

    异常:
        BusinessError: 文件状态不可重试或调度任务投递失败。
    """

    # 重试任务复用同一个文件记录和已有产物，通过 retry_from/target_step 指定断点。
    # 这里先落库再投递 Celery，保证投递失败时前端仍能看到明确失败状态。
    if file_rec.parse_status not in RETRYABLE_PARSE_STATUSES:
        raise BusinessError(
            ErrorCode.TASK_NOT_RETRYABLE,
            f"File status '{file_rec.parse_status.value}' does not allow retry",
        )

    retry_from = normalize_retry_from(retry_from_raw)
    target_step = target_step_raw or retry_from or "classify"

    task = ProcessingTask(
        tenant_id=file_rec.tenant_id,
        user_id=file_rec.user_id,
        file_id=file_rec.id,
        task_type=TaskType.retry_file,
        status=TaskStatus.queued,
        retry_from=retry_from,
        target_step=target_step,
        stages=build_retry_stages(retry_from),
    )
    db.add(task)
    file_rec.parse_status = ParseStatus.uploaded
    file_rec.error_code = None
    file_rec.error_message = None
    if file_rec.import_batch_id:
        batch = await db.get(ImportBatch, file_rec.import_batch_id)
        if batch:
            batch.updated_at = datetime.now(timezone.utc)
    await db.flush()
    await db.commit()

    try:
        from app.tasks.parse_tasks import dispatch_import_pipeline

        celery_result = dispatch_import_pipeline.delay(str(file_rec.id), str(task.id))
        task.celery_task_id = celery_result.id
        await db.flush()
        await db.commit()
    except Exception as exc:
        message = "重试任务投递失败，请确认 Redis/Celery Worker 可用。"
        logger.exception("Failed to dispatch retry task %s for file %s", task.id, file_rec.id)
        await mark_dispatch_failed(db, file_id=file_rec.id, task_id=task.id, message=message)
        raise BusinessError(ErrorCode.OCR_SERVICE_UNAVAILABLE, message) from exc

    return task


async def active_tasks_for_file(db: AsyncSession, file_id: uuid.UUID) -> list[ProcessingTask]:
    """查询文件当前排队或运行中的任务。

    参数:
        db: 异步数据库会话。
        file_id: 文件编号。

    返回:
        按创建时间倒序排列的活跃任务列表。
    """

    task_result = await db.execute(
        select(ProcessingTask)
        .where(
            ProcessingTask.file_id == file_id,
            ProcessingTask.status.in_([TaskStatus.queued, TaskStatus.running]),
        )
        .order_by(ProcessingTask.created_at.desc())
    )
    return list(task_result.scalars())


def revoke_task_if_needed(task: ProcessingTask) -> None:
    """有 Celery 任务编号时尝试撤销后台任务。

    参数:
        task: 可能已经投递到 Celery 的处理任务。
    """

    if not task.celery_task_id:
        return
    try:
        from app.tasks.celery_app import celery_app

        celery_app.control.revoke(task.celery_task_id, terminate=True)
    except Exception:
        logger.warning("Failed to revoke celery task %s", task.celery_task_id, exc_info=True)


async def pause_file_import(db: AsyncSession, file_rec: FileModel) -> None:
    """暂停文件导入并保留已完成的中间产物。

    参数:
        db: 异步数据库会话。
        file_rec: 要暂停的文件记录。

    异常:
        BusinessError: 文件当前没有可暂停的活跃任务。
    """

    # 暂停是“保留产物的取消”：撤销运行中的 Celery task，但不删 OCR/草稿，
    # 后续可从当前阶段继续。
    active_tasks = await active_tasks_for_file(db, file_rec.id)
    if not active_tasks:
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "当前没有可暂停的阶段任务。")

    task = active_tasks[0]
    task.status = TaskStatus.canceled
    task.error_code = "PAUSED"
    task.error_message = "用户暂停阶段执行"
    task.finished_at = datetime.now(timezone.utc)
    revoke_task_if_needed(task)

    stage_payload: dict[str, object] = {}
    for step_name, entry in (task.stages or {}).items():
        if not isinstance(entry, dict):
            stage_payload[step_name] = entry
            continue
        next_entry = dict(entry)
        if entry.get("status") == TaskStatus.running.value:
            next_entry["status"] = TaskStatus.canceled.value
            next_entry["error"] = "用户暂停阶段执行"
            next_entry["finished_at"] = datetime.now(timezone.utc).isoformat()
        stage_payload[step_name] = next_entry
    task.stages = stage_payload
    flag_modified(task, "stages")

    file_rec.parse_status = ParseStatus.uploaded
    file_rec.error_code = "PAUSED"
    file_rec.error_message = "阶段已暂停，可稍后继续执行。"
    if file_rec.import_batch_id:
        batch = await db.get(ImportBatch, file_rec.import_batch_id)
        if batch:
            batch.updated_at = datetime.now(timezone.utc)


async def cancel_file_import(db: AsyncSession, file_rec: FileModel) -> None:
    """取消文件导入并清理未发布的临时产物。

    参数:
        db: 异步数据库会话。
        file_rec: 要取消的文件记录。

    异常:
        BusinessError: 文件已经产生正式题目，不能从文件侧取消。
    """

    # 取消是“放弃本次导入”：只有尚未产生正式题的文件允许清理。
    # 已发布题目必须在题库里单独软删，避免从文件侧破坏题库审计链。
    published_count = await db.scalar(
        select(func.count()).select_from(Question).where(Question.source_file_id == file_rec.id)
    )
    if published_count:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "已发布到正式题库的文件不能取消导入，请在题库中单独处理题目。",
        )

    for task in await active_tasks_for_file(db, file_rec.id):
        task.status = TaskStatus.canceled
        task.error_code = "CANCELED"
        task.error_message = "用户取消导入"
        task.finished_at = datetime.now(timezone.utc)
        revoke_task_if_needed(task)

    await cleanup_file_artifacts(db, file_rec)

    file_rec.parse_status = ParseStatus.failed
    file_rec.error_code = "CANCELED"
    file_rec.error_message = "用户取消导入，临时文件已清理"
    file_rec.failed_pages = None
    file_rec.total_pages = None
    if file_rec.import_batch_id:
        batch = await db.get(ImportBatch, file_rec.import_batch_id)
        if batch:
            batch.updated_at = datetime.now(timezone.utc)


async def resolve_bulk_files(
    db: AsyncSession,
    body: FileBulkActionRequest,
) -> list[FileModel]:
    """解析批量操作要作用的文件集合。

    参数:
        db: 异步数据库会话。
        body: 批量操作请求，可以指定 file_ids 或 batch_id。

    返回:
        按更新时间倒序排列的文件记录列表。

    异常:
        BusinessError: 请求没有提供文件编号或批次编号。
    """

    if not body.file_ids and not body.batch_id:
        raise BusinessError(ErrorCode.MISSING_FIELD, "必须提供 file_ids 或 batch_id")

    query = select(FileModel)
    if body.file_ids:
        query = query.where(FileModel.id.in_(body.file_ids))
    elif body.batch_id:
        query = query.where(FileModel.import_batch_id == body.batch_id)

    result = await db.execute(query.order_by(FileModel.updated_at.desc()))
    return list(result.scalars())


def bulk_result(
    file_rec: FileModel,
    *,
    ok: bool,
    task_id: uuid.UUID | None = None,
    message: str | None = None,
) -> FileBulkActionItemResult:
    """构造单个文件的批量操作结果。

    参数:
        file_rec: 操作对应的文件记录。
        ok: 本文件是否处理成功。
        task_id: 成功创建的后续任务编号。
        message: 失败或提示信息。

    返回:
        前端批量操作列表中的单项结果。
    """

    return FileBulkActionItemResult(
        file_id=file_rec.id,
        ok=ok,
        task_id=task_id,
        message=message,
    )


async def retry_files_bulk_action(
    db: AsyncSession,
    body: FileBulkActionRequest,
) -> FileBulkActionResponse:
    """批量重试指定文件或整个批次。

    参数:
        db: 异步数据库会话。
        body: 批量操作请求，包含文件列表或批次编号以及重试起点。

    返回:
        每个文件的重试结果和汇总数量。
    """

    files = await resolve_bulk_files(db, body)
    results: list[FileBulkActionItemResult] = []
    for file_rec in files:
        try:
            task = await create_retry_task(
                db,
                file_rec,
                retry_from_raw=body.retry_from,
                target_step_raw=body.target_step,
            )
            results.append(bulk_result(file_rec, ok=True, task_id=task.id))
        except BusinessError as exc:
            results.append(bulk_result(file_rec, ok=False, message=exc.message))

    success_count = sum(1 for item in results if item.ok)
    return FileBulkActionResponse(
        total=len(results),
        success_count=success_count,
        failed_count=len(results) - success_count,
        items=results,
    )


async def pause_files_bulk_action(
    db: AsyncSession,
    body: FileBulkActionRequest,
) -> FileBulkActionResponse:
    """批量暂停正在运行的导入任务并保留产物。

    参数:
        db: 异步数据库会话。
        body: 批量操作请求，包含文件列表或批次编号。

    返回:
        每个文件的暂停结果和汇总数量。
    """

    files = await resolve_bulk_files(db, body)
    results: list[FileBulkActionItemResult] = []
    for file_rec in files:
        try:
            await pause_file_import(db, file_rec)
            results.append(bulk_result(file_rec, ok=True))
        except BusinessError as exc:
            results.append(bulk_result(file_rec, ok=False, message=exc.message))

    await db.commit()
    success_count = sum(1 for item in results if item.ok)
    return FileBulkActionResponse(
        total=len(results),
        success_count=success_count,
        failed_count=len(results) - success_count,
        items=results,
    )


async def cancel_files_bulk_action(
    db: AsyncSession,
    body: FileBulkActionRequest,
) -> FileBulkActionResponse:
    """批量取消导入并删除未发布的临时产物。

    参数:
        db: 异步数据库会话。
        body: 批量操作请求，包含文件列表或批次编号。

    返回:
        每个文件的取消结果和汇总数量。
    """

    files = await resolve_bulk_files(db, body)
    results: list[FileBulkActionItemResult] = []
    for file_rec in files:
        try:
            await cancel_file_import(db, file_rec)
            results.append(bulk_result(file_rec, ok=True))
        except BusinessError as exc:
            results.append(bulk_result(file_rec, ok=False, message=exc.message))

    await db.commit()
    success_count = sum(1 for item in results if item.ok)
    return FileBulkActionResponse(
        total=len(results),
        success_count=success_count,
        failed_count=len(results) - success_count,
        items=results,
    )
