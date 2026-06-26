"""文件导入 API 的响应序列化和查询组装。"""

import uuid

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.file import File as FileModel, ParseStatus
from app.models.import_batch import ImportBatch
from app.models.processing_task import ProcessingTask, STAGE_ORDER, TaskStatus
from app.models.question_draft import BindingStatus, QuestionDraft
from app.schemas.file import (
    FileInfo,
    FileLatestTaskInfo,
    FileTaskStageInfo,
    ImportBatchSummary,
)


def serialize_latest_task(task: ProcessingTask | None) -> FileLatestTaskInfo | None:
    """把最新处理任务转换成文件列表可展示的进度结构。

    参数:
        task: 文件最近一次处理任务；没有任务时为 None。

    返回:
        文件列表和批次页使用的任务摘要；无任务时返回 None。
    """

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


async def latest_task_for_file(db: AsyncSession, file_id: uuid.UUID) -> ProcessingTask | None:
    """查询文件最近一次处理任务。

    参数:
        db: 异步数据库会话。
        file_id: 文件编号。

    返回:
        最新处理任务；不存在时返回 None。
    """

    result = await db.execute(
        select(ProcessingTask)
        .where(ProcessingTask.file_id == file_id)
        .order_by(ProcessingTask.created_at.desc())
        .limit(1)
    )
    return result.scalar_one_or_none()


async def build_file_info(db: AsyncSession, file_rec: FileModel) -> FileInfo:
    """汇总文件列表和详情页需要的导入状态信息。

    参数:
        db: 异步数据库会话。
        file_rec: 文件记录。

    返回:
        包含草稿数量、低置信度数量、质量警告和最新任务的文件信息。
    """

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

    latest_task = await latest_task_for_file(db, file_rec.id)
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
        latest_task=serialize_latest_task(latest_task),
        created_at=file_rec.created_at,
        updated_at=file_rec.updated_at,
    )


async def build_import_batch_summary(db: AsyncSession, batch: ImportBatch) -> ImportBatchSummary:
    """汇总单个导入批次的文件状态数量。

    参数:
        db: 异步数据库会话。
        batch: 导入批次记录。

    返回:
        前端批次列表使用的汇总信息。
    """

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
    return ImportBatchSummary(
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
