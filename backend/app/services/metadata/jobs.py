"""元数据分析任务的持久状态机：创建、领取、续租、完成与对账。

run 本身就是持久待办：创建与 queued 状态在同一事务落库，网络调用在事务之外执行。
领取走行锁 + SKIP LOCKED，并生成执行代次；所有终结性写入都核对代次，旧 worker 的
迟到返回只能被拒绝。deadline 从首次领取起算，恢复不重置。
"""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, or_, select, update
from sqlalchemy.orm.attributes import set_committed_value

from app.config import settings
from app.models import Question
from app.models.question_processing import QuestionProcessingRun
from app.models.question_metadata import (
    MetadataCallReservation,
    QuestionMetadataRun,
)
from app.services.metadata.budget import lock_global_concurrency
from app.services.metadata.snapshot import (
    assert_question_supported,
    build_question_snapshot,
    freeze_rubric_sync,
    metadata_error,
    normalize_course_scope,
)
from app.utils.errors import ErrorCode
from app.utils.tracing import get_trace_id, new_trace_id, normalize_trace_id, trace_context

ACTIVE_RUN_STATUSES = ("queued", "running")
TERMINAL_RUN_STATUSES = ("succeeded", "failed", "cancelled")
DEFAULT_LEASE_SECONDS = 60
DEFAULT_DISPATCH_LIMIT = 20
MAX_IDEMPOTENCY_KEY_LENGTH = 128


@dataclass(frozen=True)
class RunClaim:
    """一次成功领取的结果。"""

    run_id: uuid.UUID
    generation: int
    lease_expires_at: datetime
    deadline_at: datetime | None
    first_claimed_at: datetime
    resumed: bool


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def ensure_run_trace(db, run: QuestionMetadataRun) -> str:
    """触达旧 run 时只补 trace，不推进更新时间、租约、代次或事务边界。

    旧行用 run UUID 作确定性兜底，不能继承此次查询／对账／消息的上下文。
    条件更新避免无行锁读取时覆盖并发先写入的 trace；调用方沿用原事务提交。
    """

    stored = run.trace_id
    trace_id = normalize_trace_id(stored)
    if trace_id is not None:
        return trace_id
    fallback = run.id.hex
    table = QuestionMetadataRun.__table__
    with db.no_autoflush:
        trace_id = await db.scalar(
            update(table)
            .where(table.c.id == run.id, table.c.trace_id == stored)
            .values(trace_id=fallback, updated_at=table.c.updated_at)
            .returning(table.c.trace_id)
        )
        if trace_id is None:
            trace_id = await db.scalar(select(table.c.trace_id).where(table.c.id == run.id))
    trace_id = normalize_trace_id(trace_id) or fallback
    set_committed_value(run, "trace_id", trace_id)
    return trace_id


def idempotency_lock_key(key: str) -> int:
    return int.from_bytes(
        hashlib.sha256(f"metadata-idempotency:{key}".encode()).digest()[:8],
        "big", signed=True,
    )


