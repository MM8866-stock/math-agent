"""Per-paper import and reprocessing jobs."""

import enum
import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import Boolean, CheckConstraint, DateTime, ForeignKey, Index, Integer, Numeric, String, func, text
from sqlalchemy.dialects.postgresql import ENUM as PGEnum
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.utils.tracing import get_trace_id


class ImportJobType(str, enum.Enum):
    """导入任务类型枚举：首次导入/重新解析/重新拆分。"""
    initial_import = "initial_import"
    reparse = "reparse"
    resplit = "resplit"


class ImportJobStatus(str, enum.Enum):
    """导入任务状态枚举：排队/进行中/成功/失败/取消/跳过重复/结果已删/待区域审核。"""
    queued = "queued"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"
    cancelled = "cancelled"
    skipped_duplicate = "skipped_duplicate"
    result_deleted = "result_deleted"
    awaiting_region_review = "awaiting_region_review"


class ImportJobStage(str, enum.Enum):
    """导入阶段枚举：从准备 PDF、MinerU 解析到拆题、向量、去重、路由与裁图。"""
    preparing_pdf = "preparing_pdf"
    mineru = "mineru"
    splitting = "splitting"
    embedding = "embedding"
    deduplicating = "deduplicating"
    routing = "routing"
    locating_questions = "locating_questions"
    cropping_questions = "cropping_questions"
    awaiting_region_review = "awaiting_region_review"
    extracting_questions = "extracting_questions"


class ImportJob(Base):
    """单篇试卷的导入或重处理任务：同一试卷只允许一个未结束任务，按阶段保存输入输出与进度。"""
    __tablename__ = "import_jobs"
    __table_args__ = (
        CheckConstraint(
            "progress >= 0 AND progress <= 1", name="ck_import_jobs_progress_range"
        ),
        CheckConstraint("retry_count >= 0", name="ck_import_jobs_retry_nonnegative"),
        CheckConstraint(
            "detached_batch_creator_id IS NULL OR (batch_id IS NULL AND job_type = 'initial_import')",
            name="ck_import_jobs_detached_creator",
        ),
        Index("idx_import_jobs_batch_created", "batch_id", "created_at"),
        Index("idx_import_jobs_paper_created", "paper_id", "created_at"),
        Index("idx_import_jobs_status_updated", "status", "updated_at"),
        Index(
            "uq_import_jobs_one_running_per_paper",
            "paper_id",
            unique=True,
            postgresql_where=text("status IN ('queued', 'running', 'awaiting_region_review')"),
        ),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    trace_id: Mapped[str | None] = mapped_column(
        String(32), nullable=True, default=get_trace_id
    )
    batch_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("import_batches.id", ondelete="SET NULL"),
        nullable=True,
    )
    # 仅由已取消的组卷网批次解绑事务保存，不能从请求或识别快照推断。
    detached_batch_creator_id: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True))
    paper_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey("papers.id", ondelete="RESTRICT"),
        nullable=False,
    )
    job_type: Mapped[ImportJobType] = mapped_column(
        PGEnum(ImportJobType, name="import_job_type_enum", create_type=False),
        nullable=False,
    )
    parent_job_id: Mapped[uuid.UUID | None] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("import_jobs.id", ondelete="SET NULL")
    )
    source_url: Mapped[str | None] = mapped_column(String(2048))
    discovered_from_url: Mapped[str | None] = mapped_column(String(2048))
    status: Mapped[ImportJobStatus] = mapped_column(
        PGEnum(ImportJobStatus, name="import_job_status_enum", create_type=False),
        nullable=False,
        server_default="queued",
    )
    current_stage: Mapped[ImportJobStage | None] = mapped_column(
        PGEnum(ImportJobStage, name="import_job_stage_enum", create_type=False)
    )
    progress: Mapped[Decimal] = mapped_column(
        Numeric(5, 4), nullable=False, server_default="0"
    )
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_detail: Mapped[dict | None] = mapped_column(JSONB)
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    retry_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0"
    )
    stage_states: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    stage_inputs: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    stage_outputs: Mapped[dict] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    celery_task_id: Mapped[str | None] = mapped_column(String(256))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )
