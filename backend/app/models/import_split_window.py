"""Source-only checkpoint metadata; response bodies live in controlled artifacts."""

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class ImportSplitWindow(Base):
    """题目拆分窗口的检查点：只存源信息与哈希，按 job_id+window_hash 唯一，同一任务至多一个 running。"""
    __tablename__ = "import_split_windows"
    __table_args__ = (
        UniqueConstraint("job_id", "window_hash", name="uq_import_split_job_window"),
        CheckConstraint(
            "state IN ('pending', 'running', 'validated', 'failed', 'superseded', 'cancelled')",
            name="ck_import_split_state",
        ),
        CheckConstraint(
            "attempts_used >= 0 AND attempts_used <= 3 AND consumed_units >= 0 AND runtime_ms >= 0",
            name="ck_import_split_counters",
        ),
        CheckConstraint(
            "char_length(window_hash) = 64 AND char_length(source_hash) = 64 AND char_length(config_hash) = 64",
            name="ck_import_split_hashes",
        ),
        CheckConstraint(
            "state <> 'validated' OR result_artifact_id IS NOT NULL",
            name="ck_import_split_result",
        ),
        Index(
            "uq_import_split_running",
            "job_id",
            unique=True,
            postgresql_where=text("state = 'running'"),
        ),
    )
    id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    job_id: Mapped[uuid.UUID] = mapped_column(
        UUID(as_uuid=True),
        ForeignKey("import_jobs.id", ondelete="CASCADE"),
        nullable=False,
    )
    plan_version: Mapped[str] = mapped_column(String(32), nullable=False)
    window_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    source_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    config_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    core: Mapped[dict] = mapped_column(JSONB, nullable=False)
    visible: Mapped[dict] = mapped_column(JSONB, nullable=False)
    state: Mapped[str] = mapped_column(
        String(16), nullable=False, default="pending", server_default="pending"
    )
    execution_token: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    lease_until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts_used: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    consumed_units: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    runtime_ms: Mapped[int] = mapped_column(
        BigInteger, nullable=False, default=0, server_default="0"
    )
    result_artifact_id: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("processing_artifacts.id", ondelete="RESTRICT")
    )
    superseded_by: Mapped[uuid.UUID | None] = mapped_column(
        UUID(as_uuid=True), ForeignKey("import_split_windows.id", ondelete="SET NULL")
    )
    last_error_code: Mapped[str | None] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
