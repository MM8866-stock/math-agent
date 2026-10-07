"""Independent production Redis permits, bound to both job and owner token."""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.services.settings.diagnostic_limits import (
    DiagnosticLimiter,
    DiagnosticPermit,
    _parse_test_redis_url,
    _require_uuid,
)
from app.utils.errors import BusinessError, ErrorCode

_ACQUIRE = """
local clock = redis.call('TIME')
local now = tonumber(clock[1]) * 1000 + math.floor(tonumber(clock[2]) / 1000)
local deadline = tonumber(ARGV[1])
local owner = ARGV[2]
if deadline <= now or deadline > now + 60000 then return {-1, 0} end
local lease = deadline + 5000
redis.call('ZREMRANGEBYSCORE', KEYS[1], '-inf', now)
if redis.call('EXISTS', KEYS[2]) == 1 then return {0, math.max(0, redis.call('PTTL', KEYS[2]))} end
if redis.call('ZCARD', KEYS[1]) >= 2 then
  local first = redis.call('ZRANGE', KEYS[1], 0, 0, 'WITHSCORES')
  return {0, math.max(0, tonumber(first[2]) - now)}
end
redis.call('SET', KEYS[2], owner, 'PX', lease - now)
redis.call('ZADD', KEYS[1], lease, owner)
if redis.call('PTTL', KEYS[1]) < lease - now then redis.call('PEXPIRE', KEYS[1], lease - now) end
return {1, lease}
"""
_REFRESH = """
local clock = redis.call('TIME')
local now = tonumber(clock[1]) * 1000 + math.floor(tonumber(clock[2]) / 1000)
local deadline = tonumber(ARGV[1])
local owner = ARGV[2]
if now >= deadline or redis.call('GET', KEYS[2]) ~= owner then return 0 end
local lease = redis.call('ZSCORE', KEYS[1], owner)
if not lease or tonumber(lease) <= now then return 0 end
return 1
"""
_RELEASE = """
if redis.call('GET', KEYS[2]) ~= ARGV[1] then return 0 end
redis.call('DEL', KEYS[2])
return redis.call('ZREM', KEYS[1], ARGV[1])
"""


@dataclass(frozen=True)
class SplitPermit(DiagnosticPermit):
    """一次生产切题许可：持有者令牌、截止时间与租约到期时间。"""
    job_id: uuid.UUID


class ProductionSplitLimiter(DiagnosticLimiter):
    """Reuse Redis connection/deadline validation, never diagnostic rate keys."""

    def __init__(
        self,
        *,
        redis_url=None,
        redis_client=None,
        key_prefix="math-agent",
        timeout_seconds=0.5,
    ):
        super().__init__(
            redis_url=redis_url,
            redis_client=redis_client,
            key_prefix=f"{key_prefix}:production_split",
            max_concurrent=2,
            timeout_seconds=timeout_seconds,
        )

    @classmethod
    def from_settings(cls):
        """按配置构造生产切题限流器，并校验测试 Redis 不得用于生产。"""
        from app.config import settings

        try:
            test_url = settings.MODEL_HUB_TEST_REDIS_URL
            if test_url:
                if settings.ENV.strip().lower() == "production":
                    raise ValueError("test Redis is forbidden in production")
                _parse_test_redis_url(test_url)
            return cls(
                redis_url=test_url
                or settings.MODEL_HUB_SPLIT_REDIS_URL
                or settings.REDIS_URL,
                key_prefix=f"{settings.MODEL_HUB_SPLIT_REDIS_PREFIX}:{settings.ENV}",
                timeout_seconds=settings.MODEL_HUB_DIAGNOSTIC_REDIS_TIMEOUT_SECONDS,
            )
        except ValueError:
            raise BusinessError(
                ErrorCode.SPLIT_DEPENDENCY_UNAVAILABLE,
                "Production permit configuration is unavailable",
            ) from None

    def _call(self, script, keys, args):
        try:
            return super()._call(script, keys, args)
        except BusinessError:
            raise BusinessError(
                ErrorCode.SPLIT_DEPENDENCY_UNAVAILABLE,
                "Production permit dependency is unavailable",
            ) from None

    def acquire(self, *, job_id, deadline, owner_token=None):
        """申请生产切题许可，校验截止时间范围并在失败时抛依赖不可用。"""
        _require_uuid(job_id, "job_id")
        if not isinstance(deadline, datetime) or deadline.tzinfo is None:
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR, "Production deadline must be timezone-aware"
            )
        now = datetime.now(timezone.utc)
        if not now < deadline <= now + timedelta(seconds=60):
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR, "Production deadline is out of range"
            )
        token = owner_token or uuid.uuid4()
        _require_uuid(token, "owner_token")
        allowed, value = self._call(
            _ACQUIRE,
            [self._key("permits"), self._key(f"job:{job_id}")],
            [int(deadline.timestamp() * 1000), str(token)],
        )
        if int(allowed) < 0:
            raise BusinessError(
                ErrorCode.SPLIT_DEPENDENCY_UNAVAILABLE,
                "Production permit clock disagrees with deadline",
            )
        if not int(allowed):
            raise BusinessError(
                ErrorCode.RATE_LIMITED,
                "Production concurrency limit is reached",
                details={"retry_after_ms": int(value)},
            )
        return SplitPermit(
            owner_token=token,
            deadline=deadline,
            lease_until=datetime.fromtimestamp(int(value) / 1000, tz=timezone.utc),
            job_id=job_id,
        )

    def refresh(self, permit):
        """续期已持有的切题许可，返回是否成功。"""
        return bool(
            self._call(
                _REFRESH,
                [self._key("permits"), self._key(f"job:{permit.job_id}")],
                [int(permit.deadline.timestamp() * 1000), str(permit.owner_token)],
            )
        )

    def release(self, permit):
        """释放切题许可，返回是否成功。"""
        return bool(
            self._call(
                _RELEASE,
                [self._key("permits"), self._key(f"job:{permit.job_id}")],
                [str(permit.owner_token)],
            )
        )
