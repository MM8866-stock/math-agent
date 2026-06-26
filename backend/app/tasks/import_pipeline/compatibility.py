"""导入流水线旧入口兼容执行器。"""

import logging
import uuid
from datetime import datetime, timezone

from app.database import SyncSessionLocal
from app.models.file import File, ParseStatus
from app.models.processing_task import (
    PipelineStep,
    ProcessingTask,
    TaskStatus,
    coarse_step,
)
from app.tasks.import_pipeline.classify_stage import run_classify_stage
from app.tasks.import_pipeline.errors import (
    LlmClassificationPipelineError,
    LlmSplitPipelineError,
    PipelineCanceled,
)
from app.tasks.import_pipeline.mineru_stage import run_mineru_stage
from app.tasks.import_pipeline.split_stage import run_split_stage
from app.tasks.import_pipeline.stage_state import set_stage
from app.tasks.import_pipeline.task_state import fail_task, mark_task_running

logger = logging.getLogger(__name__)


def run_pipeline_compat(file_id: str, task_id: str) -> None:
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

        mark_task_running(session, task, step=PipelineStep.mineru)

        run_mineru_stage(session, file_uuid=file_uuid, task=task, file=file)
        drafts = run_split_stage(
            session,
            file_uuid=file_uuid,
            task_uuid=task_uuid,
            task=task,
            file=file,
        )
        run_classify_stage(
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
                    set_stage(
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
            fail_task(session, task, file, "LLM_SPLIT_FAILED", str(exc) or type(exc).__name__)
        except Exception:
            session.rollback()
        raise
    except LlmClassificationPipelineError as exc:
        logger.exception("Pipeline failed during LLM classification for file %s", file_id)
        try:
            fail_task(session, task, file, "LLM_CLASSIFICATION_FAILED", str(exc) or type(exc).__name__)
        except Exception:
            session.rollback()
        raise
    except Exception as exc:
        logger.exception("Pipeline failed for file %s", file_id)
        try:
            message = str(exc) or type(exc).__name__
            fail_task(session, task, file, "PIPELINE_ERROR", message)
        except Exception:
            session.rollback()
        raise
    finally:
        session.close()
