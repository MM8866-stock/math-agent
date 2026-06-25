"""异步导入任务进度轮询接口。"""

import uuid

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database import get_async_session
from app.models.file import File
from app.models.llm_call_log import LlmCallLog
from app.models.processing_task import ProcessingTask, STAGE_ORDER
from app.models.question_draft import QuestionDraft
from app.schemas.task import TaskStageInfo, TaskStatusResponse
from app.utils.errors import BusinessError, ErrorCode

router = APIRouter(prefix="/tasks", tags=["tasks"])


@router.get("/{task_id}", response_model=TaskStatusResponse)
async def get_task_status(
    task_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
):
    """查询异步导入任务的当前进度。

    参数:
    task_id: 处理任务编号。
    db: 异步数据库会话。

    返回:
    总任务状态、当前阶段、三阶段进度和细粒度处理数量。

    异常:
    BusinessError: 任务不存在。
    """
    # 前端所有导入阶段都通过 ProcessingTask 轮询进度；
    # 这里把总调度任务、三阶段进度和细粒度处理数量统一整理成一个响应。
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
    stage_payload = task.stages or {}
    steps: list[TaskStageInfo] = []
    current_step = None
    for step_enum in STAGE_ORDER:
        # steps 是三阶段导入页的进度条数据源，缺失阶段默认视为 queued。
        entry = stage_payload.get(step_enum.value) or {}
        status = entry.get("status") or "queued"
        progress = entry.get("progress")
        error_message = entry.get("error")
        if status == "running" and current_step is None:
            current_step = step_enum.value
        steps.append(
            TaskStageInfo(
                step=step_enum.value,
                status=status,
                progress=progress,
                error=error_message,
            )
        )
    if current_step is None:
        for step in reversed(steps):
            if step.status in {"failed", "canceled", "succeeded"}:
                current_step = step.step
                break
    if stage == "splitting":
        # 切题阶段用 LLM 调用日志估算“已处理页数”，比单纯 task.progress 更直观。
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
        # 分类阶段按草稿总数和 classify step 进度估算“已处理题数”。
        total_items = (
            await db.scalar(
                select(func.count(QuestionDraft.id)).where(
                    QuestionDraft.file_id == task.file_id
                )
            )
        ) or None
        if total_items:
            classify_progress = 0.0
            classify_entry = stage_payload.get("classify") or {}
            try:
                classify_progress = float(classify_entry.get("progress") or 0.0)
            except (TypeError, ValueError):
                classify_progress = 0.0
            current_item = int(max(0, min(total_items, round(classify_progress * total_items))))
        item_label = "题"
    if current_item is not None and total_items:
        detail_message = f"已处理 {current_item}/{total_items} {item_label}"

    return TaskStatusResponse(
        task_id=task.id,
        stage=stage,
        current_step=current_step,
        target_step=task.target_step,
        steps=steps,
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
