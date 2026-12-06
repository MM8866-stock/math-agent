"""Container health probe for the single-process Celery runtime."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import redis

from app.config import settings

logger = logging.getLogger(__name__)


def celery_worker_process_exists(proc_root: Path = Path("/proc")) -> bool:
    """Return whether a real Celery worker process exists below container init."""

    current_pid = os.getpid()
    try:
        entries = list(proc_root.iterdir())
    except OSError:
        return False
    for entry in entries:
        if not entry.name.isdigit():
            continue
        pid = int(entry.name)
        # tini (PID 1) carries the original command line, so it cannot prove the
        # worker is alive. The probe process itself is not a worker either.
        if pid in {1, current_pid}:
            continue
        try:
            argv = [part for part in (entry / "cmdline").read_bytes().split(b"\0") if part]
        except (OSError, UnicodeError):
            continue
        if _is_celery_worker_argv([part.decode("utf-8", "replace") for part in argv]):
            return True
    return False


def _is_celery_worker_argv(argv: list[str]) -> bool:
    if "worker" not in argv:
        return False
    if not any(Path(arg).name in {"celery", "celery.exe"} for arg in argv):
        return False
    return any(
        arg == "app.tasks.celery_app"
        or arg.endswith("=app.tasks.celery_app")
        for arg in argv
    )


def redis_is_ready(redis_url: str, *, timeout_seconds: float = 1.0) -> bool:
    """在超时内探测 Redis。连接或 ping 失败都视为未就绪。"""
    client = None
    try:
        client = redis.Redis.from_url(
            redis_url,
            socket_connect_timeout=timeout_seconds,
            socket_timeout=timeout_seconds,
            health_check_interval=0,
        )
        return bool(client.ping())
    except Exception:  # noqa: BLE001 - a health probe must fail closed.
        return False
    finally:
        if client is not None:
            try:
                client.close()
            except (OSError, redis.RedisError) as exc:
                logger.debug("Redis health probe client cleanup failed: %s", type(exc).__name__)


def main() -> int:
    """worker 进程不存在或 Redis 未就绪时返回非零，供健康检查使用。"""
    if not celery_worker_process_exists():
        return 1
    return 0 if redis_is_ready(settings.REDIS_URL) else 1


if __name__ == "__main__":
    raise SystemExit(main())
