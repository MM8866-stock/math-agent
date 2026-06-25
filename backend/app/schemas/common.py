"""Common schemas: pagination, generic wrappers."""

from typing import Generic, TypeVar
from pydantic import BaseModel, Field

T = TypeVar("T")


class PaginationParams(BaseModel):
    """Query params for paginated endpoints."""
    # 所有列表默认分页，避免题库/文件库在数据量增长后一次返回过多。
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=100)


class PaginatedResponse(BaseModel, Generic[T]):
    """Standard paginated response envelope."""
    # 前后端统一分页 envelope，列表页只需要替换 items 类型。
    total: int
    page: int
    page_size: int
    items: list[T]
