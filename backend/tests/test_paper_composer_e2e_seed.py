"""组卷 E2E 种子的安全护栏契约（纯函数，不连接数据库）。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from tests import paper_composer_e2e_seed as seed_module

SYNC_URL = (
    "postgresql+psycopg2://e2e:local-only-password@127.0.0.1:15432/"
    "questionbank_e2e"
)


@pytest.fixture
def explicit_seed_environment(monkeypatch):
    """打开组卷种子所需的两个显式开关。"""

    monkeypatch.setenv("ENV", "testing")
    monkeypatch.setenv("E2E_PAPER_COMPOSER", "1")


@pytest.fixture
def temporary_storage_root(tmp_path) -> Path:
    """返回真实临时目录下、命名符合约定的 storage 根。"""

    root = tmp_path / "math-agent-e2e-storage"
    root.mkdir()
    return root


def test_seed_environment_accepts_explicit_local_e2e_configuration(
    explicit_seed_environment,
    temporary_storage_root,
):
    """合法开关、本机专用库与临时 storage 通过校验。"""

    resolved = seed_module.require_seed_environment(
        SYNC_URL, temporary_storage_root
    )

    assert resolved == temporary_storage_root.resolve()
    assert resolved.name.startswith(seed_module.STORAGE_ROOT_PREFIX)


@pytest.mark.parametrize(
    ("variable", "value"),
    (
        ("ENV", "development"),
        ("ENV", ""),
        ("E2E_PAPER_COMPOSER", "0"),
        ("E2E_PAPER_COMPOSER", "true"),
        ("E2E_PAPER_COMPOSER", ""),
    ),
)
def test_seed_environment_requires_explicit_testing_switch(
    explicit_seed_environment,
    temporary_storage_root,
    monkeypatch,
    variable,
    value,
):
    """缺少 testing 或 E2E_PAPER_COMPOSER=1 时在连接前拒绝。"""

    monkeypatch.setenv(variable, value)

    with pytest.raises(RuntimeError, match="Paper composer E2E seed requires"):
        seed_module.require_seed_environment(SYNC_URL, temporary_storage_root)


@pytest.mark.parametrize(
    "sync_url",
    (
        "postgresql+psycopg2://e2e:password@127.0.0.1:15432/questionbank",
        "postgresql+psycopg2://e2e:password@db.example.test:15432/questionbank_e2e",
        "sqlite:///tmp/questionbank_e2e.db",
    ),
)
def test_seed_environment_rejects_non_local_or_non_e2e_database(
    explicit_seed_environment,
    temporary_storage_root,
    sync_url,
):
    """非本机或非 questionbank_e2e 的连接一律拒绝。"""

    with pytest.raises(RuntimeError, match="local questionbank_e2e"):
        seed_module.require_seed_environment(sync_url, temporary_storage_root)


@pytest.mark.parametrize(
    "storage_root",
    (
        "math-agent-e2e-relative",
        "/etc/math-agent-e2e-storage",
    ),
)
def test_seed_environment_rejects_unsafe_storage_root(
    explicit_seed_environment,
    storage_root,
):
    """相对路径或临时目录之外的 storage 根一律拒绝。"""

    with pytest.raises(RuntimeError, match="storage root must"):
        seed_module.require_seed_environment(SYNC_URL, storage_root)


def test_seed_environment_rejects_storage_root_with_wrong_name(
    explicit_seed_environment,
    tmp_path,
):
    """临时目录内但命名不符的 storage 根一律拒绝。"""

    wrong_name = tmp_path / "paper-composer-storage"
    wrong_name.mkdir()

    with pytest.raises(RuntimeError, match="must be named"):
        seed_module.require_seed_environment(SYNC_URL, wrong_name)


def test_seed_environment_rejects_symlinked_storage_root(
    explicit_seed_environment,
    tmp_path,
):
    """指向临时目录之外的符号链接不能绕过 storage 校验。"""

    link = tmp_path / "math-agent-e2e-link"
    link.symlink_to(Path("/private/etc"), target_is_directory=True)

    with pytest.raises(RuntimeError, match="storage root must"):
        seed_module.require_seed_environment(SYNC_URL, link)


class _FakeResult:
    """返回固定 current_database() 结果的替身。"""

    def __init__(self, value: str) -> None:
        self._value = value

    def scalar_one(self) -> str:
        return self._value


class _FakeConnection:
    """记录执行过的 SQL，不连接任何数据库。"""

    def __init__(self, database: str) -> None:
        self.database = database
        self.statements: list[str] = []

    def execute(self, statement: Any) -> _FakeResult:
        self.statements.append(str(statement))
        return _FakeResult(self.database)


class _FakeEngine:
    """只提供 begin()/dispose() 的最小引擎替身。"""

    def __init__(self, connection: _FakeConnection) -> None:
        self.connection = connection
        self.disposed = False

    def begin(self):
        connection = self.connection

        class _Context:
            def __enter__(self) -> _FakeConnection:
                return connection

            def __exit__(self, *exc_info: Any) -> bool:
                return False

        return _Context()

    def dispose(self) -> None:
        self.disposed = True


def test_connected_database_guard_accepts_only_questionbank_e2e():
    """连接后的二次校验只放行 questionbank_e2e。"""

    seed_module._assert_connected_database(_FakeConnection("questionbank_e2e"))

    with pytest.raises(RuntimeError, match="other than questionbank_e2e"):
        seed_module._assert_connected_database(_FakeConnection("questionbank"))


def test_seed_aborts_before_connecting_when_environment_is_invalid(
    monkeypatch,
    temporary_storage_root,
):
    """环境校验失败时绝不创建数据库引擎。"""

    monkeypatch.setenv("ENV", "development")
    monkeypatch.setenv("E2E_PAPER_COMPOSER", "1")

    def _must_not_connect(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("invalid environment must not connect")

    monkeypatch.setattr(seed_module, "create_engine", _must_not_connect)

    with pytest.raises(RuntimeError, match="ENV=testing"):
        seed_module.seed_paper_composer_e2e(
            SYNC_URL, storage_root=temporary_storage_root
        )


def test_seed_rechecks_connected_database_before_any_write(
    explicit_seed_environment,
    temporary_storage_root,
    monkeypatch,
):
    """连接后库名不符时，除库名查询外不执行任何写入。"""

    connection = _FakeConnection("questionbank")
    engine = _FakeEngine(connection)
    monkeypatch.setattr(
        seed_module, "create_engine", lambda *args, **kwargs: engine
    )

    def _must_not_compute(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("unsafe database must not reach knowledge evidence")

    monkeypatch.setattr(seed_module, "_snapshot_hashes", _must_not_compute)

    with pytest.raises(RuntimeError, match="other than questionbank_e2e"):
        seed_module.seed_paper_composer_e2e(
            SYNC_URL, storage_root=temporary_storage_root
        )

    assert connection.statements == ["SELECT current_database()"]
    assert engine.disposed is True
