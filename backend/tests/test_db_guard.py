"""公共测试槽的身份边界。错误地址一律由替身模拟，不连接开发数据库。"""
from contextlib import contextmanager
import os
from pathlib import Path
import subprocess
import sys
from types import SimpleNamespace
from unittest.mock import Mock, AsyncMock

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

from tests import conftest, db_guard
from tests.db_guard import SlotError, exclusive_test_slot, guarded_transaction


def _mock_setup(monkeypatch):
    reset = Mock()
    monkeypatch.setattr(conftest, "_ensure_test_database_exists", Mock())
    monkeypatch.setattr(conftest, "_reset_test_schema", reset)
    monkeypatch.setattr(conftest, "engine", SimpleNamespace(dispose=AsyncMock()))
    return conftest.setup_database.__wrapped__(SimpleNamespace(session=SimpleNamespace())), reset


@pytest.mark.parametrize("field, value", [
    ("database", "questionbank"), ("database", "other_test"), ("host", "other.invalid"),
    ("username", "different"), ("port", 77), ("port", 0), ("query", {"host": "other.invalid"}),
])
async def test_wrong_target_stops_before_reset(monkeypatch, field, value):
    fixture, reset = _mock_setup(monkeypatch)
    bad = make_url(conftest.TEST_DB_URL).set(**{field: value})
    monkeypatch.setattr(conftest, "TEST_DB_URL", bad.render_as_string(hide_password=False))
    with pytest.raises(SlotError, match="INVALID_TARGET"):
        await anext(fixture)
    conftest._ensure_test_database_exists.assert_not_called()
    reset.assert_not_called()


async def test_busy_slot_stops_before_reset(monkeypatch):
    fixture, reset = _mock_setup(monkeypatch)
    monkeypatch.setattr(conftest, "exclusive_test_slot", Mock(side_effect=SlotError("TEST_SLOT_BUSY")))
    with pytest.raises(SlotError, match="BUSY"):
        await anext(fixture)
    reset.assert_not_called()


@pytest.mark.parametrize("when", ["witness", "upgrade"])
async def test_upgrade_error_releases_guard(monkeypatch, when):
    fixture, reset = _mock_setup(monkeypatch)
    released = Mock()

    @contextmanager
    def owned(_engine):
        try:
            yield SimpleNamespace(closed=False, invalidated=False, info={"test_slot": {}})
        finally:
            released()

    probe = AsyncMock(side_effect=SlotError("WITNESS") if when == "witness" else None)
    monkeypatch.setattr(conftest, "exclusive_test_slot", owned)
    monkeypatch.setattr(conftest, "verify_async_target", probe)
    monkeypatch.setattr(conftest, "_upgrade_test_database", Mock(side_effect=ValueError("upgrade")))
    with pytest.raises(SlotError if when == "witness" else ValueError, match=when.upper() if when == "witness" else when):
        await anext(fixture)
    assert reset.call_count == int(when == "upgrade")
    released.assert_called_once()
    conftest.engine.dispose.assert_awaited_once()


@pytest.mark.parametrize("flag", ["closed", "invalidated"])
def test_lost_connection_never_reconnects(flag):
    slot = Mock(closed=False, invalidated=False)
    setattr(slot, flag, True)
    with pytest.raises(SlotError, match="INVALID_CONNECTION"):
        with guarded_transaction(slot):
            pytest.fail("lost slot was reused")
    slot.begin.assert_not_called()


