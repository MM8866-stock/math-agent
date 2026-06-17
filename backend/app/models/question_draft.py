"""question_drafts table — question candidates from splitting, before publish."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class QuestionType(str, enum.Enum):
    choice = "choice"
    fill_blank = "fill_blank"
    subjective = "subjective"
    proof = "proof"
    unknown = "unknown"


class BindingStatus(str, enum.Enum):
    success = "success"
    low_confidence = "low_confidence"
    failed = "failed"


class LlmStatus(str, enum.Enum):
    pending = "pending"
    correcting = "correcting"
    corrected = "corrected"
    failed = "failed"
    skipped = "skipped"


class ReviewStatus(str, enum.Enum):
    pending = "pending"
    corrected = "corrected"
    rejected = "rejected"
    published = "published"
    split = "split"
    merged = "merged"
    deleted = "deleted"


class ClassificationStatus(str, enum.Enum):
    pending = "pending"
    suggested = "suggested"
    confirmed = "confirmed"
    skipped = "skipped"
    failed = "failed"


class ContentStatus(str, enum.Enum):
    pending = "pending"
    needs_review = "needs_review"
    ready = "ready"
    rejected = "rejected"
    published = "published"


class MetadataStatus(str, enum.Enum):
    pending = "pending"
    suggested = "suggested"
    confirmed = "confirmed"
    skipped = "skipped"
    failed = "failed"


class QuestionDraft(Base):
    __tablename__ = "question_drafts"
    __table_args__ = (
        Index("idx_drafts_file_status", "file_id", "review_status"),
        Index("idx_drafts_tenant", "tenant_id", "created_at"),
        Index("idx_drafts_confidence", "file_id", "confidence"),
        Index("idx_drafts_hashes", "tenant_id", "stem_hash", "content_hash"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    file_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("files.id"), nullable=False
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)

    # --- Question content ---
    question_no: Mapped[int | None] = mapped_column(Integer)
    raw_markdown: Mapped[str | None] = mapped_column(Text)
    stem_text: Mapped[str | None] = mapped_column(Text)
    options_json: Mapped[dict | None] = mapped_column(JSONB)  # {"A":"...","B":"..."} or null
    answer_text: Mapped[str | None] = mapped_column(Text)
    solution_text: Mapped[str | None] = mapped_column(Text)
    question_type: Mapped[QuestionType | None] = mapped_column(
        Enum(QuestionType, name="question_type_enum")
    )
    stem_hash: Mapped[str | None] = mapped_column(String(64))
    content_hash: Mapped[str | None] = mapped_column(String(64))

    # --- Source tracing ---
    source_pages: Mapped[dict | None] = mapped_column(JSONB)  # [{"page_no":1,"bbox":{...}}]
    source_bbox: Mapped[dict | None] = mapped_column(JSONB)
    source_block_ids: Mapped[dict | None] = mapped_column(JSONB)  # list of ocr_block UUIDs
    figures: Mapped[dict | None] = mapped_column(JSONB)  # image paths
    formulas: Mapped[dict | None] = mapped_column(JSONB)  # formula block refs

    # --- Knowledge classification & difficulty ---
    primary_topic_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("topics.id")
    )
    knowledge_points: Mapped[dict | None] = mapped_column(JSONB)
    difficulty: Mapped[int | None] = mapped_column(Integer)
    difficulty_score: Mapped[int | None] = mapped_column(Integer)
    difficulty_label: Mapped[str | None] = mapped_column(String(64))
    difficulty_meta: Mapped[dict | None] = mapped_column(JSONB)
    difficulty_rubric_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("difficulty_rubrics.id")
    )
    classification_status: Mapped[ClassificationStatus] = mapped_column(
        Enum(ClassificationStatus, name="classification_status_enum"),
        nullable=False,
        default=ClassificationStatus.pending,
    )
    metadata_status: Mapped[MetadataStatus] = mapped_column(
        Enum(MetadataStatus, name="metadata_status_enum"),
        nullable=False,
        default=MetadataStatus.pending,
    )
    classification_confidence: Mapped[float | None] = mapped_column(Float)
    classification_error: Mapped[str | None] = mapped_column(Text)

    # --- Confidence & binding ---
    confidence: Mapped[float | None] = mapped_column(Float)
    binding_status: Mapped[BindingStatus | None] = mapped_column(
        Enum(BindingStatus, name="binding_status_enum"),
        default=BindingStatus.success,
    )
    binding_score: Mapped[float | None] = mapped_column(Float)
    binding_detail: Mapped[dict | None] = mapped_column(JSONB)  # per-dimension scores

    # --- LLM correction (suggestion mode) ---
    need_llm_correction: Mapped[bool] = mapped_column(Boolean, default=False)
    llm_status: Mapped[LlmStatus] = mapped_column(
        Enum(LlmStatus, name="llm_status_enum"),
        default=LlmStatus.pending,
    )
    llm_suggestions: Mapped[dict | None] = mapped_column(JSONB)  # LLM output not applied

    # --- Human editing tracking ---
    human_edited_fields: Mapped[dict | None] = mapped_column(JSONB)  # list of edited field names
    last_human_edited_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # --- Review ---
    review_status: Mapped[ReviewStatus] = mapped_column(
        Enum(ReviewStatus, name="review_status_enum"),
        nullable=False,
        default=ReviewStatus.pending,
    )
    content_status: Mapped[ContentStatus] = mapped_column(
        Enum(ContentStatus, name="content_status_enum"),
        nullable=False,
        default=ContentStatus.pending,
    )
    review_comment: Mapped[str | None] = mapped_column(Text)

    # --- Optimistic lock ---
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