async def create_run(
    db,
    *,
    question,
    question_version: int,
    course_scope: str,
    idempotency_key: str,
    requested_by: uuid.UUID | None = None,
    config_snapshot: dict | None = None,
):
    """创建（或复用）一次分析任务，返回 ``(run, reused)``。

    幂等规则：同键同请求复用同一条 run；同键不同内容报冲突；同题同输入范围的活跃
    任务优先复用，避免重复点击产生第二份执行。
    """

    if not settings.METADATA_ANALYSIS_ENABLED:
        raise metadata_error(
            ErrorCode.METADATA_CONFIG_DISABLED, "题目元数据分析功能未开启"
        )
    scope = normalize_course_scope(course_scope)
    # 空结果的 run 行锁不提供互斥；先锁题目，再重新读取并校验版本和输入。
    question = await db.scalar(
        select(Question).where(Question.id == question.id)
        .with_for_update().execution_options(populate_existing=True)
    )
    if question is None:
        raise metadata_error(ErrorCode.RESOURCE_NOT_FOUND, "题目不存在")
    assert_question_supported(question)
    if question.version != question_version:
        raise metadata_error(
            ErrorCode.VERSION_CONFLICT, "题目版本冲突", version=question.version
        )
    if not isinstance(idempotency_key, str) or not idempotency_key.strip():
        raise metadata_error(ErrorCode.VALIDATION_ERROR, "缺少请求幂等键")
    if len(idempotency_key) > MAX_IDEMPOTENCY_KEY_LENGTH:
        raise metadata_error(ErrorCode.VALIDATION_ERROR, "请求幂等键过长")
    idempotency_key = idempotency_key.strip()
    # 唯一幂等键跨题目共享：参数化事务锁覆盖“尚无记录”的竞争窗口。
    await db.execute(select(func.pg_advisory_xact_lock(idempotency_lock_key(idempotency_key))))

    snapshot = await build_question_snapshot(db, question, course_scope=scope)
    existing = await db.scalar(
        select(QuestionMetadataRun)
        .where(QuestionMetadataRun.idempotency_key == idempotency_key)
        .with_for_update()
    )
    if existing is not None:
        if (
            existing.question_id == question.id
            and existing.input_hash == snapshot.input_hash
            and existing.course_scope == scope
        ):
            await ensure_run_trace(db, existing)
            return existing, True
        raise metadata_error(ErrorCode.IDEMPOTENCY_CONFLICT, "幂等键与已有请求内容不一致")

    active = await db.scalar(
        select(QuestionMetadataRun)
        .where(
            QuestionMetadataRun.question_id == question.id,
            QuestionMetadataRun.input_hash == snapshot.input_hash,
            QuestionMetadataRun.course_scope == scope,
            QuestionMetadataRun.status.in_(ACTIVE_RUN_STATUSES),
        )
        .order_by(QuestionMetadataRun.created_at.desc())
        .limit(1)
        .with_for_update()
    )
    if active is not None:
        await ensure_run_trace(db, active)
        return active, True
    # 解答可能更新分析输入；已持有题目锁，不并发创建基于旧输入的付费分析。
    from app.services.question_processing.jobs import ACTIVE as PROCESSING_ACTIVE
    if await db.scalar(select(QuestionProcessingRun.id).where(
        QuestionProcessingRun.question_id == question.id,
        QuestionProcessingRun.status.in_(PROCESSING_ACTIVE),
    ).limit(1)):
        raise metadata_error(ErrorCode.VERSION_CONFLICT, "正在生成答案与解析，请等待任务完成后再分析难度与知识点")
    from app.services.metadata.pipeline import freeze_run_models
    model_config = await freeze_run_models(db, snapshot.payload)
    # 新建 run 之前，最近一次 run 的范围就是先前的有效范围；没有可比的先前范围时
    # （存量题目首次分析）不动存量投影，沿用 §3.3 的存量兼容行为。失效复用既有
    # legacy 保存 + stale 写法，历史评估与决策记录保留。
    latest_row = (
        await db.execute(
            select(QuestionMetadataRun.course_scope, QuestionMetadataRun.created_at)
            .where(QuestionMetadataRun.question_id == question.id)
            .order_by(
                QuestionMetadataRun.created_at.desc(),
                QuestionMetadataRun.enqueued_at.desc(),
            )
            .limit(1)
        )
    ).first()
    previous_scope = latest_row[0] if latest_row is not None else None
    previous_created_at = latest_row[1] if latest_row is not None else None
    if previous_scope is not None and previous_scope != scope:
        from app.services.metadata.application import mark_metadata_stale

        await mark_metadata_stale(
            db, question=question, reason="course_scope_changed", course_scope=scope
        )

    now = _now()
    # 已持有题目行锁：显式保证同题 run 的 created_at 严格递增，避免同事务或同微秒内
    # 多次创建 run 时 Postgres NOW() 返回相同事务时间戳导致最新范围查询不确定。
    created_at = (
        max(now, previous_created_at + timedelta(microseconds=1))
        if previous_created_at is not None
        else now
    )
    run = QuestionMetadataRun(
        question_id=question.id,
        trace_id=get_trace_id() or new_trace_id(),
        question_version=question.version,
        course_scope=scope,
        input_snapshot=snapshot.payload,
        input_hash=snapshot.input_hash,
        config_snapshot={
            **(config_snapshot or {
                "taxonomy_version_key": None,
                "rubric_version_key": None,
                "prompt_version": None,
                "model": {},
            }),
            **model_config,
            **await db.run_sync(freeze_rubric_sync, question),
        },
        status="queued",
        generation=0,
        idempotency_key=idempotency_key,
        requested_by=requested_by,
        enqueued_at=now,
        created_at=created_at,
    )
    db.add(run)
    await db.flush()
    return run, False


