"""诊断请求的 Redis 许可、频率限制与 PostgreSQL 预算账本。"""

from __future__ import annotations

import asyncio
import hashlib
import ipaddress
import json
import logging
import math
import re
import uuid
from collections.abc import Awaitable, Callable, Generator
from contextlib import suppress
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Literal, TypeVar
from urllib.parse import urlsplit

import redis
from redis.exceptions import RedisError
from sqlalchemy import select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.models.diagnostic_budget import DiagnosticBudgetAttempt, DiagnosticBudgetCounter
from app.services.settings.budget_ledger import reserve_counter_units, settle_counter_units
from app.utils.errors import BusinessError, ErrorCode


DiagnosticAttemptState = Literal[
    "reserved",
    "dispatching",
    "settled",
    "unknown",
    "released",
]
GLOBAL_SUBJECT_ID = uuid.UUID("00000000-0000-0000-0000-000000000000")
_HASH = re.compile(r"[0-9a-f]{64}\Z")
_RELEASE_REASON = re.compile(r"[a-z0-9][a-z0-9_:-]{0,63}\Z")
_MAX_UNITS = 10_000_000
_LEASE_GRACE = timedelta(seconds=5)
_RESULT = TypeVar("_RESULT")
logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DiagnosticBudgetLimits:
    """一个 UTC 日期内冻结的诊断预算上限。"""

    global_daily_units: int
    actor_daily_units: int

    def __post_init__(self) -> None:
        for value in (self.global_daily_units, self.actor_daily_units):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError("diagnostic budget limits must be positive integers")


@dataclass(frozen=True)
class DiagnosticPermit:
    """Redis 分布式许可的随机 owner token 和截止时间。"""

    owner_token: uuid.UUID
    deadline: datetime
    lease_until: datetime


@dataclass(frozen=True)
class BudgetReservation:
    """一次诊断预算预留：尝试 ID、状态、预留单位与预算日期。"""
    attempt_id: uuid.UUID
    state: DiagnosticAttemptState
    reserved_units: int
    budget_date: date
    charged_units: int | None


@dataclass(frozen=True)
class BudgetSettlement:
    """预算结算结果：尝试 ID、状态、计费单位与是否幂等。"""
    attempt_id: uuid.UUID
    state: Literal["settled", "unknown"]
    charged_units: int
    budget_date: date
    idempotent: bool


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _require_uuid(value: uuid.UUID, field_name: str) -> None:
    if not isinstance(value, uuid.UUID):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, f"{field_name} must be a UUID")


def _require_units(value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value <= _MAX_UNITS:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Diagnostic units are out of range")


def _require_usage_units(value: int) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= _MAX_UNITS:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Diagnostic usage units are out of range")


def _require_hash(value: str, field_name: str) -> None:
    if not isinstance(value, str) or _HASH.fullmatch(value) is None:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, f"{field_name} must be a SHA-256 digest")


def _reservation_from(attempt: DiagnosticBudgetAttempt) -> BudgetReservation:
    return BudgetReservation(
        attempt_id=attempt.attempt_id,
        state=attempt.state,
        reserved_units=attempt.reserved_units,
        budget_date=attempt.budget_date,
        charged_units=attempt.charged_units,
    )


def _database_utc_date(db: Session) -> date:
    value = db.execute(
        text("SELECT (CURRENT_TIMESTAMP AT TIME ZONE 'UTC')::date")
    ).scalar_one()
    if not isinstance(value, date):
        raise BusinessError(
            ErrorCode.DIAGNOSTIC_DEPENDENCY_UNAVAILABLE,
            "Diagnostic budget clock is unavailable",
        )
    return value


def _database_utc_now(db: Session) -> datetime:
    value = db.execute(text("SELECT CURRENT_TIMESTAMP")).scalar_one()
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise BusinessError(
            ErrorCode.DIAGNOSTIC_DEPENDENCY_UNAVAILABLE,
            "Diagnostic budget clock is unavailable",
        )
    return value.astimezone(timezone.utc)


def configured_budget_limits() -> DiagnosticBudgetLimits:
    """从配置读取诊断预算上限。"""
    from app.config import settings

    return DiagnosticBudgetLimits(
        global_daily_units=settings.MODEL_HUB_DIAGNOSTIC_GLOBAL_DAILY_UNITS,
        actor_daily_units=settings.MODEL_HUB_DIAGNOSTIC_ACTOR_DAILY_UNITS,
    )


def diagnostic_probe_deadline() -> datetime:
    """读取部署配置后生成诊断调用的绝对 UTC 截止时间。"""

    from app.config import settings

    seconds = settings.MODEL_HUB_DIAGNOSTIC_PROBE_DEADLINE_SECONDS
    if isinstance(seconds, bool) or not isinstance(seconds, int) or seconds <= 0:
        raise BusinessError(
            ErrorCode.DIAGNOSTIC_DEPENDENCY_UNAVAILABLE,
            "Diagnostic probe deadline is unavailable",
        )
    return _utc_now() + timedelta(seconds=seconds)


