"""题目草稿审核、拆合题、发布和元数据建议相关的请求/响应结构。"""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


# --- 请求结构 ---

class DraftPatchRequest(BaseModel):
    """审核页修改草稿的请求。

    字段说明:
        version: 当前草稿版本，用于乐观锁。
        stem_text/options_json/answer_text/solution_text/question_type: 可编辑的题目内容。
        knowledge_points/difficulty_*: 可人工确认或修正的知识点与难度。
        content_status/metadata_status: 审核员标记的内容和元数据状态。
    """

    # 审核页所有人工修改都走这个请求，version 用于防止并发覆盖。
    version: int = Field(..., description="当前版本，用于乐观锁")
    stem_text: str | None = None
    options_json: dict[str, str] | None = None
    answer_text: str | None = None
    solution_text: str | None = None
    question_type: str | None = None
    review_comment: str | None = None
    primary_topic_id: UUID | None = None
    knowledge_points: list[dict[str, Any]] | None = None
    difficulty: int | None = Field(default=None, ge=1, le=3)
    difficulty_score: int | None = Field(default=None, ge=0, le=100)
    difficulty_label: str | None = None
    difficulty_meta: dict[str, Any] | None = None
    difficulty_rubric_id: UUID | None = None
    classification_status: str | None = None
    classification_confidence: float | None = None
    content_status: str | None = None
    metadata_status: str | None = None


class DraftSplitRequest(BaseModel):
    """草稿拆题请求。

    字段说明:
        split_after_block_id: 在某个来源块之后拆分。
        split_after_line: 在草稿文本的某一行之后拆分。
    """

    split_after_block_id: str | None = None
    split_after_line: int | None = None


class DraftMergeRequest(BaseModel):
    """草稿合题请求。

    字段说明:
        target_draft_id: 要合并到的目标草稿 id。
    """

    target_draft_id: UUID


class PublishRequest(BaseModel):
    """单个草稿发布请求。

    字段说明:
        subject/stage/grade: 发布到正式题库时写入的基础分类。
        mode: 发布校验模式，支持严格、普通和快速三种。
    """

    # 发布模式决定质量闸门严格程度：strict 更强，quick 允许带警告入库。
    subject: str = Field(..., min_length=1)
    stage: str | None = None
    grade: str | None = None
    mode: str = Field("normal", pattern="^(strict|normal|quick)$")


class BatchPublishRequest(BaseModel):
    """批量发布草稿请求。

    字段说明:
        draft_ids: 要发布的一组草稿。
        subject/stage/grade/mode: 批量发布时统一写入的题库分类和校验模式。
    """

    draft_ids: list[UUID] = Field(..., min_length=1)
    subject: str = Field(..., min_length=1)
    stage: str | None = None
    grade: str | None = None
    mode: str = Field("normal", pattern="^(strict|normal|quick)$")


class DraftListQuery(BaseModel):
    """草稿列表查询参数。

    字段说明:
        file_id: 只查询某个文件下的草稿。
        review_status/content_status/metadata_status: 审核状态筛选。
        min_confidence/need_llm_correction: 质量和纠错筛选。
        page/page_size: 分页参数。
    """

    file_id: UUID
    review_status: str | None = None
    min_confidence: float | None = None
    need_llm_correction: bool | None = None
    content_status: str | None = None
    metadata_status: str | None = None
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=100)


class BatchDraftStatusRequest(BaseModel):
    """批量修改草稿状态的请求。

    字段说明:
        draft_ids: 要修改状态的一组草稿 id。
    """

    draft_ids: list[UUID] = Field(..., min_length=1)


# --- 响应结构 ---

class DraftSummary(BaseModel):
    """草稿列表中的单个摘要。

    字段说明:
        draft_id/file_id/question_no: 草稿标识、来源文件和题号。
        stem_text/question_type/confidence: 审核列表展示的核心题面和置信度。
        content_status/metadata_status/version: 审核状态和并发控制版本。
    """

    # 草稿列表只返回审核决策所需摘要，完整题面和来源在详情接口里懒加载。
    draft_id: UUID
    file_id: UUID
    question_no: int | None = None
    stem_text: str | None = None
    question_type: str | None = None
    confidence: float | None = None
    binding_status: str | None = None
    need_llm_correction: bool = False
    llm_status: str = "pending"
    review_status: str
    primary_topic_id: UUID | None = None
    knowledge_points: list[dict[str, Any]] | None = None
    difficulty: int | None = None
    difficulty_score: int | None = None
    difficulty_label: str | None = None
    classification_status: str = "pending"
    classification_confidence: float | None = None
    content_status: str = "pending"
    metadata_status: str = "pending"
    version: int
    created_at: datetime
    updated_at: datetime


