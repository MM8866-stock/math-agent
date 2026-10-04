"""A terminal logical model call, distinct from each upstream attempt."""

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, DateTime, Index, String, func, text
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ModelCallOutcome(Base):
    """一次逻辑模型调用的终态记录（成功/失败/取消/拒绝），与上游每次重试分开统计。"""
    __tablename__ = "model_call_outcomes"
    __table_args__ = (
        CheckConstraint(
            "status IN ('succeeded', 'failed', 'cancelled', 'rejected')",
            name="ck_model_call_outcomes_status",
        ),
        CheckConstraint("duration_ms >= 0", name="ck_model_call_outcomes_duration"),
        Index("ix_model_call_outcomes_created", "created_at", "logical_call_id"),
        Index(
            "ix_model_call_outcomes_purpose_created",
            "purpose",
            "created_at",
            "logical_call_id",
        ),
        Index(
            "ix_model_call_outcomes_unaggregated",
            "created_at",
            postgresql_where=text("aggregated_at IS NULL"),
        ),
    )

    logical_call_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True
    )
    purpose: Mapped[str] = mapped_column(String(64), nullable=False)
    binding_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    revision_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    model: Mapped[str] = mapped_column(String(256), nullable=False)
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64))
    duration_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    fallback_reason: Mapped[str | None] = mapped_column(String(64))
    task_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.clock_timestamp()
    )
    aggregated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
