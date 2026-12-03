"""Mocked limiter client tests; do not imply real Redis or Lua evaluation."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from redis.exceptions import RedisError

from app.auth import login_limits


def test_limiter_uses_hashed_buckets_and_closes_client(monkeypatch):
    client = AsyncMock()
    client.eval.return_value = 17
    monkeypatch.setattr(login_limits.Redis, "from_url", lambda *args, **kwargs: client)

    result = asyncio.run(login_limits.login_retry_after("127.0.0.1", "person@example.com"))

    assert result == 17
    args = client.eval.await_args.args
    assert args[1] == 2
    assert args[2].startswith("math-agent:login:ip:")
    assert args[3].startswith("math-agent:login:pair:")
    assert "127.0.0.1" not in args[2]
    assert "person@example.com" not in args[3]
    assert len(args[2].rsplit(":", 1)[1]) == 64
    assert len(args[3].rsplit(":", 1)[1]) == 64
    client.aclose.assert_awaited_once()


@pytest.mark.parametrize("failure", [RedisError("down"), OSError("down"), TimeoutError("timeout"), ValueError("bad")])
def test_limiter_fails_closed_and_closes_client(monkeypatch, failure):
    client = AsyncMock()
    client.eval.side_effect = failure
    monkeypatch.setattr(login_limits.Redis, "from_url", lambda *args, **kwargs: client)

    with pytest.raises(login_limits.LoginLimiterUnavailable):
        asyncio.run(login_limits.login_retry_after("127.0.0.1", "someone"))
    client.aclose.assert_awaited_once()


def test_limiter_connection_failure_is_unavailable(monkeypatch):
    def disconnected(*args, **kwargs):
        raise RedisError("down")

    monkeypatch.setattr(login_limits.Redis, "from_url", disconnected)
    with pytest.raises(login_limits.LoginLimiterUnavailable):
        asyncio.run(login_limits.login_retry_after("127.0.0.1", "someone"))
