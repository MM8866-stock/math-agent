"""zjw_source_questions table - question evidence parsed from ZJW HTML."""

from decimal import Decimal
import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Index, Numeric, String, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ZjwSourceQuestion(Base):
    """A source question parsed from one ZJW source paper."""

    __tablename__ = "zjw_source_questions"
    __table_args__ = (
        Index(
            "uq_zjw_source_questions_external_id",
            "tenant_id",
            "paper_id",
            "source_version",
            "external_question_id",
            unique=True,
            postgresql_where=text("external_question_id IS NOT NULL"),
        ),
        UniqueConstraint(
            "tenant_id",
            "paper_id",
            "source_version",
            "source_order",
            name="uq_zjw_source_questions_order",
        ),
        Index(
            "uq_zjw_source_questions_current_order",
            "tenant_id",
            "paper_id",
            "source_order",
            unique=True,
            postgresql_where=text("is_current = true"),
        ),
        Index(
            "uq_zjw_source_questions_no_dom",
            "tenant_id",
            "paper_id",
            "source_version",
            text("COALESCE(question_no, '')"),
            "dom_hash",
            unique=True,
        ),
        Index(
            "idx_zjw_source_questions_no_norm",
            "paper_id",
            "source_version",
            "question_no_norm",
        ),
        Index(
            "idx_zjw_source_questions_batch_version",
            "tenant_id",
            "import_batch_id",
            "source_version",
        ),
        Index("idx_zjw_source_questions_origin_input", "tenant_id", "origin_input_id"),
        Index("idx_zjw_source_questions_current", "tenant_id", "paper_id", "is_current"),
        Index("idx_zjw_source_questions_status_updated", "tenant_id", "status", "updated_at"),
        Index("idx_zjw_source_questions_current_draft", "tenant_id", "current_draft_id"),
        Index("idx_zjw_source_questions_current_question", "tenant_id", "current_question_id"),
        Index("idx_zjw_source_questions_hashes", "tenant_id", "dom_hash", "text_hash"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    paper_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("zjw_source_papers.id"), nullable=False
    )
    import_batch_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("import_batches.id"), nullable=False
    )
    origin_input_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("zjw_import_url_inputs.id"), nullable=False
    )
    source_site: Mapped[str] = mapped_column(
        String(64), nullable=False, default="zujuan.xkw.com", server_default="zujuan.xkw.com"
    )
    source_url: Mapped[str] = mapped_column(String(1024), nullable=False)
    external_question_id: Mapped[str | None] = mapped_column(String(128))
    source_version: Mapped[int] = mapped_column(nullable=False, default=1, server_default="1")
    is_current: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true")
    )
    source_order: Mapped[int] = mapped_column(nullable=False)
    question_no: Mapped[str | None] = mapped_column(String(32))
    question_no_norm: Mapped[int | None] = mapped_column()
    display_question_no: Mapped[str | None] = mapped_column(String(64))
    section_title: Mapped[str | None] = mapped_column(String(128))
    question_type_source: Mapped[str | None] = mapped_column(String(64))
    question_type_norm: Mapped[str | None] = mapped_column(String(32))
    difficulty_coefficient: Mapped[Decimal | None] = mapped_column(Numeric(5, 4))
    difficulty_hint: Mapped[str | None] = mapped_column(String(16))
    knowledge_points_json: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    remark: Mapped[str | None] = mapped_column(Text)
    raw_html_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    answer_html_path: Mapped[str | None] = mapped_column(String(1024))
    solution_html_path: Mapped[str | None] = mapped_column(String(1024))
    preview_html_path: Mapped[str | None] = mapped_column(String(1024))
    preview_png_path: Mapped[str | None] = mapped_column(String(1024))
    raw_text: Mapped[str | None] = mapped_column(Text)
    dom_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    text_hash: Mapped[str | None] = mapped_column(String(64))
    metadata_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    quality_flags_json: Mapped[list] = mapped_column(
        JSONB, nullable=False, default=list, server_default=text("'[]'::jsonb")
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="parsed", server_default="parsed"
    )
    current_split_run_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("zjw_split_runs.id")
    )
    current_draft_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("question_drafts.id")
    )
    current_question_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("questions.id")
    )
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
