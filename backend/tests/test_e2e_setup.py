"""Safety contracts for the browser E2E database initializer."""

import pytest

from tests import e2e_setup


ASYNC_URL = (
    "postgresql+asyncpg://e2e:local-only-password@127.0.0.1:15432/"
    "questionbank_e2e"
)
SYNC_URL = (
    "postgresql+psycopg2://e2e:local-only-password@127.0.0.1:15432/"
    "questionbank_e2e"
)


@pytest.fixture
def configured_e2e_environment(monkeypatch):
    """设置 E2E 所需的测试环境变量（ENV、鉴权旁路与专用库地址）。"""
    monkeypatch.setenv("ENV", "testing")
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "1")
    monkeypatch.setenv("DATABASE_URL_ASYNC", ASYNC_URL)
    monkeypatch.setenv("DATABASE_URL_SYNC", SYNC_URL)


def test_e2e_setup_accepts_only_the_dedicated_local_database(
    configured_e2e_environment,
):
    """校验只接受本机专用的 questionbank_e2e 数据库。"""
    async_url, sync_url = e2e_setup._require_testing_environment()

    assert async_url.database == e2e_setup.E2E_DATABASE_NAME
    assert sync_url.database == e2e_setup.E2E_DATABASE_NAME
    assert sync_url.host == "127.0.0.1"


@pytest.mark.parametrize(
    ("variable", "value"),
    (
        ("DATABASE_URL_ASYNC", "postgresql+asyncpg://e2e:password@127.0.0.1:15432/questionbank"),
        ("DATABASE_URL_SYNC", "postgresql+psycopg2://e2e:password@db.example.test:15432/questionbank_e2e"),
        ("DATABASE_URL_SYNC", "sqlite:///tmp/questionbank_e2e.db"),
    ),
)
def test_e2e_setup_rejects_non_isolated_database_targets(
    configured_e2e_environment,
    monkeypatch,
    variable,
    value,
):
    """校验指向非隔离库地址时直接报错。"""
    monkeypatch.setenv(variable, value)

    with pytest.raises(RuntimeError, match="local questionbank_e2e"):
        e2e_setup._require_testing_environment()


@pytest.mark.parametrize(
    ("variable", "value"),
    (("ENV", "development"), ("AUTH_BYPASS_FOR_TEST", "0")),
)
def test_e2e_setup_requires_testing_auth_guards(
    configured_e2e_environment,
    monkeypatch,
    variable,
    value,
):
    """校验缺少测试环境鉴权开关时直接报错。"""
    monkeypatch.setenv(variable, value)

    with pytest.raises(RuntimeError, match="requires"):
        e2e_setup._require_testing_environment()
