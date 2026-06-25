"""Topic response schemas."""

from uuid import UUID

from pydantic import BaseModel


class TopicItem(BaseModel):
    # 单个知识点条目，供分类建议、审核确认和题库筛选共用。
    id: UUID
    subject: str
    chapter: str
    name: str
    sort_order: int


class TopicChapter(BaseModel):
    chapter: str
    topics: list[TopicItem]


class TopicListResponse(BaseModel):
    # 知识点按章节分组返回，前端可以直接渲染分组下拉。
    chapters: list[TopicChapter]