async def _other_active_runs(db, *, exclude_run_id: uuid.UUID, now: datetime) -> int:
    """其它持有未过期租约的 running run 数（共享存储口径的并发占用）。"""

    return int(
        await db.scalar(
            select(func.count(QuestionMetadataRun.id)).where(
                QuestionMetadataRun.id != exclude_run_id,
                QuestionMetadataRun.status == "running",
                QuestionMetadataRun.lease_expires_at.is_not(None),
                QuestionMetadataRun.lease_expires_at > now,
            )
        )
        or 0
    )


async def claim_run(
    db,
    *,
    worker_id: str,
    run_id: uuid.UUID | None = None,
    now: datetime | None = None,
    lease_seconds: int | None = None,
):
    """原子领取一条待执行或租约过期的 run；没有可领取任务时返回 None。

    题目被删除时其 run 随 CASCADE 一起消失，这里自然领取不到，worker 应终止。
    """

    if not isinstance(worker_id, str) or not worker_id.strip():
        raise metadata_error(ErrorCode.VALIDATION_ERROR, "缺少 worker 标识")
    moment = now or _now()
    statement = (
        select(QuestionMetadataRun)
        .where(
            QuestionMetadataRun.status.in_(ACTIVE_RUN_STATUSES),
            or_(
                QuestionMetadataRun.status == "queued",
                QuestionMetadataRun.lease_expires_at < moment,
            ),
            or_(
                QuestionMetadataRun.deadline_at.is_(None),
                QuestionMetadataRun.deadline_at > moment,
            ),
        )
        .order_by(
            QuestionMetadataRun.enqueued_at.asc(),
            QuestionMetadataRun.created_at.asc(),
        )
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    if run_id is not None:
        statement = statement.where(QuestionMetadataRun.id == run_id)
    run = (await db.scalars(statement)).first()
    if run is None:
        return None
    await ensure_run_trace(db, run)
    await lock_global_concurrency(db)
    if await _other_active_runs(db, exclude_run_id=run.id, now=moment) >= settings.METADATA_GLOBAL_CONCURRENCY:
        return None

    resumed = run.first_claimed_at is not None
    run.status = "running"
    run.generation += 1
    run.lease_owner = worker_id.strip()
    run.lease_expires_at = moment + timedelta(
        seconds=lease_seconds or DEFAULT_LEASE_SECONDS
    )
    if run.first_claimed_at is None:
        run.first_claimed_at = moment
    if run.deadline_at is None:
        # 总时限从首次领取开始计时，恢复执行不重置。
        run.deadline_at = moment + timedelta(seconds=settings.METADATA_RUN_DEADLINE_SECONDS)
    await db.flush()
    return RunClaim(
        run_id=run.id,
        generation=run.generation,
        lease_expires_at=run.lease_expires_at,
        deadline_at=run.deadline_at,
        first_claimed_at=run.first_claimed_at,
        resumed=resumed,
    )


async def renew_lease(
    db,
    *,
    run_id: uuid.UUID,
    worker_id: str,
    generation: int,
    now: datetime | None = None,
    lease_seconds: int | None = None,
) -> bool:
    """续租；只有同代次、同持有者的运行中任务可以续。"""

    moment = now or _now()
    run = await db.get(
        QuestionMetadataRun, run_id, with_for_update=True, populate_existing=True
    )
    if run is None:
        return False
    await ensure_run_trace(db, run)
    if run.status != "running":
        return False
    if run.generation != generation or run.lease_owner != worker_id:
        return False
    if run.deadline_at is not None and run.deadline_at <= moment:
        return False
    run.lease_expires_at = moment + timedelta(
        seconds=lease_seconds or DEFAULT_LEASE_SECONDS
    )
    await db.flush()
    return True


async def finish_run(
    db,
    *,
    run_id: uuid.UUID,
    generation: int,
    status: str,
    error_code: str | None = None,
    error_message: str | None = None,
    stop_reason: str | None = None,
    now: datetime | None = None,
) -> bool:
    """以指定代次终结任务；代次不符或任务已取消时拒绝（返回 False）。"""

    if status not in TERMINAL_RUN_STATUSES:
        raise metadata_error(
            ErrorCode.VALIDATION_ERROR, "任务终态不合法", allowed=list(TERMINAL_RUN_STATUSES)
        )
    moment = now or _now()
    run = await db.get(
        QuestionMetadataRun, run_id, with_for_update=True, populate_existing=True
    )
    if run is None:
        return False
    await ensure_run_trace(db, run)
    if run.generation != generation:
        return False
    if run.status == status:
        return True
    if run.status in TERMINAL_RUN_STATUSES:
        return False
    run.status = status
    run.error_code = error_code
    run.error_message = error_message
    run.stop_reason = stop_reason
    run.finished_at = moment
    run.lease_owner = None
    run.lease_expires_at = None
    await db.flush()
    return True


async def cancel_run(db, *, run_id: uuid.UUID, actor=None, now: datetime | None = None):
    """幂等取消：已取消直接返回；已完成的任务不可取消。"""

    moment = now or _now()
    run = await db.get(
        QuestionMetadataRun, run_id, with_for_update=True, populate_existing=True
    )
    if run is None:
        raise metadata_error(ErrorCode.RESOURCE_NOT_FOUND, "元数据任务不存在")
    trace_id = await ensure_run_trace(db, run)
    if run.status == "succeeded":
        raise metadata_error(ErrorCode.METADATA_RUN_NOT_CANCELLABLE, "任务已完成，无法取消")
    if run.status == "cancelled":
        return run
    previous = run.status
    run.status = "cancelled"
    run.stop_reason = "cancelled_by_user"
    run.finished_at = moment
    run.lease_owner = None
    run.lease_expires_at = None
    if actor is not None:
        from app.services.audit import append_audit_event

        with trace_context(trace_id, stage="metadata.cancel"):
            await append_audit_event(
                db,
                entity_type="question_metadata_run",
                entity_id=run.id,
                action="question_metadata.run.cancelled",
                actor=actor,
                reason="用户取消",
                context={"question_id": run.question_id},
                evidence={"previous_status": previous},
            )
    await db.flush()
    return run


async def run_for_question(db, *, question_id: uuid.UUID, run_id: uuid.UUID):
    """按题目校验归属后取 run。"""

    return await db.scalar(
        select(QuestionMetadataRun).where(
            QuestionMetadataRun.id == run_id,
            QuestionMetadataRun.question_id == question_id,
        )
    )


async def latest_run(db, question_id: uuid.UUID):
    return await db.scalar(
        select(QuestionMetadataRun)
        .where(QuestionMetadataRun.question_id == question_id)
        .order_by(QuestionMetadataRun.created_at.desc())
        .limit(1)
    )


async def queued_runs_for_dispatch(db, *, limit: int = DEFAULT_DISPATCH_LIMIT):
    """queued 且尚未派发的任务（beat 对账用）。"""

    return (
        await db.scalars(
            select(QuestionMetadataRun)
            .where(QuestionMetadataRun.status == "queued")
            .order_by(QuestionMetadataRun.enqueued_at.asc())
            .limit(limit)
        )
    ).all()


async def expired_lease_runs(
    db, *, now: datetime | None = None, limit: int = DEFAULT_DISPATCH_LIMIT
):
    """running 但租约已过期的任务（可重新领取或按代次收敛）。"""

    moment = now or _now()
    return (
        await db.scalars(
            select(QuestionMetadataRun)
            .where(
                QuestionMetadataRun.status == "running",
                QuestionMetadataRun.lease_expires_at.is_not(None),
                QuestionMetadataRun.lease_expires_at <= moment,
            )
            .order_by(QuestionMetadataRun.lease_expires_at.asc())
            .limit(limit)
        )
    ).all()


async def fail_deadline_exceeded_runs(
    db, *, now: datetime | None = None, limit: int = 50
) -> int:
    """把超过总时限仍未结束的任务标记失败，记录明确停止原因。"""

    moment = now or _now()
    runs = (
        await db.scalars(
            select(QuestionMetadataRun)
            .where(
                QuestionMetadataRun.status.in_(ACTIVE_RUN_STATUSES),
                QuestionMetadataRun.deadline_at.is_not(None),
                QuestionMetadataRun.deadline_at <= moment,
            )
            .order_by(QuestionMetadataRun.deadline_at.asc())
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    ).all()
    for run in runs:
        trace_id = await ensure_run_trace(db, run)
        with trace_context(trace_id, stage="metadata.deadline"):
            run.status = "failed"
            run.error_code = "metadata_deadline_exceeded"
            run.error_message = "任务超过总执行时限"
            run.stop_reason = "deadline_exceeded"
            run.finished_at = moment
            run.lease_owner = None
            run.lease_expires_at = None
            await db.flush([run])
    return len(runs)


async def pending_reservation_count(db, run_id: uuid.UUID) -> int:
    """未结算预约数（取消或收敛时判断是否还有在途调用）。"""

    return int(
        await db.scalar(
            select(func.count(MetadataCallReservation.id)).where(
                MetadataCallReservation.run_id == run_id,
                MetadataCallReservation.status == "reserved",
            )
        )
        or 0
    )
