"""questions table — published (formal) questions with full-text search."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    Computed,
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
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.file import LicenseType
from app.models.question_draft import ContentStatus, MetadataStatus, QuestionType


class QualityStatus(str, enum.Enum):
    published = "published"
    deleted = "deleted"


class Question(Base):
    __tablename__ = "questions"
    __table_args__ = (
        Index("idx_questions_tenant_subject", "tenant_id", "subject", "question_type"),
        Index("idx_questions_hashes", "tenant_id", "stem_hash", "content_hash"),
        Index(
            "idx_questions_stem_tsv",
            "stem_tsv",
            postgresql_using="gin",
        ),
        # Partial unique index: prevent duplicate publish of same draft
        # (handled via raw SQL in Alembic migration)
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)

    # --- Classification ---
    subject: Mapped[str] = mapped_column(String(64), nullable=False)
    stage: Mapped[str | None] = mapped_column(String(64))
    grade: Mapped[str | None] = mapped_column(String(64))
    question_type: Mapped[QuestionType] = mapped_column(
        Enum(QuestionType, name="question_type_enum", create_type=False),
        nullable=False,
    )
    stem_hash: Mapped[str | None] = mapped_column(String(64))
    content_hash: Mapped[str | None] = mapped_column(String(64))

    # --- Content ---
    stem_text: Mapped[str] = mapped_column(Text, nullable=False)
    options_json: Mapped[dict | None] = mapped_column(JSONB)
    answer_text: Mapped[str | None] = mapped_column(Text)
    solution_text: Mapped[str | None] = mapped_column(Text)

    # --- Source tracing ---
    source_file_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("files.id")
    )
    source_draft_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    source_pages: Mapped[dict | None] = mapped_column(JSONB)
    source_bbox: Mapped[dict | None] = mapped_column(JSONB)
    figures: Mapped[dict | None] = mapped_column(JSONB)
    formulas: Mapped[dict | None] = mapped_column(JSONB)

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
    classification_status: Mapped[str | None] = mapped_column(String(32))
    classification_confidence: Mapped[float | None] = mapped_column(Float)
    metadata_status: Mapped[MetadataStatus | None] = mapped_column(
        Enum(MetadataStatus, name="metadata_status_enum", create_type=False)
    )

    # --- Quality & license ---
    quality_status: Mapped[QualityStatus] = mapped_column(
        Enum(QualityStatus, name="quality_status_enum"),
        nullable=False,
        default=QualityStatus.published,
    )
    content_status: Mapped[ContentStatus | None] = mapped_column(
        Enum(ContentStatus, name="content_status_enum", create_type=False)
    )
    license_type: Mapped[LicenseType | None] = mapped_column(
        Enum(LicenseType, name="license_type_enum", create_type=False)
    )

    # --- Audit ---
    created_by: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    approved_by: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # --- Full-text search: tsvector generated column ---
    stem_tsv = mapped_column(
        TSVECTOR,
        Computed(
            "to_tsvector('simple', coalesce(stem_text, '')) || "
            "to_tsvector('simple', coalesce(answer_text, ''))",
            persisted=True,
        ),
    )

    # --- Optimistic lock ---
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
