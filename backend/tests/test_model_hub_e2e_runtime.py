"""Test-only process wiring must never be enabled against application data."""

import json
import os
import uuid
from urllib.parse import urlsplit

import pytest


@pytest.fixture
def environment(monkeypatch, tmp_path):
    diagnostic_redis = (
        os.environ.get("MODEL_HUB_TEST_REDIS_URL") or "redis://127.0.0.1:6379/14"
    )
    broker_redis = urlsplit(diagnostic_redis)._replace(path="/15").geturl()
    values = {
        "ENV": "testing",
        "AUTH_BYPASS_FOR_TEST": "1",
        "E2E_START_FAKE_PROVIDER": "1",
        "DATABASE_URL_ASYNC": "postgresql+asyncpg://e2e:test@127.0.0.1:1234/questionbank_e2e",
        "DATABASE_URL_SYNC": "postgresql+psycopg2://e2e:test@127.0.0.1:1234/questionbank_e2e",
        "REDIS_URL": broker_redis,
        "MODEL_HUB_TEST_REDIS_URL": diagnostic_redis,
        "MODEL_HUB_E2E_NAMESPACE": "math-agent:diagnostic:test:guard-fixture",
        "MODEL_HUB_DIAGNOSTIC_REDIS_PREFIX": "math-agent:diagnostic:test:guard-fixture",
        "MATH_AGENT_INTRANET_ALLOWLIST": json.dumps(
            [
                {
                    "target_id": "e2e-production-provider",
                    "hostname": "127.0.0.1",
                    "scheme": "http",
                    "port": 18080,
                }
            ]
        ),
    }
    for key, value in values.items():
        monkeypatch.setenv(key, value)
    return values


def test_fixture_runtime_requires_all_isolation_guards(environment):
    from tests.model_hub_e2e_runtime import require_runtime

    assert require_runtime() == "math-agent:diagnostic:test:guard-fixture"


@pytest.mark.parametrize(
    "key,value",
    [
        ("ENV", "production"),
        ("E2E_START_FAKE_PROVIDER", "0"),
        ("MODEL_HUB_E2E_NAMESPACE", "production"),
        ("REDIS_URL", "redis://127.0.0.1:16379/0"),
        (
            "DATABASE_URL_SYNC",
            "postgresql+psycopg2://e2e:test@127.0.0.1:1234/questionbank",
        ),
        (
            "MATH_AGENT_INTRANET_ALLOWLIST",
            '[{"target_id":"real","hostname":"external.example","scheme":"https","port":443}]',
        ),
    ],
)
def test_fixture_runtime_refuses_unsafe_targets(environment, monkeypatch, key, value):
    from tests.model_hub_e2e_runtime import require_runtime

    monkeypatch.setenv(key, value)
    with pytest.raises(RuntimeError):
        require_runtime()


def test_case_reset_only_removes_owned_diagnostic_frequency_keys(
    environment, monkeypatch
):
    import redis
    from tests.model_hub_e2e_runtime import reset_diagnostics

    prefix = f"math-agent:diagnostic:test:case-reset-{uuid.uuid4().hex}"
    monkeypatch.setenv("MODEL_HUB_E2E_NAMESPACE", prefix)
    monkeypatch.setenv("MODEL_HUB_DIAGNOSTIC_REDIS_PREFIX", prefix)
    client = redis.Redis.from_url(
        environment["MODEL_HUB_TEST_REDIS_URL"],
        socket_timeout=1,
        socket_connect_timeout=1,
    )
    rate, production = (
        f"{prefix}:rate:actor:fixture",
        f"{prefix}:production:testing:permit",
    )
    client.set(rate, "5", ex=60)
    client.set(production, "active-owner", ex=60)
    try:
        reset_diagnostics()
        assert client.get(rate) is None
        assert client.get(production) == b"active-owner"
    finally:
        client.delete(rate, production)
        client.close()
