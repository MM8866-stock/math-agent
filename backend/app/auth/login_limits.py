"""Atomic, shared login admission; Redis errors fail closed."""
import hashlib

from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.config import settings

_WINDOW_SECONDS = 600
_SCRIPT = """
local a = redis.call('INCR', KEYS[1])
if a == 1 then redis.call('EXPIRE', KEYS[1], 600) end
-- Once the IP bucket is exhausted, do not allocate arbitrary pair keys.
if a > 60 then return math.max(redis.call('TTL', KEYS[1]), 1) end
local b = redis.call('INCR', KEYS[2])
if b == 1 then redis.call('EXPIRE', KEYS[2], 600) end
if b > 5 then return math.max(redis.call('TTL', KEYS[2]), 1) end
return 0
"""


_WRITE_SCRIPT = """
local n = redis.call('INCR', KEYS[1])
if n == 1 then redis.call('EXPIRE', KEYS[1], 60) end
if n > 120 then return math.max(redis.call('TTL', KEYS[1]), 1) end
return 0
"""


class LoginLimiterUnavailable(Exception):
    pass


async def write_retry_after(ip: str) -> int:
    """One shared, IP-only bucket for family-creating/mutating operations."""
    ip_hash = hashlib.sha256(ip.encode("utf-8")).hexdigest()
    client = None
    try:
        client = Redis.from_url(settings.REDIS_URL, socket_connect_timeout=0.5, socket_timeout=0.5)
        retry = await client.eval(_WRITE_SCRIPT, 1, f"math-agent:auth-write:ip:{ip_hash}")
        return max(0, int(retry))
    except (RedisError, OSError, TimeoutError, ValueError, TypeError):
        raise LoginLimiterUnavailable from None
    finally:
        if client is not None:
            try:
                await client.aclose()
            except (RedisError, OSError, TimeoutError):
                pass


async def login_retry_after(ip: str, username: str) -> int:
    # Do not store usernames or addresses directly in Redis keys.
    ip_hash = hashlib.sha256(ip.encode("utf-8")).hexdigest()
    pair_hash = hashlib.sha256((ip + "\0" + username).encode("utf-8")).hexdigest()
    client = None
    try:
        client = Redis.from_url(settings.REDIS_URL, socket_connect_timeout=0.5, socket_timeout=0.5)
        retry = await client.eval(_SCRIPT, 2, f"math-agent:login:ip:{ip_hash}", f"math-agent:login:pair:{pair_hash}")
        return max(0, int(retry))
    except (RedisError, OSError, TimeoutError, ValueError, TypeError):
        raise LoginLimiterUnavailable from None
    finally:
        if client is not None:
            try:
                await client.aclose()
            except (RedisError, OSError, TimeoutError):
                pass
