"""Task polling endpoint."""

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_async_session
from app.models.processing_task import ProcessingTask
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

    return TaskStatusResponse(
        task_id=task.id,
        stage=task.current_stage.value if task.current_stage else None,
        progress=task.progress,
        status=task.status.value,
        started_at=task.started_at,
        finished_at=task.finished_at,
        error=error,
    )
