"""Celery tasks — file parsing pipeline orchestration.

Uses sync SQLAlchemy sessions (from database.py sync engine).
Each stage updates processing_tasks.current_stage + progress + files.parse_status.
"""

import asyncio
import logging
import uuid
from datetime import datetime, timezone

from app.database import SyncSessionLocal
from app.models.file import File, ParseStatus
from app.models.processing_task import (
    PipelineStep,
    ProcessingTask,
    TaskStage,
    TaskStatus,
)
from app.models.question_draft import (
    QuestionDraft,
    QuestionType,
)
from app.services.content_hash import question_content_hash, question_stem_hash
from app.services.ingestion_quality import apply_content_quality, record_ingestion_issues
from app.tasks.celery_app import celery_app
from app.tasks.import_pipeline.classify_stage import run_classify_stage as _run_classify_stage
from app.tasks.import_pipeline.compatibility import run_pipeline_compat as _run_pipeline_compat
from app.tasks.import_pipeline.dispatcher import (
    load_draft_ids as _load_draft_ids,
    resolve_dispatch_step as _resolve_dispatch_step,
    target_step_reached as _target_step_reached,
)
from app.tasks.import_pipeline.errors import (
    LlmSplitPipelineError,
    PipelineCanceled,
)
from app.tasks.import_pipeline.stage_state import (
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
