"""导入流水线的草稿分类阶段。"""

import asyncio
import logging
import uuid
from datetime import datetime, timezone

from app.config import settings
from app.database import SyncSessionLocal
from app.models.file import File, ParseStatus
from app.models.processing_task import PipelineStep, ProcessingTask, TaskStage, TaskStatus
from app.models.question_draft import (
    ClassificationStatus,
    MetadataStatus,
    QuestionDraft,
)
from app.services.classification_service import apply_classification_batch
from app.tasks.import_pipeline.stage_state import set_stage
from app.tasks.import_pipeline.task_state import raise_if_canceled

logger = logging.getLogger(__name__)


def classify_draft_batch_thread(
    draft_ids: list[str],
    *,
    file_id: str,
    task_id: str,
) -> tuple[int, list[tuple[str, str]]]:
    """在线程隔离会话中分类一个草稿批次。

    参数:
        draft_ids: 当前批次内的草稿 id 列表。
        file_id: 草稿所属文件 id。
        task_id: 当前处理任务 id。

    返回:
        当前批次成功数量，以及失败草稿 id 与错误信息列表。
    """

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
                    draft.classification_status = ClassificationStatus.failed
                    draft.metadata_status = MetadataStatus.failed
                    draft.classification_error = message
            session.commit()
        except Exception:
            session.rollback()
        return 0, [(draft_id, message) for draft_id in draft_ids]
    finally:
        session.close()


async def run_parallel_classification(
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
                classify_draft_batch_thread,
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


def run_classify_stage(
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

        def classification_progress(done_items: int, total_items: int):
            """更新分类阶段题目级进度。

            参数:
                done_items: 已完成分类的题目数。
                total_items: 需要分类的题目总数。
            """

            # 分类阶段按题目数推进，和任务查询接口里的 current_item/total_items 对齐。
            if total_items <= 0:
                return
            raise_if_canceled(session, task)
            task.current_stage = TaskStage.classifying
            task.progress = 0.95 + 0.05 * (done_items / total_items)
            set_stage(
                session,
                task,
                PipelineStep.classify,
                status=TaskStatus.running,
                progress=max(0.0, min(1.0, done_items / total_items)),
            )
            task.current_stage = TaskStage.classifying
            session.commit()

        raise_if_canceled(session, task)
        succeeded_count, failed_classifications = asyncio.run(
            run_parallel_classification(
                draft_ids,
                file_id=str(file_uuid),
                task_id=str(task_uuid),
                on_batch_done=classification_progress,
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
    set_stage(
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
