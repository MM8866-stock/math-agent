"""Topic response schemas."""

from uuid import UUID

from pydantic import BaseModel


class TopicItem(BaseModel):
    id: UUID
    subject: str
    chapter: str
    name: str
    sort_order: int


class TopicChapter(BaseModel):
    chapter: str
    topics: list[TopicItem]


class TopicListResponse(BaseModel):
    chapters: list[TopicChapter]
