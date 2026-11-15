"""Safety contracts for the browser E2E database initializer."""

import pytest

from app.config import settings
from tests import e2e_setup
from tests import paper_composer_e2e_seed as seed_module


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


def _record_setup_steps(monkeypatch, calls: list[str]) -> dict[str, object]:
    """把重建流程替换为只记录顺序的替身，确保测试不连接数据库。"""

    monkeypatch.setattr(
        e2e_setup, "_ensure_e2e_database_exists", lambda url: calls.append("ensure")
    )
    monkeypatch.setattr(
        e2e_setup, "_reset_e2e_schema", lambda url: calls.append("reset")
    )
    monkeypatch.setattr(
        e2e_setup, "_upgrade_e2e_database", lambda url: calls.append("upgrade")
    )
    monkeypatch.delenv("E2E_METADATA_ANALYSIS", raising=False)
    recorded: dict[str, object] = {}

    def fake_seed(sync_url, *, storage_root):
        calls.append("seed")
        recorded["url"] = sync_url
        recorded["storage_root"] = storage_root
        return {}

    def fake_reference_seed(sync_url, storage_root):
        calls.append("reference_seed")
        recorded["reference_url"] = sync_url
        recorded["reference_storage_root"] = storage_root

    monkeypatch.setattr(seed_module, "seed_paper_composer_e2e", fake_seed)
    monkeypatch.setattr(
        e2e_setup, "_seed_difficulty_reference", fake_reference_seed
    )
    return recorded


def test_paper_composer_seed_is_skipped_without_explicit_switch(
    configured_e2e_environment,
    monkeypatch,
    tmp_path,
):
    """未设置 E2E_PAPER_COMPOSER=1 时只重建 schema，不写入组卷种子。"""

    monkeypatch.delenv("E2E_PAPER_COMPOSER", raising=False)
    monkeypatch.delenv("E2E_DIFFICULTY_REFERENCE", raising=False)
    monkeypatch.setattr(
        settings, "STORAGE_ROOT", tmp_path / "math-agent-e2e-storage"
    )
    calls: list[str] = []
    _record_setup_steps(monkeypatch, calls)

    e2e_setup.main()

    assert calls == ["ensure", "reset", "upgrade"]


def test_paper_composer_seed_runs_after_schema_rebuild(
    configured_e2e_environment,
    monkeypatch,
    tmp_path,
):
    """显式开关开启时，在重建与迁移之后用 settings.STORAGE_ROOT 写入种子。"""

    monkeypatch.setenv("E2E_PAPER_COMPOSER", "1")
    monkeypatch.delenv("E2E_DIFFICULTY_REFERENCE", raising=False)
    storage_root = tmp_path / "math-agent-e2e-storage"
    storage_root.mkdir()
    monkeypatch.setattr(settings, "STORAGE_ROOT", storage_root)
    calls: list[str] = []
    recorded = _record_setup_steps(monkeypatch, calls)

    e2e_setup.main()

    assert calls == ["ensure", "reset", "upgrade", "seed"]
    assert recorded["url"] is not None
    assert recorded["url"].database == e2e_setup.E2E_DATABASE_NAME
    assert recorded["storage_root"] == storage_root


@pytest.mark.parametrize(
    ("variable", "value"),
    (
        ("ENV", "development"),
        ("DATABASE_URL_SYNC", "postgresql+psycopg2://e2e:password@127.0.0.1:15432/questionbank"),
        ("DATABASE_URL_ASYNC", "postgresql+asyncpg://e2e:password@db.example.test:15432/questionbank_e2e"),
    ),
)
def test_paper_composer_seed_is_rejected_before_any_write(
    configured_e2e_environment,
    monkeypatch,
    tmp_path,
    variable,
    value,
):
    """环境或库地址不安全时，重建、迁移与种子都不得执行。"""

    monkeypatch.setenv("E2E_PAPER_COMPOSER", "1")
    monkeypatch.setenv(variable, value)
    monkeypatch.setattr(
        settings, "STORAGE_ROOT", tmp_path / "math-agent-e2e-storage"
    )
    calls: list[str] = []
    _record_setup_steps(monkeypatch, calls)

    with pytest.raises(RuntimeError):
        e2e_setup.main()

    assert calls == []

