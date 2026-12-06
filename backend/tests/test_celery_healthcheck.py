"""模块职责：后端自动化测试（backend/tests/test_celery_healthcheck.py）。"""

from pathlib import Path

from app.tasks import celery_healthcheck


def _write_cmdline(proc_root: Path, pid: int, *argv: str) -> None:
    process = proc_root / str(pid)
    process.mkdir()
    (process / "cmdline").write_bytes(b"\0".join(item.encode() for item in argv) + b"\0")


def test_worker_probe_ignores_tini_command_line(tmp_path):
    """校验 cmdline 里的 tini 包装进程不会被误判为 celery worker。"""
    _write_cmdline(
        tmp_path,
        1,
        "tini",
        "--",
        "celery",
        "-A",
        "app.tasks.celery_app",
        "worker",
        "--pool=solo",
    )

    assert not celery_healthcheck.celery_worker_process_exists(tmp_path)


def test_worker_probe_finds_real_worker_child(tmp_path):
    """校验能识别出真正的 celery worker 子进程。"""
    _write_cmdline(
        tmp_path,
        1,
        "tini",
        "--",
        "celery",
        "-A",
        "app.tasks.celery_app",
        "worker",
    )
    _write_cmdline(
        tmp_path,
        7,
        "/workspace/backend/.venv/bin/python",
        "/workspace/backend/.venv/bin/celery",
        "-A",
        "app.tasks.celery_app",
        "worker",
        "--pool=solo",
    )

    assert celery_healthcheck.celery_worker_process_exists(tmp_path)


def test_redis_probe_uses_short_timeouts_and_closes_client(monkeypatch):
    """校验 Redis 探针使用短超时并关闭客户端连接。"""
    class FakeClient:
        def __init__(self):
            self.closed = False

        def ping(self):
            return True

        def close(self):
            self.closed = True

    fake = FakeClient()
    captured = {}

    def from_url(url, **kwargs):
        captured["url"] = url
        captured["kwargs"] = kwargs
        return fake

    monkeypatch.setattr(celery_healthcheck.redis.Redis, "from_url", from_url)

    assert celery_healthcheck.redis_is_ready("redis://redis:6379/0")
    assert captured["kwargs"]["socket_connect_timeout"] == 1.0
    assert captured["kwargs"]["socket_timeout"] == 1.0
    assert fake.closed


def test_database_engines_enable_pre_ping_and_worker_process_init_disposes_pools(monkeypatch):
    """确认引擎开启 pool_pre_ping，且 fork 子进程初始化时以 close=False 丢弃父进程遗留连接池。"""
    from app import database
    from app.tasks import celery_app as celery_module

    assert database.sync_engine.pool._pre_ping is True
    assert database.async_engine.sync_engine.pool._pre_ping is True

    calls: list[tuple[str, bool]] = []
    monkeypatch.setattr(
        database.sync_engine,
        "dispose",
        lambda *, close=True: calls.append(("sync", close)),
    )
    monkeypatch.setattr(
        database.async_engine.sync_engine,
        "dispose",
        lambda *, close=True: calls.append(("async", close)),
    )

    celery_module._dispose_inherited_db_pools()
    assert calls == [("sync", False), ("async", False)]
