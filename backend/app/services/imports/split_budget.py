"""Production budgets; transactions never cross HTTP or lock business owners."""

from __future__ import annotations

import hashlib
import asyncio
import logging
import json
import math
import time
import uuid
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from app.models import ImportJob, ImportJobStatus
from app.database import AsyncSessionLocal
from app.models.production_split_budget import (
    ProductionSplitAttempt as Attempt,
    ProductionSplitBudgetCounter as Counter,
    ProductionSplitRuntimeReservation as Runtime,
)
from app.services.imports.split_config import restore_split_config
from app.services.imports.split_permits import (
    ProductionSplitLimiter as ProductionSplitLimiter,
)
from app.services.settings.budget_ledger import (
    reserve_counter_units,
    settle_counter_units,
)
from app.services.settings.diagnostic_limits import (
    BudgetReservation,
    BudgetSettlement,
    GLOBAL_SUBJECT_ID,
    _commit_after,
    _require_hash,
    _require_units,
    _require_usage_units,
    _require_uuid,
)
from app.utils.errors import BusinessError, ErrorCode

logger = logging.getLogger(__name__)
_RUNTIME_ADVISORY_KEY = 1296585552
_RANK = {"global_day": 0, "actor_day": 1, "batch": 2, "job": 3}


def database_utc_now(db):
    # CURRENT_TIMESTAMP freezes at transaction start and can incorrectly admit
    # a dispatch after it spent the remaining lease waiting on a counter lock.
    """读取数据库当前时间并转换为 UTC，取值异常时抛依赖错误。"""
    value = db.scalar(text("SELECT clock_timestamp()"))
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise _dependency()
    return value.astimezone(timezone.utc)


def acquire_split_permit(job_id, deadline, *, limiter=None):
    """获取生产切题许可，未传入限流器时自建并在结束时关闭。"""
    owned = limiter is None
    limiter = limiter or ProductionSplitLimiter.from_settings()
    try:
        return limiter.acquire(job_id=job_id, deadline=deadline)
    finally:
        if owned:
            limiter.close()


def _dependency():
    return BusinessError(
        ErrorCode.SPLIT_DEPENDENCY_UNAVAILABLE, "Production split ledger is unavailable"
    )


def _conflict():
    return BusinessError(
        ErrorCode.VERSION_CONFLICT,
        "Production split execution ownership changed",
        details={"retryable": False},
    )


def _exhausted(code):
    return BusinessError(
        code,
        "Production split execution budget is exhausted",
        details={"retryable": False},
    )


def _job_config(db, job_id, *, batch_id=None, actor_id=None):
    row = db.execute(
        select(
            ImportJob.stage_inputs,
            ImportJob.batch_id,
            ImportJob.status,
            ImportJob.cancel_requested,
        ).where(ImportJob.id == job_id)
    ).one_or_none()
    if row is None or row.status is not ImportJobStatus.running or row.cancel_requested:
        raise _conflict()
    config = restore_split_config(row.stage_inputs or {})
    if config.strategy != "llm" or config.limits is None:
        raise _conflict()
    if (batch_id is not None and row.batch_id != batch_id) or (
        actor_id is not None and config.authorized_by != actor_id
    ):
        raise _conflict()
    return config


