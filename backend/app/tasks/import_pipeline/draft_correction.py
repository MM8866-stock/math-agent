"""导入后单题 LLM 纠错执行器。"""

import asyncio
import logging
import uuid
from datetime import datetime, timezone

from app.database import SyncSessionLocal
from app.models.processing_task import ProcessingTask, TaskStatus
from app.models.question_draft import LlmStatus, QuestionDraft, QuestionType
from app.services.content_hash import question_content_hash, question_stem_hash
from app.services.ingestion_quality import apply_content_quality, record_ingestion_issues

logger = logging.getLogger(__name__)


def run_llm_correct_draft(draft_id: str, task_id: str) -> None:
    """执行单个草稿的 LLM 纠错任务。

    参数:
        draft_id: 需要纠错的草稿 id。
        task_id: 对应的处理任务 id。
    """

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
            draft.llm_status = LlmStatus.failed
            task.status = TaskStatus.failed
            task.error_message = str(exc)
            task.finished_at = datetime.now(timezone.utc)
            session.commit()
        except Exception:
            session.rollback()
    finally:
        session.close()
