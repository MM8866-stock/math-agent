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
    """异步任务类型。

    用途:
        区分首次解析、文件重试和单题 LLM 纠错任务。
    """

    # task_type 区分首次解析、重试解析和单题纠错，便于前端展示任务来源。
    parse_file = "parse_file"
    retry_file = "retry_file"
    llm_correct = "llm_correct"


class TaskStatus(str, enum.Enum):
    """异步任务生命周期状态。

    用途:
        给前端轮询接口和批量导入看板展示任务是否排队、运行、完成、失败或取消。
    """

    # TaskStatus 是异步任务生命周期；文件状态会按任务结果同步推进。
    queued = "queued"
    running = "running"
    succeeded = "succeeded"
    failed = "failed"
    canceled = "canceled"


class TaskStage(str, enum.Enum):
    """后台任务内部细粒度阶段。

    用途:
        记录任务当前动作，再由 API 折叠成用户可理解的三阶段进度。
    """

    # 细粒度 stage 记录后台任务当前动作，API 会再折叠成三阶段导入进度。
    preprocessing = "preprocessing"
    mineru_submitting = "mineru_submitting"
    mineru_polling = "mineru_polling"
    normalizing = "normalizing"
    splitting = "splitting"
    binding = "binding"
    classifying = "classifying"
    llm_correcting = "llm_correcting"


class PipelineStep(str, enum.Enum):
    """用户视角的导入三阶段。

    用途:
        对应前端 MinerU 解析、切题、分类三个页面和断点重试目标。
    """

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
    # 将后台任务内部 stage 映射到用户可理解的三阶段 step。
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
    """把后台任务内部阶段转换成用户视角三阶段。

    参数:
        stage: 当前后台任务阶段；None 表示任务尚未进入具体阶段。

    返回:
        对应的 PipelineStep；无法映射时返回 None。
    """

    # 任务详情接口使用粗粒度 step，避免前端理解过多后台任务内部状态。
    if stage is None:
        return None
    return STEP_BY_STAGE.get(stage)


class ProcessingTask(Base):
    """前端可轮询的异步任务记录。

    字段说明:
        file_id/task_type/status/current_stage: 任务归属和当前状态。
        progress/stages: 总进度和三阶段进度载荷。
        retry_from/target_step: 断点重试和阶段目标。
        celery_task_id: 用于暂停/取消时定位实际 Celery 任务。
    """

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
    page_range: Mapped[dict | None] = mapped_column(JSON)  # 后续页级重试预留字段
    error_code: Mapped[str | None] = mapped_column(String(64))
    error_message: Mapped[str | None] = mapped_column(Text)
    celery_task_id: Mapped[str | None] = mapped_column(String(256))
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
