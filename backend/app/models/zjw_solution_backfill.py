"""组卷网自动慢补解析的配置、熔断状态与单题执行账本模型。"""

from __future__ import annotations

from datetime import date, datetime
import uuid

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base

BACKFILL_CIRCUIT_STATES = frozenset({"closed", "open_rate_limited", "open_auth_required"})
BACKFILL_RUN_STATUSES = frozenset({"running", "succeeded", "rate_limited", "auth_required", "failed", "skipped"})


class ZjwSolutionBackfillConfig(Base):
    """全局唯一的组卷网慢补解析开关、单日配额与熔断器状态。"""

    __tablename__ = "zjw_solution_backfill_config"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_zjw_backfill_config_singleton"),
        CheckConstraint("daily_limit >= 1 AND daily_limit <= 1000", name="ck_zjw_backfill_config_daily_limit"),
        CheckConstraint(
            "min_interval_seconds >= 5 AND min_interval_seconds <= 600",
            name="ck_zjw_backfill_config_min_interval",
        ),
        CheckConstraint(
            "max_interval_seconds >= min_interval_seconds AND max_interval_seconds <= 900",
            name="ck_zjw_backfill_config_max_interval",
        ),
        CheckConstraint("cooldown_hours >= 1 AND cooldown_hours <= 72", name="ck_zjw_backfill_config_cooldown"),
        CheckConstraint(
            "circuit_state IN ('closed', 'open_rate_limited', 'open_auth_required')",
            name="ck_zjw_backfill_config_circuit",
        ),
    )

    id: Mapped[int] = mapped_column(SmallInteger, primary_key=True, default=1, server_default=text("1"))
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default=text("false"))
    daily_limit: Mapped[int] = mapped_column(Integer, nullable=False, default=1000, server_default=text("1000"))
    min_interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=25, server_default=text("25"))
    max_interval_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=45, server_default=text("45"))
    cooldown_hours: Mapped[int] = mapped_column(Integer, nullable=False, default=24, server_default=text("24"))
    circuit_state: Mapped[str] = mapped_column(
        String(32), nullable=False, default="closed", server_default=text("'closed'"),
    )
    circuit_opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    circuit_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    circuit_reason: Mapped[str | None] = mapped_column(Text, nullable=True)
    last_fetch_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=func.now(), server_default=func.now(),
    )


class ZjwSolutionBackfillRun(Base):
    """单题慢补解析执行与配额审计记录，由部分唯一索引强制全局单并发。"""

    __tablename__ = "zjw_solution_backfill_runs"
    __table_args__ = (
        CheckConstraint(
            "status IN ('running', 'succeeded', 'rate_limited', 'auth_required', 'failed', 'skipped')",
            name="ck_zjw_backfill_runs_status",
        ),
        Index(
            "uq_zjw_backfill_global_running",
            text("(1)"),
            unique=True,
            postgresql_where=text("status = 'running'"),
        ),
        Index("idx_zjw_backfill_runs_quota", "quota_date", "counted_against_quota"),
        Index("idx_zjw_backfill_runs_candidate_status", "candidate_id", "status", "started_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    candidate_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("question_candidates.id", ondelete="CASCADE"), nullable=False,
    )
    import_job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), ForeignKey("import_jobs.id", ondelete="CASCADE"), nullable=False,
    )
    question_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("questions.id", ondelete="SET NULL"), nullable=True,
    )
    question_key: Mapped[str] = mapped_column(String(64), nullable=False)
    quota_date: Mapped[date] = mapped_column(Date, nullable=False)
    counted_against_quota: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default=text("true"),
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    error_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    error_message: Mapped[str | None] = mapped_column(Text, nullable=True)
    started_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=func.now(), server_default=func.now(),
    )
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
