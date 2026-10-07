"""事务 outbox：重建任务在提交后可靠投递。"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, DateTime, ForeignKey, Integer, String, UniqueConstraint, func
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ModelHubOutbox(Base):
    """事务 outbox：重建任务在提交后可靠投递，按 rebuild_id+event_type 唯一，用租约+重试次数驱动投递。"""
    __tablename__ = "model_hub_outbox"
    __table_args__ = (
        UniqueConstraint(
            "rebuild_id",
            "event_type",
            name="uq_model_hub_outbox_rebuild_event",
        ),
        CheckConstraint(
            "state IN ('pending', 'claimed', 'sent')",
            name="ck_model_hub_outbox_state",
        ),
        CheckConstraint(
            "attempt_count >= 0",
            name="ck_model_hub_outbox_attempt_count",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    rebuild_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("embedding_rebuild_jobs.id", ondelete="RESTRICT"),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="pending"
    )
    claim_token: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempt_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