def _counter(db, scope, scope_id, budget_date=None, *, limit=None, runtime_limit=0):
    keys = {"scope": scope, "scope_id": scope_id, "budget_date": budget_date}
    if limit is not None:
        statement = insert(Counter).values(
            id=uuid.uuid4(), **keys, limit_units=limit, runtime_limit_ms=runtime_limit
        )
        db.execute(
            statement.on_conflict_do_nothing(
                index_elements=["scope", "scope_id", "budget_date"]
                if budget_date is not None
                else ["scope", "scope_id"],
                index_where=Counter.budget_date.is_not(None)
                if budget_date is not None
                else Counter.budget_date.is_(None),
            )
        )
    result = db.scalar(
        select(Counter)
        .filter_by(**keys)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if result is None:
        raise _dependency()
    return result


def _scope_keys(attempt):
    return [
        ("global_day", GLOBAL_SUBJECT_ID, attempt.budget_date),
        ("actor_day", attempt.actor_id, attempt.budget_date),
        ("batch", attempt.batch_id, None),
        ("job", attempt.job_id, None),
    ]


def _attempt_scope(db, attempt_id):
    peek = db.get(Attempt, attempt_id, populate_existing=True)
    if peek is None:
        raise BusinessError(
            ErrorCode.RESOURCE_NOT_FOUND, "Production split attempt not found"
        )
    counters = [_counter(db, *key) for key in _scope_keys(peek)]
    attempt = db.get(Attempt, attempt_id, with_for_update=True, populate_existing=True)
    return counters, attempt


def _reservation(attempt):
    return BudgetReservation(
        attempt.attempt_id,
        attempt.state,
        attempt.reserved_units,
        attempt.budget_date,
        attempt.charged_units,
    )


def _owned_runtime(db, logical_call_id, job_id, owner_token):
    runtime = db.get(Runtime, logical_call_id, populate_existing=True)
    if (
        runtime is None
        or runtime.job_id != job_id
        or runtime.owner_token != owner_token
        or runtime.state != "running"
        or runtime.deadline_at <= database_utc_now(db)
    ):
        raise _conflict()
    return runtime


def attempts_used(db, job_id, window_hash):
    """统计该任务在该窗口已开始的切题尝试次数。"""
    return (
        db.scalar(
            select(func.count())
            .select_from(Attempt)
            .where(
                Attempt.job_id == job_id,
                Attempt.window_hash == window_hash,
                Attempt.dispatch_started_at.is_not(None),
            )
        )
        or 0
    )


def reserve_split_attempt(
    db,
    *,
    job_id,
    batch_id,
    actor_id,
    attempt_id,
    logical_call_id,
    window_hash,
    owner_token,
    request_hash,
    units,
):
    """预留一次切题尝试：校验入参、预算与次数后写入预留记录。"""
    for name, value in (
        ("job_id", job_id),
        ("batch_id", batch_id),
        ("actor_id", actor_id),
        ("attempt_id", attempt_id),
        ("logical_call_id", logical_call_id),
        ("owner_token", owner_token),
    ):
        _require_uuid(value, name)
    _require_hash(window_hash, "window_hash")
    _require_hash(request_hash, "request_hash")
    _require_units(units)
    identity = dict(
        job_id=job_id,
        batch_id=batch_id,
        actor_id=actor_id,
        logical_call_id=logical_call_id,
        window_hash=window_hash,
        owner_token=owner_token,
        request_hash=request_hash,
        reserved_units=units,
    )

    def replay(existing):
        if any(getattr(existing, key) != value for key, value in identity.items()):
            raise BusinessError(
                ErrorCode.IDEMPOTENCY_CONFLICT,
                "Split attempt ID was reused with different inputs",
            )
        return _reservation(existing)

    existing = db.get(Attempt, attempt_id, populate_existing=True)
    if existing is not None:
        return replay(existing)
    config = _job_config(db, job_id, batch_id=batch_id, actor_id=actor_id)
    limits = config.limits
    day = database_utc_now(db).date()
    ceilings = [
        limits.global_daily_units,
        limits.actor_daily_units,
        limits.batch_units,
        limits.job_units,
    ]
    counters = [
        _counter(db, "global_day", GLOBAL_SUBJECT_ID, day, limit=ceilings[0]),
        _counter(db, "actor_day", actor_id, day, limit=ceilings[1]),
        _counter(db, "batch", batch_id, limit=ceilings[2]),
        _counter(
            db, "job", job_id, limit=ceilings[3], runtime_limit=limits.job_runtime_ms
        ),
    ]
    existing = db.get(Attempt, attempt_id, populate_existing=True)
    if existing is not None:
        return replay(existing)
    runtime = _owned_runtime(db, logical_call_id, job_id, owner_token)
    if attempts_used(db, job_id, window_hash) >= limits.max_attempts:
        raise _exhausted(ErrorCode.SPLIT_ATTEMPTS_EXHAUSTED)
    known_windows = set(
        db.scalars(
            select(Attempt.window_hash).where(Attempt.job_id == job_id).distinct()
        )
    )
    if window_hash not in known_windows and len(known_windows) >= limits.max_windows:
        raise _exhausted(ErrorCode.SPLIT_ATTEMPTS_EXHAUSTED)
    reserve_counter_units(
        counters,
        units,
        ceilings=ceilings,
        exhausted=_exhausted(ErrorCode.SPLIT_BUDGET_EXHAUSTED),
    )
    attempt = Attempt(
        attempt_id=attempt_id,
        **identity,
        budget_date=day,
        permit_lease_until=runtime.lease_until,
        state="reserved",
    )
    db.add(attempt)
    db.flush()
    return _reservation(attempt)


def mark_split_attempt_dispatching(db, *, attempt_id, owner_token):
    """把预留尝试标记为派发中；令牌或状态不符返回 False，超出次数抛错。"""
    _require_uuid(attempt_id, "attempt_id")
    _require_uuid(owner_token, "owner_token")
    _counters, attempt = _attempt_scope(db, attempt_id)
    if attempt.state != "reserved" or attempt.owner_token != owner_token:
        return False
    _owned_runtime(db, attempt.logical_call_id, attempt.job_id, owner_token)
    config = _job_config(
        db, attempt.job_id, batch_id=attempt.batch_id, actor_id=attempt.actor_id
    )
    if (
        attempts_used(db, attempt.job_id, attempt.window_hash)
        >= config.limits.max_attempts
    ):
        raise _exhausted(ErrorCode.SPLIT_ATTEMPTS_EXHAUSTED)
    attempt.state = "dispatching"
    attempt.dispatch_started_at = database_utc_now(db)
    db.flush()
    return True


def release_reserved_split_attempt(db, *, attempt_id, owner_token):
    """释放预留的切题尝试：退还预留单位并标记为已释放。"""
    counters, attempt = _attempt_scope(db, attempt_id)
    if attempt.owner_token != owner_token or attempt.state != "reserved":
        return False
    settle_counter_units(
        counters, attempt.reserved_units, 0, inconsistent=_dependency()
    )
    attempt.state = "released"
    attempt.settled_at = database_utc_now(db)
    db.flush()
    return True


def settle_split_attempt(db, *, attempt_id, usage_units, receipt_hash):
    """结算切题尝试用量，重复结算需与首次一致，否则抛冲突。"""
    _require_uuid(attempt_id, "attempt_id")
    _require_hash(receipt_hash, "receipt_hash")
    if usage_units is not None:
        _require_usage_units(usage_units)
    counters, attempt = _attempt_scope(db, attempt_id)
    charged = attempt.reserved_units if usage_units is None else usage_units
    state = "unknown" if usage_units is None else "settled"
    if attempt.state in {"settled", "unknown"}:
        if (attempt.state, attempt.charged_units, attempt.receipt_hash) != (
            state,
            charged,
            receipt_hash,
        ):
            raise BusinessError(
                ErrorCode.IDEMPOTENCY_CONFLICT,
                "Split attempt was already settled differently",
            )
        return BudgetSettlement(attempt_id, state, charged, attempt.budget_date, True)
    if attempt.state != "dispatching":
        raise _conflict()
    if charged > attempt.reserved_units:
        logger.warning(
            "Production usage exceeded reservation",
            extra={"attempt_id": str(attempt_id), "charged_units": charged},
        )
    settle_counter_units(
        counters, attempt.reserved_units, charged, inconsistent=_dependency()
    )
    attempt.state, attempt.charged_units, attempt.receipt_hash = (
        state,
        charged,
        receipt_hash,
    )
    attempt.settled_at = database_utc_now(db)
    db.flush()
    return BudgetSettlement(attempt_id, state, charged, attempt.budget_date, False)


def reserve_split_runtime(db, *, logical_call_id, job_id, owner_token, deadline_ms):
    """预留切题运行时长，校验截止时间与任务预算后写入运行记录。"""
    for name, value in (
        ("logical_call_id", logical_call_id),
        ("job_id", job_id),
        ("owner_token", owner_token),
    ):
        _require_uuid(value, name)
    if type(deadline_ms) is not int or not 0 < deadline_ms <= 60000:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR, "Invalid production window deadline"
        )
    # Short DB backstop: a Redis restart cannot forget the two live executions.
    db.execute(
        text("SELECT pg_advisory_xact_lock(:key)"), {"key": _RUNTIME_ADVISORY_KEY}
    )
    config = _job_config(db, job_id)
    counter = _counter(
        db,
        "job",
        job_id,
        limit=config.limits.job_units,
        runtime_limit=config.limits.job_runtime_ms,
    )
    existing = db.get(Runtime, logical_call_id, populate_existing=True)
    if existing is not None:
        if (
            existing.job_id != job_id
            or existing.owner_token != owner_token
            or existing.state != "running"
        ):
            raise _conflict()
        return _owned_runtime(db, logical_call_id, job_id, owner_token).reserved_ms
    if (
        db.scalar(
            select(Runtime.logical_call_id).where(
                Runtime.job_id == job_id, Runtime.state == "running"
            )
        )
        is not None
    ):
        raise _conflict()
    remaining = (
        min(counter.runtime_limit_ms, config.limits.job_runtime_ms)
        - counter.reserved_runtime_ms
        - counter.charged_runtime_ms
    )
    if remaining <= 0:
        raise _exhausted(ErrorCode.SPLIT_RUNTIME_EXHAUSTED)
    now = database_utc_now(db)
    active = (
        db.scalar(
            select(func.count())
            .select_from(Runtime)
            .where(Runtime.state == "running", Runtime.lease_until > now)
        )
        or 0
    )
    if active >= 2:
        raise BusinessError(
            ErrorCode.RATE_LIMITED, "Production split concurrency limit is reached"
        )
    reserved_ms = min(deadline_ms, config.limits.window_deadline_ms, remaining)
    deadline = now + timedelta(milliseconds=reserved_ms)
    counter.reserved_runtime_ms += reserved_ms
    db.add(
        Runtime(
            logical_call_id=logical_call_id,
            job_id=job_id,
            owner_token=owner_token,
            state="running",
            reserved_ms=reserved_ms,
            started_at=now,
            deadline_at=deadline,
            lease_until=deadline + timedelta(seconds=5),
        )
    )
    db.flush()
    return reserved_ms


