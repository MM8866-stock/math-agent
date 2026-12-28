"""英语正式题分词与词形还原异步刷新任务。"""

from __future__ import annotations

from collections.abc import Callable
import logging
from math import ceil
from time import time
import uuid

from kombu.exceptions import OperationalError
import redis
from redis.backoff import NoBackoff
from redis.retry import Retry

from app.config import settings
from app.database import SyncSessionLocal
from app.services.questions import english_grading, english_rank_counts
from app.services.questions.english_vocabulary_store import (
    find_reconcile_english_vocabulary_ids,
    refresh_question_english_vocabulary,
    vocabulary_session_lock,
)
from app.tasks.celery_app import celery_app
from app.utils.tracing import get_trace_id, normalize_trace_id, trace_context

logger = logging.getLogger(__name__)
_PREFIX = "mathagent:english_vocab:"
_GRADING_SCHEDULED = _PREFIX + "grading_scheduled"
_GRADING_COOLDOWN = _PREFIX + "grading_cooldown"
_SNAPSHOT_SCHEDULED = _PREFIX + "snapshot_scheduled"
_DIRTY = _PREFIX + "snapshot_dirty_at"
_FIRST_DIRTY = _PREFIX + "snapshot_first_dirty_at"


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
    acks_late=True,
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

    with SyncSessionLocal() as session:
        result = refresh_question_english_vocabulary(session, parsed_id, force=force)
        session.commit()
        if result.status in {"analyzed", "cleared"}:
            schedule_english_rank_snapshot_refresh()
        if result.collocation_count:
            pending = session.scalar(english_grading.pending_statement(parsed_id).limit(1))
            session.commit()
            if pending is not None:
                schedule_english_collocation_grading()
        return {
            "status": result.status,
            "question_id": str(result.question_id),
            "word_count": result.word_count,
            "total_occurrences": result.total_occurrences,
            "analyzer_version": result.analyzer_version,
        }


def _redis_client():
    return redis.Redis.from_url(
        settings.REDIS_URL, socket_connect_timeout=0.5, socket_timeout=0.5,
        retry=Retry(NoBackoff(), 0),
    )


def _with_redis(action: Callable) -> bool:
    """调度标记只用于合并请求。Redis 或投递失败时由 Beat 再检查持久化结果。"""
    try:
        client = _redis_client()
        try:
            return bool(action(client))
        finally:
            client.close()
    except (redis.RedisError, OSError, OperationalError, ValueError) as exc:
        logger.warning("英语词汇后台调度暂不可用", extra={"error_type": type(exc).__name__})
        return False


def schedule_english_collocation_grading(*, countdown: int = 15) -> bool:
    def schedule(client):
        if not client.set(_GRADING_SCHEDULED, 1, nx=True, ex=countdown + 15):
            return False
        dispatch_english_grading.apply_async(args=[], countdown=countdown, retry=False)
        return True

    return _with_redis(schedule)


def _queue_snapshot(client, countdown: int, quiet_seconds: int, max_delay_seconds: int) -> bool:
    if not client.set(_SNAPSHOT_SCHEDULED, 1, nx=True, ex=countdown + 15):
        return False
    kwargs = {"respect_debounce": True}
    if (quiet_seconds, max_delay_seconds) != (15, 60):
        kwargs.update(quiet_seconds=quiet_seconds, max_delay_seconds=max_delay_seconds)
    refresh_english_rank_snapshot.apply_async(kwargs=kwargs, countdown=countdown, retry=False)
    return True


def schedule_english_rank_snapshot_refresh(*, quiet_seconds: int = 15, max_delay_seconds: int = 60) -> bool:
    def schedule(client):
        now = time()
        client.set(_DIRTY, now, ex=180)
        client.set(_FIRST_DIRTY, now, nx=True, ex=180)
        return _queue_snapshot(client, min(quiet_seconds, max_delay_seconds), quiet_seconds, max_delay_seconds)

    return _with_redis(schedule)


