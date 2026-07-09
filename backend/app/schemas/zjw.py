"""组卷网导入 API 请求与响应结构。"""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


class ZjwMinerUCallBudgetInfo(BaseModel):
    """组卷网批次的 MinerU 调用预算。"""

    mode: str = "once_per_paper"
    planned_calls_known: bool = False
    planned_calls: int | None = None
    reused_calls: int | None = None
    actual_calls: int = 0


class ZjwUrlImportRequest(BaseModel):
    """组卷网 URL 导入请求。"""

    urls: list[str]
    input_mode: str = "manual_batch"
    limit_per_page: int = 10
    delay_ms: int = 5000
    subject: str | None = None
    stage: str | None = None
    grade: str | None = None
    document_type: str = "pure_paper"
    split_strategy: str = "rule"
    refresh: bool = False
    batch_name: str | None = None


class ZjwBrowserPayloadQuestion(BaseModel):
    """浏览器 payload 中的一道来源题。"""

    external_question_id: str | None = None
    source_url: str | None = None
    question_no: str | None = None
    question_type_source: str | None = None
    content_html: str
    answer_html: str | None = None
    solution_html: str | None = None
    difficulty_coefficient: float | str | None = None
    knowledge_points: list[str] = Field(default_factory=list)


class ZjwBrowserPayloadImportRequest(BaseModel):
    """浏览器结构化 payload 导入请求。"""

    source_url: str
    title: str | None = None
    subject: str | None = None
    stage: str | None = None
    grade: str | None = None
    document_type: str = "pure_paper"
    split_strategy: str = "rule"
    refresh: bool = False
    paper_html: str | None = None
    questions: list[ZjwBrowserPayloadQuestion]
    batch_name: str | None = None


class ZjwImportAcceptedResponse(BaseModel):
    """导入请求被接受后的响应。"""

    batch_id: UUID
    input_id: UUID | None = None
    paper_id: UUID | None = None
    status: str
    input_count: int = 0
    accepted_input_count: int = 0
    rejected_input_count: int = 0
    discovered_detail_url_count: int = 0
    paper_count: int = 0
    question_count: int = 0
    mineru_call_budget: ZjwMinerUCallBudgetInfo
    polling_url: str


class ZjwUrlInputInfo(BaseModel):
    """批次详情中的 URL 输入证据。"""

    input_id: UUID
    parent_input_id: UUID | None = None
    input_kind: str
    page_type: str
    input_mode: str | None = None
    submitted_url: str
    normalized_url: str | None = None
    status: str
    source_paper_id: UUID | None = None
    error_code: str | None = None
    error_message: str | None = None
    report: dict[str, Any] = Field(default_factory=dict)
    created_at: datetime | None = None


class ZjwPaperSummary(BaseModel):
    """批次和试卷详情中的来源试卷摘要。"""

    paper_id: UUID
    title: str | None = None
    url: str
    status: str
    document_type: str
    split_strategy: str
    source_version: int | None = None
    question_count: int = 0
    draft_count: int = 0
    file_id: UUID | None = None
    task_id: UUID | None = None
    render_id: UUID | None = None
    split_run_id: UUID | None = None
    error_code: str | None = None
    error_message: str | None = None
    updated_at: datetime | None = None


class ZjwBatchSummaryInfo(BaseModel):
    """ZJW 批次统计摘要。"""

    input_count: int = 0
    accepted_input_count: int = 0
    rejected_input_count: int = 0
    discovered_detail_url_count: int = 0
    paper_count: int = 0
    question_count: int = 0
    planned_mineru_call_count: int | None = None
    actual_mineru_call_count: int = 0
    reused_mineru_result_count: int | None = None
    draft_created_count: int = 0
    failed_question_count: int = 0
    split_warning_count: int = 0
    failed_count: int = 0
    failed_paper_count: int = 0
    running_count: int = 0
    skipped_count: int = 0


class ZjwBatchDetailResponse(BaseModel):
    """ZJW 导入批次详情。"""

    batch_id: UUID
    status: str
    name: str
    summary: ZjwBatchSummaryInfo
    mineru_call_budget: ZjwMinerUCallBudgetInfo
    url_inputs: list[ZjwUrlInputInfo] = Field(default_factory=list)
    papers: list[ZjwPaperSummary] = Field(default_factory=list)


class ZjwFailedQuestionInfo(BaseModel):
    """来源试卷中未能生成草稿的来源题信息。"""

    source_question_id: UUID
    source_order: int | None = None
    question_no: str | None = None
    error_code: str | None = None
    error_message: str | None = None
    source_url: str | None = None


class ZjwPaperDetailResponse(BaseModel):
    """来源试卷详情。"""

    paper: ZjwPaperSummary
    url_inputs: list[ZjwUrlInputInfo] = Field(default_factory=list)
    renders: list[dict[str, Any]] = Field(default_factory=list)
    split_runs: list[dict[str, Any]] = Field(default_factory=list)
    questions: list[dict[str, Any]] = Field(default_factory=list)
    failed_questions: list[ZjwFailedQuestionInfo] = Field(default_factory=list)


class ZjwSourceQuestionDetailResponse(BaseModel):
    """来源题详情和审核来源信息。"""

    source_question_id: UUID
    paper: dict[str, Any]
    metadata: dict[str, Any]
    preview: dict[str, Any]
    task: dict[str, Any] | None = None
    split: dict[str, Any] | None = None
    split_evidence: dict[str, Any] | None = None
    links: dict[str, UUID | None]


class ZjwPaperRetryRequest(BaseModel):
    """来源试卷级重试请求。"""

    retry_from: str
    document_type: str | None = None
    split_strategy: str | None = None
    refresh: bool | None = None


class ZjwQuestionRetryRequest(BaseModel):
    """来源题级重试请求。"""

    retry_from: str
    refresh: bool | None = None


class ZjwRetryResponse(BaseModel):
    """ZJW 重试请求响应。"""

    ok: bool
    retry_from: str
    paper_id: UUID | None = None
    source_question_id: UUID | None = None
    task_id: UUID | None = None
    polling_url: str | None = None
    message: str
