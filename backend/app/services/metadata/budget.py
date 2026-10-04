"""元数据任务的持久调用预约与预算限额。

每次出站请求前先落一条 metadata_call_reservations：只有确认「未出站」的预约才能
释放；已出站或结果不明的预约按 consumed／unknown 保守占用额度，租约过期与用户取消
都不追回已经发生的调用，unknown 继续占额度。

限额读 Settings（METADATA_MAX_CALLS_PER_RUN、METADATA_GLOBAL_CONCURRENCY），在
调用时读取，便于测试与运行期调整。全局并发由数据库计数约束，不使用进程内
semaphore：单个 run 持有未过期预约即占用一个并发名额，租约过期也不代表上游已经
停止，因此旧 worker 迟到时仍按保守额度拒绝新出站。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select

from app.config import settings
from app.models.question_metadata import (
    RESERVATION_KINDS,
    RESERVATION_STATUSES,
    MetadataCallReservation,
    QuestionMetadataRun,
)
from app.services.metadata.snapshot import metadata_error
from app.utils.errors import ErrorCode

DEFAULT_RESERVATION_LEASE_SECONDS = 120
# 结构修复至多一次、语义复核至多一轮；其余额度留给首轮与瞬时重试。
KIND_LIMITS = {"repair": 1, "review": 1}
# 只有确认未出站才不算消耗。
CONSUMING_STATUSES = ("reserved", "consumed", "unknown")
TERMINAL_RESERVATION_STATUSES = ("released", "consumed", "unknown")
# 全局并发计数与写入必须串行化，否则两个事务可能同时看到“未满”而一起放行。
# 编号接在模型绑定（6_210_024_00x）与 LLM 绑定（6_210_024_10x）之后，避免冲突。
METADATA_CONCURRENCY_LOCK = 6_210_024_201


@dataclass(frozen=True)
class BudgetState:
    """一个 run 的调用预算快照。"""

    max_calls: int
    used_calls: int
    repair_used: int
    review_used: int

    @property
    def remaining_calls(self) -> int:
        return max(0, self.max_calls - self.used_calls)

    @property
    def exhausted(self) -> bool:
        return self.remaining_calls <= 0


def max_calls_per_run() -> int:
    return int(settings.METADATA_MAX_CALLS_PER_RUN)


def global_concurrency() -> int:
    return int(settings.METADATA_GLOBAL_CONCURRENCY)


async def lock_global_concurrency(db) -> None:
    """在当前事务内串行化全局并发判定，事务结束自动释放。"""

    await db.execute(select(func.pg_advisory_xact_lock(METADATA_CONCURRENCY_LOCK)))


def _now() -> datetime:
    return datetime.now(timezone.utc)


async def budget_state(db, run_id: uuid.UUID) -> BudgetState:
    rows = (
        await db.execute(
            select(MetadataCallReservation.kind, MetadataCallReservation.status).where(
                MetadataCallReservation.run_id == run_id
            )
        )
    ).all()
    used = sum(1 for _, status in rows if status in CONSUMING_STATUSES)
    repair_used = sum(
        1 for kind, status in rows if kind == "repair" and status in CONSUMING_STATUSES
    )
    review_used = sum(
        1 for kind, status in rows if kind == "review" and status in CONSUMING_STATUSES
    )
    return BudgetState(
        max_calls=max_calls_per_run(),
        used_calls=used,
        repair_used=repair_used,
        review_used=review_used,
    )


async def active_reservation_runs(
    db,
    *,
    exclude_run_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> int:
    """当前持有未过期预约的 run 数（共享存储口径的并发占用）。"""

    moment = now or _now()
    statement = select(func.count(func.distinct(MetadataCallReservation.run_id))).where(
        MetadataCallReservation.status == "reserved",
        MetadataCallReservation.lease_expires_at.is_not(None),
        MetadataCallReservation.lease_expires_at > moment,
    )
    if exclude_run_id is not None:
        statement = statement.where(MetadataCallReservation.run_id != exclude_run_id)
    return int(await db.scalar(statement) or 0)


async def reserve_call(
    db,
    *,
    run: QuestionMetadataRun,
    kind: str,
    generation: int,
    now: datetime | None = None,
    lease_seconds: int | None = None,
) -> MetadataCallReservation | None:
    """出站前预约。返回 None 表示预算或全局并发额度不足（调用方不得出站）。

    执行状态与代次不匹配属于安全性问题，直接抛错，避免旧 worker 继续调用模型。
    """

    if kind not in RESERVATION_KINDS:
        raise metadata_error(
            ErrorCode.VALIDATION_ERROR, "调用类型不合法", allowed=list(RESERVATION_KINDS)
        )
    moment = now or _now()
    locked = await db.get(
        QuestionMetadataRun, run.id, with_for_update=True, populate_existing=True
    )
    if locked is None:
        raise metadata_error(ErrorCode.RESOURCE_NOT_FOUND, "元数据任务不存在")
    if locked.status == "cancelled":
        raise metadata_error(ErrorCode.METADATA_RUN_NOT_CANCELLABLE, "任务已取消")
    if locked.status in ("succeeded", "failed"):
        raise metadata_error(ErrorCode.METADATA_RESULT_STALE, "任务已经结束")
    if locked.status != "running":
        raise metadata_error(ErrorCode.METADATA_RESULT_STALE, "任务尚未被领取")
    if locked.generation != generation:
        raise metadata_error(ErrorCode.METADATA_RESULT_STALE, "执行代次已过期")

    state = await budget_state(db, locked.id)
    if state.exhausted:
        return None
    limit = KIND_LIMITS.get(kind)
    if limit is not None:
        used = state.repair_used if kind == "repair" else state.review_used
        if used >= limit:
            return None
    await lock_global_concurrency(db)
    if await active_reservation_runs(db, exclude_run_id=locked.id, now=moment) >= global_concurrency():
        return None

    next_call_no = int(
        await db.scalar(
            select(func.coalesce(func.max(MetadataCallReservation.call_no), 0) + 1).where(
                MetadataCallReservation.run_id == locked.id
            )
        )
        or 1
    )
    reservation = MetadataCallReservation(
        run_id=locked.id,
        call_no=next_call_no,
        kind=kind,
        generation=generation,
        status="reserved",
        reserved_at=moment,
        lease_expires_at=moment
        + timedelta(seconds=lease_seconds or DEFAULT_RESERVATION_LEASE_SECONDS),
    )
    db.add(reservation)
    await db.flush()
    return reservation


async def settle_call(
    db,
    reservation: MetadataCallReservation,
    *,
    status: str,
    generation: int,
    now: datetime | None = None,
) -> MetadataCallReservation:
    """结算预约；重复结算幂等。

    released 只允许在「确认未出站」时使用；已出站或结果不明必须记
    consumed／unknown，以便继续占用保守额度。
    """

    if status not in TERMINAL_RESERVATION_STATUSES:
        raise metadata_error(
            ErrorCode.VALIDATION_ERROR,
            "结算状态不合法",
            allowed=list(TERMINAL_RESERVATION_STATUSES),
        )
    # 网络期间本会话不持有行锁；重新读取，避免覆写对账已经结算的 unknown。
    locked = await db.get(
        MetadataCallReservation, reservation.id, with_for_update=True, populate_existing=True
    )
    if locked is None:
        raise metadata_error(ErrorCode.RESOURCE_NOT_FOUND, "调用预约不存在")
    reservation = locked
    if reservation.status != "reserved":
        return reservation
    if reservation.generation != generation:
        raise metadata_error(ErrorCode.METADATA_RESULT_STALE, "执行代次已过期")
    reservation.status = status
    reservation.settled_at = now or _now()
    await db.flush()
    return reservation


async def expire_stale_reservations(
    db,
    *,
    run_id: uuid.UUID | None = None,
    now: datetime | None = None,
    limit: int = 200,
) -> int:
    """把租约过期的未结算预约保守记为 unknown（继续占用额度）。"""

    moment = now or _now()
    statement = (
        select(MetadataCallReservation)
        .where(
            MetadataCallReservation.status == "reserved",
            MetadataCallReservation.lease_expires_at.is_not(None),
            MetadataCallReservation.lease_expires_at <= moment,
        )
        .order_by(MetadataCallReservation.reserved_at)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    if run_id is not None:
        statement = statement.where(MetadataCallReservation.run_id == run_id)
    reservations = (await db.scalars(statement)).all()
    for reservation in reservations:
        reservation.status = "unknown"
        reservation.settled_at = moment
    if reservations:
        await db.flush()
    return len(reservations)


async def active_reservation_for_run(db, run_id: uuid.UUID):
    """当前未结算预约（用于取消/对账时判断是否已出站）。"""

    return (
        await db.scalars(
            select(MetadataCallReservation)
            .where(
                MetadataCallReservation.run_id == run_id,
                MetadataCallReservation.status == "reserved",
            )
            .order_by(MetadataCallReservation.call_no)
        )
    ).all()


def reservation_status_values() -> tuple[str, ...]:
    return RESERVATION_STATUSES