def settle_split_runtime(db, *, logical_call_id, elapsed_ms):
    """结算切题运行时长，返回实际计费的毫秒数。"""
    peek = db.get(Runtime, logical_call_id, populate_existing=True)
    if peek is None:
        raise BusinessError(
            ErrorCode.RESOURCE_NOT_FOUND, "Split runtime reservation not found"
        )
    if elapsed_ms is not None and (type(elapsed_ms) is not int or elapsed_ms < 0):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid split elapsed time")
    counter = _counter(db, "job", peek.job_id)
    runtime = db.get(
        Runtime, logical_call_id, with_for_update=True, populate_existing=True
    )
    charged = runtime.reserved_ms if elapsed_ms is None else elapsed_ms
    state = "unknown" if elapsed_ms is None else "settled"
    if runtime.state != "running":
        if runtime.state != state or runtime.charged_ms != charged:
            raise BusinessError(
                ErrorCode.IDEMPOTENCY_CONFLICT,
                "Split runtime was already settled differently",
            )
        return charged
    if counter.reserved_runtime_ms < runtime.reserved_ms:
        raise _dependency()
    counter.reserved_runtime_ms -= runtime.reserved_ms
    counter.charged_runtime_ms += charged
    runtime.state, runtime.charged_ms, runtime.settled_at = (
        state,
        charged,
        database_utc_now(db),
    )
    db.flush()
    return charged


