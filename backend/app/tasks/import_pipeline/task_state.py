"""导入流水线任务和文件状态工具。"""

from datetime import datetime, timezone

from app.models.file import File, ParseStatus
from app.models.processing_task import (
    PipelineStep,
    ProcessingTask,
    TaskStage,
    TaskStatus,
    coarse_step,
)
from app.tasks.import_pipeline.errors import PipelineCanceled
from app.tasks.import_pipeline.stage_state import (
    init_stages,
    set_stage,
    step_progress_from_stage,
)


def raise_if_canceled(session, task: ProcessingTask) -> None:
    """检测任务是否已取消。

    参数:
        session: 当前数据库会话。
        task: 待检查的处理任务。

    异常:
        PipelineCanceled: 任务已被用户取消。
    """

    # 长耗时阶段之间都刷新任务状态，保证用户取消后不会继续落库新产物。
    session.refresh(task)
    if task.status == TaskStatus.canceled:
        raise PipelineCanceled("用户取消导入")


def update_stage(
    session,
    task: ProcessingTask,
    file: File,
    stage: TaskStage,
    progress: float,
    parse_status: ParseStatus | None = None,
):
    """推进任务内部阶段并可同步文件解析状态。

    参数:
        session: 当前数据库会话。
        task: 被更新的任务。
        file: 任务对应文件。
        stage: 后台任务内部阶段。
        progress: 总任务进度。
        parse_status: 需要同步到文件的解析状态。
    """

    # 这里同时推进 task 和 file.parse_status，前端文件列表不用再推断后台任务内部状态。
    raise_if_canceled(session, task)
    task.current_stage = stage
    task.progress = progress
    step = coarse_step(stage)
    if step is not None:
        set_stage(
            session,
            task,
            step,
            status=TaskStatus.running,
            progress=step_progress_from_stage(stage, progress),
        )
        task.current_stage = stage
    if parse_status:
        file.parse_status = parse_status
    session.commit()


def fail_task(session, task: ProcessingTask, file: File, error_code: str, message: str):
    """把任务和文件统一标记为失败。

    参数:
        session: 当前数据库会话。
        task: 失败的任务。
        file: 任务对应文件。
        error_code: 业务错误码字符串。
        message: 错误说明。
    """

    # 任何阶段失败都必须同步写 task 和 file，保证轮询页、文件库、批次统计看到同一个结论。
    step = coarse_step(task.current_stage)
    if step is not None:
        set_stage(
            session,
            task,
            step,
            status=TaskStatus.failed,
            error=message,
        )
    task.status = TaskStatus.failed
    task.error_code = error_code
    task.error_message = message
    task.finished_at = datetime.now(timezone.utc)
    file.parse_status = ParseStatus.failed
    file.error_code = error_code
    file.error_message = message
    session.commit()


def mark_task_running(
    session,
    task: ProcessingTask,
    *,
    step: PipelineStep,
    celery_task_id: str | None = None,
) -> None:
    """把任务标记为某个三阶段正在运行。

    参数:
        session: 当前数据库会话。
        task: 被更新的处理任务。
        step: 当前启动的三阶段。
        celery_task_id: 实际执行阶段的 Celery 任务 id。
    """

    # 单阶段任务启动时写入 celery_task_id，暂停/取消时才能定位正在运行的 Celery 任务。
    if not task.stages:
        task.stages = init_stages()
    task.status = TaskStatus.running
    task.started_at = task.started_at or datetime.now(timezone.utc)
    task.celery_task_id = celery_task_id or task.celery_task_id
    set_stage(
        session,
        task,
        step,
        status=TaskStatus.running,
        progress=float((task.stages or {}).get(step.value, {}).get("progress") or 0.0),
        celery_task_id=celery_task_id,
    )
    session.commit()


def mark_dispatcher_active(
    session,
    task: ProcessingTask,
    *,
    celery_task_id: str | None = None,
) -> None:
    """记录调度任务已启动。

    参数:
        session: 当前数据库会话。
        task: 被调度的总任务。
        celery_task_id: 当前调度任务的 Celery id。
    """

    # dispatcher 本身不执行业务，只记录当前 Celery id 并决定下一阶段任务。
    task.started_at = task.started_at or datetime.now(timezone.utc)
    task.celery_task_id = celery_task_id or task.celery_task_id
    session.commit()
