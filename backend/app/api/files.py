"""File upload, query, retry, and delete endpoints."""

import logging
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Depends, File as FastAPIFile, Form, Query, Request, UploadFile
import sqlalchemy
from sqlalchemy import delete, select, func
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm.attributes import flag_modified

from app.config import settings
from app.database import get_async_session
from app.models.file import File as FileModel, FileType, LicenseType, ParseStatus
from app.models.import_batch import ImportBatch
from app.models.llm_call_log import LlmCallLog
from app.models.ocr_block import OcrBlock
from app.models.parsed_page import ParsedPage
from app.models.processing_task import ProcessingTask, TaskStatus, TaskType, STAGE_ORDER
from app.models.question import Question
from app.models.question_draft import BindingStatus, QuestionDraft
from app.models.question_ingestion_issue import QuestionIngestionIssue
from app.models.question_metadata_suggestion import QuestionMetadataSuggestion
from app.schemas.file import (
    FileBulkActionItemResult,
    FileBulkActionRequest,
    FileBulkActionResponse,
    FileInfo,
    FileLatestTaskInfo,
    FilePatchRequest,
    FilePagesResponse,
    FileRetryRequest,
    FileTaskStageInfo,
    FileUploadResponse,
    ImportBatchSummary,
    PageInfo,
    RetryResponse,
)
from app.schemas.common import PaginatedResponse
from app.services.content_hash import sha256_file
from app.utils.errors import BusinessError, ErrorCode
from app.utils.security import (
    sanitize_filename,
    validate_file_extension,
    validate_file_metadata,
)

router = APIRouter(prefix="/files", tags=["files"])
logger = logging.getLogger(__name__)
UPLOAD_CHUNK_SIZE = 1024 * 1024
UPLOAD_HEADER_BYTES = 16
RETRY_FROM_ALIASES = {
    "splitting": "split",
    "classifying": "classify",
    "parsing": "mineru",
    "normalizing": "mineru",
    "preprocessing": "mineru",
    "mineru": "mineru",
    "split": "split",
    "classify": "classify",
}
DEFAULT_TENANT_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
DEFAULT_USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
FINAL_PARSE_STATUSES = {
    ParseStatus.review_pending,
    ParseStatus.published,
    ParseStatus.archived,
}
RETRYABLE_PARSE_STATUSES = {
    ParseStatus.failed,
    ParseStatus.partially_failed,
    ParseStatus.uploaded,
    ParseStatus.normalizing,
    ParseStatus.splitting,
    ParseStatus.classifying,
    ParseStatus.review_pending,
}


def _stage_template() -> dict[str, dict[str, object]]:
    # 三阶段任务的前端展示数据源：每个文件上传/重试都会带一份独立进度快照。
    return {
        "mineru": {
            "status": "queued",
            "progress": 0.0,
            "celery_task_id": None,
            "finished_at": None,
            "error": None,
        },
        "split": {
            "status": "queued",
            "progress": 0.0,
            "celery_task_id": None,
            "finished_at": None,
            "error": None,
        },
        "classify": {
            "status": "queued",
            "progress": 0.0,
            "celery_task_id": None,
            "finished_at": None,
            "error": None,
        },
    }


def _normalize_retry_from(retry_from: str | None) -> str | None:
    if not retry_from:
        return None
    return RETRY_FROM_ALIASES.get(retry_from, retry_from)


def _safe_remove_path(path: Path) -> None:
    storage_root = settings.STORAGE_ROOT.resolve()
    try:
        resolved = path.resolve()
    except FileNotFoundError:
        return
    if resolved != storage_root and storage_root not in resolved.parents:
        return
    if resolved.is_dir():
        shutil.rmtree(resolved, ignore_errors=True)
    elif resolved.exists():
        resolved.unlink()


def _resolve_storage_path(raw_path: str) -> Path:
    path = Path(raw_path)
    if path.is_absolute():
        return path
    storage_root_name = settings.STORAGE_ROOT.name
    if path.parts and path.parts[0] == storage_root_name:
        return path
    return settings.STORAGE_ROOT / path