def recover_split_execution(db, *, job_id):
    """Settle expired owners before permitting a new logical execution."""
    db.execute(
        text("SELECT pg_advisory_xact_lock(:key)"), {"key": _RUNTIME_ADVISORY_KEY}
    )
    now = database_utc_now(db)
    attempts = list(
        db.scalars(
            select(Attempt).where(
                Attempt.job_id == job_id,
                Attempt.state.in_(["reserved", "dispatching"]),
                Attempt.permit_lease_until <= now,
            )
        )
    )
    runtimes = list(
        db.scalars(
            select(Runtime).where(
                Runtime.job_id == job_id,
                Runtime.state == "running",
                Runtime.lease_until <= now,
            )
        )
    )
    # Prelock ALL dates before batch/job rows, including when recovery crosses
    # midnight, so today's reservation cannot form a cycle with an old day.
    keys = {key for attempt in attempts for key in _scope_keys(attempt)}
    if runtimes:
        keys.add(("job", job_id, None))
    for key in sorted(
        keys, key=lambda key: (_RANK[key[0]], key[2] or date.min, str(key[1]))
    ):
        _counter(db, *key)
    recovered = 0
    for peek in attempts:
        attempt = db.get(Attempt, peek.attempt_id, populate_existing=True)
        if attempt.state == "reserved":
            recovered += int(
                release_reserved_split_attempt(
                    db, attempt_id=attempt.attempt_id, owner_token=attempt.owner_token
                )
            )
        elif attempt.state == "dispatching":
            receipt = hashlib.sha256(
                f"recovered-unknown:{attempt.attempt_id}".encode()
            ).hexdigest()
            settle_split_attempt(
                db,
                attempt_id=attempt.attempt_id,
                usage_units=None,
                receipt_hash=receipt,
            )
            recovered += 1
    for runtime in runtimes:
        settle_split_runtime(
            db, logical_call_id=runtime.logical_call_id, elapsed_ms=None
        )
        recovered += 1
    return recovered


