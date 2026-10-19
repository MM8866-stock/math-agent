"""元数据分析的 Celery 任务：执行单个 run 与定时对账。

沿用仓库模式：任务里 `asyncio.run` + NullPool 异步引擎，用完即 dispose；不使用
`self.retry`／autoretry——重派与重领由 beat 对账完成。派发失败不影响 API 的 202 返回。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections import Counter
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from app.config import settings
from app.models.question_metadata import MetadataCallReservation, QuestionMetadataRun
from app.services.metadata import budget, jobs
from app.services.metadata.pipeline import DEFAULT_WORKER_ID, execute_metadata_run
from app.tasks.celery_app import celery_app
from app.utils.tracing import trace_context

logger = logging.getLogger(__name__)

_RECONCILE_DISPATCH_LIMIT = 20


def _session_factory() -> tuple[object, async_sessionmaker]:
    engine = create_async_engine(settings.DATABASE_URL_ASYNC, poolclass=NullPool)
    return engine, async_sessionmaker(bind=engine, expire_on_commit=False)


async def _run_in_session(handler):
    """会话生命周期保护；pipeline 自行提交领取／预约／结算等短事务。

    此处最终提交用于对账，不把整次模型分析作为可整体回滚的大事务。
    """
    engine, factory = _session_factory()
    try:
        async with factory() as session:
            try:
                result = await handler(session)
                await session.commit()
                return result
            except BaseException:
                await session.rollback()
                raise
    finally:
        await engine.dispose()


def _dispatch(run_id: uuid.UUID, *, reason: str) -> bool:
    """尽力派发；失败只记日志，由下一次对账补派。"""

    try:
        dispatch_metadata_run.delay(str(run_id))
        return True
    except Exception as exc:  # noqa: BLE001 - 派发失败不影响 API 返回
        logger.warning(
            "metadata run dispatch failed; reconciliation will retry",
            extra={"run_id": str(run_id), "reason": reason, "error_type": type(exc).__name__},
        )
        return False


@celery_app.task(name="app.tasks.execute_metadata_run", acks_late=False)
def dispatch_metadata_run(run_id: str) -> str:
    """执行一次元数据分析；未领取到任务时直接结束（重复投递不重复领取）。"""

    try:
        identifier = uuid.UUID(str(run_id))
    except (TypeError, ValueError):
        logger.warning("metadata run id is invalid", extra={"run_id": str(run_id)})
        return "invalid"
    try:
        result = asyncio.run(
            _run_in_session(
                lambda session: execute_metadata_run(
                    session, run_id=identifier, worker_id=DEFAULT_WORKER_ID
                )
            )
        )
    except Exception:  # noqa: BLE001 - pipeline 在持久 trace 作用域内记录安全摘要
        return "failed"
    return result.status


async def _reconcile(session) -> dict:
    dispatched_queued = 0
    for run in await jobs.queued_runs_for_dispatch(session, limit=_RECONCILE_DISPATCH_LIMIT):
        trace_id = await jobs.ensure_run_trace(session, run)
        with trace_context(trace_id, stage="metadata.reconcile.dispatch"):
            if _dispatch(run.id, reason="queued"):
                dispatched_queued += 1

    redispatched_expired = 0
    for run in await jobs.expired_lease_runs(session, limit=_RECONCILE_DISPATCH_LIMIT):
        # 过期租约重新排队：重新领取会生成新代次，旧代次的迟到写入已被拒绝。
        trace_id = await jobs.ensure_run_trace(session, run)
        with trace_context(trace_id, stage="metadata.reconcile.dispatch"):
            if _dispatch(run.id, reason="expired_lease"):
                redispatched_expired += 1

    deadline_failed = await jobs.fail_deadline_exceeded_runs(session)
    unknown_reservations = await _expire_stale_reservations(session)
    return {
        "dispatched_queued": dispatched_queued,
        "redispatched_expired": redispatched_expired,
        "deadline_failed": deadline_failed,
        "unknown_reservations": unknown_reservations,
    }


async def _expire_stale_reservations(session) -> int:
    """保留全局最多 200 条预约的扫描边界，逐 run 恢复上下文后结算。"""

    now = datetime.now(timezone.utc)
    reservations = (
        await session.scalars(
            select(MetadataCallReservation)
            .where(
                MetadataCallReservation.status == "reserved",
                MetadataCallReservation.lease_expires_at.is_not(None),
                MetadataCallReservation.lease_expires_at <= now,
            )
            .order_by(MetadataCallReservation.reserved_at)
            .limit(200)
        )
    ).all()
    expired = 0
    for run_id, count in Counter(item.run_id for item in reservations).items():
        run = await session.get(QuestionMetadataRun, run_id)
        if run is None:
            continue
        trace_id = await jobs.ensure_run_trace(session, run)
        with trace_context(trace_id, stage="metadata.reconcile.reservations"):
            expired += await budget.expire_stale_reservations(
                session, run_id=run_id, now=now, limit=count
            )
    return expired


@celery_app.task(name="app.tasks.reconcile_metadata_runs", acks_late=False)
def reconcile_metadata_runs() -> dict:
    """beat 每 60 秒执行：补派、重领、超时收敛与过期预约结算。"""

    return asyncio.run(_run_in_session(_reconcile))
