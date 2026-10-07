"""Durable production budget metadata; deleting a job never erases its spend."""

import uuid
from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    Index,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ProductionSplitBudgetCounter(Base):
    """按 scope（全局日/操作人日/批次/任务）累计的拆分预算计数器，同时记单位数与运行时长。"""
    __tablename__ = "production_split_budget_counters"
    __table_args__ = (
        CheckConstraint(
            "scope IN ('global_day', 'actor_day', 'batch', 'job')",
            name="ck_split_counters_scope",
        ),
        CheckConstraint(
            "(scope IN ('global_day', 'actor_day')) = (budget_date IS NOT NULL)",
            name="ck_split_counters_date",
        ),
        CheckConstraint(
            "reserved_units >= 0 AND charged_units >= 0 AND limit_units > 0",
            name="ck_split_counters_units",
        ),
        CheckConstraint(
            "reserved_runtime_ms >= 0 AND charged_runtime_ms >= 0 AND runtime_limit_ms >= 0",
            name="ck_split_counters_runtime",
        ),
        Index(
            "uq_split_counters_day",
            "scope",
            "scope_id",
            "budget_date",
            unique=True,
            postgresql_where=text("budget_date IS NOT NULL"),
        ),
        Index(
            "uq_split_counters_lifetime",
            "scope",
            "scope_id",
            unique=True,
            postgresql_where=text("budget_date IS NULL"),
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    scope_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    budget_date: Mapped[date | None] = mapped_column(Date)
    reserved_units: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    charged_units: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    limit_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    reserved_runtime_ms: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    charged_runtime_ms: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    runtime_limit_ms: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )


class ProductionSplitAttempt(Base):
    """一次拆分调用的预算占用：预留/派发/结算/未知/释放五态，结算态必须带回执哈希。"""
    __tablename__ = "production_split_attempts"
    __table_args__ = (
        CheckConstraint(
            "state IN ('reserved', 'dispatching', 'settled', 'unknown', 'released')",
            name="ck_split_attempts_state",
        ),
        CheckConstraint(
            "reserved_units > 0 AND (charged_units IS NULL OR charged_units >= 0)",
            name="ck_split_attempts_units",
        ),
        CheckConstraint(
            "char_length(request_hash) = 64 AND char_length(window_hash) = 64",
            name="ck_split_attempts_hashes",
        ),
        CheckConstraint(
            "receipt_hash IS NULL OR char_length(receipt_hash) = 64",
            name="ck_split_attempts_receipt",
        ),
        CheckConstraint(
            "(state IN ('settled', 'unknown')) = (charged_units IS NOT NULL)",
            name="ck_split_attempts_settlement",
        ),
        CheckConstraint(
            "state NOT IN ('settled', 'unknown') OR receipt_hash IS NOT NULL",
            name="ck_split_attempts_terminal_receipt",
        ),
        Index("ix_split_attempts_job_window", "job_id", "window_hash"),
        Index("ix_split_attempts_state_lease", "state", "permit_lease_until"),
        Index("ix_split_attempts_logical", "logical_call_id"),
    )
    attempt_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True
    )
    logical_call_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), nullable=False
    )
    job_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    batch_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    actor_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    window_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    budget_date: Mapped[date] = mapped_column(Date, nullable=False)
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="reserved", server_default="reserved"
    )
    reserved_units: Mapped[int] = mapped_column(BigInteger, nullable=False)
    charged_units: Mapped[int | None] = mapped_column(BigInteger)
    owner_token: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), nullable=False
    )
    permit_lease_until: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    receipt_hash: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    dispatch_started_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class ProductionSplitRuntimeReservation(Base):
    """按 logical_call_id 的运行时长预留：同一任务至多一条 running，结算时写入实际耗时。"""
    __tablename__ = "production_split_runtime_reservations"
    __table_args__ = (
        CheckConstraint(
            "state IN ('running', 'settled', 'unknown')", name="ck_split_runtime_state"
        ),
        CheckConstraint(
            "reserved_ms > 0 AND reserved_ms <= 60000 AND (charged_ms IS NULL OR charged_ms >= 0)",
            name="ck_split_runtime_units",
        ),
        CheckConstraint(
            "(state IN ('settled', 'unknown')) = (charged_ms IS NOT NULL)",
            name="ck_split_runtime_settlement",
        ),
        Index(
            "uq_split_runtime_job_running",
            "job_id",
            unique=True,
            postgresql_where=text("state = 'running'"),
        ),
        Index("ix_split_runtime_state_lease", "state", "lease_until"),
    )
    logical_call_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True
    )
    job_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    owner_token: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), nullable=False
    )
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="running", server_default="running"
    )
    reserved_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    charged_ms: Mapped[int | None] = mapped_column(BigInteger)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    deadline_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    lease_until: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
