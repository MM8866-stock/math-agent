"""批次开跑前检查：登录剩余时间、来源暂停、MinerU 配置各自给出明确拒绝原因。"""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
import uuid

import pytest

from app.services.imports import batch_preflight as pre
from app.utils.errors import BusinessError

NOW = datetime(2026, 12, 25, 12, 0, tzinfo=timezone.utc)


def _view(**overrides):
    base = dict(status="valid", reason=None, refreshed_at=NOW - timedelta(hours=1), cookie_updated_at=NOW - timedelta(hours=2))
    return SimpleNamespace(**{**base, **overrides})


def _login(monkeypatch, view, *, edition="annotated", pending=10):
    monkeypatch.setattr("app.services.zjw.cookie_session.get_cookie_session", lambda owner: view)
    return pre._login_check({"source_edition": edition}, uuid.uuid4(), pending, NOW)


def test_student_edition_needs_no_login(monkeypatch):
    assert _login(monkeypatch, _view(status="expired"), edition="student") is None


def test_invalid_login_is_refused_with_the_session_reason(monkeypatch):
    check = _login(monkeypatch, _view(status="expired", reason="登录态已失效"))
    assert (check.status, check.message) == ("fail", "登录态已失效")


def test_login_about_to_expire_is_refused(monkeypatch):
    # 最近一次登录在 5 小时 50 分钟前，服务端 6 小时过期，只剩 10 分钟。
    check = _login(monkeypatch, _view(refreshed_at=NOW - timedelta(hours=5, minutes=50), cookie_updated_at=NOW - timedelta(hours=6)))
    assert check.status == "fail" and "10 分钟" in check.message


def test_login_too_short_for_the_whole_batch_only_warns(monkeypatch):
    # 剩余 1 小时，30 份预计 90 分钟：提示但不阻止。
    check = _login(monkeypatch, _view(refreshed_at=NOW - timedelta(hours=5), cookie_updated_at=NOW - timedelta(hours=5)), pending=30)
    assert check.status == "warn"


def test_fresh_login_passes(monkeypatch):
    assert _login(monkeypatch, _view(refreshed_at=NOW - timedelta(minutes=5))).status == "ok"


def test_unknown_login_time_warns_instead_of_guessing(monkeypatch):
    assert _login(monkeypatch, _view(refreshed_at=None, cookie_updated_at=None)).status == "warn"


def test_paused_source_blocks(monkeypatch):
    monkeypatch.setattr("app.services.zjw.source_gate.status", lambda: SimpleNamespace(paused=True, retry_after_seconds=120))
    check = pre._source_gate_check()
    assert check.status == "fail" and "120 秒" in check.message


def test_assert_preflight_reports_every_failure_and_ignores_warnings():
    checks = [pre.PreflightCheck("a", "warn", "提示"), pre.PreflightCheck("b", "fail", "甲"), pre.PreflightCheck("c", "fail", "乙")]
    with pytest.raises(BusinessError, match="甲；乙"):
        pre.assert_preflight(checks)
    pre.assert_preflight(checks[:1])
