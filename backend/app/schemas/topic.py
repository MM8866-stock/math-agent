"""知识点列表响应结构。"""

from uuid import UUID

from pydantic import BaseModel


class TopicItem(BaseModel):
    """单个知识点响应项。

    字段说明:
        id: 知识点 id。
        subject/chapter/name: 学科、章节和知识点名称。
        sort_order: 章节内排序。
    """

    # 单个知识点条目，供分类建议、审核确认和题库筛选共用。
    id: UUID
    subject: str
    chapter: str
    name: str
    sort_order: int


class TopicChapter(BaseModel):
    """按章节分组的一组知识点。

    字段说明:
        chapter: 章节名称。
        topics: 该章节下的知识点列表。
    """

    chapter: str
    topics: list[TopicItem]


class TopicListResponse(BaseModel):
    """知识点列表响应。

    字段说明:
        chapters: 按章节聚合后的知识点数组，供前端直接渲染分组下拉。
    """

    # 知识点按章节分组返回，前端可以直接渲染分组下拉。
    chapters: list[TopicChapter]
