"""Independent immutable question text and image assets for private composed papers."""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger, CheckConstraint, DateTime, ForeignKey, Index, Integer, String,
    Text, UniqueConstraint, func,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ComposerSnapshot(Base):
    """Historical source identifiers are values, never live-source foreign keys."""

    __tablename__ = "composer_snapshots"
    __table_args__ = (
        CheckConstraint("source_version > 0", name="ck_composer_snapshots_source_version"),
        CheckConstraint("schema_version > 0", name="ck_composer_snapshots_schema_version"),
        Index("idx_composer_snapshots_source", "source_question_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    source_question_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    source_version: Mapped[int] = mapped_column(Integer, nullable=False)
    schema_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ComposerResource(Base):
    """A verified local copy, independent of import jobs, artifacts and original files."""

    __tablename__ = "composer_resources"
    __table_args__ = (
        UniqueConstraint("storage_key", name="uq_composer_resources_storage_key"),
        CheckConstraint("size_bytes >= 0", name="ck_composer_resources_size_nonnegative"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    storage_key: Mapped[str] = mapped_column(Text, nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    mime_type: Mapped[str] = mapped_column(String(128), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ComposerSnapshotFigure(Base):
    """Ordered image associations; unclassified figures remain explicitly unclassified."""

    __tablename__ = "composer_snapshot_figures"
    __table_args__ = (
        UniqueConstraint("snapshot_id", "position", name="uq_composer_snapshot_figures_position"),
        CheckConstraint("position >= 0", name="ck_composer_snapshot_figures_position_nonnegative"),
        CheckConstraint("role IS NULL OR role IN ('stem', 'solution')", name="ck_composer_snapshot_figures_role"),
        CheckConstraint("option_label IS NULL OR option_label IN ('A','B','C','D','E','F','G','H')", name="ck_composer_snapshot_figures_option_label"),
        CheckConstraint("option_label IS NULL OR (role IS NOT NULL AND role = 'stem')", name="ck_composer_snapshot_figures_option_label_stem"),
        Index("idx_composer_snapshot_figures_resource", "resource_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("composer_snapshots.id", ondelete="CASCADE"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    resource_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("composer_resources.id", ondelete="RESTRICT"), nullable=False)
    role: Mapped[str | None] = mapped_column(Text)
    option_label: Mapped[str | None] = mapped_column(Text)