async def _cleanup_file_artifacts(db: AsyncSession, file_rec: FileModel) -> None:
    # 取消导入时需要清理“未入正式题库”的中间产物，避免下次重试读到旧草稿/OCR 块。
    # LLM 调用日志也按文件清掉；正式题库本身不在这里删除。
    draft_ids = select(QuestionDraft.id).where(QuestionDraft.file_id == file_rec.id)
    await db.execute(
        delete(QuestionMetadataSuggestion).where(
            QuestionMetadataSuggestion.draft_id.in_(draft_ids)
        )
    )
    await db.execute(
        delete(QuestionIngestionIssue).where(QuestionIngestionIssue.file_id == file_rec.id)
    )
    await db.execute(delete(QuestionDraft).where(QuestionDraft.file_id == file_rec.id))
    await db.execute(delete(OcrBlock).where(OcrBlock.file_id == file_rec.id))
    await db.execute(delete(ParsedPage).where(ParsedPage.file_id == file_rec.id))

    # Keep LLM usage logs for audit unless the row is not linked to a published question.
    await db.execute(delete(LlmCallLog).where(LlmCallLog.file_id == file_rec.id))

    storage_path = _resolve_storage_path(file_rec.storage_path)
    _safe_remove_path(storage_path)
    _safe_remove_path(settings.STORAGE_ROOT / str(file_rec.id))


def _serialize_latest_task(task: ProcessingTask | None) -> FileLatestTaskInfo | None:
    if task is None:
        return None
    stage_payload = task.stages or {}
    steps: list[FileTaskStageInfo] = []
    current_step = None
    for step_enum in STAGE_ORDER:
        entry = stage_payload.get(step_enum.value) or {}
        status = entry.get("status") or "queued"
        if status == TaskStatus.running.value and current_step is None:
            current_step = step_enum.value
        steps.append(
            FileTaskStageInfo(
                step=step_enum.value,
                status=status,
                progress=entry.get("progress"),
                error=entry.get("error"),
            )
        )
    if current_step is None:
        for step in reversed(steps):
            if step.status in {"running", "failed", "canceled", "succeeded"}:
                current_step = step.step
                break
    return FileLatestTaskInfo(
        task_id=task.id,
        status=task.status.value,
        current_step=current_step,
        steps=steps,
        started_at=task.started_at,
        finished_at=task.finished_at,
    )