def test_second_user_cannot_take_live_slot(setup_database):
    guard = create_engine(conftest.TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with pytest.raises(SlotError, match="BUSY"):
            with exclusive_test_slot(guard):
                pytest.fail("a second holder was admitted")
        with guard.connect() as other:
            assert other.scalar(text("SELECT 1")) == 1
            with pytest.raises(SlotError, match="BUSY"):
                with guarded_transaction(setup_database, exclusive=True):
                    pytest.fail("external user was missed")
        with guarded_transaction(setup_database) as owner:
            marker = dict(owner.info["test_slot"], tag="other-instance")
            with pytest.raises(SlotError, match="MISMATCHED"):
                db_guard._verify(owner, marker)
    finally:
        guard.dispose()


@pytest.mark.parametrize("field, value", [("host", "other.invalid"), ("username", "other")])
async def test_two_equally_wrong_targets_are_not_accepted(monkeypatch, field, value):
    fixture, reset = _mock_setup(monkeypatch)
    for key in ("TEST_DB_URL", "TEST_DB_SYNC_URL"):
        url = make_url(getattr(conftest, key)).set(**{field: value})
        monkeypatch.setattr(conftest, key, url.render_as_string(hide_password=False))
    with pytest.raises(SlotError, match="INVALID_TARGET"):
        await anext(fixture)
    conftest._ensure_test_database_exists.assert_not_called()
    reset.assert_not_called()


async def test_exit_error_still_resets_and_releases(monkeypatch):
    from contextlib import nullcontext

    fixture, reset = _mock_setup(monkeypatch)
    guard = Mock()
    monkeypatch.setattr(conftest, "create_engine", Mock(return_value=guard))
    lease = SimpleNamespace(closed=False, invalidated=False, info={"test_slot": {}})
    monkeypatch.setattr(conftest, "exclusive_test_slot", lambda _: nullcontext(lease))
    monkeypatch.setattr(conftest, "verify_async_target", AsyncMock())
    monkeypatch.setattr(conftest, "_upgrade_test_database", Mock())
    monkeypatch.setattr(conftest, "guarded_transaction", lambda *a, **kw: nullcontext())
    assert await anext(fixture) is lease
    with pytest.raises(ValueError, match="controlled"):
        await fixture.athrow(ValueError("controlled"))
    assert reset.call_count == 2
    guard.dispose.assert_called_once()
    conftest.engine.dispose.assert_awaited_once()


def test_invalidated_physical_connection_never_reused(setup_database):
    engine = create_engine(conftest.TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with engine.connect() as connection:
            connection.invalidate()
            with pytest.raises(SlotError, match="INVALID_CONNECTION"):
                with guarded_transaction(connection):
                    pytest.fail("an invalidated connection has been reused")
            assert connection.invalidated
    finally:
        engine.dispose()

@pytest.mark.parametrize("name", ["PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PGOPTIONS"])
async def test_external_routing_stops_before_bootstrap(monkeypatch, name):
    fixture, reset = _mock_setup(monkeypatch)
    monkeypatch.setenv(name, "unexpected-routing-configuration")
    with pytest.raises(SlotError, match="INVALID_TARGET"):
        await anext(fixture)
    conftest._ensure_test_database_exists.assert_not_called()
    reset.assert_not_called()


async def test_production_is_rejected_before_bootstrap(monkeypatch):
    fixture, reset = _mock_setup(monkeypatch)
    monkeypatch.setitem(conftest.settings.__dict__, "ENV", " Production ")
    with pytest.raises(SlotError, match="INVALID_SOURCE"):
        await anext(fixture)
    conftest._ensure_test_database_exists.assert_not_called()
    reset.assert_not_called()


def test_unexpected_actual_endpoint_is_rejected(monkeypatch):
    import socket

    from app import _isolated_settings

    monkeypatch.setattr(_isolated_settings, "current", lambda: None)
    with socket.socket() as sock:
        connection = SimpleNamespace(connection=SimpleNamespace(driver_connection=sock))
        with pytest.raises(SlotError, match="UNVERIFIED_ENDPOINT"):
            db_guard.verify_local_endpoint(connection)


def test_migration_rejected_connection_is_closed_and_listener_removed(setup_database, monkeypatch):
    seen = []

    def fail(connection, marker):
        seen.append(connection)
        raise SlotError("TEST_SLOT_BAD_MIGRATION_TARGET")

    guard = create_engine(conftest.TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with monkeypatch.context() as patch:
            patch.setattr(db_guard, "_verify", fail)
            with pytest.raises(SlotError, match="BAD_MIGRATION_TARGET"):
                with db_guard.migration_guard(setup_database):
                    guard.connect()
            assert len(seen) == 1 and seen[0].closed
            with guard.connect() as probe:
                assert probe.scalar(text("SELECT 1")) == 1
            assert len(seen) == 1
    finally:
        guard.dispose()


def test_cleanup_failure_stops_next_case(tmp_path):
    """公共清理失败时必须立即中止会话，后续用例绝不在脏库基线上执行。"""
    first_case_marker = tmp_path / "first_case.ran"
    next_case_marker = tmp_path / "next_case.ran"
    child_conftest = """
from contextlib import nullcontext
import pytest
from tests import conftest
from tests.conftest import clean_business_tables  # noqa: F401

calls = 0


def failing_clean(slot, *, exclusive=True):
    global calls
    assert slot == "test-slot" and exclusive
    calls += 1
    if calls == 2:
        raise RuntimeError("CONTROLLED_CLEANUP_FAILURE")


conftest._truncate_business_tables = failing_clean
conftest.guarded_transaction = lambda *args, **kwargs: nullcontext()


@pytest.fixture(scope="session")
def setup_database():
    return "test-slot"
"""
    child_tests = f"""
from pathlib import Path


def test_first(clean_business_tables):
    Path({str(first_case_marker)!r}).write_text("ran")


def test_second(clean_business_tables):
    Path({str(next_case_marker)!r}).write_text("ran")
"""
    (tmp_path / "conftest.py").write_text(child_conftest)
    target = tmp_path / "test_cleanup_sentinel.py"
    target.write_text(child_tests)
    backend_root = Path(__file__).resolve().parents[1]
    env = dict(os.environ)
    env["PYTHONPATH"] = str(backend_root)
    result = subprocess.run(
        [
            sys.executable,
            "-B",
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "--rootdir",
            str(tmp_path),
            str(target),
        ],
        cwd=backend_root,
        env=env,
        text=True,
        capture_output=True,
        timeout=45,
    )
    output = result.stdout + result.stderr
    assert first_case_marker.exists(), output
    assert result.returncode != 0, output
    assert "测试库清理失败" in output, output
    assert not next_case_marker.exists(), output
