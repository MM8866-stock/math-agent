"""zjw_paper_renders table - whole-paper render attempts for ZJW imports."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ZjwPaperRender(Base):
    """A whole-paper HTML/PDF render version for a source paper."""

    __tablename__ = "zjw_paper_renders"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "paper_id",
            "source_version",
            "render_hash",
            name="uq_zjw_renders_version_hash",
        ),
        Index("idx_zjw_renders_paper_created", "paper_id", "created_at"),
        Index("idx_zjw_renders_paper_version", "tenant_id", "paper_id", "source_version"),
        Index("idx_zjw_renders_hash_lookup", "tenant_id", "paper_id", "render_hash"),
        Index("idx_zjw_renders_batch", "tenant_id", "import_batch_id"),
        Index("idx_zjw_renders_origin_input", "tenant_id", "origin_input_id"),
        Index("idx_zjw_renders_status_updated", "tenant_id", "status", "updated_at"),
        Index("idx_zjw_renders_pdf_hash", "tenant_id", "pdf_hash"),
        Index("idx_zjw_renders_file", "tenant_id", "file_id"),
        Index("idx_zjw_renders_task", "tenant_id", "processing_task_id"),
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
    file_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("files.id"))
    processing_task_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("processing_tasks.id")
    )
    render_version: Mapped[str] = mapped_column(String(64), nullable=False)
    normalized_html_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    asset_dir: Mapped[str | None] = mapped_column(String(1024))
    asset_manifest_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    pdf_path: Mapped[str | None] = mapped_column(String(1024))
    render_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    pdf_hash: Mapped[str | None] = mapped_column(String(64))
    page_count: Mapped[int | None] = mapped_column()
    viewport_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, default="rendered", server_default="rendered"
    )
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