def _lock_counter(
    db: Session,
    *,
    budget_date: date,
    subject_type: Literal["global", "actor"],
    subject_id: uuid.UUID,
    limit_units: int,
) -> DiagnosticBudgetCounter:
    """插入或锁定一个计数器，调用者必须按 global→actor 顺序调用。"""

    db.execute(
        insert(DiagnosticBudgetCounter)
        .values(
            budget_date=budget_date,
            subject_type=subject_type,
            subject_id=subject_id,
            reserved_units=0,
            charged_units=0,
            limit_units=limit_units,
        )
        .on_conflict_do_nothing(
            index_elements=["budget_date", "subject_type", "subject_id"]
        )
    )
    counter = db.scalar(
        select(DiagnosticBudgetCounter)
        .where(
            DiagnosticBudgetCounter.budget_date == budget_date,
            DiagnosticBudgetCounter.subject_type == subject_type,
            DiagnosticBudgetCounter.subject_id == subject_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if counter is None:
        raise BusinessError(
            ErrorCode.DIAGNOSTIC_DEPENDENCY_UNAVAILABLE,
            "Diagnostic budget counter is unavailable",
        )
    return counter


def _lock_attempt(db: Session, attempt_id: uuid.UUID) -> DiagnosticBudgetAttempt:
    attempt = db.scalar(
        select(DiagnosticBudgetAttempt)
        .where(DiagnosticBudgetAttempt.attempt_id == attempt_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if attempt is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Diagnostic attempt not found")
    return attempt


def _lock_existing_counter(
    db: Session,
    *,
    budget_date: date,
    subject_type: Literal["global", "actor"],
    subject_id: uuid.UUID,
) -> DiagnosticBudgetCounter:
    counter = db.scalar(
        select(DiagnosticBudgetCounter)
        .where(
            DiagnosticBudgetCounter.budget_date == budget_date,
            DiagnosticBudgetCounter.subject_type == subject_type,
            DiagnosticBudgetCounter.subject_id == subject_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if counter is None:
        raise BusinessError(
            ErrorCode.DIAGNOSTIC_DEPENDENCY_UNAVAILABLE,
            "Diagnostic budget ledger is incomplete",
        )
    return counter


def _peek_attempt(db: Session, attempt_id: uuid.UUID) -> DiagnosticBudgetAttempt | None:
    return db.get(DiagnosticBudgetAttempt, attempt_id, populate_existing=True)


def _lock_attempt_scope(
    db: Session,
    attempt_id: uuid.UUID,
) -> tuple[DiagnosticBudgetCounter, DiagnosticBudgetCounter, DiagnosticBudgetAttempt]:
    """保持全局→用户→attempt 锁顺序，避免结算与预留反向死锁。"""

    peeked = _peek_attempt(db, attempt_id)
    if peeked is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Diagnostic attempt not found")
    global_counter = _lock_existing_counter(
        db,
        budget_date=peeked.budget_date,
        subject_type="global",
        subject_id=GLOBAL_SUBJECT_ID,
    )
    actor_counter = _lock_existing_counter(
        db,
        budget_date=peeked.budget_date,
        subject_type="actor",
        subject_id=peeked.actor_id,
    )
    attempt = _lock_attempt(db, attempt_id)
    return global_counter, actor_counter, attempt


def _ensure_counter_balance(counter: DiagnosticBudgetCounter, reserved_units: int) -> None:
    if counter.reserved_units < reserved_units:
        raise BusinessError(
            ErrorCode.DIAGNOSTIC_DEPENDENCY_UNAVAILABLE,
            "Diagnostic budget ledger is inconsistent",
        )


def _matches_existing_reservation(
    attempt: DiagnosticBudgetAttempt,
    *,
    logical_call_id: uuid.UUID,
    actor_id: uuid.UUID,
    owner_token: uuid.UUID,
    request_hash: str,
    units: int,
    permit_lease_until: datetime | None,
) -> bool:
    return (
        attempt.logical_call_id == logical_call_id
        and attempt.actor_id == actor_id
        and attempt.owner_token == owner_token
        and attempt.request_hash == request_hash
        and attempt.reserved_units == units
        and attempt.permit_lease_until == permit_lease_until
    )


def reserve_attempt(
    db: Session,
    *,
    attempt_id: uuid.UUID,
    logical_call_id: uuid.UUID,
    actor_id: uuid.UUID,
    owner_token: uuid.UUID,
    request_hash: str,
    units: int,
    permit_lease_until: datetime | None = None,
    limits: DiagnosticBudgetLimits | None = None,
) -> BudgetReservation:
    """原子预留一次尚未发送的上游诊断尝试，不提交调用方事务。"""

    for field_name, value in (
        ("attempt_id", attempt_id),
        ("logical_call_id", logical_call_id),
        ("actor_id", actor_id),
        ("owner_token", owner_token),
    ):
        _require_uuid(value, field_name)
    _require_hash(request_hash, "request_hash")
    _require_units(units)
    if permit_lease_until is not None:
        if not isinstance(permit_lease_until, datetime) or permit_lease_until.tzinfo is None:
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR,
                "Diagnostic permit lease must be timezone-aware",
            )
        permit_lease_until = permit_lease_until.astimezone(timezone.utc)
    limits = limits or configured_budget_limits()

    existing = _peek_attempt(db, attempt_id)
    if existing is not None:
        if not _matches_existing_reservation(
            existing,
            logical_call_id=logical_call_id,
            actor_id=actor_id,
            owner_token=owner_token,
            request_hash=request_hash,
            units=units,
            permit_lease_until=permit_lease_until,
        ):
            raise BusinessError(
                ErrorCode.IDEMPOTENCY_CONFLICT,
                "Diagnostic attempt ID was reused with different inputs",
            )
        return _reservation_from(existing)

    budget_date = _database_utc_date(db)
    global_counter = _lock_counter(
        db,
        budget_date=budget_date,
        subject_type="global",
        subject_id=GLOBAL_SUBJECT_ID,
        limit_units=limits.global_daily_units,
    )
    actor_counter = _lock_counter(
        db,
        budget_date=budget_date,
        subject_type="actor",
        subject_id=actor_id,
        limit_units=limits.actor_daily_units,
    )
    # 等待全局计数器后重读：并发的相同 attempt 只能由一个事务创建。
    existing = _peek_attempt(db, attempt_id)
    if existing is not None:
        if not _matches_existing_reservation(
            existing,
            logical_call_id=logical_call_id,
            actor_id=actor_id,
            owner_token=owner_token,
            request_hash=request_hash,
            units=units,
            permit_lease_until=permit_lease_until,
        ):
            raise BusinessError(
                ErrorCode.IDEMPOTENCY_CONFLICT,
                "Diagnostic attempt ID was reused with different inputs",
            )
        return _reservation_from(existing)

    reserve_counter_units(
        (global_counter, actor_counter),
        units,
        exhausted=BusinessError(
            ErrorCode.RATE_LIMITED,
            "Diagnostic daily budget is exhausted",
            details={"retry_after_ms": 0},
        ),
    )
    attempt = DiagnosticBudgetAttempt(
        attempt_id=attempt_id,
        logical_call_id=logical_call_id,
        actor_id=actor_id,
        budget_date=budget_date,
        request_hash=request_hash,
        reserved_units=units,
        state="reserved",
        owner_token=owner_token,
        permit_lease_until=permit_lease_until,
    )
    db.add(attempt)
    db.flush()
    return _reservation_from(attempt)


def mark_attempt_dispatching(
    db: Session,
    *,
    attempt_id: uuid.UUID,
    owner_token: uuid.UUID,
) -> bool:
    """CAS 领取发送权；只有返回 True 的执行者可以开始 HTTP。"""

    _require_uuid(attempt_id, "attempt_id")
    _require_uuid(owner_token, "owner_token")
    attempt = _lock_attempt(db, attempt_id)
    if attempt.owner_token != owner_token or attempt.state != "reserved":
        return False
    if (
        attempt.permit_lease_until is not None
        and attempt.permit_lease_until <= _database_utc_now(db)
    ):
        return False
    attempt.state = "dispatching"
    attempt.dispatch_started_at = _utc_now()
    db.flush()
    return True


def release_reserved_attempt(
    db: Session,
    *,
    attempt_id: uuid.UUID,
    owner_token: uuid.UUID,
    reason: str,
) -> bool:
    """仅释放可证明从未发送的预留，并围栏迟到 owner。"""

    _require_uuid(attempt_id, "attempt_id")
    _require_uuid(owner_token, "owner_token")
    if not isinstance(reason, str) or _RELEASE_REASON.fullmatch(reason) is None:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid diagnostic release reason")
    global_counter, actor_counter, attempt = _lock_attempt_scope(db, attempt_id)
    if attempt.owner_token != owner_token or attempt.state != "reserved":
        return False
    _ensure_counter_balance(global_counter, attempt.reserved_units)
    _ensure_counter_balance(actor_counter, attempt.reserved_units)
    global_counter.reserved_units -= attempt.reserved_units
    actor_counter.reserved_units -= attempt.reserved_units
    attempt.state = "released"
    attempt.release_reason = reason
    attempt.released_at = _utc_now()
    db.flush()
    return True


def recover_expired_reserved_attempt(
    db: Session,
    *,
    attempt_id: uuid.UUID,
) -> bool:
    """释放已知租约到期、且尚未取得发送权的崩溃预留。

    只处理新版本写入了 ``permit_lease_until`` 的记录。历史 NULL 记录以及已经
    dispatching 的记录无法证明未发网，必须保留预算并由受控运维处理。
    """

    _require_uuid(attempt_id, "attempt_id")
    global_counter, actor_counter, attempt = _lock_attempt_scope(db, attempt_id)
    if (
        attempt.state != "reserved"
        or attempt.permit_lease_until is None
        or attempt.permit_lease_until > _database_utc_now(db)
    ):
        return False
    _ensure_counter_balance(global_counter, attempt.reserved_units)
    _ensure_counter_balance(actor_counter, attempt.reserved_units)
    global_counter.reserved_units -= attempt.reserved_units
    actor_counter.reserved_units -= attempt.reserved_units
    attempt.state = "released"
    attempt.release_reason = "permit_lease_expired"
    attempt.released_at = _utc_now()
    db.flush()
    return True


def recover_expired_reserved_attempts(db: Session, *, limit: int = 100) -> int:
    """有新诊断进入时，有限回收可证明未发送的过期预留。"""

    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1_000:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Diagnostic recovery limit is invalid")
    now = _database_utc_now(db)
    attempt_ids = db.scalars(
        select(DiagnosticBudgetAttempt.attempt_id)
        .where(
            DiagnosticBudgetAttempt.state == "reserved",
            DiagnosticBudgetAttempt.permit_lease_until.is_not(None),
            DiagnosticBudgetAttempt.permit_lease_until <= now,
        )
        .order_by(
            DiagnosticBudgetAttempt.permit_lease_until,
            DiagnosticBudgetAttempt.attempt_id,
        )
        .limit(limit)
    ).all()
    return sum(
        recover_expired_reserved_attempt(db, attempt_id=attempt_id)
        for attempt_id in attempt_ids
    )


def settle_attempt(
    db: Session,
    *,
    attempt_id: uuid.UUID,
    usage_units: int | None,
    receipt_hash: str,
) -> BudgetSettlement:
    """结算已发送尝试；未知用量按预留全额记账且不可退款。"""

    _require_uuid(attempt_id, "attempt_id")
    if usage_units is not None:
        _require_usage_units(usage_units)
    _require_hash(receipt_hash, "receipt_hash")

    global_counter, actor_counter, attempt = _lock_attempt_scope(db, attempt_id)
    charged_units = attempt.reserved_units if usage_units is None else usage_units
    target_state: Literal["settled", "unknown"] = (
        "unknown" if usage_units is None else "settled"
    )
    if attempt.state in {"settled", "unknown"}:
        if (
            attempt.state != target_state
            or attempt.charged_units != charged_units
            or attempt.receipt_hash != receipt_hash
        ):
            raise BusinessError(
                ErrorCode.IDEMPOTENCY_CONFLICT,
                "Diagnostic attempt was already settled differently",
            )
        return BudgetSettlement(
            attempt_id=attempt.attempt_id,
            state=attempt.state,
            charged_units=attempt.charged_units,
            budget_date=attempt.budget_date,
            idempotent=True,
        )
    if attempt.state != "dispatching":
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Diagnostic attempt does not own a dispatched request",
        )

    if charged_units > attempt.reserved_units:
        # 不裁剪供应商实际用量：这会使同日后续准入自然 fail-closed，并给运维留出
        # 不含正文、URL 或凭据的异常信号。
        logger.warning(
            "Diagnostic usage exceeded the reserved budget",
            extra={
                "attempt_id": str(attempt.attempt_id),
                "reserved_units": attempt.reserved_units,
                "charged_units": charged_units,
            },
        )

    settle_counter_units(
        (global_counter, actor_counter),
        attempt.reserved_units,
        charged_units,
        inconsistent=BusinessError(
            ErrorCode.DIAGNOSTIC_DEPENDENCY_UNAVAILABLE,
            "Diagnostic budget ledger is inconsistent",
        ),
    )
    attempt.state = target_state
    attempt.charged_units = charged_units
    attempt.receipt_hash = receipt_hash
    attempt.settled_at = _utc_now()
    db.flush()
    return BudgetSettlement(
        attempt_id=attempt.attempt_id,
        state=target_state,
        charged_units=charged_units,
        budget_date=attempt.budget_date,
        idempotent=False,
    )


_PREFIX = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9:_-]{0,127}\Z")
_PERMIT_ACQUIRE_SCRIPT = """
local now = tonumber(ARGV[1])
local lease_until = tonumber(ARGV[2])
local max_permits = tonumber(ARGV[3])
local owner = ARGV[4]
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now)
if redis.call('ZCARD', KEYS[1]) >= max_permits then
  local earliest = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
  local retry = 0
  if earliest[2] ~= nil then retry = math.max(0, tonumber(earliest[2]) - now) end
  return {0, retry}
end
redis.call('ZADD', KEYS[1], lease_until, owner)
local ttl = math.max(1, lease_until - now)
local old_ttl = redis.call('PTTL', KEYS[1])
if old_ttl < ttl then redis.call('PEXPIRE', KEYS[1], ttl) end
return {1, 0}
"""
_PERMIT_REFRESH_SCRIPT = """
local now = tonumber(ARGV[1])
local lease_until = tonumber(ARGV[2])
local owner = ARGV[3]
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now)
local current = redis.call('ZSCORE', KEYS[1], owner)
if current == false or current == nil or tonumber(current) <= now then
  return 0
end
redis.call('ZADD', KEYS[1], lease_until, owner)
local ttl = math.max(1, lease_until - now)
local old_ttl = redis.call('PTTL', KEYS[1])
if old_ttl < ttl then redis.call('PEXPIRE', KEYS[1], ttl) end
return 1
"""
_PERMIT_RELEASE_SCRIPT = """
return redis.call('ZREM', KEYS[1], ARGV[1])
"""
_RATE_LIMIT_SCRIPT = """
local actor_count = redis.call('INCR', KEYS[1])
if actor_count == 1 then redis.call('EXPIRE', KEYS[1], 60) end
local ip_count = redis.call('INCR', KEYS[2])
if ip_count == 1 then redis.call('EXPIRE', KEYS[2], 60) end
local actor_limit = tonumber(ARGV[1])
local ip_limit = tonumber(ARGV[2])
local retry = math.max(redis.call('PTTL', KEYS[1]), redis.call('PTTL', KEYS[2]))
if actor_count > actor_limit or ip_count > ip_limit then
  return {0, math.max(0, retry)}
end
return {1, 0}
"""


def _parse_test_redis_url(value: str) -> None:
    try:
        parsed = urlsplit(value)
        if parsed.scheme != "redis" or not parsed.hostname:
            raise ValueError
        _ = parsed.port
        address = ipaddress.ip_address(parsed.hostname)
        if not address.is_loopback:
            raise ValueError
        if parsed.path != "/14" or parsed.query or parsed.fragment:
            raise ValueError
    except ValueError:
        raise ValueError(
            "MODEL_HUB_TEST_REDIS_URL must be a loopback redis:// URL using DB 14"
        ) from None


def validate_diagnostic_settings(config: object) -> None:
    """在使用 Redis 前验证配置，不在配置加载阶段形成 database 循环导入。"""

    prefix = getattr(config, "MODEL_HUB_DIAGNOSTIC_REDIS_PREFIX", "")
    if not isinstance(prefix, str) or _PREFIX.fullmatch(prefix) is None:
        raise ValueError("MODEL_HUB_DIAGNOSTIC_REDIS_PREFIX is invalid")
    _trusted_networks(getattr(config, "MODEL_HUB_TRUSTED_PROXY_CIDRS", []))
    test_url = getattr(config, "MODEL_HUB_TEST_REDIS_URL", "")
    if test_url:
        environment = getattr(config, "ENV", "")
        if isinstance(environment, str) and environment.strip().lower() == "production":
            raise ValueError("MODEL_HUB_TEST_REDIS_URL is forbidden in production")
        _parse_test_redis_url(test_url)


def _configured_redis_url(config: object) -> str:
    test_url = getattr(config, "MODEL_HUB_TEST_REDIS_URL", "")
    if test_url:
        return test_url
    return (
        getattr(config, "MODEL_HUB_DIAGNOSTIC_REDIS_URL", "")
        or getattr(config, "REDIS_URL", "")
    )


def _normalize_client_ip(value: str | None) -> str:
    try:
        return ipaddress.ip_address(value or "").compressed
    except ValueError:
        # 无法确定来源时共用一个低配额桶，绝不按“未知”绕过限流。
        return "unavailable"


class DiagnosticLimiter:
    """使用 Redis Lua 原子操作实现诊断频率与 owner-token 许可。"""

    def __init__(
        self,
        *,
        redis_url: str | None = None,
        redis_client: redis.Redis | None = None,
        key_prefix: str = "math-agent:diagnostic",
        max_concurrent: int = 3,
        actor_per_minute: int = 20,
        ip_per_minute: int = 20,
        timeout_seconds: float = 0.5,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        if _PREFIX.fullmatch(key_prefix) is None:
            raise ValueError("diagnostic Redis prefix is invalid")
        for value in (max_concurrent, actor_per_minute, ip_per_minute):
            if isinstance(value, bool) or not isinstance(value, int) or value <= 0:
                raise ValueError("diagnostic limiter limits must be positive integers")
        if (
            isinstance(timeout_seconds, bool)
            or not isinstance(timeout_seconds, (int, float))
            or not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
        ):
            raise ValueError("diagnostic Redis timeout must be positive")
        if redis_client is None and not redis_url:
            raise ValueError("diagnostic Redis URL is required")
        self._prefix = key_prefix
        self._max_concurrent = max_concurrent
        self._actor_per_minute = actor_per_minute
        self._ip_per_minute = ip_per_minute
        self._clock = clock
        self._owns_client = redis_client is None
        self._client = redis_client or redis.Redis.from_url(
            redis_url,
            decode_responses=False,
            socket_connect_timeout=timeout_seconds,
            socket_timeout=timeout_seconds,
            health_check_interval=0,
        )

    @classmethod
    def from_settings(cls) -> "DiagnosticLimiter":
        """按配置构造诊断限流器，配置非法时抛依赖不可用。"""
        from app.config import settings

        try:
            validate_diagnostic_settings(settings)
            return cls(
                redis_url=_configured_redis_url(settings),
                key_prefix=settings.MODEL_HUB_DIAGNOSTIC_REDIS_PREFIX,
                max_concurrent=settings.MODEL_HUB_DIAGNOSTIC_MAX_CONCURRENT,
                actor_per_minute=settings.MODEL_HUB_DIAGNOSTIC_ACTOR_PER_MINUTE,
                ip_per_minute=settings.MODEL_HUB_DIAGNOSTIC_IP_PER_MINUTE,
                timeout_seconds=settings.MODEL_HUB_DIAGNOSTIC_REDIS_TIMEOUT_SECONDS,
            )
        except ValueError as exc:
            raise BusinessError(
                ErrorCode.DIAGNOSTIC_DEPENDENCY_UNAVAILABLE,
                "Diagnostic limiter configuration is unavailable",
            ) from exc

    @property
    def key_prefix(self) -> str:
        """返回 Redis 键前缀。"""
        return self._prefix

    def _now(self) -> datetime:
        value = self._clock()
        if value.tzinfo is None:
            raise RuntimeError("diagnostic limiter clock must be timezone-aware")
        return value.astimezone(timezone.utc)

    def _key(self, suffix: str) -> str:
        return f"{self._prefix}:{suffix}"

    def _call(self, script: str, keys: list[str], args: list[object]):
        try:
            return self._client.eval(script, len(keys), *keys, *args)
        except (RedisError, OSError, TimeoutError) as exc:
            raise BusinessError(
                ErrorCode.DIAGNOSTIC_DEPENDENCY_UNAVAILABLE,
                "Diagnostic limiter dependency is unavailable",
            ) from exc

    def _rate_limit(self, actor_id: uuid.UUID, client_ip: str) -> None:
        actor_key = self._key(f"rate:actor:{actor_id}")
        ip_hash = hashlib.sha256(client_ip.encode("utf-8")).hexdigest()
        ip_key = self._key(f"rate:ip:{ip_hash}")
        result = self._call(
            _RATE_LIMIT_SCRIPT,
            [actor_key, ip_key],
            [self._actor_per_minute, self._ip_per_minute],
        )
        allowed, retry_ms = int(result[0]), int(result[1])
        if not allowed:
            raise BusinessError(
                ErrorCode.RATE_LIMITED,
                "Diagnostic request rate is limited",
                details={"retry_after_ms": retry_ms},
            )

    def acquire(
        self,
        *,
        actor_id: uuid.UUID,
        client_ip: str | None,
        deadline: datetime,
        owner_token: uuid.UUID | None = None,
    ) -> DiagnosticPermit:
        """申请诊断许可：校验截止时间与限流后占用并发名额。"""
        _require_uuid(actor_id, "actor_id")
        now = self._now()
        if deadline.tzinfo is None:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "Diagnostic deadline must be timezone-aware")
        deadline = deadline.astimezone(timezone.utc)
        if deadline <= now:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "Diagnostic deadline has elapsed")
        token = owner_token or uuid.uuid4()
        _require_uuid(token, "owner_token")
        self._rate_limit(actor_id, _normalize_client_ip(client_ip))
        lease_until = deadline + _LEASE_GRACE
        now_ms = int(now.timestamp() * 1000)
        lease_until_ms = int(lease_until.timestamp() * 1000)
        result = self._call(
            _PERMIT_ACQUIRE_SCRIPT,
            [self._key("permits")],
            [now_ms, lease_until_ms, self._max_concurrent, str(token)],
        )
        acquired, retry_ms = int(result[0]), int(result[1])
        if not acquired:
            raise BusinessError(
                ErrorCode.RATE_LIMITED,
                "Diagnostic concurrency limit is reached",
                details={"retry_after_ms": retry_ms},
            )
        return DiagnosticPermit(
            owner_token=token,
            deadline=deadline,
            lease_until=lease_until,
        )

    def refresh(self, permit: DiagnosticPermit) -> bool:
        """续期诊断许可租约，已过期返回 False。"""
        now = self._now()
        if now >= permit.deadline:
            return False
        lease_until = permit.deadline + _LEASE_GRACE
        result = self._call(
            _PERMIT_REFRESH_SCRIPT,
            [self._key("permits")],
            [
                int(now.timestamp() * 1000),
                int(lease_until.timestamp() * 1000),
                str(permit.owner_token),
            ],
        )
        return bool(int(result))

    def release(self, permit: DiagnosticPermit) -> bool:
        """释放诊断许可，返回是否成功。"""
        result = self._call(
            _PERMIT_RELEASE_SCRIPT,
            [self._key("permits")],
            [str(permit.owner_token)],
        )
        return bool(int(result))

    def delete_test_keys(self) -> None:
        """测试仅删除自己随机 prefix 的键，永不使用 FLUSHDB。"""

        if ":test:" not in self._prefix:
            raise ValueError("only a test diagnostic prefix may be cleaned")
        try:
            keys = list(self._client.scan_iter(match=f"{self._prefix}:*"))
            if keys:
                self._client.delete(*keys)
        except (RedisError, OSError, TimeoutError) as exc:
            raise BusinessError(
                ErrorCode.DIAGNOSTIC_DEPENDENCY_UNAVAILABLE,
                "Diagnostic limiter dependency is unavailable",
            ) from exc

    def close(self) -> None:
        """关闭自有的 Redis 客户端。"""
        if self._owns_client:
            close = getattr(self._client, "close", None)
            if callable(close):
                close()


def get_diagnostic_limiter() -> Generator[DiagnosticLimiter, None, None]:
    """FastAPI 依赖入口；每次读取当前部署配置，不缓存失效目标。"""

    limiter = DiagnosticLimiter.from_settings()
    try:
        yield limiter
    finally:
        limiter.close()


def diagnostic_request_hash(
    *,
    operation: str,
    subject_id: uuid.UUID,
    config_version: int,
    units: int,
) -> str:
    """对无秘密诊断契约字段做稳定摘要，绝不保存输入正文。"""

    _require_uuid(subject_id, "subject_id")
    _require_units(units)
    if (
        not isinstance(operation, str)
        or not operation
        or len(operation) > 64
        or any(not (char.islower() or char.isdigit() or char == "_") for char in operation)
    ):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Diagnostic operation is invalid")
    if isinstance(config_version, bool) or not isinstance(config_version, int) or config_version < 0:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Diagnostic configuration version is invalid")
    payload = json.dumps(
        {
            "operation": operation,
            "subject_id": str(subject_id),
            "config_version": config_version,
            "units": units,
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def diagnostic_receipt_hash(request_hash: str, outcome: str) -> str:
    """为幂等结算生成不含上游正文、URL 或密钥的收据摘要。"""

    _require_hash(request_hash, "request_hash")
    if (
        not isinstance(outcome, str)
        or not outcome
        or len(outcome) > 64
        or any(not (char.islower() or char.isdigit() or char in "_:-") for char in outcome)
    ):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Diagnostic outcome is invalid")
    return hashlib.sha256(f"{request_hash}\x00{outcome}".encode("utf-8")).hexdigest()


def _trusted_networks(values: list[str]) -> tuple[ipaddress.IPv4Network | ipaddress.IPv6Network, ...]:
    if not isinstance(values, list):
        raise ValueError("MODEL_HUB_TRUSTED_PROXY_CIDRS must be a list")
    networks: list[ipaddress.IPv4Network | ipaddress.IPv6Network] = []
    for value in values:
        try:
            network = ipaddress.ip_network(value, strict=True)
        except (TypeError, ValueError):
            raise ValueError("MODEL_HUB_TRUSTED_PROXY_CIDRS contains an invalid network") from None
        minimum_prefix = 8 if network.version == 4 else 32
        if network.prefixlen < minimum_prefix:
            raise ValueError("MODEL_HUB_TRUSTED_PROXY_CIDRS network is too broad")
        networks.append(network)
    return tuple(networks)


def resolve_trusted_client_ip(
    *,
    peer_ip: str | None,
    forwarded_for: str | None,
    trusted_proxy_cidrs: list[str],
) -> str:
    """仅在直连 peer 属于部署可信代理时解析 X-Forwarded-For。"""

    try:
        peer = ipaddress.ip_address(peer_ip or "")
    except ValueError:
        return "unavailable"
    networks = _trusted_networks(trusted_proxy_cidrs)
    if not any(peer.version == network.version and peer in network for network in networks):
        return peer.compressed
    if not forwarded_for:
        return peer.compressed
    raw_hops = [item.strip() for item in forwarded_for.split(",") if item.strip()]
    try:
        hops = [ipaddress.ip_address(value) for value in raw_hops] + [peer]
    except ValueError:
        return peer.compressed
    for hop in reversed(hops):
        if any(hop.version == network.version and hop in network for network in networks):
            continue
        return hop.compressed
    return "unavailable"


def trusted_client_ip(request: object) -> str:
    """从 FastAPI/Starlette request 提取可信客户端 IP；未配置代理时从不信任 XFF。"""

    from app.config import settings

    client = getattr(request, "client", None)
    peer_ip = getattr(client, "host", None)
    headers = getattr(request, "headers", None)
    forwarded_for = headers.get("x-forwarded-for") if headers is not None else None
    return resolve_trusted_client_ip(
        peer_ip=peer_ip,
        forwarded_for=forwarded_for,
        trusted_proxy_cidrs=settings.MODEL_HUB_TRUSTED_PROXY_CIDRS,
    )


async def _rollback_safely(db: AsyncSession) -> None:
    if db.in_transaction():
        await db.rollback()


def _remaining_deadline_seconds(deadline: datetime) -> float:
    remaining = (deadline.astimezone(timezone.utc) - _utc_now()).total_seconds()
    if remaining <= 0:
        raise TimeoutError("Diagnostic deadline elapsed")
    return remaining


async def _set_transaction_deadline(
    db: AsyncSession,
    *,
    deadline: datetime,
) -> None:
    """把一轮诊断剩余时间同时施加给 PostgreSQL 锁和语句。

    Redis 许可只约束可否入场，预算预留/结算仍会竞争 PostgreSQL 计数行。
    因此每个独立事务都必须有同一个绝对 deadline，不能让锁等待绕过
    调用层的总时限。
    """

    if deadline.tzinfo is None:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Diagnostic deadline must be timezone-aware",
        )
    remaining_ms = math.floor(_remaining_deadline_seconds(deadline) * 1000)
    if remaining_ms <= 0:
        raise TimeoutError("Diagnostic deadline elapsed before database work")
    timeout_value = f"{remaining_ms}ms"
    await db.execute(
        text(
            "SELECT set_config('lock_timeout', :timeout_value, true), "
            "set_config('statement_timeout', :timeout_value, true)"
        ),
        {"timeout_value": timeout_value},
    )


def _is_database_deadline_timeout(exc: BaseException) -> bool:
    current: BaseException | None = exc
    while current is not None:
        if getattr(current, "pgcode", None) in {"55P03", "57014"}:
            return True
        message = str(current).lower()
        if any(
            marker in message
            for marker in (
                "lock timeout",
                "lock_not_available",
                "statement timeout",
                "querycanceled",
            )
        ):
            return True
        current = current.__cause__ or current.__context__
    return False


async def _commit_after(
    db: AsyncSession,
    operation: Callable[[Session], _RESULT],
    *,
    deadline: datetime | None = None,
) -> _RESULT:
    try:
        if deadline is not None:
            await _set_transaction_deadline(db, deadline=deadline)
        result = await db.run_sync(operation)
        await db.commit()
        return result
    except SQLAlchemyError as exc:
        await _rollback_safely(db)
        if _is_database_deadline_timeout(exc):
            raise TimeoutError("Diagnostic database deadline elapsed") from None
        raise BusinessError(
            ErrorCode.DIAGNOSTIC_DEPENDENCY_UNAVAILABLE,
            "Diagnostic budget dependency is unavailable",
        ) from exc
    except BaseException:
        await _rollback_safely(db)
        raise


async def _refresh_permit_until_stopped(
    limiter: DiagnosticLimiter,
    permit: DiagnosticPermit,
    stopped: asyncio.Event,
) -> None:
    """在 lease 剩余时间的三分之一内刷新；失败不触发第二次发送。"""

    while True:
        now = _utc_now()
        if now >= permit.deadline:
            return
        remaining_lease = (permit.lease_until - now).total_seconds()
        remaining_deadline = (permit.deadline - now).total_seconds()
        wait_seconds = min(remaining_lease / 3, remaining_deadline) * 0.9
        if wait_seconds <= 0:
            return
        try:
            await asyncio.wait_for(stopped.wait(), timeout=wait_seconds)
            return
        except TimeoutError:
            try:
                if not await asyncio.to_thread(limiter.refresh, permit):
                    return
            except BusinessError:
                # 已拿到 dispatching 的请求不能因为 Redis 故障而安全重发；
                # 让本次调用继续走结算，后续新请求会在 acquire 处 fail-closed。
                return


async def _settle_unknown_after_dispatch(
    db: AsyncSession,
    *,
    attempt_id: uuid.UUID,
    request_hash: str,
    outcome: str,
    deadline: datetime,
) -> None:
    """在剩余 deadline 内尽力把已发送尝试结为 unknown。

    结算超时不能为了清理而阻塞原请求；此时保留 dispatching 记录和预留预算，
    让受控恢复流程按 fail-closed 语义处理，绝不退款或重发。
    """

    try:
        remaining = _remaining_deadline_seconds(deadline)
    except TimeoutError:
        return
    try:
        async with asyncio.timeout(remaining):
            await _commit_after(
                db,
                lambda sync_db: settle_attempt(
                    sync_db,
                    attempt_id=attempt_id,
                    usage_units=None,
                    receipt_hash=diagnostic_receipt_hash(request_hash, outcome),
                ),
                deadline=deadline,
            )
    except TimeoutError:
        await _rollback_safely(db)


async def execute_diagnostic_attempt(
    db: AsyncSession,
    *,
    limiter: DiagnosticLimiter,
    actor_id: uuid.UUID,
    client_ip: str | None,
    logical_call_id: uuid.UUID,
    request_hash: str,
    units: int,
    deadline: datetime,
    invoke: Callable[[], Awaitable[_RESULT]],
    receipt_outcome: Callable[[_RESULT], str],
    usage_units: Callable[[_RESULT], int | None] | None = None,
    attempt_id: uuid.UUID | None = None,
    limits: DiagnosticBudgetLimits | None = None,
) -> _RESULT:
    """在所有 DB 事务提交后才实际出站的一次诊断编排。"""

    _require_uuid(actor_id, "actor_id")
    _require_uuid(logical_call_id, "logical_call_id")
    _require_hash(request_hash, "request_hash")
    _require_units(units)
    if deadline.tzinfo is None:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Diagnostic deadline must be timezone-aware",
        )
    deadline = deadline.astimezone(timezone.utc)
    attempt_id = attempt_id or uuid.uuid4()
    _require_uuid(attempt_id, "attempt_id")
    async with asyncio.timeout(_remaining_deadline_seconds(deadline)):
        permit = await asyncio.to_thread(
            limiter.acquire,
            actor_id=actor_id,
            client_ip=client_ip,
            deadline=deadline,
        )
    dispatched = False
    refresher: asyncio.Task[None] | None = None
    refresh_stopped = asyncio.Event()
    try:
        # 前一个进程可能在预留提交后崩溃。仅有持久 lease 证据且仍为
        # reserved 的记录可以回收；dispatching/历史记录继续保守占用预算。
        await _commit_after(
            db,
            lambda sync_db: recover_expired_reserved_attempts(sync_db),
            deadline=deadline,
        )
        reservation = await _commit_after(
            db,
            lambda sync_db: reserve_attempt(
                sync_db,
                attempt_id=attempt_id,
                logical_call_id=logical_call_id,
                actor_id=actor_id,
                owner_token=permit.owner_token,
                request_hash=request_hash,
                units=units,
                permit_lease_until=permit.lease_until,
                limits=limits,
            ),
            deadline=deadline,
        )
        if reservation.state != "reserved":
            raise BusinessError(
                ErrorCode.VERSION_CONFLICT,
                "Diagnostic attempt is not available for dispatch",
            )
        try:
            async with asyncio.timeout(_remaining_deadline_seconds(deadline)):
                permit_owned = await asyncio.to_thread(limiter.refresh, permit)
        except BusinessError:
            await _commit_after(
                db,
                lambda sync_db: release_reserved_attempt(
                    sync_db,
                    attempt_id=attempt_id,
                    owner_token=permit.owner_token,
                    reason="permit_dependency_lost",
                ),
                deadline=deadline,
            )
            raise
        if not permit_owned:
            await _commit_after(
                db,
                lambda sync_db: release_reserved_attempt(
                    sync_db,
                    attempt_id=attempt_id,
                    owner_token=permit.owner_token,
                    reason="permit_lost",
                ),
                deadline=deadline,
            )
            raise BusinessError(
                ErrorCode.DIAGNOSTIC_DEPENDENCY_UNAVAILABLE,
                "Diagnostic permit ownership was lost",
            )
        dispatched = await _commit_after(
            db,
            lambda sync_db: mark_attempt_dispatching(
                sync_db,
                attempt_id=attempt_id,
                owner_token=permit.owner_token,
            ),
            deadline=deadline,
        )
        if not dispatched:
            raise BusinessError(
                ErrorCode.VERSION_CONFLICT,
                "Diagnostic attempt sending right was not acquired",
            )
        refresher = asyncio.create_task(
            _refresh_permit_until_stopped(limiter, permit, refresh_stopped)
        )
        try:
            remaining = _remaining_deadline_seconds(deadline)
            async with asyncio.timeout(remaining):
                result = await invoke()
            measured_usage = usage_units(result) if usage_units is not None else None
            if measured_usage is not None:
                _require_usage_units(measured_usage)
            receipt_hash = diagnostic_receipt_hash(request_hash, receipt_outcome(result))
        except asyncio.CancelledError:
            await asyncio.shield(
                _settle_unknown_after_dispatch(
                    db,
                    attempt_id=attempt_id,
                    request_hash=request_hash,
                    outcome="cancelled",
                    deadline=deadline,
                )
            )
            raise
        except BaseException as exc:
            await _settle_unknown_after_dispatch(
                db,
                attempt_id=attempt_id,
                request_hash=request_hash,
                outcome="timeout" if isinstance(exc, TimeoutError) else "failed",
                deadline=deadline,
            )
            raise
        # 若这一提交的结果未知，恢复器必须保守地把 dispatching 结算为 unknown，
        # 绝不能改用不同 receipt 重试结算而意外退款。
        await _commit_after(
            db,
            lambda sync_db: settle_attempt(
                sync_db,
                attempt_id=attempt_id,
                usage_units=measured_usage,
                receipt_hash=receipt_hash,
            ),
            deadline=deadline,
        )
        return result
    finally:
        if refresher is not None:
            refresh_stopped.set()
            refresher.cancel()
            with suppress(asyncio.CancelledError, BusinessError):
                await refresher
        # Redis release is compare-by-owner token; a failed release merely leaves
        # the bounded lease until deadline+grace and never deletes another owner.
        try:
            async with asyncio.timeout(_remaining_deadline_seconds(deadline)):
                await asyncio.to_thread(limiter.release, permit)
        except TimeoutError:
            # deadline 后遗留的许可会在 deadline + grace 自然过期；不为清理
            # 再延长调用，也不在未 dispatch 状态下乐观释放可能已被使用的预算。
            pass
        except BusinessError:
            if not dispatched:
                raise
