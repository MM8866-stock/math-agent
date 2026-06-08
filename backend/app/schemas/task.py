"""Task polling response schema."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel


class TaskStatusResponse(BaseModel):
    """GET /tasks/{task_id}"""
    task_id: UUID
    stage: str | None = None
    progress: float = 0.0
    current_item: int | None = None
    total_items: int | None = None
    item_label: str | None = None
    detail_message: str | None = None
    status: str = "queued"
    started_at: datetime | None = None
    finished_at: datetime | None = None
    error: dict[str, Any] | None = None
