"""正式题库查询、编辑和详情相关的请求/响应结构。"""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


# --- 请求结构 ---

class QuestionSearchQuery(BaseModel):
    """正式题库搜索查询参数。

    字段说明:
        q: 题干或答案关键词。
        subject/stage/grade/question_type: 基础分类筛选。
        topic_id/difficulty_*: 知识点和难度筛选。
        metadata_status/content_status/has_answer: 质量状态和答案完整性筛选。
        source_* / created_*: 来源和创建时间筛选。
        page/page_size: 分页参数。
    """

    # 正式题库搜索支持内容、知识点、难度、来源和质量状态的组合筛选。
    q: str | None = None
    subject: str | None = None
    stage: str | None = None
    grade: str | None = None
    question_type: str | None = None
    topic_id: UUID | None = None
    difficulty: int | None = None
    min_difficulty_score: int | None = None
    max_difficulty_score: int | None = None
    metadata_status: str | None = None
    content_status: str | None = None
    has_answer: bool | None = None
    source_year: int | None = None
    source_region: str | None = None
    license_type: str | None = None
    created_after: datetime | None = None
    created_before: datetime | None = None
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=100)


class QuestionPatchRequest(BaseModel):
    """正式题编辑请求。

    字段说明:
        version: 当前正式题版本，用于乐观锁。
        stem_text/options_json/answer_text/solution_text: 可编辑的正式题内容。
        knowledge_points/difficulty_*: 可编辑的知识点和难度信息。
    """

    # 正式题后续编辑同样走乐观锁，避免覆盖其他审核人员的修改。
    version: int = Field(..., description="当前版本，用于乐观锁")
    subject: str | None = None
    stage: str | None = None
    grade: str | None = None
    question_type: str | None = None
    stem_text: str | None = None
    options_json: dict[str, str] | None = None
    answer_text: str | None = None
    solution_text: str | None = None
    primary_topic_id: UUID | None = None
    knowledge_points: list[dict[str, Any]] | None = None
    difficulty: int | None = Field(default=None, ge=1, le=3)
    difficulty_score: int | None = Field(default=None, ge=0, le=100)
    difficulty_label: str | None = None
    difficulty_meta: dict[str, Any] | None = None
    difficulty_rubric_id: UUID | None = None
    classification_status: str | None = None
    metadata_status: str | None = None
    content_status: str | None = None


# --- 响应结构 ---

class QuestionSummary(BaseModel):
    """正式题搜索结果摘要。

    字段说明:
        question_id/question_type/stem_text: 题目标识、题型和题干。
        answer_text/options_json: 列表可直接展示的答案和选项。
        knowledge_points/difficulty_*: 元数据筛选和展示字段。
        metadata_status/content_status/version: 质量状态和编辑版本。
    """

    # 搜索结果返回足够浏览和筛选的摘要，详情页再按需取来源和解析等重字段。
    question_id: UUID
    question_type: str
    stem_text: str
    stem_highlight: str | None = None
    answer_text: str | None = None
    options_json: dict[str, str] | None = None
    source_file_id: UUID | None = None
    subject: str
    stage: str | None = None
    grade: str | None = None
    license_type: str | None = None
    primary_topic_id: UUID | None = None
    knowledge_points: list[dict[str, Any]] | None = None
    difficulty: int | None = None
    difficulty_score: int | None = None
    difficulty_label: str | None = None
    metadata_status: str | None = None
    content_status: str | None = None
    version: int
    created_at: datetime


class QuestionDetail(QuestionSummary):
    """正式题详情响应。

    字段说明:
        solution_text: 解析内容。
        source_*: 来源草稿、文件页码、定位框和附图信息。
        quality_status/approved_*: 入库质量状态和审核审计信息。
    """

    # 正式题详情保留审核来源、质量状态和难度证据，支持题库资产回溯。
    solution_text: str | None = None
    source_draft_id: UUID | None = None
    source_pages: list[dict[str, Any]] | None = None
    source_bbox: dict[str, Any] | None = None
    figures: list[str] | None = None
    formulas: list[Any] | None = None
    quality_status: str
    created_by: UUID | None = None
    approved_by: UUID | None = None
    approved_at: datetime | None = None
    updated_at: datetime
    difficulty_meta: dict[str, Any] | None = None
    difficulty_rubric_id: UUID | None = None
    classification_status: str | None = None
    classification_confidence: float | None = None


class QuestionZjwSourceHistoryPaper(BaseModel):
    """ZJW source paper summary for a formal-question source history row."""

    paper_id: UUID
    title: str | None = None
    url: str | None = None


class QuestionZjwSourceHistoryItem(BaseModel):
    """One ZJW source link that points at a formal question."""

    link_id: UUID
    source_question_id: UUID
    source_version: int
    source_order: int
    draft_id: UUID | None = None
    split_run_id: UUID
    render_id: UUID | None = None
    file_id: UUID
    processing_task_id: UUID | None = None
    status: str
    is_current_source: bool
    created_at: datetime
    updated_at: datetime
    paper: QuestionZjwSourceHistoryPaper
    question_no: str | None = None
    question_type_source: str | None = None
    question_type_norm: str | None = None
    difficulty_hint: str | None = None
    quality_flags: list[Any] = Field(default_factory=list)
    source_question_status: str
    preview_png_url: str | None = None


class QuestionZjwSourceHistoryResponse(BaseModel):
    """ZJW source history for one formal question."""

    question_id: UUID
    version: int
    source_draft_id: UUID | None = None
    items: list[QuestionZjwSourceHistoryItem] = Field(default_factory=list)


class QuestionPatchResponse(BaseModel):
    """正式题编辑成功响应。

    字段说明:
        question_id: 被编辑的正式题 id。
        version: 编辑后的新版本。
        updated_at: 更新时间。
    """

    question_id: UUID
    version: int
    updated_at: datetime