async def _budget_step(session_factory, operation, *, deadline=None):
    limit = datetime.now(timezone.utc) + timedelta(seconds=2)
    if deadline is not None:
        limit = min(limit, deadline)
    remaining = (limit - datetime.now(timezone.utc)).total_seconds()
    try:
        async with asyncio.timeout(max(0, remaining)):
            async with session_factory() as db:
                return await _commit_after(db, operation, deadline=limit)
    except BusinessError as error:
        if error.code is ErrorCode.DIAGNOSTIC_DEPENDENCY_UNAVAILABLE:
            raise _dependency() from None
        raise
    except (TimeoutError, OSError, SQLAlchemyError):
        raise _dependency() from None


class DatabaseProductionSplitAdmission:
    """Server-owned job/window capability; actor and limits come from B5."""

    def __init__(
        self, *, job_id, window_hash, limiter=None, session_factory=AsyncSessionLocal
    ):
        _require_uuid(job_id, "job_id")
        _require_hash(window_hash, "window_hash")
        self.job_id, self.window_hash = job_id, window_hash
        self.limiter = limiter
        self.session_factory = session_factory

    async def acquire(self, *, call_context):
        """在生产切题上下文中申请许可与运行时长预留，上下文不符或超时则抛错。"""
        if (
            call_context.budget_scope != "production_split"
            or call_context.task_id != self.job_id
        ):
            raise _conflict()
        limiter = self.limiter or ProductionSplitLimiter.from_settings()
        remaining = min(
            60, (call_context.deadline or time.monotonic()) - time.monotonic()
        )
        if remaining <= 0:
            raise _exhausted(ErrorCode.SPLIT_RUNTIME_EXHAUSTED)
        deadline = datetime.now(timezone.utc) + timedelta(seconds=remaining)
        permit = await asyncio.to_thread(
            acquire_split_permit, self.job_id, deadline, limiter=limiter
        )
        try:
            await _budget_step(
                self.session_factory,
                lambda db: recover_split_execution(db, job_id=self.job_id),
                deadline=deadline,
            )

            def prepare(db):
                config = _job_config(db, self.job_id)
                used = attempts_used(db, self.job_id, self.window_hash)
                if used >= config.limits.max_attempts:
                    raise _exhausted(ErrorCode.SPLIT_ATTEMPTS_EXHAUSTED)
                batch_id = db.scalar(
                    select(ImportJob.batch_id).where(ImportJob.id == self.job_id)
                )
                duration = min(
                    60000,
                    math.floor(
                        (deadline - datetime.now(timezone.utc)).total_seconds() * 1000
                    ),
                )
                reserve_split_runtime(
                    db,
                    logical_call_id=call_context.logical_call_id,
                    job_id=self.job_id,
                    owner_token=permit.owner_token,
                    deadline_ms=max(1, duration),
                )
                runtime = db.get(Runtime, call_context.logical_call_id)
                return (
                    config,
                    batch_id,
                    runtime.deadline_at,
                    used,
                )

            config, batch_id, actual_deadline, used = await _budget_step(
                self.session_factory, prepare, deadline=deadline
            )
            call_context.deadline = min(
                call_context.deadline,
                time.monotonic()
                + (actual_deadline - datetime.now(timezone.utc)).total_seconds(),
            )
            call_context.attempts_used = max(call_context.attempts_used, used)
            return _ProductionSplitDispatch(
                job_id=self.job_id,
                batch_id=batch_id,
                window_hash=self.window_hash,
                config=config,
                limiter=limiter,
                permit=permit,
                context=call_context,
                session_factory=self.session_factory,
                owns_limiter=self.limiter is None,
                deadline=actual_deadline,
            )
        except BaseException:
            try:
                await asyncio.to_thread(limiter.release, permit)
            finally:
                if self.limiter is None:
                    limiter.close()
            raise


