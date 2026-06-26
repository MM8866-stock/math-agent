"""Celery tasks — file parsing pipeline orchestration.

Uses sync SQLAlchemy sessions (from database.py sync engine).
Each stage updates processing_tasks.current_stage + progress + files.parse_status.
"""

import asyncio
import logging
import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select

from app.config import settings
from app.database import SyncSessionLocal
from app.models.file import File, ParseStatus
from app.models.ocr_block import OcrBlock
from app.models.parsed_page import ParsedPage
from app.models.processing_task import (
    PipelineStep,
    ProcessingTask,
    STAGE_ORDER,
    TaskStage,
    TaskStatus,
    coarse_step,
)
from app.models.question_draft import (
    QuestionDraft,
    QuestionType,
)
from app.services.content_hash import question_content_hash, question_stem_hash
from app.services.classification_service import apply_classification_batch
from app.services.ingestion_quality import apply_content_quality, record_ingestion_issues
from app.tasks.celery_app import celery_app
from app.tasks.import_pipeline.errors import (
    LlmClassificationPipelineError,
    LlmSplitPipelineError,
    PipelineCanceled,
)
from app.tasks.import_pipeline.stage_state import (
    ensure_stages as _ensure_stages,
    set_stage as _set_stage,
)
from app.tasks.import_pipeline.mineru_stage import run_mineru_stage as _run_mineru_stage
from app.tasks.import_pipeline.split_stage import run_split_stage as _run_split_stage
from app.tasks.import_pipeline.task_state import (
    fail_task as _fail_task,
    mark_dispatcher_active as _mark_dispatcher_active,
    mark_task_running as _mark_task_running,
    raise_if_canceled as _raise_if_canceled,
    update_stage as _update_stage,
)

logger = logging.getLogger(__name__)


def _classify_draft_batch_thread(
    draft_ids: list[str],
    *,
    file_id: str,
    task_id: str,
) -> tuple[int, list[tuple[str, str]]]:
    """Classify one draft batch in an isolated sync session for parallel calls."""
    # 每个分类批次在线程里使用独立 session，避免并发 LLM 调用共享 SQLAlchemy 状态。
    session = SyncSessionLocal()
    try:
        task = session.get(ProcessingTask, uuid.UUID(task_id))
        if task and task.status == TaskStatus.canceled:
            # 批次开始前再次看任务状态，确保用户暂停/取消能尽快停止后续分类。
            return 0, [(draft_id, "用户取消导入") for draft_id in draft_ids]
        drafts = [
            draft
            for draft_id in draft_ids
            if (draft := session.get(QuestionDraft, uuid.UUID(draft_id))) is not None
        ]
        succeeded, failed = apply_classification_batch(
            session,
            drafts,
            file_id=uuid.UUID(file_id),
            task_id=uuid.UUID(task_id),
            force_llm=False,
        )
        session.commit()
        return succeeded, [(str(draft_id), message) for draft_id, message in failed]
    except Exception as exc:
        session.rollback()
        message = str(exc) or type(exc).__name__
        try:
            # 批次级失败要落到每个草稿的元数据状态，否则审核页无法定位哪几题需要人工补。
            for draft_id in draft_ids:
                draft = session.get(QuestionDraft, uuid.UUID(draft_id))
                if draft:
                    from app.models.question_draft import ClassificationStatus, MetadataStatus

                    draft.classification_status = ClassificationStatus.failed
                    draft.metadata_status = MetadataStatus.failed
                    draft.classification_error = message
            session.commit()
        except Exception:
            session.rollback()
        return 0, [(draft_id, message) for draft_id in draft_ids]
    finally:
        session.close()


