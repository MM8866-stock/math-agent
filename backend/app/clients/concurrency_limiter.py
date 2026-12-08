"""生产模型出站跨进程并发限流器（基于 Redis Lua 原子多桶租约）。

设计目标：
1. 跨 Celery prefork 多 worker 与 FastAPI 进程共享并发上限，防止高并发大 PDF/题库任务
   同时压垮上游网关（默认单服务商总并发 <= 12，重型版面定位 `question_layout` <= 3）。
2. 多桶（provider + purpose）通过单次 Lua 原子脚本同时检查与占槽，消除死锁和半占槽浪费。
3. 每个槽位带租约过期时间，进程被 SIGKILL/OOM 杀死后由 Redis 自动回收，绝不永久泄漏。
4. Redis 异常时 fail-open（限频告警并放行），不因限流基础设施抖动放大为全量模型故障。
"""

from __future__ import annotations

import asyncio
import logging
import math
import random
import re
import threading
import time
import uuid
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import AsyncIterator, Protocol

import redis
from redis.exceptions import RedisError

logger = logging.getLogger(__name__)

_SAFE_PREFIX = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9:_-]{0,127}\Z")
_LAYOUT_PURPOSE = "question_layout"
_MIN_LEASE_SECONDS = 30.0
_MAX_LEASE_SECONDS = 690.0
_LEASE_SAFETY_MARGIN_SECONDS = 30.0
_REDIS_WARN_INTERVAL_SECONDS = 60.0

_ACQUIRE_MULTI_SCRIPT = """
local clock = redis.call('TIME')
local now = tonumber(clock[1]) * 1000 + math.floor(tonumber(clock[2]) / 1000)
local lease_ms = tonumber(ARGV[1])
local lease_until = now + lease_ms
local owner = ARGV[2]
for i = 1, #KEYS do
  local key = KEYS[i]
  local limit = tonumber(ARGV[2 + i])
  redis.call('ZREMRANGEBYSCORE', key, '-inf', now)
  if redis.call('ZCARD', key) >= limit then
    local earliest = redis.call('ZRANGE', key, 0, 0, 'WITHSCORES')
    local retry = 0
    if earliest[2] ~= nil then
      retry = math.max(0, tonumber(earliest[2]) - now)
    end
    return {0, retry}
  end
end
for i = 1, #KEYS do
  local key = KEYS[i]
  redis.call('ZADD', key, lease_until, owner)
  local old_ttl = redis.call('PTTL', key)
  if old_ttl < lease_ms then
    redis.call('PEXPIRE', key, lease_ms)
  end
end
return {1, 0}
"""

_RELEASE_MULTI_SCRIPT = """
local owner = ARGV[1]
local removed = 0
for i = 1, #KEYS do
  removed = removed + redis.call('ZREM', KEYS[i], owner)
end
return removed
"""


class SlotBackend(Protocol):
    """多桶原子占槽/释放后端协议，便于单测注入内存实现。"""

    def try_acquire(
        self,
        buckets: list[tuple[str, int]],
        *,
        owner: str,
        lease_ms: int,
    ) -> tuple[bool, int]: ...

    def release(self, keys: list[str], *, owner: str) -> None: ...


class RedisSlotBackend:
    """基于 Redis Lua 的跨进程原子占槽后端。"""

    def __init__(
        self,
        *,
        redis_url: str | None = None,
        redis_client: redis.Redis | None = None,
        timeout_seconds: float = 0.5,
    ) -> None:
        if redis_client is None and not redis_url:
            raise ValueError("redis_url or redis_client is required")
        self._owns_client = redis_client is None
        self._client = redis_client or redis.Redis.from_url(
            redis_url,
            decode_responses=False,
            socket_connect_timeout=timeout_seconds,
            socket_timeout=timeout_seconds,
            health_check_interval=0,
        )
        self._acquire = self._client.register_script(_ACQUIRE_MULTI_SCRIPT)
        self._release = self._client.register_script(_RELEASE_MULTI_SCRIPT)

    def try_acquire(
        self,
        buckets: list[tuple[str, int]],
        *,
        owner: str,
        lease_ms: int,
    ) -> tuple[bool, int]:
        keys = [key for key, _ in buckets]
        limits = [limit for _, limit in buckets]
        result = self._acquire(keys=keys, args=[lease_ms, owner, *limits])
        acquired = bool(result and int(result[0]) == 1)
        retry_ms = int(result[1]) if result and len(result) > 1 else 0
        return acquired, max(0, retry_ms)

    def release(self, keys: list[str], *, owner: str) -> None:
        if not keys:
            return
        self._release(keys=keys, args=[owner])

    def close(self) -> None:
        if self._owns_client:
            self._client.close()


