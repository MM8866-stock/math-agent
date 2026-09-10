"""诊断模型调用的持久预算账本。"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import BigInteger, CheckConstraint, Date, DateTime, Index, String, func
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class DiagnosticBudgetCounter(Base):
    """UTC 日期及主体维度的已预留/已结算额度。"""

    __tablename__ = "diagnostic_budget_counters"
    __table_args__ = (
        CheckConstraint(
            "subject_type IN ('global', 'actor')",
            name="ck_diagnostic_budget_counters_subject_type",
        ),
        CheckConstraint(
            "reserved_units >= 0 AND charged_units >= 0 AND limit_units > 0",
            name="ck_diagnostic_budget_counters_units",
        ),
    )

    budget_date: Mapped[date] = mapped_column(Date, primary_key=True)
    subject_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    subject_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), primary_key=True)
    reserved_units: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    charged_units: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    limit_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )


class DiagnosticBudgetAttempt(Base):
    """一个真实诊断上游尝试的不可重复记账记录。"""

    __tablename__ = "diagnostic_budget_attempts"
    __table_args__ = (
        CheckConstraint(
            "state IN ('reserved', 'dispatching', 'settled', 'unknown', 'released')",
            name="ck_diagnostic_budget_attempts_state",
        ),
        CheckConstraint(
            "reserved_units > 0 AND (charged_units IS NULL OR charged_units >= 0)",
            name="ck_diagnostic_budget_attempts_units",
        ),
        CheckConstraint(
            "char_length(request_hash) = 64",
            name="ck_diagnostic_budget_attempts_request_hash",
        ),
        CheckConstraint(
            "receipt_hash IS NULL OR char_length(receipt_hash) = 64",
            name="ck_diagnostic_budget_attempts_receipt_hash",
        ),
        CheckConstraint(
            "(state IN ('settled', 'unknown')) = (charged_units IS NOT NULL)",
            name="ck_diagnostic_budget_attempts_settlement",
        ),
        CheckConstraint(
            "state NOT IN ('settled', 'unknown') OR receipt_hash IS NOT NULL",
            name="ck_diagnostic_budget_attempts_terminal_receipt",
        ),
        CheckConstraint(
            "state <> 'released' OR release_reason IS NOT NULL",
            name="ck_diagnostic_budget_attempts_release_reason",
        ),
        Index(
            "ix_diagnostic_budget_attempts_actor_date",
            "actor_id",
            "budget_date",
        ),
        Index(
            "ix_diagnostic_budget_attempts_state_created",
            "state",
            "created_at",
        ),
        Index(
            "ix_diagnostic_budget_attempts_reserved_lease",
            "permit_lease_until",
            postgresql_where="state = 'reserved' AND permit_lease_until IS NOT NULL",
        ),
    )

    attempt_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    logical_call_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    actor_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    budget_date: Mapped[date] = mapped_column(Date, nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    reserved_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    charged_units: Mapped[int | None] = mapped_column(BigInteger)
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="reserved", server_default="reserved"
    )
    owner_token: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    # 新尝试把 Redis owner 租约的绝对截止时间持久化。NULL 仅兼容修复前历史
    # 记录；这类记录无法证明未发送，恢复器必须继续 fail-closed。
    permit_lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    receipt_hash: Mapped[str | None] = mapped_column(String(64))
    release_reason: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    dispatch_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    released_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