async def _run_parallel_classification(
    draft_ids: list[str],
    *,
    file_id: str,
    task_id: str,
    on_batch_done,
) -> tuple[int, list[tuple[str, str]]]:
    """并发执行草稿元数据分类。

    参数:
        draft_ids: 需要分类的草稿 id 列表。
        file_id: 草稿所属文件 id。
        task_id: 当前处理任务 id。
        on_batch_done: 单批完成后的进度回调。

    返回:
        成功数量，以及失败草稿 id 与错误信息列表。
    """

    # 分类批大小和并发数来自配置，避免一次文件题量过大时把 LLM 服务打满。
    batch_size = max(1, min(5, settings.LLM_CLASSIFICATION_BATCH_SIZE or 4))
    max_concurrency = max(1, settings.LLM_CLASSIFICATION_MAX_CONCURRENCY or 3)
    batches = [draft_ids[index:index + batch_size] for index in range(0, len(draft_ids), batch_size)]
    semaphore = asyncio.Semaphore(max_concurrency)
    completed = 0
    lock = asyncio.Lock()

    async def run_one(batch: list[str]) -> tuple[int, list[tuple[str, str]]]:
        """执行一个分类批次。

        参数:
            batch: 当前批次内的草稿 id 列表。

        返回:
            当前批次成功数量和失败列表。
        """

        nonlocal completed
        async with semaphore:
            # 真实分类是同步数据库写入，所以放到线程池里跑，外层 asyncio 只负责并发编排。
            result = await asyncio.to_thread(
                _classify_draft_batch_thread,
                batch,
                file_id=file_id,
                task_id=task_id,
            )
            async with lock:
                # 进度按批次完成数推进，供任务轮询接口估算“已处理题数”。
                completed += len(batch)
                on_batch_done(completed, len(draft_ids))
            return result

    results = await asyncio.gather(*(run_one(batch) for batch in batches))
    succeeded = sum(item[0] for item in results)
    failed: list[tuple[str, str]] = []
    for _success, batch_failed in results:
        failed.extend(batch_failed)
    return succeeded, failed


def _run_classify_stage(
    session,
    *,
    file_uuid: uuid.UUID,
    task_uuid: uuid.UUID,
    task: ProcessingTask,
    file: File,
    draft_ids: list[str],
) -> None:
    """执行草稿知识点和难度分类阶段。

    参数:
        session: 当前数据库会话。
        file_uuid: 草稿所属文件 id。
        task_uuid: 当前处理任务 id。
        task: 当前处理任务。
        file: 文件记录。
        draft_ids: 需要分类的草稿 id 列表。
    """

    # 分类失败不阻断文件进入审核；失败信息会落到草稿元数据状态，交给审核页处理。
    if draft_ids:
        def _classification_progress(done_items: int, total_items: int):
            """更新分类阶段题目级进度。

            参数:
                done_items: 已完成分类的题目数。
                total_items: 需要分类的题目总数。
            """

            # 分类阶段按题目数推进，和任务查询接口里的 current_item/total_items 对齐。
            if total_items <= 0:
                return
            _raise_if_canceled(session, task)
            task.current_stage = TaskStage.classifying
            task.progress = 0.95 + 0.05 * (done_items / total_items)
            _set_stage(
                session,
                task,
                PipelineStep.classify,
                status=TaskStatus.running,
                progress=max(0.0, min(1.0, done_items / total_items)),
            )
            task.current_stage = TaskStage.classifying
            session.commit()

        _raise_if_canceled(session, task)
        succeeded_count, failed_classifications = asyncio.run(
            _run_parallel_classification(
                draft_ids,
                file_id=str(file_uuid),
                task_id=str(task_uuid),
                on_batch_done=_classification_progress,
            )
        )
        if failed_classifications:
            logger.warning(
                "File %s classification finished with %d/%d failures",
                file_uuid,
                len(failed_classifications),
                len(draft_ids),
            )
        logger.info(
            "File %s classification finished: %d succeeded, %d failed",
            file_uuid,
            succeeded_count,
            len(failed_classifications),
        )

    file.parse_status = ParseStatus.review_pending
    file.error_code = None
    file.error_message = None
    _set_stage(
        session,
        task,
        PipelineStep.classify,
        status=TaskStatus.succeeded,
        progress=1.0,
    )
    task.status = TaskStatus.succeeded
    task.current_stage = TaskStage.classifying
    task.progress = 1.0
    task.finished_at = datetime.now(timezone.utc)
    session.commit()


def _has_mineru_artifacts(session, file_uuid: uuid.UUID) -> bool:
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


