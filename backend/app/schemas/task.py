"""Task polling response schema."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel


class TaskStageInfo(BaseModel):
    # 单个粗阶段的状态，直接对应前端三阶段导入进度条。
    step: str
    status: str
    progress: float | None = None
    error: str | None = None


class TaskStatusResponse(BaseModel):
    """GET /tasks/{task_id}"""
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
