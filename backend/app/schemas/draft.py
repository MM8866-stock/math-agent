"""Question draft request/response schemas."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


# --- Request ---

class DraftPatchRequest(BaseModel):
    """PATCH /question-drafts/{draft_id} — must carry version (optimistic lock)."""
    version: int = Field(..., description="Current version for optimistic lock")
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
    """POST /question-drafts/{draft_id}/split"""
    split_after_block_id: str | None = None
    split_after_line: int | None = None


class DraftMergeRequest(BaseModel):
    """POST /question-drafts/{draft_id}/merge"""
    target_draft_id: UUID


class PublishRequest(BaseModel):
    """POST /question-drafts/{draft_id}/publish"""
    subject: str = Field(..., min_length=1)
    stage: str | None = None
    grade: str | None = None
    mode: str = Field("normal", pattern="^(strict|normal|quick)$")


class BatchPublishRequest(BaseModel):
    """POST /question-drafts/batch-publish"""
    draft_ids: list[UUID] = Field(..., min_length=1)
    subject: str = Field(..., min_length=1)
    stage: str | None = None
    grade: str | None = None
    mode: str = Field("normal", pattern="^(strict|normal|quick)$")


class DraftListQuery(BaseModel):
    """GET /question-drafts query params."""
    file_id: UUID
    review_status: str | None = None
    min_confidence: float | None = None
    need_llm_correction: bool | None = None
    content_status: str | None = None
    metadata_status: str | None = None
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=100)


class BatchDraftStatusRequest(BaseModel):
    """Batch status mutation request."""
    draft_ids: list[UUID] = Field(..., min_length=1)


# --- Response ---

class DraftSummary(BaseModel):
    """List item in paginated response."""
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
    """GET /question-drafts/{draft_id} — full info."""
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
    """OCR block used for source tracing."""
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
    """One source page with OCR blocks for review tracing."""
    page_no: int
    bbox: dict[str, Any] | None = None
    page_image_url: str | None = None
    blocks: list[DraftSourceBlock] = Field(default_factory=list)


class DraftSourceResponse(BaseModel):
    """GET /question-drafts/{draft_id}/source."""
    draft_id: UUID
    file_id: UUID
    filename: str
    source_pages: list[dict[str, Any]] = Field(default_factory=list)
    source_bbox: dict[str, Any] | None = None
    source_block_ids: list[str] = Field(default_factory=list)
    pages: list[DraftSourcePage] = Field(default_factory=list)


class DraftPatchResponse(BaseModel):
    """200 OK after PATCH."""
    draft_id: UUID
    version: int
    review_status: str
    updated_at: datetime


class DraftSplitResponse(BaseModel):
    """201 Created after split."""
    original_draft_id: UUID
    original_status: str
    new_drafts: list[dict[str, Any]]


class DraftMergeResponse(BaseModel):
    """200 OK after merge."""
    merged_draft_id: UUID
    source_status: str
    target_status: str
    new_draft: dict[str, Any]


class PublishResponse(BaseModel):
    """201 Created after single publish."""
    question_id: UUID
    draft_id: UUID
    quality_status: str
    warnings: list[str] = Field(default_factory=list)


class BatchPublishItem(BaseModel):
    """One item in batch-publish result."""
    draft_id: UUID
    question_id: UUID | None = None
    error_code: str | None = None
    message: str | None = None
    warnings: list[str] = Field(default_factory=list)


class BatchPublishResponse(BaseModel):
    """200 OK for batch-publish (not 207)."""
    data: dict[str, list[dict[str, Any]]]  # succeeded / failed
    summary: dict[str, int]  # total / success_count / failed_count


class BatchDraftStatusResponse(BaseModel):
    """Batch status mutation response."""
    data: dict[str, list[dict[str, Any]]]
    summary: dict[str, int]


class LlmCorrectResponse(BaseModel):
    """202 Accepted for manual LLM correct trigger."""
    task_id: UUID
    llm_status: str
    polling_url: str


class DraftClassifyResponse(BaseModel):
    """200 OK after manual classification."""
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
    """Metadata suggestion history item."""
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
    """Metadata status mutation response."""
    draft_id: UUID
    metadata_status: str
    classification_status: str
    version: int


class IngestionIssueResponse(BaseModel):
    """Detected ingestion issue."""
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
