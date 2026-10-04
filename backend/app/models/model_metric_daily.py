"""Daily counters, written only by the separately privileged maintenance job."""

import uuid
from datetime import date, datetime

from sqlalchemy import BigInteger, CheckConstraint, Date, DateTime, Index, String
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ModelMetricDaily(Base):
    """按天+用途+版本+模型+操作唯一的调用计数汇总，只由独立权限的维护任务写入。"""
    __tablename__ = "model_metric_daily"
    __table_args__ = (
        Index(
            "uq_model_metric_daily_group",
            "day",
            "purpose",
            "revision_id",
            "model",
            "operation",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint(
            "attempts >= 0 AND duration_sum_ms >= 0 AND total_tokens >= 0 AND known_usage_count >= 0 AND unknown_usage_count >= 0 AND estimated_usage_count >= 0 AND succeeded_calls >= 0 AND failed_calls >= 0 AND cancelled_calls >= 0 AND rejected_calls >= 0",
            name="ck_model_metric_daily_counts",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    day: Mapped[date] = mapped_column(Date, nullable=False)
    purpose: Mapped[str] = mapped_column(String(64), nullable=False)
    revision_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    model: Mapped[str] = mapped_column(String(256), nullable=False)
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    attempts: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default="0"
    )
    duration_sum_ms: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default="0"
    )
    total_tokens: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default="0"
    )
    known_usage_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default="0"
    )
    unknown_usage_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default="0"
    )
    estimated_usage_count: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default="0"
    )
    succeeded_calls: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default="0"
    )
    failed_calls: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default="0"
    )
    cancelled_calls: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default="0"
    )
    rejected_calls: Mapped[int] = mapped_column(
        BigInteger, nullable=False, server_default="0"
    )
    aggregated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
