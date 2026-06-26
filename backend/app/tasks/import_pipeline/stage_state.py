"""导入流水线三阶段进度状态工具。"""

from datetime import datetime, timezone

from app.models.processing_task import (
    PipelineStep,
    ProcessingTask,
    STAGE_ORDER,
    TaskStage,
    TaskStatus,
)

_STEP_WEIGHT = {
    # 前端总进度按业务阶段加权展示：MinerU 最耗时，切题次之，分类通常较短。
    PipelineStep.mineru: (0.0, 0.40),
    PipelineStep.split: (0.40, 0.80),
    PipelineStep.classify: (0.80, 1.0),
}

_FINAL_STAGE_BY_STEP = {
    PipelineStep.mineru: TaskStage.normalizing,
    PipelineStep.split: TaskStage.binding,
    PipelineStep.classify: TaskStage.classifying,
}


def init_stages() -> dict[str, dict]:
    """创建三阶段任务进度的默认载荷。

    返回:
        包含 mineru、split、classify 三个阶段默认状态的字典。
    """

    # 总任务的 stages 字段是前端三阶段进度条的唯一数据源。
    return {
        step.value: {
            "status": TaskStatus.queued.value,
            "progress": 0.0,
            "celery_task_id": None,
            "finished_at": None,
            "error": None,
        }
        for step in STAGE_ORDER
    }


def stage_weight(step: PipelineStep) -> tuple[float, float]:
    """读取三阶段在总进度中的权重区间。

    参数:
        step: 用户视角三阶段名称。

    返回:
        该阶段在总进度中的起止比例。
    """

    return _STEP_WEIGHT[step]


def ensure_stages(task: ProcessingTask) -> dict[str, dict]:
    """确保任务包含完整三阶段进度载荷。

    参数:
        task: 需要补全 stages 字段的任务。

    返回:
        包含三个阶段的 stages 字典。
    """

    # 兼容旧任务或中途创建失败的任务，缺哪个阶段就补哪个阶段的默认载荷。
    stages = dict(task.stages or {})
    changed = False
    for step in STAGE_ORDER:
        if step.value not in stages or not isinstance(stages[step.value], dict):
            stages[step.value] = {
                "status": TaskStatus.queued.value,
                "progress": 0.0,
                "celery_task_id": None,
                "finished_at": None,
                "error": None,
            }
            changed = True
    if changed or task.stages is None:
        task.stages = stages
    return stages


def step_progress_from_stage(stage: TaskStage, progress: float) -> float:
    """把内部阶段进度折算为当前三阶段进度。

    参数:
        stage: 后台任务内部阶段。
        progress: 总任务进度。

    返回:
        当前三阶段内的 0 到 1 进度。
    """

    # 后台任务内部 stage 进度要折算到当前三阶段 step 内，避免前端进度条跳跃。
    if stage == TaskStage.preprocessing:
        return 0.05 if progress <= 0.05 else 0.10
    if stage == TaskStage.mineru_submitting:
        return 0.10
    if stage == TaskStage.mineru_polling:
        return 0.70
    if stage == TaskStage.normalizing:
        return 1.0
    if stage == TaskStage.splitting:
        return max(0.0, min(0.95, (progress - 0.65) / 0.20))
    if stage == TaskStage.binding:
        return 1.0
    if stage == TaskStage.classifying:
        return max(0.0, min(1.0, (progress - 0.95) / 0.05))
    if stage == TaskStage.llm_correcting:
        return max(0.0, min(1.0, progress))
    return max(0.0, min(1.0, progress))


def update_umbrella(session, task: ProcessingTask) -> None:
    """根据三阶段载荷重算总任务状态。

    参数:
        session: 当前数据库会话。
        task: 需要刷新总状态的任务记录。
    """

    stages = ensure_stages(task)
    total_progress = 0.0
    failed_step: PipelineStep | None = None
    canceled_step: PipelineStep | None = None
    latest_succeeded: PipelineStep | None = None
    all_succeeded = True
    any_running = False

    for step in STAGE_ORDER:
        # 总任务是前端轮询入口，真实执行状态来自每个粗阶段的 stages 载荷。
        entry = stages[step.value]
        status = str(entry.get("status") or TaskStatus.queued.value)
        step_progress = max(0.0, min(1.0, float(entry.get("progress") or 0.0)))
        start, end = stage_weight(step)
        span = end - start

        if status == TaskStatus.succeeded.value:
            total_progress += span
            latest_succeeded = step
            continue

        all_succeeded = False
        if status == TaskStatus.running.value:
            total_progress += span * step_progress
            any_running = True
        elif status == TaskStatus.failed.value:
            total_progress += span * step_progress
            failed_step = step
        elif status == TaskStatus.canceled.value:
            total_progress += span * step_progress
            canceled_step = step

    task.progress = round(min(total_progress, 1.0), 6)

    if failed_step is not None:
        task.status = TaskStatus.failed
    elif canceled_step is not None:
        task.status = TaskStatus.canceled
    elif all_succeeded:
        task.status = TaskStatus.succeeded
        task.progress = 1.0
    elif any_running:
        task.status = TaskStatus.running
    else:
        task.status = TaskStatus.queued

    if failed_step is not None:
        task.current_stage = _FINAL_STAGE_BY_STEP[failed_step]
    elif canceled_step is not None:
        task.current_stage = _FINAL_STAGE_BY_STEP[canceled_step]
    elif latest_succeeded is not None:
        task.current_stage = _FINAL_STAGE_BY_STEP[latest_succeeded]


def set_stage(
    session,
    task: ProcessingTask,
    step: PipelineStep,
    *,
    status: TaskStatus | str,
    progress: float | None = None,
    error: str | None = None,
    celery_task_id: str | None = None,
):
    """更新单个三阶段状态并刷新总任务视图。

    参数:
        session: 当前数据库会话。
        task: 被更新的任务。
        step: 用户视角的三阶段名称。
        status: 阶段状态。
        progress: 阶段内进度。
        error: 阶段错误信息。
        celery_task_id: 实际执行该阶段的 Celery 任务 id。
    """

    # 每次更新粗阶段后都重算总任务，让任务详情和批量列表保持同一套状态。
    stages = ensure_stages(task)
    entry = dict(stages.get(step.value) or {})
    entry["status"] = status.value if isinstance(status, TaskStatus) else str(status)
    if progress is not None:
        entry["progress"] = max(0.0, min(1.0, float(progress)))
    if celery_task_id is not None:
        entry["celery_task_id"] = celery_task_id
    if error is not None or entry["status"] in {
        TaskStatus.failed.value,
        TaskStatus.canceled.value,
    }:
        # 失败/取消阶段保留错误信息；重新 running 或 succeeded 时清掉旧错误。
        entry["error"] = error
    elif entry["status"] in {TaskStatus.running.value, TaskStatus.succeeded.value}:
        entry["error"] = None
    if entry["status"] in {
        TaskStatus.succeeded.value,
        TaskStatus.failed.value,
        TaskStatus.canceled.value,
    }:
        entry["finished_at"] = datetime.now(timezone.utc).isoformat()
    else:
        entry["finished_at"] = None
    stages[step.value] = entry
    task.stages = stages
    update_umbrella(session, task)
