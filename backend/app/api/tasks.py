"""Task polling endpoint."""

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_async_session
from app.models.file import File
from app.models.llm_call_log import LlmCallLog
from app.models.processing_task import ProcessingTask
from app.models.question_draft import QuestionDraft
from app.schemas.task import TaskStatusResponse
from app.utils.errors import BusinessError, ErrorCode

router = APIRouter(prefix="/tasks", tags=["tasks"])


@router.get("/{task_id}", response_model=TaskStatusResponse)
async def get_task_status(
    task_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """Poll async task progress."""
    result = await db.execute(
        select(ProcessingTask).where(ProcessingTask.id == task_id)
    )
    task = result.scalar_one_or_none()
    if not task:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, f"Task {task_id} not found")

    error = None
    if task.error_code:
        error = {"code": task.error_code, "message": task.error_message}

    current_item = None
    total_items = None
    item_label = None
    detail_message = None
    stage = task.current_stage.value if task.current_stage else None
    if stage == "splitting":
        current_item = (
            await db.scalar(
                select(func.count(func.distinct(LlmCallLog.page_no))).where(
                    LlmCallLog.task_id == task.id,
                    LlmCallLog.stage.in_(["split_routing", "splitting"]),
                    LlmCallLog.page_no.is_not(None),
                )
            )
        ) or 0
        total_items = await db.scalar(
            select(File.total_pages).where(File.id == task.file_id)
        )
        item_label = "页"
    elif stage == "classifying":
        total_items = (
            await db.scalar(
                select(func.count(QuestionDraft.id)).where(
                    QuestionDraft.file_id == task.file_id
                )
            )
        ) or None
        if total_items:
            current_item = int(
                max(0, min(total_items, round((task.progress - 0.95) / 0.05 * total_items)))
            )
        item_label = "题"
    if current_item is not None and total_items:
        detail_message = f"已处理 {current_item}/{total_items} {item_label}"

    return TaskStatusResponse(
        task_id=task.id,
        stage=stage,
        progress=task.progress,
        current_item=current_item,
        total_items=total_items,
        item_label=item_label,
        detail_message=detail_message,
        status=task.status.value,
        started_at=task.started_at,
        finished_at=task.finished_at,
        error=error,
    )