def test_difficulty_reference_enabled_requires_exact_flag(monkeypatch):
    """只有 E2E_DIFFICULTY_REFERENCE=1 才开启参考批次种子。"""

    monkeypatch.delenv("E2E_DIFFICULTY_REFERENCE", raising=False)
    assert e2e_setup._difficulty_reference_enabled() is False
    for value in ("0", "true", "", " 1 "):
        monkeypatch.setenv("E2E_DIFFICULTY_REFERENCE", value)
        assert e2e_setup._difficulty_reference_enabled() is (value.strip() == "1")
    monkeypatch.setenv("E2E_DIFFICULTY_REFERENCE", "1")
    assert e2e_setup._difficulty_reference_enabled() is True


def test_difficulty_reference_seed_is_skipped_without_explicit_switch(
    configured_e2e_environment,
    monkeypatch,
    tmp_path,
):
    """未设置开关时只重建 schema，不写入参考候选。"""

    monkeypatch.delenv("E2E_DIFFICULTY_REFERENCE", raising=False)
    monkeypatch.delenv("E2E_PAPER_COMPOSER", raising=False)
    monkeypatch.delenv("E2E_DIFFICULTY_REFERENCE", raising=False)
    monkeypatch.setattr(
        settings, "STORAGE_ROOT", tmp_path / "math-agent-e2e-storage"
    )
    calls: list[str] = []
    _record_setup_steps(monkeypatch, calls)

    e2e_setup.main()

    assert calls == ["ensure", "reset", "upgrade"]


def test_difficulty_reference_seed_runs_after_schema_rebuild(
    configured_e2e_environment,
    monkeypatch,
    tmp_path,
):
    """参考开关单独开启时，在重建与迁移之后用 settings.STORAGE_ROOT 写入。"""

    monkeypatch.delenv("E2E_PAPER_COMPOSER", raising=False)
    monkeypatch.setenv("E2E_DIFFICULTY_REFERENCE", "1")
    storage_root = tmp_path / "math-agent-e2e-storage"
    storage_root.mkdir()
    monkeypatch.setattr(settings, "STORAGE_ROOT", storage_root)
    calls: list[str] = []
    recorded = _record_setup_steps(monkeypatch, calls)

    e2e_setup.main()

    assert calls == ["ensure", "reset", "upgrade", "reference_seed"]
    assert recorded["reference_url"] is not None
    assert recorded["reference_url"].database == e2e_setup.E2E_DATABASE_NAME
    assert recorded["reference_storage_root"] == storage_root


@pytest.mark.parametrize(
    ("variable", "value"),
    (
        ("ENV", "development"),
        ("DATABASE_URL_SYNC", "postgresql+psycopg2://e2e:password@127.0.0.1:15432/questionbank"),
        ("DATABASE_URL_ASYNC", "postgresql+asyncpg://e2e:password@db.example.test:15432/questionbank_e2e"),
    ),
)
def test_difficulty_reference_seed_is_rejected_before_any_write(
    configured_e2e_environment,
    monkeypatch,
    tmp_path,
    variable,
    value,
):
    """环境或库地址不安全时，重建、迁移与参考种子都不得执行。"""

    monkeypatch.setenv("E2E_DIFFICULTY_REFERENCE", "1")
    monkeypatch.setenv(variable, value)
    monkeypatch.setattr(
        settings, "STORAGE_ROOT", tmp_path / "math-agent-e2e-storage"
    )
    calls: list[str] = []
    _record_setup_steps(monkeypatch, calls)

    with pytest.raises(RuntimeError):
        e2e_setup.main()

    assert calls == []

def test_reference_seed_rejects_combined_e2e_switches_before_any_write(
    configured_e2e_environment,
    monkeypatch,
    tmp_path,
):
    """参考种子与 metadata/组卷种子互斥，且在建库前就拒绝。"""

    monkeypatch.setenv("E2E_DIFFICULTY_REFERENCE", "1")
    monkeypatch.setenv("E2E_PAPER_COMPOSER", "1")
    monkeypatch.setattr(
        settings, "STORAGE_ROOT", tmp_path / "math-agent-e2e-storage"
    )
    calls: list[str] = []
    _record_setup_steps(monkeypatch, calls)

    with pytest.raises(RuntimeError, match="cannot be combined"):
        e2e_setup.main()

    assert calls == []


def test_reference_seed_rejects_bad_storage_before_any_write(
    configured_e2e_environment,
    monkeypatch,
    tmp_path,
):
    """storage 真实路径 guard 必须在 reset 之前执行。"""

    monkeypatch.setenv("E2E_DIFFICULTY_REFERENCE", "1")
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "plain-storage")
    calls: list[str] = []
    _record_setup_steps(monkeypatch, calls)

    with pytest.raises(RuntimeError, match="math-agent-e2e"):
        e2e_setup.main()

    assert calls == []
