"""任务轮询响应结构。"""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel


class TaskStageInfo(BaseModel):
    """任务轮询中的单个三阶段进度。

    字段说明:
        step: 阶段名称。
        status: 阶段状态。
        progress: 阶段内进度。
        error: 阶段错误信息。
    """

    # 单个粗阶段的状态，直接对应前端三阶段导入进度条。
    step: str
    status: str
    progress: float | None = None
    error: str | None = None


class TaskStatusResponse(BaseModel):
    """任务轮询响应。

    字段说明:
        task_id/status/stage/current_step: 任务标识和当前状态。
        target_step/steps/progress: 三阶段目标、阶段进度和总进度。
        current_item/total_items/item_label: 当前处理页数或题数。
        error: 任务失败或取消时的错误信息。
    """

    # 任务轮询响应同时给出总进度、三阶段进度和当前处理页/题数。
    task_id: UUID
    stage: str | None = None
    current_step: str | None = None
    target_step: str | None = None
    steps: list[TaskStageInfo] | None = None
    progress: float = 0.0
    current_item: int | None = None
    total_items: int | None = None
    item_label: str | None = None
    detail_message: str | None = None
    status: str = "queued"
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: dict[str, Any] | None = None
