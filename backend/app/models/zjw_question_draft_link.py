"""zjw_question_draft_links table - bridge from ZJW source evidence to drafts."""

from decimal import Decimal
import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, Numeric, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ZjwQuestionDraftLink(Base):
    """Bridge row linking a source question, split evidence, draft, and question."""

    __tablename__ = "zjw_question_draft_links"
    __table_args__ = (
        Index(
            "uq_zjw_links_active_source",
            "tenant_id",
            "source_question_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
        ),
        Index(
            "uq_zjw_links_draft",
            "tenant_id",
            "draft_id",
            unique=True,
            postgresql_where=text("draft_id IS NOT NULL"),
        ),
        Index(
            "uq_zjw_links_question",
            "tenant_id",
            "question_id",
            unique=True,
            postgresql_where=text("question_id IS NOT NULL"),
        ),
        Index("idx_zjw_links_file", "tenant_id", "file_id"),
        Index("idx_zjw_links_task", "tenant_id", "processing_task_id"),
        Index("idx_zjw_links_split_run", "tenant_id", "split_run_id"),
        Index("idx_zjw_links_status_updated", "tenant_id", "status", "updated_at"),
        Index("idx_zjw_links_markdown_hash", "tenant_id", "markdown_hash"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    source_question_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("zjw_source_questions.id"), nullable=False
    )
    split_run_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("zjw_split_runs.id"), nullable=False
    )
    file_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("files.id"), nullable=False
    )
    processing_task_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("processing_tasks.id")
    )
    draft_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("question_drafts.id")
    )
    question_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("questions.id")
    )
    markdown_hash: Mapped[str | None] = mapped_column(String(64))
    markdown_span_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    page_range_json: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    block_ids_json: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    split_evidence_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    split_confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    metadata_snapshot: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="active", server_default="active"
    )
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
