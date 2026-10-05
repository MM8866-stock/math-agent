"""The opt-in worker harness must never inherit shared service endpoints."""

import pytest

from tests.zjw_batch_worker_harness import require_isolated_resources


@pytest.fixture
def exclusive_environment(monkeypatch):
    monkeypatch.setenv("ZJW_BATCH_WORKER_E2E", "1")
    monkeypatch.setenv(
        "DATABASE_URL_SYNC", "postgresql+psycopg2://localhost:55991/questionbank"
    )
    monkeypatch.setenv(
        "DATABASE_URL_ASYNC", "postgresql+asyncpg://localhost:55991/questionbank"
    )
    monkeypatch.setenv("REDIS_URL", "redis://localhost:55992/0")


def test_worker_harness_requires_opt_in(monkeypatch):
    monkeypatch.delenv("ZJW_BATCH_WORKER_E2E", raising=False)
    with pytest.raises(RuntimeError, match="ZJW_BATCH_WORKER_E2E"):
        require_isolated_resources()


@pytest.mark.parametrize(
    "name", ["DATABASE_URL_SYNC", "DATABASE_URL_ASYNC", "REDIS_URL"]
)
def test_worker_harness_requires_explicit_endpoints(
    exclusive_environment, monkeypatch, name
):
    monkeypatch.delenv(name)
    with pytest.raises(RuntimeError, match="explicit"):
        require_isolated_resources()


@pytest.mark.parametrize(
    "name,url",
    [
        ("DATABASE_URL_SYNC", "postgresql+psycopg2://127.0.0.1:5432/questionbank"),
        ("DATABASE_URL_ASYNC", "postgresql+asyncpg://127.0.0.1:55433/questionbank"),
        ("REDIS_URL", "redis://127.0.0.1:6379/0"),
        ("REDIS_URL", "redis://remote-host:55992/0"),
    ],
)
def test_worker_harness_rejects_shared_or_remote_endpoints(
    exclusive_environment, monkeypatch, name, url
):
    monkeypatch.setenv(name, url)
    with pytest.raises(RuntimeError, match="exclusive"):
        require_isolated_resources()


def test_worker_harness_requires_same_database(exclusive_environment, monkeypatch):
    monkeypatch.setenv(
        "DATABASE_URL_ASYNC", "postgresql+asyncpg://localhost:55993/questionbank"
    )
    with pytest.raises(RuntimeError, match="must match"):
        require_isolated_resources()


def test_worker_harness_accepts_exclusive_endpoints(exclusive_environment):
    require_isolated_resources()


@pytest.mark.parametrize(
    "name,suffix",
    [
        ("DATABASE_URL_SYNC", "?host=127.0.0.1&port=5432"),
        ("DATABASE_URL_ASYNC", "?port=5432"),
        ("REDIS_URL", "#shared-endpoint"),
    ],
)
def test_worker_harness_rejects_url_overrides(
    exclusive_environment, monkeypatch, name, suffix
):
    import os

    monkeypatch.setenv(name, os.environ[name] + suffix)
    with pytest.raises(RuntimeError, match="query or fragment"):
        require_isolated_resources()