class DraftDetail(DraftSummary):
    """草稿详情响应。

    字段说明:
        raw_markdown/options_json/answer_text/solution_text: 完整题面内容。
        source_pages/source_bbox/source_block_ids: 来源定位信息。
        llm_suggestions/human_edited_fields: 建议式纠错和人工编辑记录。
    """

    # 详情包含原始 Markdown、答案解析、来源定位和 LLM 建议，是审核编辑的主数据。
    raw_markdown: str | None = None
    options_json: dict[str, str] | None = None
    answer_text: str | None = None
    solution_text: str | None = None
    source_pages: list[dict[str, Any]] | None = None
    source_bbox: dict[str, Any] | None = None
    figures: list[str] | None = None
    formulas: list[Any] | None = None
    binding_score: float | None = None
    binding_detail: dict[str, Any] | None = None
    llm_suggestions: dict[str, Any] | None = None
    human_edited_fields: list[str] | None = None
    review_comment: str | None = None
    difficulty_meta: dict[str, Any] | None = None
    difficulty_rubric_id: UUID | None = None
    classification_error: str | None = None


class DraftSourceBlock(BaseModel):
    """草稿来源追踪中的单个 OCR 块。

    字段说明:
        block_id/page_no/reading_order: 块标识、页码和阅读顺序。
        text/markdown_text/bbox/asset_url: 审核页展示和定位所需内容。
        linked: 当前块是否直接绑定到草稿。
    """

    block_id: UUID
    source_block_id: str | None = None
    page_no: int
    reading_order: int | None = None
    block_type: str
    text: str | None = None
    markdown_text: str | None = None
    bbox: dict[str, Any] | None = None
    asset_url: str | None = None
    linked: bool = False


class DraftSourcePage(BaseModel):
    """草稿来源追踪中的单页信息。

    字段说明:
        page_no/bbox/page_image_url: 页码、草稿在页内的位置和页图地址。
        blocks: 该页参与展示的 OCR 块。
    """

    page_no: int
    bbox: dict[str, Any] | None = None
    page_image_url: str | None = None
    blocks: list[DraftSourceBlock] = Field(default_factory=list)


class DraftSourceResponse(BaseModel):
    """草稿来源追踪响应。

    字段说明:
        draft_id/file_id/filename: 草稿和来源文件信息。
        source_pages/source_bbox/source_block_ids: 草稿绑定结果。
        pages: 按页组织后的来源块。
    """

    # 来源响应把草稿绑定到页图和 OCR 块，供审核页核对原文。
    draft_id: UUID
    file_id: UUID
    filename: str
    source_pages: list[dict[str, Any]] = Field(default_factory=list)
    source_bbox: dict[str, Any] | None = None
    source_block_ids: list[str] = Field(default_factory=list)
    pages: list[DraftSourcePage] = Field(default_factory=list)


class DraftPatchResponse(BaseModel):
    """草稿修改成功响应。

    字段说明:
        draft_id/version/review_status/updated_at: 修改后的草稿版本、审核状态和更新时间。
    """

    draft_id: UUID
    version: int
    review_status: str
    updated_at: datetime


class DraftSplitResponse(BaseModel):
    """草稿拆分成功响应。

    字段说明:
        original_draft_id/original_status: 原草稿和拆分后的状态。
        new_drafts: 拆分生成的新草稿摘要。
    """

    original_draft_id: UUID
    original_status: str
    new_drafts: list[dict[str, Any]]


class DraftMergeResponse(BaseModel):
    """草稿合并成功响应。

    字段说明:
        merged_draft_id/source_status/target_status: 合并涉及草稿的状态。
        new_draft: 合并后生成的草稿摘要。
    """

    merged_draft_id: UUID
    source_status: str
    target_status: str
    new_draft: dict[str, Any]


class PublishResponse(BaseModel):
    """单个草稿发布成功响应。

    字段说明:
        question_id/draft_id: 正式题和来源草稿 id。
        quality_status: 正式题质量状态。
        warnings: 发布时产生的非阻断警告。
    """

    question_id: UUID
    draft_id: UUID
    quality_status: str
    warnings: list[str] = Field(default_factory=list)


