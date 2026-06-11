"""Formal question request/response schemas."""

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field


# --- Request ---

class QuestionSearchQuery(BaseModel):
    """GET /questions/search query params."""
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
    """PATCH /questions/{question_id} — must carry version."""
    version: int = Field(..., description="Current version for optimistic lock")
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


# --- Response ---

class QuestionSummary(BaseModel):
    """List item in search results."""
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
    """GET /questions/{question_id} — full info."""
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


class QuestionPatchResponse(BaseModel):
    """200 OK after PATCH."""
    question_id: UUID
    version: int
    updated_at: datetime