class _ProductionSplitDispatch:
    def __init__(
        self,
        *,
        job_id,
        batch_id,
        window_hash,
        config,
        limiter,
        permit,
        context,
        session_factory,
        owns_limiter,
        deadline,
    ):
        self.job_id, self.batch_id, self.window_hash = job_id, batch_id, window_hash
        self.config, self.limiter, self.permit = config, limiter, permit
        self.context, self.session_factory = context, session_factory
        self.output_limit = config.limits.output_tokens
        self.deadline = deadline
        self._owns_limiter, self._closed, self._lost = owns_limiter, False, False
        self._started = time.monotonic()

    async def _refresh(self):
        if self._closed or self._lost:
            raise _dependency()
        if time.monotonic() >= self.context.deadline:
            raise BusinessError(
                ErrorCode.UPSTREAM_TIMEOUT, "Production split deadline elapsed"
            )
        try:
            if not await asyncio.to_thread(self.limiter.refresh, self.permit):
                raise _dependency()
        except BusinessError:
            self._lost = True
            raise

    async def _invoke(self, invoke):
        if time.monotonic() >= self.context.deadline:
            raise TimeoutError("Production split deadline elapsed before dispatch")

        async def heartbeat():
            while True:
                await asyncio.sleep(0.5)
                await self._refresh()

        request = asyncio.create_task(invoke())
        monitor = asyncio.create_task(heartbeat())
        try:
            done, _ = await asyncio.wait(
                [request, monitor],
                timeout=max(0, self.context.deadline - time.monotonic()),
                return_when=asyncio.FIRST_COMPLETED,
            )
            if monitor in done:
                await monitor
                raise _dependency()
            if request not in done:
                raise TimeoutError("Production split deadline elapsed")
            response = await request
            await self._refresh()
            return response
        finally:
            for task in (request, monitor):
                if not task.done():
                    task.cancel()
            await asyncio.gather(request, monitor, return_exceptions=True)

    async def dispatch(
        self,
        *,
        snapshot,
        call_context,
        input_units,
        max_output_tokens,
        attempt_id,
        invoke,
        receipt_outcome,
        usage_units,
    ):
        """派发单个切题窗口调用，校验上下文、快照与用量后执行。"""
        if (
            call_context is not self.context
            or snapshot.to_stage_state() != self.config.llm_snapshot.to_stage_state()
            or not 0 < input_units <= self.config.limits.input_tokens
            or not 0 < max_output_tokens <= self.output_limit
        ):
            raise _conflict()
        await self._refresh()
        request_hash = hashlib.sha256(
            json.dumps(
                {
                    "window": self.window_hash,
                    "binding": str(snapshot.binding_id),
                    "config_version": snapshot.config_version,
                    "input_units": input_units,
                    "output_tokens": max_output_tokens,
                },
                sort_keys=True,
            ).encode()
        ).hexdigest()
        reserved = sent = False
        try:
            await _budget_step(
                self.session_factory,
                lambda db: reserve_split_attempt(
                    db,
                    job_id=self.job_id,
                    batch_id=self.batch_id,
                    actor_id=self.config.authorized_by,
                    attempt_id=attempt_id,
                    logical_call_id=call_context.logical_call_id,
                    window_hash=self.window_hash,
                    owner_token=self.permit.owner_token,
                    request_hash=request_hash,
                    units=input_units + max_output_tokens,
                ),
                deadline=self.deadline,
            )
            reserved = True
            await self._refresh()
            sent = await _budget_step(
                self.session_factory,
                lambda db: mark_split_attempt_dispatching(
                    db, attempt_id=attempt_id, owner_token=self.permit.owner_token
                ),
                deadline=self.deadline,
            )
            if not sent:
                raise _conflict()
            response = await self._invoke(invoke)
        except BaseException:
            if reserved:
                try:
                    if sent:
                        await _budget_step(
                            self.session_factory,
                            lambda db: settle_split_attempt(
                                db,
                                attempt_id=attempt_id,
                                usage_units=None,
                                receipt_hash=hashlib.sha256(
                                    f"unknown:{attempt_id}".encode()
                                ).hexdigest(),
                            ),
                        )
                    else:
                        await _budget_step(
                            self.session_factory,
                            lambda db: release_reserved_split_attempt(
                                db,
                                attempt_id=attempt_id,
                                owner_token=self.permit.owner_token,
                            ),
                        )
                except (BusinessError, asyncio.CancelledError):
                    logger.warning(
                        "Split attempt awaits lease recovery",
                        extra={"attempt_id": str(attempt_id)},
                    )
            raise
        usage = usage_units(response)
        receipt = hashlib.sha256(
            f"{attempt_id}:{receipt_outcome(response)}:{usage}".encode()
        ).hexdigest()
        await _budget_step(
            self.session_factory,
            lambda db: settle_split_attempt(
                db, attempt_id=attempt_id, usage_units=usage, receipt_hash=receipt
            ),
        )
        return response

    async def close(self):
        """关闭派发器：结算运行时长并释放相关资源。"""
        if self._closed:
            return
        self._closed = True
        try:
            await _budget_step(
                self.session_factory,
                lambda db: settle_split_runtime(
                    db,
                    logical_call_id=self.context.logical_call_id,
                    elapsed_ms=max(
                        0, math.ceil((time.monotonic() - self._started) * 1000)
                    ),
                ),
            )
        finally:
            try:
                await asyncio.to_thread(self.limiter.release, self.permit)
            except BusinessError:
                logger.warning("Split permit will expire by its original deadline")
            if self._owns_limiter:
                self.limiter.close()