class PublishToQuestionRequest(BaseModel):
    """用草稿更新一个已存在的正式题。

    字段说明:
        question_id: 要更新的正式题 id。
        version: 正式题当前版本，用于乐观锁。
        mode: 发布校验强度，沿用普通发布的 strict/normal/quick。
    """

    question_id: UUID
    version: int
    mode: str = "normal"


class BatchPublishItem(BaseModel):
    """批量发布中的单个草稿结果。

    字段说明:
        draft_id/question_id: 来源草稿和成功发布后的正式题 id。
        error_code/message: 发布失败时的错误信息。
        warnings: 发布成功但存在风险时的警告。
    """

    draft_id: UUID
    question_id: UUID | None = None
    error_code: str | None = None
    message: str | None = None
    warnings: list[str] = Field(default_factory=list)


class BatchPublishResponse(BaseModel):
    """批量发布汇总响应。

    字段说明:
        data: 成功和失败分组。
        summary: 总数、成功数和失败数统计。
    """

    # 批量发布始终返回成功/失败分组，前端不依赖 HTTP 207 这类特殊状态。
    data: dict[str, list[dict[str, Any]]]  # 成功和失败分组
    summary: dict[str, int]  # 总数、成功数、失败数


class BatchDraftStatusResponse(BaseModel):
    """批量草稿状态修改响应。

    字段说明:
        data: 成功和失败分组。
        summary: 总数、成功数和失败数统计。
    """

    data: dict[str, list[dict[str, Any]]]
    summary: dict[str, int]


class LlmCorrectResponse(BaseModel):
    """手动触发单题大模型纠错后的响应。

    字段说明:
        task_id: 新建纠错任务 id。
        llm_status: 草稿当前纠错状态。
        polling_url: 纠错任务轮询地址。
    """

    task_id: UUID
    llm_status: str
    polling_url: str


class DraftClassifyResponse(BaseModel):
    """手动分类草稿后的响应。

    字段说明:
        draft_id/classification_status: 草稿和分类状态。
        primary_topic_id/knowledge_points/difficulty_*: 分类后的知识点和难度。
        classification_error: 分类失败时的错误信息。
    """

    draft_id: UUID
    classification_status: str
    primary_topic_id: UUID | None = None
    knowledge_points: list[dict[str, Any]] | None = None
    difficulty: int | None = None
    difficulty_score: int | None = None
    difficulty_label: str | None = None
    difficulty_meta: dict[str, Any] | None = None
    classification_error: str | None = None
    metadata_status: str = "pending"


class MetadataSuggestionResponse(BaseModel):
    """元数据建议历史项。

    字段说明:
        suggestion_id/draft_id/question_id: 建议标识和归属对象。
        primary_topic_id/knowledge_points/difficulty_*: 建议内容。
        confidence/evidence/raw_output/status: 置信度、证据、原始输出和处理状态。
    """

    # 自动分类建议保留模型、证据和原始输出，方便人工采纳/拒绝和后续审计。
    suggestion_id: UUID
    draft_id: UUID | None = None
    question_id: UUID | None = None
    source: str
    model: str | None = None
    prompt_version: str | None = None
    primary_topic_id: UUID | None = None
    knowledge_points: list[dict[str, Any]] | None = None
    difficulty: int | None = None
    difficulty_score: int | None = None
    difficulty_label: str | None = None
    difficulty_meta: dict[str, Any] | None = None
    difficulty_rubric_id: UUID | None = None
    confidence: float | None = None
    evidence: dict[str, Any] | None = None
    raw_output: dict[str, Any] | None = None
    error_message: str | None = None
    status: str
    created_at: datetime


class MetadataStatusResponse(BaseModel):
    """元数据状态修改响应。

    字段说明:
        draft_id: 被修改的草稿 id。
        metadata_status/classification_status: 修改后的元数据和分类状态。
        version: 修改后的草稿版本。
    """

    draft_id: UUID
    metadata_status: str
    classification_status: str
    version: int


class IngestionIssueResponse(BaseModel):
    """导入质检问题响应。

    字段说明:
        file_id/draft_id/stage: 问题归属和发现阶段。
        issue_type/severity/message/details: 问题类型、严重程度和展示细节。
        status: 问题处理状态。
    """

    # 导入质检问题是非阻断提示，前端按 severity 引导人工复核。
    issue_id: UUID
    file_id: UUID
    draft_id: UUID | None = None
    stage: str
    issue_type: str
    severity: str
    message: str
    details: dict[str, Any] | None = None
    status: str
    created_at: datetime
