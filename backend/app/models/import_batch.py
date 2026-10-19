"""Shared import discovery batches."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, DateTime, Index, Integer, String, func
from sqlalchemy.dialects.postgresql import ENUM as PGEnum
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.utils.tracing import get_trace_id


class ImportBatchDiscoveryStatus(str, enum.Enum):
    """导入发现批次的状态枚举：待处理/进行中/暂停/完成/失败/取消。"""
    pending = "pending"
    running = "running"
    paused = "paused"
    completed = "completed"
    failed = "failed"
    cancelled = "cancelled"


class ImportBatchExecutionStatus(str, enum.Enum):
    idle = "idle"
    running = "running"
    paused = "paused"
    completed = "completed"
    cancelled = "cancelled"


class ImportBatch(Base):
    """一次来源发现批次的统计与租约：记录扫描页数、发现/新建/跳过重复数，用 version 做乐观锁。"""
    __tablename__ = "import_batches"
    __table_args__ = (
        Index("idx_import_batches_execution_status", "execution_status", "updated_at"),
        CheckConstraint(
            "pages_scanned >= 0 AND discovered_count >= 0 AND created_count >= 0 "
            "AND duplicate_skipped_count >= 0 AND restricted_count >= 0",
            name="ck_import_batches_counts_nonnegative",
        ),
        Index(
            "idx_import_batches_status_updated", "discovery_status", "updated_at"
        ),
        Index(
            "idx_import_batches_created_by_created", "created_by", "created_at"
        ),
        Index(
            "idx_import_batches_discovery_lease",
            "discovery_status",
            "discovery_lease_expires_at",
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    trace_id: Mapped[str | None] = mapped_column(
        String(32), nullable=True, default=get_trace_id
    )
    created_by: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    source: Mapped[str] = mapped_column(String(64), nullable=False)
    input_payload: Mapped[dict] = mapped_column(JSONB, nullable=False)
    discovery_status: Mapped[ImportBatchDiscoveryStatus] = mapped_column(
        PGEnum(
            ImportBatchDiscoveryStatus,
            name="import_batch_discovery_status_enum",
            create_type=False,
        ),
        nullable=False,
        server_default="pending",
    )
    execution_status: Mapped[ImportBatchExecutionStatus] = mapped_column(
        PGEnum(ImportBatchExecutionStatus, name="import_batch_execution_status_enum", create_type=False),
        nullable=False, server_default="idle",
    )
    execution_error: Mapped[dict | None] = mapped_column(JSONB)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    paused_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    pages_scanned: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    discovered_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    created_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    duplicate_skipped_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    restricted_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    error_summary: Mapped[dict | None] = mapped_column(JSONB)
    discovery_run_token: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    discovery_lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    __mapper_args__ = {"version_id_col": version}
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
