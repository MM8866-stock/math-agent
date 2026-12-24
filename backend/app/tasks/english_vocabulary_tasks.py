"""英语正式题分词与词形还原异步刷新任务。"""

from __future__ import annotations

from collections.abc import Callable
import logging
import uuid


from app.database import SyncSessionLocal
from app.services.questions.english_vocabulary_store import (
    refresh_question_english_vocabulary,
)
from app.tasks.celery_app import celery_app
from app.utils.tracing import get_trace_id, normalize_trace_id, trace_context

logger = logging.getLogger(__name__)


def _default_publish(raw_question_id: str) -> object:
    return dispatch_question_english_vocabulary_refresh.apply_async(
        args=[raw_question_id],
        retry=False,
        retry_policy={"max_retries": 0},
    )


def try_dispatch_english_vocabulary_refresh(
    question_id: str | uuid.UUID,
    *,
    dispatcher: Callable[[str], object] | None = None,
    trace_id: str | None = None,
) -> bool:
    """尽力异步投递单题英语词汇统计任务；broker 异常时快速降级记告警，不阻塞主事务。"""
    target_dispatcher = _default_publish if dispatcher is None else dispatcher
    with trace_context(normalize_trace_id(trace_id) or get_trace_id()):
        try:
            target_dispatcher(str(question_id))
        except Exception as exc:  # noqa: BLE001 - 派发失败不影响已提交主事务
            logger.warning(
                "english vocabulary refresh dispatch failed",
                extra={
                    "question_id": str(question_id),
                    "error_type": type(exc).__name__,
                },
            )
            return False
    return True


@celery_app.task(
    name="app.tasks.refresh_question_english_vocabulary",
    acks_late=False,
    ignore_result=True,
)
def dispatch_question_english_vocabulary_refresh(
    question_id: str,
    *,
    force: bool = False,
) -> dict[str, object]:
    """按当前分析版本刷新单道正式题的英语分词与词形还原记录。"""
    try:
        parsed_id = uuid.UUID(str(question_id))
    except (TypeError, ValueError, AttributeError):
        logger.warning(
            "english vocabulary refresh question id is invalid",
            extra={"question_id": str(question_id)},
        )
        return {
            "status": "invalid_id",
            "question_id": str(question_id),
        }

    # 没有自动重试或对账：数据库异常直接让任务失败留痕，由 backfill-english-vocabulary 补齐。
    with SyncSessionLocal() as session:
        result = refresh_question_english_vocabulary(
            session,
            parsed_id,
            force=force,
        )
        session.commit()
        if result.collocation_count:
            from app.services.questions.english_grading import pending_statement

            pending = session.scalar(pending_statement(parsed_id).limit(1))
            if pending is not None:
                dispatch_english_grading.apply_async(args=[str(parsed_id)], retry=False)
        return {
            "status": result.status,
            "question_id": str(result.question_id),
            "word_count": result.word_count,
            "total_occurrences": result.total_occurrences,
            "analyzer_version": result.analyzer_version,
        }


@celery_app.task(name="app.tasks.grade_english_collocations", acks_late=False, ignore_result=True)
def dispatch_english_grading(question_id: str):
    from app.services.questions.english_grading import grade_collocations

    with SyncSessionLocal() as session:
        return grade_collocations(session, question_id=uuid.UUID(question_id))


@celery_app.task(name="app.tasks.refresh_english_rank_snapshot", ignore_result=True)
def refresh_english_rank_snapshot():
    """有变化时合并刷新全范围排行，避免每道题都重扫全库。"""
    from app.services.questions.english_rank_counts import refresh_snapshot

    with SyncSessionLocal() as session:
        refresh_snapshot(session)
        session.commit()
