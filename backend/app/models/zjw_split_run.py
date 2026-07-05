"""zjw_split_runs table - split attempts for one rendered ZJW paper."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ZjwSplitRun(Base):
    """One rule or LLM split run for a ZJW source paper."""

    __tablename__ = "zjw_split_runs"
    __table_args__ = (
        Index("idx_zjw_split_runs_paper_created", "tenant_id", "paper_id", "created_at"),
        Index("idx_zjw_split_runs_paper_version", "tenant_id", "paper_id", "source_version"),
        Index("idx_zjw_split_runs_batch", "tenant_id", "import_batch_id"),
        Index("idx_zjw_split_runs_origin_input", "tenant_id", "origin_input_id"),
        Index("idx_zjw_split_runs_file", "tenant_id", "file_id"),
        Index("idx_zjw_split_runs_task", "tenant_id", "processing_task_id"),
        Index("idx_zjw_split_runs_status_updated", "tenant_id", "status", "updated_at"),
        Index("idx_zjw_split_runs_doc_strategy", "tenant_id", "document_type", "split_strategy"),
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
    source_version: Mapped[int] = mapped_column(nullable=False, default=1, server_default="1")
    render_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("zjw_paper_renders.id"), nullable=False
    )
    file_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("files.id"), nullable=False
    )
    processing_task_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("processing_tasks.id")
    )
    document_type: Mapped[str] = mapped_column(String(32), nullable=False)
    split_strategy: Mapped[str] = mapped_column(String(32), nullable=False)
    rule_version: Mapped[str] = mapped_column(String(64), nullable=False)
    mineru_markdown_hash: Mapped[str | None] = mapped_column(String(64))
    question_count_expected: Mapped[int] = mapped_column(nullable=False)
    question_count_matched: Mapped[int] = mapped_column(nullable=False)
    low_confidence_count: Mapped[int] = mapped_column(nullable=False, default=0, server_default="0")
    split_report_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="running", server_default="running"
    )
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