class InMemorySlotBackend:
    """线程安全的纯内存多桶租约后端，用于离线单测（不依赖 Redis 服务）。"""

    def __init__(self, *, clock=time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._buckets: dict[str, dict[str, float]] = {}

    def try_acquire(
        self,
        buckets: list[tuple[str, int]],
        *,
        owner: str,
        lease_ms: int,
    ) -> tuple[bool, int]:
        now = self._clock()
        lease_until = now + (lease_ms / 1000.0)
        with self._lock:
            for key, limit in buckets:
                entries = self._buckets.setdefault(key, {})
                expired = [token for token, exp in entries.items() if exp <= now]
                for token in expired:
                    del entries[token]
                if len(entries) >= limit:
                    earliest = min(entries.values()) if entries else now
                    retry_ms = max(0, int(math.ceil((earliest - now) * 1000)))
                    return False, retry_ms
            for key, _ in buckets:
                self._buckets.setdefault(key, {})[owner] = lease_until
            return True, 0

    def release(self, keys: list[str], *, owner: str) -> None:
        with self._lock:
            for key in keys:
                entries = self._buckets.get(key)
                if entries is not None:
                    entries.pop(owner, None)

    def active_count(self, key: str) -> int:
        now = self._clock()
        with self._lock:
            entries = self._buckets.get(key, {})
            return sum(1 for exp in entries.values() if exp > now)


@dataclass(frozen=True)
class ConcurrencyLimits:
    """出站并发限流配置快照。"""

    provider_max: int = 12
    layout_max: int = 3
    key_prefix: str = "math-agent:llm-outbound"
    poll_interval_seconds: float = 0.25


class OutboundConcurrencyLimiter:
    """模型网关跨进程出站并发限流器。"""

    def __init__(
        self,
        backend: SlotBackend,
        *,
        limits: ConcurrencyLimits | None = None,
        rng=random.uniform,
    ) -> None:
        self._backend = backend
        self._limits = limits or ConcurrencyLimits()
        self._rng = rng
        self._warn_lock = threading.Lock()
        self._last_warn_at = 0.0

    def _warn_backend_error(self, action: str, exc: BaseException) -> None:
        now = time.monotonic()
        with self._warn_lock:
            if now - self._last_warn_at < _REDIS_WARN_INTERVAL_SECONDS:
                return
            self._last_warn_at = now
        logger.warning(
            "llm outbound concurrency limiter %s bypassed due to backend error: %s",
            action,
            type(exc).__name__,
        )

    def _build_buckets(
        self,
        *,
        provider_id: uuid.UUID | str | None,
        purpose: str | None,
    ) -> list[tuple[str, int]]:
        buckets: list[tuple[str, int]] = []
        prefix = self._limits.key_prefix
        if provider_id is not None and self._limits.provider_max > 0:
            buckets.append((f"{prefix}:provider:{provider_id}", self._limits.provider_max))
        if purpose == _LAYOUT_PURPOSE and self._limits.layout_max > 0:
            buckets.append((f"{prefix}:purpose:{purpose}", self._limits.layout_max))
        return buckets

    def _safe_release_sync(self, keys: list[str], *, owner: str) -> None:
        try:
            self._backend.release(keys, owner=owner)
        except (RedisError, OSError, RuntimeError) as exc:
            self._warn_backend_error("release", exc)

    @asynccontextmanager
    async def slot(
        self,
        *,
        provider_id: uuid.UUID | str | None,
        purpose: str | None,
        deadline: float,
    ) -> AsyncIterator[bool]:
        """在 deadline 前原子获取并发槽位；退出时保证释放（含取消保护）。

        yield 值：True 表示真实持槽，False 表示无需限流或后端降级放行。
        """
        buckets = self._build_buckets(provider_id=provider_id, purpose=purpose)
        if not buckets:
            yield False
            return

        loop = asyncio.get_running_loop()
        owner = uuid.uuid4().hex
        keys = [key for key, _ in buckets]
        acquired = False
        while True:
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise TimeoutError("llm_concurrency_wait_timeout")
            lease_seconds = min(
                _MAX_LEASE_SECONDS,
                max(_MIN_LEASE_SECONDS, remaining) + _LEASE_SAFETY_MARGIN_SECONDS,
            )
            lease_ms = int(lease_seconds * 1000)
            try:
                ok, retry_ms = await asyncio.to_thread(
                    self._backend.try_acquire,
                    buckets,
                    owner=owner,
                    lease_ms=lease_ms,
                )
            except (RedisError, OSError, RuntimeError) as exc:
                self._warn_backend_error("acquire", exc)
                yield False
                return

            if ok:
                acquired = True
                break

            remaining = deadline - loop.time()
            if remaining <= 0:
                raise TimeoutError("llm_concurrency_wait_timeout")
            base_wait = self._limits.poll_interval_seconds
            if retry_ms > 0:
                base_wait = min(base_wait, max(0.05, retry_ms / 1000.0))
            jitter = self._rng(0.0, min(0.1, base_wait * 0.4))
            await asyncio.sleep(min(remaining, base_wait + jitter))

        try:
            yield acquired
        finally:
            if acquired:
                try:
                    await asyncio.shield(
                        asyncio.to_thread(self._safe_release_sync, keys, owner=owner)
                    )
                except asyncio.CancelledError:
                    self._safe_release_sync(keys, owner=owner)
                    raise


_default_lock = threading.Lock()
_default_limiter: OutboundConcurrencyLimiter | None = None
_default_config_key: tuple[str, int, int, str, float, float] | None = None


def _resolve_redis_url(config: object) -> str:
    test_url = getattr(config, "MODEL_HUB_TEST_REDIS_URL", "")
    if isinstance(test_url, str) and test_url.strip():
        return test_url.strip()
    url = getattr(config, "REDIS_URL", "")
    return url.strip() if isinstance(url, str) else ""


def get_outbound_concurrency_limiter() -> OutboundConcurrencyLimiter | None:
    """按当前配置返回进程级复用的出站限流器；配置关闭或无 Redis URL 时返回 None。"""
    global _default_limiter, _default_config_key
    from app.config import settings

    provider_max = int(getattr(settings, "LLM_OUTBOUND_PROVIDER_MAX_CONCURRENCY", ConcurrencyLimits.provider_max))
    layout_max = int(getattr(settings, "LLM_OUTBOUND_LAYOUT_MAX_CONCURRENCY", 3))
    if provider_max <= 0 and layout_max <= 0:
        return None
    redis_url = _resolve_redis_url(settings)
    if not redis_url:
        return None
    prefix = str(getattr(settings, "LLM_OUTBOUND_LIMITER_REDIS_PREFIX", "math-agent:llm-outbound"))
    if _SAFE_PREFIX.fullmatch(prefix) is None:
        prefix = "math-agent:llm-outbound"
    redis_timeout = float(getattr(settings, "LLM_OUTBOUND_LIMITER_REDIS_TIMEOUT_SECONDS", 0.5))
    poll_interval = float(getattr(settings, "LLM_OUTBOUND_LIMITER_POLL_INTERVAL_SECONDS", 0.25))
    config_key = (redis_url, provider_max, layout_max, prefix, redis_timeout, poll_interval)
    with _default_lock:
        if _default_limiter is not None and _default_config_key == config_key:
            return _default_limiter
        backend = RedisSlotBackend(redis_url=redis_url, timeout_seconds=redis_timeout)
        _default_limiter = OutboundConcurrencyLimiter(
            backend,
            limits=ConcurrencyLimits(
                provider_max=provider_max,
                layout_max=layout_max,
                key_prefix=prefix,
                poll_interval_seconds=poll_interval,
            ),
        )
        _default_config_key = config_key
        return _default_limiter
