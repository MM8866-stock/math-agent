"""导入流水线调度判断工具。"""

import uuid

from sqlalchemy import func, select

from app.models.ocr_block import OcrBlock
from app.models.parsed_page import ParsedPage
from app.models.processing_task import (
    PipelineStep,
    ProcessingTask,
    STAGE_ORDER,
    TaskStatus,
)
from app.models.question_draft import QuestionDraft
from app.services.zjw.pipeline_bridge import has_zjw_render_context, load_current_zjw_draft_ids
from app.tasks.import_pipeline.stage_state import ensure_stages, set_stage


def has_mineru_artifacts(session, file_uuid: uuid.UUID) -> bool:
    """判断文件是否已有可继续切题的 MinerU 产物。

    参数:
        session: 当前数据库会话。
        file_uuid: 文件 id。

    返回:
        同时存在 OCR 块和页级记录时返回 True。
    """

    # 判断是否可从切题阶段继续：必须同时存在 OCR 块和页级 ParsedPage。
    block_count = session.execute(
        select(func.count(OcrBlock.id)).where(OcrBlock.file_id == file_uuid)
    ).scalar_one()
    page_count = session.execute(
        select(func.count(ParsedPage.id)).where(ParsedPage.file_id == file_uuid)
    ).scalar_one()
    return bool(block_count and page_count)


def load_draft_ids(session, file_uuid: uuid.UUID) -> list[str]:
    """读取某个文件下的草稿 id 列表。

    参数:
        session: 当前数据库会话。
        file_uuid: 文件 id。

    返回:
        草稿 id 字符串列表。
    """

    # 分类阶段只需要草稿 id 列表，真正草稿内容由批次线程自己的 session 读取。
    return [
        str(draft_id)
        for draft_id in session.execute(
            select(QuestionDraft.id).where(QuestionDraft.file_id == file_uuid)
        ).scalars().all()
    ]


def load_classification_draft_ids(
    session,
    *,
    task: ProcessingTask,
    file_uuid: uuid.UUID,
) -> list[str]:
    """Load the draft ids that should be classified for this task."""

    if has_zjw_render_context(session, tenant_id=task.tenant_id, file_id=file_uuid):
        return load_current_zjw_draft_ids(
            session,
            tenant_id=task.tenant_id,
            file_id=file_uuid,
            task_id=task.id,
        )
    return load_draft_ids(session, file_uuid)


def target_step_reached(task: ProcessingTask, step: PipelineStep) -> bool:
    """判断当前阶段是否已经达到用户指定的目标阶段。

    参数:
        task: 当前处理任务。
        step: 刚完成或正在判断的三阶段。

    返回:
        当前阶段顺序大于等于 target_step 时返回 True。
    """

    # target_step 让用户只跑到某一阶段停住，例如先完成 MinerU 再稍后切题。
    target_raw = (task.target_step or "").strip().lower()
    if not target_raw:
        return False
    try:
        target = PipelineStep(target_raw)
    except ValueError:
        return False
    return STAGE_ORDER.index(step) >= STAGE_ORDER.index(target)


def resolve_dispatch_step(
    session,
    task: ProcessingTask,
    file_uuid: uuid.UUID,
) -> PipelineStep | None:
    """根据断点参数和现有产物决定下一步调度阶段。

    参数:
        session: 当前数据库会话。
        task: 当前处理任务。
        file_uuid: 文件 id。

    返回:
        下一步要执行的三阶段；全部完成时返回 None。
    """

    # 调度器根据“用户想从哪一步开始”和“数据库里已有哪类产物”决定下一步。
    # 这让暂停/重试可以安全地从 split 或 classify 继续，而不是盲目重跑全流程。
    stages = ensure_stages(task)
    retry_from = (task.retry_from or "").strip().lower()

    if retry_from == PipelineStep.classify.value:
        if str((stages.get(PipelineStep.classify.value) or {}).get("status")) == TaskStatus.succeeded.value:
            return None
        if load_classification_draft_ids(session, task=task, file_uuid=file_uuid):
            return PipelineStep.classify
        if has_mineru_artifacts(session, file_uuid):
            return PipelineStep.split
        return PipelineStep.mineru

    if retry_from == PipelineStep.split.value:
        if str((stages.get(PipelineStep.split.value) or {}).get("status")) == TaskStatus.succeeded.value:
            return PipelineStep.classify
        if has_mineru_artifacts(session, file_uuid):
            return PipelineStep.split
        return PipelineStep.mineru

    if str((stages.get(PipelineStep.mineru.value) or {}).get("status")) != TaskStatus.succeeded.value:
        return PipelineStep.mineru
    if str((stages.get(PipelineStep.split.value) or {}).get("status")) != TaskStatus.succeeded.value:
        return PipelineStep.split
    if str((stages.get(PipelineStep.classify.value) or {}).get("status")) != TaskStatus.succeeded.value:
        return PipelineStep.classify
    return None


def queue_stage_task(
    session,
    task: ProcessingTask,
    *,
    step: PipelineStep,
    file_id: str,
    task_id: str,
    stage_tasks: dict[PipelineStep, object],
):
    """把某个单阶段任务加入 Celery 队列。

    参数:
        session: 当前数据库会话。
        task: 当前处理任务。
        step: 要入队的三阶段。
        file_id: 文件 id 字符串。
        task_id: 处理任务 id 字符串。
        stage_tasks: 三阶段到 Celery task 对象的映射。

    返回:
        Celery 入队结果对象。
    """

    # 阶段任务单独入队，便于暂停/重试时只重跑当前阶段而非整条流水线。
    stage_task = stage_tasks.get(step)
    if stage_task is None:
        raise ValueError(f"Unsupported next step: {step}")
    result = stage_task.delay(file_id, task_id)
    task.celery_task_id = result.id
    set_stage(
        session,
        task,
        step,
        status=TaskStatus.queued,
        celery_task_id=result.id,
    )
    session.commit()
    return result


def queue_dispatcher(
    session,
    task: ProcessingTask,
    *,
    file_id: str,
    task_id: str,
    dispatcher_task,
):
    """把调度任务加入 Celery 队列。

    参数:
        session: 当前数据库会话。
        task: 当前处理任务。
        file_id: 文件 id 字符串。
        task_id: 处理任务 id 字符串。
        dispatcher_task: 调度器 Celery task 对象。

    返回:
        Celery 入队结果对象。
    """

    # dispatcher 用来串联三阶段；阶段任务完成后会再次入队 dispatcher 决定下一步。
    result = dispatcher_task.delay(file_id, task_id)
    task.celery_task_id = result.id
    session.commit()
    return result
