"""zjw_import_url_inputs table - URL provenance for ZJW imports."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ZjwImportUrlInput(Base):
    """One URL input or discovered URL row for a ZJW import batch."""

    __tablename__ = "zjw_import_url_inputs"
    __table_args__ = (
        Index("idx_zjw_url_inputs_batch_created", "tenant_id", "import_batch_id", "created_at"),
        Index("idx_zjw_url_inputs_normalized", "tenant_id", "normalized_url"),
        Index("idx_zjw_url_inputs_kind_status", "tenant_id", "input_kind", "status"),
        Index("idx_zjw_url_inputs_parent", "parent_input_id"),
        Index("idx_zjw_url_inputs_source_paper", "source_paper_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    import_batch_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("import_batches.id"), nullable=False
    )
    parent_input_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("zjw_import_url_inputs.id")
    )
    source_paper_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(
            "zjw_source_papers.id",
            name="fk_zjw_url_inputs_source_paper_id",
            use_alter=True,
        ),
    )
    source_site: Mapped[str] = mapped_column(
        String(64), nullable=False, default="zujuan.xkw.com", server_default="zujuan.xkw.com"
    )
    input_kind: Mapped[str] = mapped_column(String(32), nullable=False)
    page_type: Mapped[str] = mapped_column(String(16), nullable=False)
    input_mode: Mapped[str | None] = mapped_column(String(32))
    submitted_url: Mapped[str] = mapped_column(Text, nullable=False)
    normalized_url: Mapped[str | None] = mapped_column(String(1024))
    canonical_url: Mapped[str | None] = mapped_column(String(1024))
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    report_json: Mapped[dict] = mapped_column(
        JSONB, nullable=False, default=dict, server_default=text("'{}'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )
