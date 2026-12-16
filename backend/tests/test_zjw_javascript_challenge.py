"""组卷网脚本执行边界的取消与日志契约。"""

import asyncio
import logging
import threading
from types import SimpleNamespace

import pytest

from app.services.zjw import javascript_challenge


def _enable_logger_capture(monkeypatch: pytest.MonkeyPatch, logger_name: str) -> None:
    """解除 Alembic fileConfig 等前置配置留下的 disabled/propagate 阻断，确保 caplog 稳定捕获。"""
    current: logging.Logger | None = logging.getLogger(logger_name)
    while current is not None:
        monkeypatch.setattr(current, "disabled", False)
        monkeypatch.setattr(current, "propagate", True)
        current = current.parent


@pytest.mark.asyncio
async def test_cancellation_drains_failed_worker_without_logging_exception_text(caplog, monkeypatch):
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release_worker = threading.Event()
    saw_cancellation = threading.Event()
    secret = "synthetic-cookie-secret"

    def resolve(*, url, html, user_agent, cancel_requested):
        loop.call_soon_threadsafe(started.set)
        if not release_worker.wait(timeout=3):
            raise TimeoutError("test did not release worker")
        if cancel_requested():
            saw_cancellation.set()
        raise ValueError(secret)

    _enable_logger_capture(monkeypatch, javascript_challenge.__name__)
    with caplog.at_level("DEBUG", logger=javascript_challenge.__name__):
        task = asyncio.create_task(javascript_challenge.resolve_javascript_challenge(
            SimpleNamespace(resolve=resolve),
            url="https://example.invalid",
            html="<html></html>",
            user_agent="test-worker",
        ))
        try:
            await asyncio.wait_for(started.wait(), timeout=3)
            task.cancel("caller cancelled")
            loop.call_soon(release_worker.set)
            with pytest.raises(asyncio.CancelledError, match="caller cancelled"):
                await asyncio.wait_for(task, timeout=3)
        finally:
            release_worker.set()

    assert saw_cancellation.is_set()
    assert "ValueError" in caplog.text
    assert secret not in caplog.text
