"""只保存脱敏元数据的模型上游调用 attempt。"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import BigInteger, Boolean, CheckConstraint, Date, DateTime, FetchedValue, Index, String, func, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.utils.tracing import get_trace_id


class ModelCallAttempt(Base):
    """一个实际模型调用的不可变、无正文记录。"""

    __tablename__ = "model_call_attempts"
    __table_args__ = (
        Index("ix_model_call_attempts_created", "created_at", "attempt_id"),
        Index("ix_model_call_attempts_purpose_created", "purpose", "created_at", "attempt_id"),
        Index("ix_model_call_attempts_task_created", "task_id", "created_at"),
        Index("ix_model_call_attempts_unaggregated", "created_at", postgresql_where=text("aggregated_at IS NULL")),
        CheckConstraint(
            "char_length(purpose) BETWEEN 1 AND 64",
            name="ck_model_call_attempts_purpose",
        ),
        CheckConstraint(
            "char_length(model) BETWEEN 1 AND 256",
            name="ck_model_call_attempts_model",
        ),
        CheckConstraint(
            "char_length(operation) BETWEEN 1 AND 64",
            name="ck_model_call_attempts_operation",
        ),
        CheckConstraint(
            "char_length(status) BETWEEN 1 AND 64",
            name="ck_model_call_attempts_status",
        ),
        CheckConstraint(
            "duration_ms >= 0",
            name="ck_model_call_attempts_duration",
        ),
        CheckConstraint(
            "token_usage IS NULL OR token_usage >= 0",
            name="ck_model_call_attempts_usage",
        ),
        CheckConstraint(
            "token_usage IS NOT NULL OR usage_estimated",
            name="ck_model_call_attempts_usage_estimated",
        ),
        CheckConstraint(
            "input_tokens IS NULL OR input_tokens >= 0",
            name="ck_model_call_attempts_input_tokens",
        ),
        CheckConstraint(
            "output_tokens IS NULL OR output_tokens >= 0",
            name="ck_model_call_attempts_output_tokens",
        ),
        CheckConstraint("cost_catalog_date IS NULL OR cost_micros IS NOT NULL", name="ck_model_call_attempts_cost_catalog"),
        CheckConstraint(
            "cost_micros IS NULL OR cost_micros >= 0",
            name="ck_model_call_attempts_cost_micros",
        ),
        Index(
            "ix_model_call_attempts_logical_created",
            "logical_call_id",
            "created_at",
        ),
        Index(
            "ix_model_call_attempts_purpose_status_created",
            "purpose",
            "status",
            "created_at",
        ),
        Index(
            "ix_model_call_attempts_binding_created",
            "binding_id",
            "created_at",
        ),
        Index(
            "ix_model_call_attempts_operation_created",
            "operation",
            "created_at",
        ),
    )

    attempt_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    trace_id: Mapped[str | None] = mapped_column(
        String(32), nullable=True, default=get_trace_id
    )
    logical_call_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    purpose: Mapped[str] = mapped_column(String(64), nullable=False)
    binding_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    revision_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    model: Mapped[str] = mapped_column(String(256), nullable=False)
    operation: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(64), nullable=False)
    duration_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    input_tokens: Mapped[int | None] = mapped_column(BigInteger)
    output_tokens: Mapped[int | None] = mapped_column(BigInteger)
    token_usage: Mapped[int | None] = mapped_column(BigInteger)
    cost_catalog_date: Mapped[date | None] = mapped_column(Date, server_default=FetchedValue())
    cost_micros: Mapped[int | None] = mapped_column(BigInteger, server_default=FetchedValue())
    usage_estimated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="true"
    )
    fallback_reason: Mapped[str | None] = mapped_column(String(64))
    provider_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    task_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    aggregated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