def _run_global_grading(session, max_batches: int):
    if _with_redis(lambda client: client.get(_GRADING_COOLDOWN)):
        return {"status": "cooldown"}
    try:
        configured = english_grading.is_grading_model_configured(session)
        session.rollback()
        if not configured:
            return {"status": "model_not_configured"}
        return english_grading.grade_collocations(session, blocking=False, max_batches=max_batches)
    except Exception as exc:
        session.rollback()
        _with_redis(lambda client: client.set(_GRADING_COOLDOWN, 1, ex=180))
        logger.warning("英语搭配分级失败，暂停 180 秒", extra={"error_type": type(exc).__name__})
        return {"status": "failed"}


@celery_app.task(name="app.tasks.grade_english_collocations", acks_late=False, ignore_result=True)
def dispatch_english_grading(question_id: str | None = None, *, max_batches: int | None = None):
    _with_redis(lambda client: client.delete(_GRADING_SCHEDULED))
    with SyncSessionLocal() as session:
        if question_id is not None:
            return english_grading.grade_collocations(session, question_id=uuid.UUID(question_id))
        return _run_global_grading(session, max_batches or 5)


@celery_app.task(name="app.tasks.reconcile_english_collocation_grading", ignore_result=True)
def reconcile_english_collocation_grading(*, max_batches: int = 5):
    with SyncSessionLocal() as session:
        pending = session.scalar(english_grading.pending_statement().limit(1))
        session.commit()
        if pending is None:
            return {"status": "idle", "pending": 0}
        return _run_global_grading(session, max_batches)


@celery_app.task(name="app.tasks.reconcile_english_vocabulary", ignore_result=True)
def reconcile_english_vocabulary(*, limit: int = 60):
    counts = {"analyzed": 0, "cleared": 0, "failed": 0}
    has_collocations = False
    with SyncSessionLocal() as session, vocabulary_session_lock(session, 6_210_024_016) as acquired:
        if not acquired:
            return {"status": "locked"}
        stale, pending = find_reconcile_english_vocabulary_ids(session, limit=limit)
        session.commit()
        for qid in stale + pending:
            try:
                result = refresh_question_english_vocabulary(session, qid)
                session.commit()
            except Exception as exc:
                session.rollback()
                counts["failed"] += 1
                logger.warning("英语词汇单题补跑失败", extra={
                    "question_id": str(qid), "error_type": type(exc).__name__,
                })
                continue
            if result.status in {"analyzed", "cleared"}:
                counts[result.status] += 1
            has_collocations |= result.collocation_count > 0
        if counts["analyzed"] or counts["cleared"]:
            schedule_english_rank_snapshot_refresh()
        if has_collocations:
            ungraded = session.scalar(english_grading.pending_statement().limit(1))
            session.commit()
            if ungraded is not None:
                schedule_english_collocation_grading()
    return counts


@celery_app.task(name="app.tasks.refresh_english_rank_snapshot", ignore_result=True)
def refresh_english_rank_snapshot(
    *, respect_debounce: bool = False, quiet_seconds: int = 15, max_delay_seconds: int = 60,
):
    """延期时保留首次写入时间，持续导入也必须在最大等待时间内放行。"""
    def prepare(client):
        if respect_debounce:
            dirty, first = client.mget([_DIRTY, _FIRST_DIRTY])
            if dirty is not None and first is not None:
                remaining = min(float(dirty) + quiet_seconds, float(first) + max_delay_seconds) - time()
                if remaining > 0:
                    client.delete(_SNAPSHOT_SCHEDULED)
                    _queue_snapshot(client, max(1, ceil(remaining)), quiet_seconds, max_delay_seconds)
                    return True
        client.delete(_SNAPSHOT_SCHEDULED, _DIRTY, _FIRST_DIRTY)
        return False

    if _with_redis(prepare):
        return {"status": "deferred"}
    with SyncSessionLocal() as session:
        checked = english_rank_counts.refresh_snapshot(session, non_blocking=True)
        session.commit()
    return {"status": "ok" if checked else "locked"}
