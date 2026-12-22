"""Append-only audit events without entity foreign keys."""

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Index, Integer, String, Text, desc, func, text
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.utils.tracing import get_trace_id


class AuditEvent(Base):
    """只追加的审计事件表：按实体/操作者/动作建索引，实体外键以普通列保存以便留痕。"""
    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_created", "created_at", "id"),
        Index("idx_audit_events_entity_created", "entity_type", "entity_id", "created_at"),
        Index("idx_audit_events_actor_created", "actor_user_id", "created_at"),
        Index("idx_audit_events_action_created", "action", "created_at"),
        Index(
            "idx_audit_events_paper_created",
            "paper_id",
            desc("created_at"),
            desc("id"),
            postgresql_where=text("paper_id IS NOT NULL"),
        ),
        Index(
            "idx_audit_events_question_created",
            "question_id",
            desc("created_at"),
            desc("id"),
            postgresql_where=text("question_id IS NOT NULL"),
        ),
    )

    def __init__(self, **kwargs) -> None:
        # Capture while the event is created, not when its transaction later flushes.
        # Explicit values (including None and legacy correlation IDs) remain authoritative.
        trace_id = get_trace_id()
        kwargs.setdefault("request_id", trace_id)
        kwargs.setdefault("trace_id", trace_id)
        super().__init__(**kwargs)

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_user_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    actor_role: Mapped[str | None] = mapped_column(String(32))
    request_id: Mapped[str | None] = mapped_column(String(128))
    trace_id: Mapped[str | None] = mapped_column(String(128))
    changes: Mapped[dict | None] = mapped_column(JSONB)
    identity_summary: Mapped[dict | None] = mapped_column(JSONB)
    reason: Mapped[str | None] = mapped_column(Text)
    evidence: Mapped[dict | None] = mapped_column(JSONB)
    import_job_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    candidate_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    question_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    paper_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    rule_version: Mapped[str | None] = mapped_column(String(64))
    embedding_model: Mapped[str | None] = mapped_column(String(256))
    embedding_version: Mapped[str | None] = mapped_column(String(256))
    review_policy_version: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