async def _latest_task_for_file(db: AsyncSession, file_id: uuid.UUID) -> ProcessingTask | None:
    result = await db.execute(
        select(ProcessingTask)
        .where(ProcessingTask.file_id == file_id)
        .order_by(ProcessingTask.created_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def _get_or_create_import_batch(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    user_id: uuid.UUID,
    batch_id: uuid.UUID | None,
    batch_name: str | None,
) -> ImportBatch | None:
    normalized_name = batch_name.strip() if batch_name else None
    if batch_id:
        batch = await db.get(ImportBatch, batch_id)
        if not batch or batch.tenant_id != tenant_id or batch.user_id != user_id:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, f"Import batch {batch_id} not found")
        if normalized_name and normalized_name != batch.name:
            batch.name = normalized_name
        return batch

    if not normalized_name:
        return None

    result = await db.execute(
        select(ImportBatch)
        .where(
            ImportBatch.tenant_id == tenant_id,
            ImportBatch.user_id == user_id,
            ImportBatch.name == normalized_name,
        )
        .order_by(ImportBatch.updated_at.desc())
        .limit(1)
    )
    batch = result.scalar_one_or_none()
    if batch:
        return batch

    batch = ImportBatch(tenant_id=tenant_id, user_id=user_id, name=normalized_name)
    db.add(batch)
    await db.flush()
    return batch


async def _build_file_info(db: AsyncSession, file_rec: FileModel) -> FileInfo:
    count_result = await db.execute(
        select(func.count()).select_from(QuestionDraft).where(
            QuestionDraft.file_id == file_rec.id
        )
    )
    draft_count = count_result.scalar() or 0

    low_conf_result = await db.execute(
        select(func.count()).select_from(QuestionDraft).where(
            QuestionDraft.file_id == file_rec.id,
            QuestionDraft.confidence < 0.65,
        )
    )
    low_conf_count = low_conf_result.scalar() or 0

    failed_binding_result = await db.execute(
        select(func.count()).select_from(QuestionDraft).where(
            QuestionDraft.file_id == file_rec.id,
            QuestionDraft.binding_status == BindingStatus.failed,
        )
    )
    failed_binding_count = failed_binding_result.scalar() or 0

    quality_warnings: list[str] = []
    if draft_count and failed_binding_count / draft_count > 0.5:
        quality_warnings.append(
            f"{failed_binding_count}/{draft_count} 题溯源绑定失败，原文定位可靠性偏低，请优先抽查题干、答案和解析。"
        )

    error = None
    if file_rec.error_code:
        error = {"code": file_rec.error_code, "message": file_rec.error_message}

    latest_task = await _latest_task_for_file(db, file_rec.id)
    batch_name = None
    if file_rec.import_batch_id:
        batch = await db.get(ImportBatch, file_rec.import_batch_id)
        batch_name = batch.name if batch else None

    return FileInfo(
        file_id=file_rec.id,
        batch_id=file_rec.import_batch_id,
        batch_name=batch_name,
        filename=file_rec.filename,
        file_type=file_rec.file_type.value,
        subject=file_rec.subject,
        stage=file_rec.stage,
        grade=file_rec.grade,
        total_pages=file_rec.total_pages,
        parse_status=file_rec.parse_status.value,
        draft_count=draft_count,
        low_confidence_count=low_conf_count,
        quality_warnings=quality_warnings,
        error=error,
        latest_task=_serialize_latest_task(latest_task),
        created_at=file_rec.created_at,
        updated_at=file_rec.updated_at,
    )


async def _mark_dispatch_failed(
    db: AsyncSession,
    *,
    file_id: uuid.UUID,
    task_id: uuid.UUID,
    message: str,
) -> None:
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


async def _save_upload_stream(file: UploadFile, original_name: str) -> tuple[Path, str, str]:
    # 上传文件可能很大，必须边读边写、边累计大小；不能一次性读入内存。
    # header 只保留前几个字节，用于后续 magic bytes 校验。
    ext = validate_file_extension(original_name)
    dest_dir = settings.STORAGE_ROOT / "uploads"
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest_path = dest_dir / f"{uuid.uuid4()}{ext}"
    max_bytes = settings.MAX_FILE_SIZE_MB * 1024 * 1024
    total_size = 0
    header = bytearray()

    try:
        with dest_path.open("wb") as dest:
            while True:
                chunk = await file.read(UPLOAD_CHUNK_SIZE)
                if not chunk:
                    break
                total_size += len(chunk)
                if total_size > max_bytes:
                    raise BusinessError(
                        ErrorCode.FILE_TOO_LARGE,
                        f"File exceeds {settings.MAX_FILE_SIZE_MB}MB limit",
                    )
                if len(header) < UPLOAD_HEADER_BYTES:
                    header.extend(chunk[: UPLOAD_HEADER_BYTES - len(header)])
                dest.write(chunk)
        ext = validate_file_metadata(total_size, original_name, bytes(header))
    except Exception:
        _safe_remove_path(dest_path)
        raise
    return dest_path, ext, sha256_file(dest_path)


def _build_retry_stages(retry_from: str | None) -> dict[str, dict[str, object]]:
    stages = _stage_template()
    # 从后置阶段重试时，前置阶段必须在进度模型里显式标记成功，
    # 否则调度器和前端都会把文件误判为还需要重跑 MinerU。
    if retry_from == "split":
        stages["mineru"] = {
            "status": "succeeded",
            "progress": 1.0,
            "celery_task_id": None,
            "finished_at": None,
            "error": None,
        }
    elif retry_from == "classify":
        stages["mineru"] = {
            "status": "succeeded",
            "progress": 1.0,
            "celery_task_id": None,
            "finished_at": None,
            "error": None,
        }
        stages["split"] = {
            "status": "succeeded",
            "progress": 1.0,
            "celery_task_id": None,
            "finished_at": None,
            "error": None,
        }
    return stages


async def _create_retry_task(
    db: AsyncSession,
    file_rec: FileModel,
    *,
    retry_from_raw: str | None,
    target_step_raw: str | None,
) -> ProcessingTask:
    # 重试任务复用同一个文件记录和已有产物，通过 retry_from/target_step 指定断点。
    # 这里先落库再投递 Celery，保证投递失败时前端仍能看到明确失败状态。
    if file_rec.parse_status not in RETRYABLE_PARSE_STATUSES:
        raise BusinessError(
            ErrorCode.TASK_NOT_RETRYABLE,
            f"File status '{file_rec.parse_status.value}' does not allow retry",
        )

    retry_from = _normalize_retry_from(retry_from_raw)
    target_step = target_step_raw or retry_from or "classify"

    task = ProcessingTask(
        tenant_id=file_rec.tenant_id,
        user_id=file_rec.user_id,
        file_id=file_rec.id,
        task_type=TaskType.retry_file,
        status=TaskStatus.queued,
        retry_from=retry_from,
        target_step=target_step,
        stages=_build_retry_stages(retry_from),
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
        await _mark_dispatch_failed(db, file_id=file_rec.id, task_id=task.id, message=message)
        raise BusinessError(ErrorCode.OCR_SERVICE_UNAVAILABLE, message) from exc

    return task


async def _active_tasks_for_file(db: AsyncSession, file_id: uuid.UUID) -> list[ProcessingTask]:
    task_result = await db.execute(
        select(ProcessingTask)
        .where(
            ProcessingTask.file_id == file_id,
            ProcessingTask.status.in_([TaskStatus.queued, TaskStatus.running]),
        )
        .order_by(ProcessingTask.created_at.desc())
    )
    return list(task_result.scalars())


def _revoke_task_if_needed(task: ProcessingTask) -> None:
    if not task.celery_task_id:
        return
    try:
        from app.tasks.celery_app import celery_app

        celery_app.control.revoke(task.celery_task_id, terminate=True)
    except Exception:
        logger.warning("Failed to revoke celery task %s", task.celery_task_id, exc_info=True)


async def _pause_file_import(db: AsyncSession, file_rec: FileModel) -> None:
    # 暂停是“保留产物的取消”：撤销运行中的 Celery task，但不删 OCR/草稿，
    # 后续可从当前阶段继续。
    active_tasks = await _active_tasks_for_file(db, file_rec.id)
    if not active_tasks:
        raise BusinessError(ErrorCode.TASK_NOT_RETRYABLE, "当前没有可暂停的阶段任务。")

    task = active_tasks[0]
    task.status = TaskStatus.canceled
    task.error_code = "PAUSED"
    task.error_message = "用户暂停阶段执行"
    task.finished_at = datetime.now(timezone.utc)
    _revoke_task_if_needed(task)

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


async def _cancel_file_import(db: AsyncSession, file_rec: FileModel) -> None:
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

    for task in await _active_tasks_for_file(db, file_rec.id):
        task.status = TaskStatus.canceled
        task.error_code = "CANCELED"
        task.error_message = "用户取消导入"
        task.finished_at = datetime.now(timezone.utc)
        _revoke_task_if_needed(task)

    await _cleanup_file_artifacts(db, file_rec)

    file_rec.parse_status = ParseStatus.failed
    file_rec.error_code = "CANCELED"
    file_rec.error_message = "用户取消导入，临时文件已清理"
    file_rec.failed_pages = None
    file_rec.total_pages = None
    if file_rec.import_batch_id:
        batch = await db.get(ImportBatch, file_rec.import_batch_id)
        if batch:
            batch.updated_at = datetime.now(timezone.utc)


async def _resolve_bulk_files(
    db: AsyncSession,
    body: FileBulkActionRequest,
) -> list[FileModel]:
    if not body.file_ids and not body.batch_id:
        raise BusinessError(ErrorCode.MISSING_FIELD, "必须提供 file_ids 或 batch_id")

    query = select(FileModel)
    if body.file_ids:
        query = query.where(FileModel.id.in_(body.file_ids))
    elif body.batch_id:
        query = query.where(FileModel.import_batch_id == body.batch_id)

    result = await db.execute(query.order_by(FileModel.updated_at.desc()))
    return list(result.scalars())


def _bulk_result(
    file_rec: FileModel,
    *,
    ok: bool,
    task_id: uuid.UUID | None = None,
    message: str | None = None,
) -> FileBulkActionItemResult:
    return FileBulkActionItemResult(
        file_id=file_rec.id,
        ok=ok,
        task_id=task_id,
        message=message,
    )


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
    """Upload a file and trigger async parsing."""
    original_name = sanitize_filename(file.filename or "unnamed")

    # Stream to disk while enforcing size and type checks.
    storage_path, ext, content_hash = await _save_upload_stream(file, original_name)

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

    tenant_id = DEFAULT_TENANT_ID  # MVP placeholder
    user_id = DEFAULT_USER_ID  # MVP placeholder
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

    # Create File record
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

    # Create ProcessingTask record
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
    
    # Trigger Celery task (or thread for E2E)
    try:
        await db.commit()
        import os
        from app.tasks.parse_tasks import dispatch_import_pipeline, parse_file_pipeline
        
        if os.environ.get("E2E_TEST"):
            # E2E 测试没有真实 worker，用后台线程模拟完整流水线，保持 API 行为一致。
            import asyncio
            # Run in a separate thread to avoid blocking the API loop and allow its own nested loop
            asyncio.create_task(asyncio.to_thread(parse_file_pipeline, str(file_id), str(task_id)))
        else:
            celery_result = dispatch_import_pipeline.delay(str(file_id), str(task_id))
            # safely update celery_task_id without triggering lazy load on task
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
    """List imported files for archive/review views."""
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
    """List import batches with status counts for resume dashboards."""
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
        files_result = await db.execute(
            select(FileModel).where(FileModel.import_batch_id == batch.id)
        )
        files = list(files_result.scalars())
        running_statuses = {
            ParseStatus.preprocessing,
            ParseStatus.parsing,
            ParseStatus.normalizing,
            ParseStatus.splitting,
            ParseStatus.classifying,
            ParseStatus.llm_correcting,
        }
        summaries.append(
            ImportBatchSummary(
                batch_id=batch.id,
                name=batch.name,
                description=batch.description,
                total_count=len(files),
                uploaded_count=sum(
                    1
                    for item in files
                    if item.parse_status == ParseStatus.uploaded
                    and item.error_code != "PAUSED"
                ),
                running_count=sum(
                    1 for item in files if item.parse_status in running_statuses
                ),
                failed_count=sum(
                    1
                    for item in files
                    if item.parse_status == ParseStatus.failed
                    and item.error_code != "CANCELED"
                ),
                paused_count=sum(1 for item in files if item.error_code == "PAUSED"),
                canceled_count=sum(1 for item in files if item.error_code == "CANCELED"),
                review_pending_count=sum(
                    1 for item in files if item.parse_status == ParseStatus.review_pending
                ),
                published_count=sum(
                    1 for item in files if item.parse_status == ParseStatus.published
                ),
                archived_count=sum(
                    1 for item in files if item.parse_status == ParseStatus.archived
                ),
                created_at=batch.created_at,
                updated_at=batch.updated_at,
            )
        )
    return summaries


@router.get("/batches/{batch_id}", response_model=PaginatedResponse[FileInfo])
async def get_import_batch_files(
    batch_id: uuid.UUID,
    page: int = Query(1, ge=1),
    page_size: int = Query(100, ge=1, le=100),
    db: AsyncSession = Depends(get_async_session),
):
    """List files inside one import batch."""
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
    """Retry selected files or every file in a batch."""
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
    """Pause selected active imports while keeping completed artifacts."""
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
    """Cancel selected imports and remove temporary artifacts."""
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
    """Cancel all active imports and remove temporary artifacts."""
    result = await db.execute(
        select(FileModel).where(
            FileModel.parse_status.notin_(FINAL_PARSE_STATUSES),
            sqlalchemy.or_(FileModel.error_code != "CANCELED", FileModel.error_code.is_(None))
        )
    )
    files = list(result.scalars())

    for file_rec in files:
        # Check if published_count exists (safety check)
        published_count = await db.scalar(
            select(func.count()).select_from(Question).where(Question.source_file_id == file_rec.id)
        )
        if published_count:
            continue  # skip files that already have published questions

        # Find and cancel active tasks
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

        # Cleanup artifacts and update status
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
    """Query file parse status."""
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
    """Manually correct file metadata and parse status."""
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
    """Archive a file (soft delete). Archived files are hidden from the main list."""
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
    """Pause current stage but keep completed artifacts for later resume."""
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
    """Cancel an import and remove temporary artifacts."""
    result = await db.execute(select(FileModel).where(FileModel.id == file_id))
    file_rec = result.scalar_one_or_none()
    if not file_rec:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, f"File {file_id} not found")

    await _cancel_file_import(db, file_rec)
    await db.commit()

