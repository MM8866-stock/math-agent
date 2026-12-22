"""Question textbook associations are append-only revisions with one current snapshot."""

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, String, Text,
    UniqueConstraint, func, text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class QuestionTextbookRevision(Base):
    __tablename__ = "question_textbook_revisions"
    __table_args__ = (
        UniqueConstraint("question_id", "textbook_key", "revision", name="uq_question_textbook_revision"),
        CheckConstraint("revision > 0 AND question_version > 0", name="ck_question_textbook_version"),
        CheckConstraint("state IN ('linked', 'skipped')", name="ck_question_textbook_state"),
        CheckConstraint("source IN ('manual', 'ai')", name="ck_question_textbook_source"),
        Index("uq_question_textbook_current", "question_id", "textbook_key", unique=True,
              postgresql_where=text("is_current")),
        Index(
            "ix_question_textbook_current_state",
            "textbook_key",
            "state",
            "catalog_version",
            "question_id",
            postgresql_where=text("is_current"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    question_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("questions.id", ondelete="CASCADE"), nullable=False,
    )
    textbook_key: Mapped[str] = mapped_column(String(32))
    catalog_version: Mapped[str] = mapped_column(String(32))
    revision: Mapped[int] = mapped_column(Integer)
    question_version: Mapped[int] = mapped_column(Integer)
    content_fingerprint: Mapped[str] = mapped_column(String(64))
    is_current: Mapped[bool] = mapped_column(Boolean)
    state: Mapped[str] = mapped_column(String(12))
    source: Mapped[str] = mapped_column(String(12))
    actor_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    reason: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class QuestionTextbookLink(Base):
    __tablename__ = "question_textbook_links"
    __table_args__ = (
        CheckConstraint("length(scope_key) > 0", name="ck_question_textbook_scope"),
        CheckConstraint("role IN ('primary', 'supporting', 'prerequisite')", name="ck_question_textbook_role"),
        Index("uq_question_textbook_primary", "revision_id", "scope_key", unique=True,
              postgresql_where=text("role = 'primary'")),
        Index("ix_question_textbook_node_role", "node_id", "role", "revision_id"),
    )

    revision_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("question_textbook_revisions.id", ondelete="CASCADE"), primary_key=True,
    )
    scope_key: Mapped[str] = mapped_column(String(12), primary_key=True)
    node_id: Mapped[str] = mapped_column(String(80), primary_key=True)
    role: Mapped[str] = mapped_column(String(12))
    evidence: Mapped[str] = mapped_column(Text)
