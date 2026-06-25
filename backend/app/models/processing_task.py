"""processing_tasks table — async task persistence for frontend polling."""

import enum
import uuid
from datetime import datetime

from sqlalchemy import (
    JSON,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    String,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class TaskType(str, enum.Enum):
    # task_type 区分首次解析、重试解析和单题纠错，便于前端展示任务来源。
    parse_file = "parse_file"
    retry_file = "retry_file"
    llm_correct = "llm_correct"


class TaskStatus(str, enum.Enum):
    # TaskStatus 是异步任务生命周期；文件状态会按任务结果同步推进。
    queued = "queued"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"
    canceled = "canceled"


class TaskStage(str, enum.Enum):
    # 细粒度 stage 记录 worker 当前动作，API 会再折叠成三阶段导入进度。
    preprocessing = "preprocessing"
    mineru_submitting = "mineru_submitting"
    mineru_polling = "mineru_polling"
    normalizing = "normalizing"
    splitting = "splitting"
    binding = "binding"
    classifying = "classifying"
    llm_correcting = "llm_correcting"


class PipelineStep(str, enum.Enum):
    # 三阶段 step 是产品视角：MinerU 解析、切题、分类。
    mineru = "mineru"
    split = "split"
    classify = "classify"


STAGE_ORDER = [
    # 前端阶段页按这个顺序渲染进度条和重试入口。
    PipelineStep.mineru,
    PipelineStep.split,
    PipelineStep.classify,
]

STEP_BY_STAGE = {
    # 将 worker 内部 stage 映射到用户可理解的三阶段 step。
    TaskStage.preprocessing: PipelineStep.mineru,
    TaskStage.mineru_submitting: PipelineStep.mineru,
    TaskStage.mineru_polling: PipelineStep.mineru,
    TaskStage.normalizing: PipelineStep.mineru,
    TaskStage.splitting: PipelineStep.split,
    TaskStage.binding: PipelineStep.split,
    TaskStage.classifying: PipelineStep.classify,
    TaskStage.llm_correcting: PipelineStep.classify,
}


def coarse_step(stage: TaskStage | None) -> PipelineStep | None:
    # 任务详情接口使用粗粒度 step，避免前端理解过多 worker 内部状态。
    if stage is None:
        return None
    return STEP_BY_STAGE.get(stage)


class ProcessingTask(Base):
    __tablename__ = "processing_tasks"

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    tenant_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    user_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), nullable=False)
    file_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("files.id"), nullable=False
    )
    task_type: Mapped[TaskType] = mapped_column(
        Enum(TaskType, name="task_type_enum"), nullable=False
    )
    status: Mapped[TaskStatus] = mapped_column(
        Enum(TaskStatus, name="task_status_enum"),
        nullable=False,
        default=TaskStatus.queued,
    )
    current_stage: Mapped[TaskStage | None] = mapped_column(
        Enum(TaskStage, name="task_stage_enum")
    )
    progress: Mapped[float] = mapped_column(Float, default=0.0)
    retry_from: Mapped[str | None] = mapped_column(String(64))
    target_step: Mapped[str | None] = mapped_column(String(64))
    stages: Mapped[dict | None] = mapped_column(JSON)
    page_range: Mapped[dict | None] = mapped_column(JSON)  # reserved for MVP+
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    celery_task_id: Mapped[str | None] = mapped_column(String(256))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
