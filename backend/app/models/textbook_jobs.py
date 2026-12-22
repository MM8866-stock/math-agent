"""Durable publisher/batch outbox for textbook classification."""

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Index, Integer, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class TextbookBatch(Base):
    __tablename__ = "textbook_batches"
    __table_args__ = (CheckConstraint("state IN ('running', 'paused')", name="ck_textbook_batch_state"),)

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    idempotency_key: Mapped[str] = mapped_column(String(128), unique=True)
    request_hash: Mapped[str] = mapped_column(String(64))
    requested_count: Mapped[int] = mapped_column(Integer)
    queued_count: Mapped[int] = mapped_column(Integer)
    actor_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    state: Mapped[str] = mapped_column(String(12), default="running")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class TextbookJob(Base):
    __tablename__ = "textbook_jobs"
    __table_args__ = (
        UniqueConstraint("question_id", "question_version", "association_revision", "catalog_version",
                         name="uq_textbook_job_input"),
        CheckConstraint("state IN ('queued','running','linked','unlinked','failed','unknown','superseded')",
                        name="ck_textbook_job_state"),
        Index("ix_textbook_job_pending", "state", "created_at"),
        Index("ix_textbook_job_reserved", "send_reserved_at"),
        Index("ix_textbook_job_batch", "batch_id", "state"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    batch_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("textbook_batches.id", ondelete="RESTRICT"))
    question_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("questions.id", ondelete="SET NULL"))
    question_version: Mapped[int] = mapped_column(Integer)
    content_fingerprint: Mapped[str] = mapped_column(String(64))
    association_revision: Mapped[int] = mapped_column(Integer)
    catalog_version: Mapped[str] = mapped_column(String(32))
    model_binding_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    provider_revision_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True))
    state: Mapped[str] = mapped_column(String(12), default="queued")
    result_code: Mapped[str | None] = mapped_column(String(64))
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    send_reserved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
