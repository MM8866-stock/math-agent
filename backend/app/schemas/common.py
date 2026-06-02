"""Common schemas: pagination, generic wrappers."""

from typing import Generic, TypeVar
from pydantic import BaseModel, Field

T = TypeVar("T")


class PaginationParams(BaseModel):
    """Query params for paginated endpoints."""
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=100)


class PaginatedResponse(BaseModel, Generic[T]):
    """Standard paginated response envelope."""
    total: int
    page: int
    page_size: int
    items: list[T]
