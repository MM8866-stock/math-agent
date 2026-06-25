"""通用分页请求和分页响应结构。"""

from typing import Generic, TypeVar
from pydantic import BaseModel, Field

T = TypeVar("T")


class PaginationParams(BaseModel):
    """列表接口通用分页参数。

    字段说明:
        page: 当前页码，从 1 开始。
        page_size: 每页条数，限制在 1 到 100。
    """

    # 所有列表默认分页，避免题库/文件库在数据量增长后一次返回过多。
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=100)


class PaginatedResponse(BaseModel, Generic[T]):
    """列表接口通用分页响应。

    字段说明:
        total: 符合条件的总条数。
        page/page_size: 当前分页参数。
        items: 当前页数据列表。
    """

    # 前后端统一分页外壳，列表页只需要替换 items 类型。
    total: int
    page: int
    page_size: int
    items: list[T]
