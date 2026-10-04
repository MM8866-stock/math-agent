"""Ordered manifest entries, independently persisted before recognition."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ENUM as PGEnum
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ImportBatchItemStatus(str, enum.Enum):
    discovered = "discovered"
    duplicate = "duplicate"
    restricted = "restricted"
    queued = "queued"
    running = "running"
    awaiting_review = "awaiting_review"
    failed = "failed"
    skipped = "skipped"
    cancelled = "cancelled"


class ImportBatchItem(Base):
    __tablename__ = "import_batch_items"
    __table_args__ = (
        UniqueConstraint(
            "batch_id", "source_order", name="uq_import_batch_items_batch_order"
        ),
        Index(
            "uq_import_batch_items_one_running",
            "batch_id",
            unique=True,
            postgresql_where=text("status = 'running'"),
        ),
        Index(
            "idx_import_batch_items_batch_status_order",
            "batch_id",
            "status",
            "source_order",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    batch_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("import_batches.id", ondelete="CASCADE"),
        nullable=False,
    )
    source_order: Mapped[int] = mapped_column(Integer, nullable=False)
    source_url: Mapped[str] = mapped_column(String(1024), nullable=False)
    canonical_url: Mapped[str | None] = mapped_column(String(1024))
    source_external_id: Mapped[str | None] = mapped_column(String(255))
    paper_title: Mapped[str | None] = mapped_column(String(512))
    paper_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("papers.id", ondelete="SET NULL")
    )
    job_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("import_jobs.id", ondelete="SET NULL")
    )
    status: Mapped[ImportBatchItemStatus] = mapped_column(
        PGEnum(
            ImportBatchItemStatus,
            name="import_batch_item_status_enum",
            create_type=False,
        ),
        nullable=False,
        server_default="discovered",
    )
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_detail: Mapped[dict | None] = mapped_column(JSONB)
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
