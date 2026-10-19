"""Embedding rebuild state for model-binding switches."""

import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, Numeric, String, Text, func
from sqlalchemy.dialects.postgresql import ENUM as PGEnum
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.utils.tracing import get_trace_id


class EmbeddingRebuildStatus(str, enum.Enum):
    """向量重建任务状态枚举：排队/进行中/失败/取消/可切换/已完成。"""
    queued = "queued"
    running = "running"
    failed = "failed"
    cancelled = "cancelled"
    ready_to_switch = "ready_to_switch"
    completed = "completed"


class EmbeddingRebuildJob(Base):
    """模型绑定切换时的向量重建任务：记录新旧绑定、进度计数与取消标记，两个绑定必须不同。"""
    __tablename__ = "embedding_rebuild_jobs"
    __table_args__ = (
        CheckConstraint(
            "total_count >= 0 AND processed_count >= 0 AND failed_count >= 0 "
            "AND retry_count >= 0",
            name="ck_embedding_rebuild_jobs_counts_nonnegative",
        ),
        CheckConstraint(
            "progress >= 0 AND progress <= 1",
            name="ck_embedding_rebuild_jobs_progress_range",
        ),
        CheckConstraint(
            "old_binding_id <> new_binding_id",
            name="ck_embedding_rebuild_jobs_distinct_bindings",
        ),
        Index(
            "idx_embedding_rebuild_jobs_status_updated", "status", "updated_at"
        ),
        Index("idx_embedding_rebuild_jobs_new_binding", "new_binding_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    trace_id: Mapped[str | None] = mapped_column(
        String(32), nullable=True, default=get_trace_id
    )
    old_binding_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("model_bindings.id", ondelete="RESTRICT"),
        nullable=False,
    )
    new_binding_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("model_bindings.id", ondelete="RESTRICT"),
        nullable=False,
    )
    status: Mapped[EmbeddingRebuildStatus] = mapped_column(
        PGEnum(
            EmbeddingRebuildStatus,
            name="embedding_rebuild_status_enum",
            create_type=False,
        ),
        nullable=False,
        server_default="queued",
    )
    total_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    processed_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    failed_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    progress: Mapped[Decimal] = mapped_column(
        Numeric(5, 4), nullable=False, server_default="0"
    )
    current_error: Mapped[str | None] = mapped_column(Text)
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    retry_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    created_by: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
