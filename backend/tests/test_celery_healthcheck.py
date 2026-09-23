from pathlib import Path

from app.tasks import celery_healthcheck


def _write_cmdline(proc_root: Path, pid: int, *argv: str) -> None:
    process = proc_root / str(pid)
    process.mkdir()
    (process / "cmdline").write_bytes(b"\0".join(item.encode() for item in argv) + b"\0")


def test_worker_probe_ignores_tini_command_line(tmp_path):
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
