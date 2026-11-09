"""Creator-private composed papers and permanent generation receipts."""

import uuid
from datetime import datetime

from sqlalchemy import (
    CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text,
    UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ComposerGenerationRequest(Base):
    """A durable receipt; historical paper IDs survive preview garbage collection."""

    __tablename__ = "composer_generation_requests"
    __table_args__ = (
        UniqueConstraint("owner_id", "request_key", name="uq_composer_generation_requests_owner_key"),
        CheckConstraint("result_status IN ('complete', 'partial', 'empty')", name="ck_composer_generation_requests_status"),
        CheckConstraint("payload_hash ~ '^[0-9a-f]{64}$'", name="ck_composer_generation_requests_hash"),
        CheckConstraint(
            "(result_status = 'empty' AND paper_id IS NULL AND expires_at IS NULL) OR "
            "(result_status IN ('complete', 'partial') AND paper_id IS NOT NULL AND expires_at IS NOT NULL)",
            name="ck_composer_generation_requests_result",
        ),
        Index("idx_composer_generation_requests_paper", "paper_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    request_key: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    payload_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    result_status: Mapped[str] = mapped_column(String(16), nullable=False)
    counts: Mapped[dict] = mapped_column(JSONB, nullable=False)
    # These are historical values, not foreign keys to temporary preview rows.
    paper_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())


class ComposedPaper(Base):
    """The immutable content contract is separate from mutable save state and title."""

    __tablename__ = "composed_papers"
    __table_args__ = (
        CheckConstraint("state IN ('preview', 'saved')", name="ck_composed_papers_state"),
        CheckConstraint("result_status IN ('complete', 'partial')", name="ck_composed_papers_result_status"),
        CheckConstraint("preview_hash ~ '^[0-9a-f]{64}$'", name="ck_composed_papers_hash"),
        CheckConstraint(
            "(state = 'preview' AND title IS NULL AND saved_at IS NULL AND expires_at IS NOT NULL) OR "
            "(state = 'saved' AND title IS NOT NULL AND title = btrim(title) "
            "AND length(title) BETWEEN 1 AND 120 AND saved_at IS NOT NULL)",
            name="ck_composed_papers_save_state",
        ),
        Index("idx_composed_papers_owner_saved", "owner_id", "saved_at", "id"),
        Index("idx_composed_papers_expiry", "state", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    owner_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False)
    result_status: Mapped[str] = mapped_column(String(16), nullable=False)
    conditions: Mapped[dict] = mapped_column(JSONB, nullable=False)
    expanded_scope: Mapped[dict] = mapped_column(JSONB, nullable=False)
    seed: Mapped[str] = mapped_column(String(128), nullable=False)
    algorithm_version: Mapped[str] = mapped_column(String(32), nullable=False)
    counts: Mapped[dict] = mapped_column(JSONB, nullable=False)
    preview_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    title: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, server_default=func.now())
    expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    saved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ComposedPaperItem(Base):
    """Fixed ordered associations; source deletion must never delete a paper item."""

    __tablename__ = "composed_paper_items"
    __table_args__ = (
        UniqueConstraint("paper_id", "position", name="uq_composed_paper_items_position"),
        UniqueConstraint("paper_id", "source_question_id", name="uq_composed_paper_items_source"),
        CheckConstraint("position >= 1", name="ck_composed_paper_items_position"),
        CheckConstraint("content_fingerprint IS NULL OR length(content_fingerprint) > 0", name="ck_composed_paper_items_fingerprint"),
        Index(
            "uq_composed_paper_items_fingerprint", "paper_id", "content_fingerprint",
            unique=True, postgresql_where=text("content_fingerprint IS NOT NULL"),
        ),
        Index("idx_composed_paper_items_snapshot", "snapshot_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    paper_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("composed_papers.id", ondelete="CASCADE"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    snapshot_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), ForeignKey("composer_snapshots.id", ondelete="RESTRICT"), nullable=False)
    source_question_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    content_fingerprint: Mapped[str | None] = mapped_column(Text)
