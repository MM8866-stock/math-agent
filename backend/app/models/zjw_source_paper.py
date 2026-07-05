"""zjw_source_papers table - canonical source paper rows for ZJW imports."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ZjwSourcePaper(Base):
    """A single canonical ZJW detail-page paper."""

    __tablename__ = "zjw_source_papers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "source_site", "url", name="uq_zjw_source_papers_url"),
        Index(
            "uq_zjw_source_papers_canonical",
            "tenant_id",
            "source_site",
            "canonical_url",
            unique=True,
            postgresql_where=text("canonical_url IS NOT NULL"),
        ),
        Index("idx_zjw_source_papers_batch_updated", "import_batch_id", "updated_at"),
        Index("idx_zjw_source_papers_status_updated", "tenant_id", "status", "updated_at"),
        Index(
            "idx_zjw_source_papers_doc_strategy",
            "tenant_id",
            "document_type",
            "split_strategy",
        ),
        Index("idx_zjw_source_papers_raw_hash", "tenant_id", "raw_html_hash"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    import_batch_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("import_batches.id"), nullable=False
    )
    origin_input_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("zjw_import_url_inputs.id"), nullable=False
    )
    discovered_from_input_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("zjw_import_url_inputs.id")
    )
    source_site: Mapped[str] = mapped_column(
        String(64), nullable=False, default="zujuan.xkw.com", server_default="zujuan.xkw.com"
    )
    url: Mapped[str] = mapped_column(String(1024), nullable=False)
    canonical_url: Mapped[str | None] = mapped_column(String(1024))
    title: Mapped[str | None] = mapped_column(String(512))
    subject: Mapped[str | None] = mapped_column(String(64))
    stage: Mapped[str | None] = mapped_column(String(64))
    grade: Mapped[str | None] = mapped_column(String(64))
    document_type: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pure_paper", server_default="pure_paper"
    )
    split_strategy: Mapped[str] = mapped_column(
        String(32), nullable=False, default="rule", server_default="rule"
    )
    raw_html_path: Mapped[str | None] = mapped_column(String(1024))
    raw_html_hash: Mapped[str | None] = mapped_column(String(64))
    parser_version: Mapped[str | None] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="pending", server_default="pending"
    )
    question_count: Mapped[int] = mapped_column(nullable=False, default=0, server_default="0")
    draft_count: Mapped[int] = mapped_column(nullable=False, default=0, server_default="0")
    skipped_question_count: Mapped[int] = mapped_column(
        nullable=False, default=0, server_default="0"
    )
    report_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    last_downloaded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