def _load_draft_ids(session, file_uuid: uuid.UUID) -> list[str]:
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


def _target_step_reached(task: ProcessingTask, step: PipelineStep) -> bool:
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


def _resolve_dispatch_step(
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
    stages = _ensure_stages(task)
    retry_from = (task.retry_from or "").strip().lower()

    if retry_from == PipelineStep.classify.value:
        if str((stages.get(PipelineStep.classify.value) or {}).get("status")) == TaskStatus.succeeded.value:
            return None
        if _load_draft_ids(session, file_uuid):
            return PipelineStep.classify
        if _has_mineru_artifacts(session, file_uuid):
            return PipelineStep.split
        return PipelineStep.mineru

    if retry_from == PipelineStep.split.value:
        if str((stages.get(PipelineStep.split.value) or {}).get("status")) == TaskStatus.succeeded.value:
            return PipelineStep.classify
        if _has_mineru_artifacts(session, file_uuid):
            return PipelineStep.split
        return PipelineStep.mineru

    if str((stages.get(PipelineStep.mineru.value) or {}).get("status")) != TaskStatus.succeeded.value:
        return PipelineStep.mineru
    if str((stages.get(PipelineStep.split.value) or {}).get("status")) != TaskStatus.succeeded.value:
        return PipelineStep.split
    if str((stages.get(PipelineStep.classify.value) or {}).get("status")) != TaskStatus.succeeded.value:
        return PipelineStep.classify
    return None


def _queue_stage_task(
    session,
    task: ProcessingTask,
    *,
    step: PipelineStep,
    file_id: str,
    task_id: str,
):
    """把某个单阶段任务加入 Celery 队列。

    参数:
        session: 当前数据库会话。
        task: 当前处理任务。
        step: 要入队的三阶段。
        file_id: 文件 id 字符串。
        task_id: 处理任务 id 字符串。

    返回:
        Celery 入队结果对象。
    """

    # 阶段任务单独入队，便于暂停/重试时只重跑当前阶段而非整条流水线。
    if step == PipelineStep.mineru:
        result = parse_mineru_task.delay(file_id, task_id)
    elif step == PipelineStep.split:
        result = split_questions_task.delay(file_id, task_id)
    elif step == PipelineStep.classify:
        result = classify_drafts_task.delay(file_id, task_id)
    else:
        raise ValueError(f"Unsupported next step: {step}")
    task.celery_task_id = result.id
    _set_stage(
        session,
        task,
        step,
        status=TaskStatus.queued,
        celery_task_id=result.id,
    )
    session.commit()
    return result


def _queue_dispatcher(
    session,
    task: ProcessingTask,
    *,
    file_id: str,
    task_id: str,
):
    """把调度任务加入 Celery 队列。

    参数:
        session: 当前数据库会话。
        task: 当前处理任务。
        file_id: 文件 id 字符串。
        task_id: 处理任务 id 字符串。

    返回:
        Celery 入队结果对象。
    """

    # dispatcher 用来串联三阶段；阶段任务完成后会再次入队 dispatcher 决定下一步。
    result = dispatch_import_pipeline.delay(file_id, task_id)
    task.celery_task_id = result.id
    session.commit()
    return result


def _run_pipeline_compat(file_id: str, task_id: str) -> None:
    """顺序执行完整导入流水线的兼容入口。

    参数:
        file_id: 要解析的文件 id。
        task_id: 对应的处理任务 id。
    """

    # 兼容旧的顺序执行入口，E2E 和本地调试仍可一次跑完整链路。
    file_uuid = uuid.UUID(file_id)
    task_uuid = uuid.UUID(task_id)

    session = SyncSessionLocal()
    try:
        file = session.get(File, file_uuid)
        task = session.get(ProcessingTask, task_uuid)
        if not file or not task:
            logger.error("File %s or Task %s not found", file_id, task_id)
            return
        if task.status == TaskStatus.canceled:
            logger.info("Pipeline canceled before start for file %s", file_id)
            return

        _mark_task_running(session, task, step=PipelineStep.mineru)
        storage_root = settings.STORAGE_ROOT / str(file_uuid)
        storage_root.mkdir(parents=True, exist_ok=True)

        _run_mineru_stage(session, file_uuid=file_uuid, task=task, file=file)
        drafts = _run_split_stage(
            session,
            file_uuid=file_uuid,
            task_uuid=task_uuid,
            task=task,
            file=file,
        )
        _run_classify_stage(
            session,
            file_uuid=file_uuid,
            task_uuid=task_uuid,
            task=task,
            file=file,
            draft_ids=[str(draft.id) for draft in drafts],
        )
        logger.info("Pipeline completed for file %s: %d drafts created", file_id, len(drafts))
    except PipelineCanceled:
        logger.info("Pipeline canceled for file %s", file_id)
        try:
            session.rollback()
            task = session.get(ProcessingTask, task_uuid)
            file = session.get(File, file_uuid)
            if task:
                step = coarse_step(task.current_stage)
                if step is not None:
                    _set_stage(
                        session,
                        task,
                        step,
                        status=TaskStatus.canceled,
                        error="用户取消导入",
                    )
                task.status = TaskStatus.canceled
                task.error_code = "CANCELED"
                task.error_message = "用户取消导入"
                task.finished_at = datetime.now(timezone.utc)
            if file:
                file.parse_status = ParseStatus.failed
                file.error_code = "CANCELED"
                file.error_message = "用户取消导入"
            session.commit()
        except Exception:
            session.rollback()
    except LlmSplitPipelineError as exc:
        logger.exception("Pipeline failed during LLM splitting for file %s", file_id)
        try:
            _fail_task(session, task, file, "LLM_SPLIT_FAILED", str(exc) or type(exc).__name__)
        except Exception:
            session.rollback()
        raise
    except LlmClassificationPipelineError as exc:
        logger.exception("Pipeline failed during LLM classification for file %s", file_id)
        try:
            _fail_task(session, task, file, "LLM_CLASSIFICATION_FAILED", str(exc) or type(exc).__name__)
        except Exception:
            session.rollback()
        raise
    except Exception as exc:
        logger.exception("Pipeline failed for file %s", file_id)
        try:
            message = str(exc) or type(exc).__name__
            _fail_task(session, task, file, "PIPELINE_ERROR", message)
        except Exception:
            session.rollback()
        raise
    finally:
        session.close()


@celery_app.task(bind=True, name="app.tasks.dispatch_import_pipeline")
def dispatch_import_pipeline(self, file_id: str, task_id: str):
    """Celery 调度入口，决定下一阶段并入队。

    参数:
        file_id: 文件 id 字符串。
        task_id: 处理任务 id 字符串。
    """

    # 调度任务只做“下一步该跑什么”的决策，真正业务执行交给单阶段 Celery task。
    file_uuid = uuid.UUID(file_id)
    task_uuid = uuid.UUID(task_id)

    session = SyncSessionLocal()
    try:
        file = session.get(File, file_uuid)
        task = session.get(ProcessingTask, task_uuid)
        if not file or not task:
            logger.error("File %s or Task %s not found", file_id, task_id)
            return
        if task.status == TaskStatus.canceled:
            logger.info("Dispatcher canceled before start for file %s", file_id)
            return

        current_celery_id = getattr(self.request, "id", None)
        _mark_dispatcher_active(session, task, celery_task_id=current_celery_id)
        _raise_if_canceled(session, task)

        next_step = _resolve_dispatch_step(session, task, file_uuid)
        if next_step is None:
            logger.info("Dispatcher found no remaining steps for file %s", file_id)
            return

        _queue_stage_task(
            session,
            task,
            step=next_step,
            file_id=file_id,
            task_id=task_id,
        )
    except PipelineCanceled:
        logger.info("Dispatcher canceled for file %s", file_id)
        try:
            session.rollback()
            task = session.get(ProcessingTask, task_uuid)
            file = session.get(File, file_uuid)
            if task:
                task.status = TaskStatus.canceled
                task.error_code = "CANCELED"
                task.error_message = "用户取消导入"
                task.finished_at = datetime.now(timezone.utc)
            if file:
                file.parse_status = ParseStatus.failed
                file.error_code = "CANCELED"
                file.error_message = "用户取消导入"
            session.commit()
        except Exception:
            session.rollback()
    except Exception as exc:
        logger.exception("Dispatcher failed for file %s", file_id)
        try:
            message = str(exc) or type(exc).__name__
            _fail_task(session, task, file, "DISPATCH_FAILED", message)
        except Exception:
            session.rollback()
        raise
    finally:
        session.close()


@celery_app.task(bind=True, name="app.tasks.parse_mineru_task")
def parse_mineru_task(self, file_id: str, task_id: str):
    """Celery 单阶段入口，执行 MinerU 解析。

    参数:
        file_id: 文件 id 字符串。
        task_id: 处理任务 id 字符串。
    """

    # 单独运行 MinerU 阶段，完成后按 target_step 决定停住还是回到 dispatcher。
    file_uuid = uuid.UUID(file_id)
    task_uuid = uuid.UUID(task_id)

    session = SyncSessionLocal()
    try:
        file = session.get(File, file_uuid)
        task = session.get(ProcessingTask, task_uuid)
        if not file or not task:
            logger.error("File %s or Task %s not found", file_id, task_id)
            return
        if task.status == TaskStatus.canceled:
            logger.info("MinerU stage canceled before start for file %s", file_id)
            return

        current_celery_id = getattr(self.request, "id", None)
        _mark_task_running(
            session,
            task,
            step=PipelineStep.mineru,
            celery_task_id=current_celery_id,
        )

        _run_mineru_stage(session, file_uuid=file_uuid, task=task, file=file)
        if task.status in {TaskStatus.failed, TaskStatus.canceled}:
            return
        if _target_step_reached(task, PipelineStep.mineru):
            # 目标只到 MinerU 时，文件保持 uploaded，等待用户在切题阶段继续。
            logger.info("MinerU target reached for file %s", file_id)
            file.parse_status = ParseStatus.uploaded
            file.error_code = None
            file.error_message = None
            task.status = TaskStatus.succeeded
            task.progress = 1.0
            task.finished_at = datetime.now(timezone.utc)
            session.commit()
            return
        _queue_dispatcher(
            session,
            task,
            file_id=file_id,
            task_id=task_id,
        )
    except PipelineCanceled:
        logger.info("MinerU stage canceled for file %s", file_id)
        try:
            session.rollback()
            task = session.get(ProcessingTask, task_uuid)
            file = session.get(File, file_uuid)
            if task:
                _set_stage(
                    session,
                    task,
                    PipelineStep.mineru,
                    status=TaskStatus.canceled,
                    error="用户取消导入",
                )
                task.status = TaskStatus.canceled
                task.error_code = "CANCELED"
                task.error_message = "用户取消导入"
                task.finished_at = datetime.now(timezone.utc)
            if file:
                file.parse_status = ParseStatus.failed
                file.error_code = "CANCELED"
                file.error_message = "用户取消导入"
            session.commit()
        except Exception:
            session.rollback()
    except Exception as exc:
        logger.exception("MinerU stage failed for file %s", file_id)
        try:
            message = str(exc) or type(exc).__name__
            _fail_task(session, task, file, "MINERU_FAILED", message)
        except Exception:
            session.rollback()
        raise
    finally:
        session.close()


@celery_app.task(bind=True, name="app.tasks.split_questions_task")
def split_questions_task(self, file_id: str, task_id: str):
    """Celery 单阶段入口，执行切题并生成草稿。

    参数:
        file_id: 文件 id 字符串。
        task_id: 处理任务 id 字符串。
    """

    # 单独运行切题阶段，要求数据库已有 MinerU 产物。
    file_uuid = uuid.UUID(file_id)
    task_uuid = uuid.UUID(task_id)

    session = SyncSessionLocal()
    try:
        file = session.get(File, file_uuid)
        task = session.get(ProcessingTask, task_uuid)
        if not file or not task:
            logger.error("File %s or Task %s not found", file_id, task_id)
            return
        if task.status == TaskStatus.canceled:
            logger.info("Split stage canceled before start for file %s", file_id)
            return

        current_celery_id = getattr(self.request, "id", None)
        _mark_task_running(
            session,
            task,
            step=PipelineStep.split,
            celery_task_id=current_celery_id,
        )

        _run_split_stage(
            session,
            file_uuid=file_uuid,
            task_uuid=task_uuid,
            task=task,
            file=file,
        )
        if task.status in {TaskStatus.failed, TaskStatus.canceled}:
            return
        if _target_step_reached(task, PipelineStep.split):
            # 目标只到切题时，草稿已生成但还没分类，文件仍等待后续分类阶段。
            logger.info("Split target reached for file %s", file_id)
            file.parse_status = ParseStatus.uploaded
            file.error_code = None
            file.error_message = None
            task.status = TaskStatus.succeeded
            task.progress = 1.0
            task.finished_at = datetime.now(timezone.utc)
            session.commit()
            return
        _queue_dispatcher(
            session,
            task,
            file_id=file_id,
            task_id=task_id,
        )
    except PipelineCanceled:
        logger.info("Split stage canceled for file %s", file_id)
        try:
            session.rollback()
            task = session.get(ProcessingTask, task_uuid)
            file = session.get(File, file_uuid)
            if task:
                _set_stage(
                    session,
                    task,
                    PipelineStep.split,
                    status=TaskStatus.canceled,
                    error="用户取消导入",
                )
                task.status = TaskStatus.canceled
                task.error_code = "CANCELED"
                task.error_message = "用户取消导入"
                task.finished_at = datetime.now(timezone.utc)
            if file:
                file.parse_status = ParseStatus.failed
                file.error_code = "CANCELED"
                file.error_message = "用户取消导入"
            session.commit()
        except Exception:
            session.rollback()
    except LlmSplitPipelineError as exc:
        logger.exception("Split stage failed during LLM splitting for file %s", file_id)
        try:
            _fail_task(session, task, file, "LLM_SPLIT_FAILED", str(exc) or type(exc).__name__)
        except Exception:
            session.rollback()
        raise
    except Exception as exc:
        logger.exception("Split stage failed for file %s", file_id)
        try:
            message = str(exc) or type(exc).__name__
            _fail_task(session, task, file, "SPLIT_FAILED", message)
        except Exception:
            session.rollback()
        raise
    finally:
        session.close()


@celery_app.task(bind=True, name="app.tasks.classify_drafts_task")
def classify_drafts_task(self, file_id: str, task_id: str):
    """Celery 单阶段入口，执行草稿分类。

    参数:
        file_id: 文件 id 字符串。
        task_id: 处理任务 id 字符串。
    """

    # 单独运行分类阶段，处理已有草稿并在完成后把文件推进到待审核。
    file_uuid = uuid.UUID(file_id)
    task_uuid = uuid.UUID(task_id)

    session = SyncSessionLocal()
    try:
        file = session.get(File, file_uuid)
        task = session.get(ProcessingTask, task_uuid)
        if not file or not task:
            logger.error("File %s or Task %s not found", file_id, task_id)
            return
        if task.status == TaskStatus.canceled:
            logger.info("Classify stage canceled before start for file %s", file_id)
            return

        current_celery_id = getattr(self.request, "id", None)
        _mark_task_running(
            session,
            task,
            step=PipelineStep.classify,
            celery_task_id=current_celery_id,
        )
        _update_stage(session, task, file, TaskStage.classifying, 0.95, ParseStatus.classifying)

        draft_ids = _load_draft_ids(session, file_uuid)
        _run_classify_stage(
            session,
            file_uuid=file_uuid,
            task_uuid=task_uuid,
            task=task,
            file=file,
            draft_ids=draft_ids,
        )
    except PipelineCanceled:
        logger.info("Classify stage canceled for file %s", file_id)
        try:
            session.rollback()
            task = session.get(ProcessingTask, task_uuid)
            file = session.get(File, file_uuid)
            if task:
                _set_stage(
                    session,
                    task,
                    PipelineStep.classify,
                    status=TaskStatus.canceled,
                    error="用户取消导入",
                )
                task.status = TaskStatus.canceled
                task.error_code = "CANCELED"
                task.error_message = "用户取消导入"
                task.finished_at = datetime.now(timezone.utc)
            if file:
                file.parse_status = ParseStatus.failed
                file.error_code = "CANCELED"
                file.error_message = "用户取消导入"
            session.commit()
        except Exception:
            session.rollback()
    except Exception as exc:
        logger.exception("Classify stage failed for file %s", file_id)
        try:
            message = str(exc) or type(exc).__name__
            _fail_task(session, task, file, "CLASSIFY_FAILED", message)
        except Exception:
            session.rollback()
        raise
    finally:
        session.close()


@celery_app.task(bind=True, name="app.tasks.parse_file_pipeline")
def parse_file_pipeline(self, file_id: str, task_id: str):
    """兼容旧版顺序流水线入口。

    参数:
        file_id: 要解析的文件 id。
        task_id: 对应的处理任务 id。
    """

    # 旧入口保留给测试和本地兼容，新导入页默认走 dispatcher + 单阶段任务。
    _run_pipeline_compat(file_id, task_id)


@celery_app.task(bind=True, name="app.tasks.llm_correct_draft")
def llm_correct_draft(self, draft_id: str, task_id: str):
    """Run LLM correction on a single draft (triggered manually)."""
    # 单题纠错是人工触发的后处理任务，不参与文件三阶段导入进度。
    draft_uuid = uuid.UUID(draft_id)
    task_uuid = uuid.UUID(task_id)

    session = SyncSessionLocal()
    try:
        draft = session.get(QuestionDraft, draft_uuid)
        task = session.get(ProcessingTask, task_uuid)
        if not draft or not task:
            return

        task.status = TaskStatus.running
        task.started_at = datetime.now(timezone.utc)
        session.commit()

        # 调用建议模式纠错器，返回 auto_apply 和 suggestions 两类字段。
        loop = asyncio.new_event_loop()
        try:
            from app.pipeline.llm_corrector import correct_question
            result = loop.run_until_complete(
                correct_question(
                    raw_markdown=draft.raw_markdown or "",
                    human_edited_fields=draft.human_edited_fields or [],
                )
            )
        finally:
            loop.close()

        # LLM 输出字段名来自不可信题面，只允许写题目内容字段，不能写 workflow/state 列。
        from app.models.question_draft import LlmStatus

        correctable_fields = {
            "stem_text", "options_json", "answer_text", "solution_text", "question_type",
        }
        for field_name, value in result.get("auto_apply", {}).items():
            if field_name not in correctable_fields:
                logger.warning(
                    "Ignoring non-correctable field %r in LLM auto_apply for draft %s",
                    field_name, draft_id,
                )
                continue
            if field_name == "question_type":
                try:
                    value = QuestionType(value)
                except ValueError:
                    logger.warning(
                        "Ignoring invalid question_type %r from LLM for draft %s",
                        value, draft_id,
                    )
                    continue
            setattr(draft, field_name, value)

        # 人工已编辑字段只进入 llm_suggestions，审核员可手动采纳。
        draft.llm_suggestions = result.get("suggestions", {})
        draft.llm_status = LlmStatus.corrected

        # 内容变化后重新计算 hash 和质检问题，避免纠错后仍沿用旧质量结论。
        draft.stem_hash = question_stem_hash(draft.stem_text)
        draft.content_hash = question_content_hash(
            stem_text=draft.stem_text,
            options_json=draft.options_json,
            answer_text=draft.answer_text,
            question_type=draft.question_type.value if draft.question_type else None,
        )
        issues = apply_content_quality(draft)
        record_ingestion_issues(session, draft, issues, stage="llm_correction")

        task.status = TaskStatus.succeeded
        task.finished_at = datetime.now(timezone.utc)
        session.commit()

    except Exception as exc:
        logger.exception("LLM correction failed for draft %s", draft_id)
        try:
            from app.models.question_draft import LlmStatus
            draft.llm_status = LlmStatus.failed
            task.status = TaskStatus.failed
            task.error_message = str(exc)
            task.finished_at = datetime.now(timezone.utc)
            session.commit()
        except Exception:
            session.rollback()
    finally:
        session.close()
