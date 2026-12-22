"""离线覆盖组卷网后台巡检维护记录、健康度与只读投影。"""

from datetime import UTC, datetime, timedelta
import asyncio
import fcntl
import json
import os
import stat
import time

import httpx

from app.config import settings
from app.services.zjw.cookie_renew import RenewalResult
from app.services.zjw import cookie_session
from app.utils.security import create_jwt_token
from tests.test_zjw_cookie_session import (
    ORIGINAL,
    OTHER_ADMIN,
    OWNER,
    cookie_file as cookie_file,
    network as network,
)


def _maintenance(cookie_file):
    return cookie_file.with_name(cookie_file.name + ".maintenance.json")


def _journal(cookie_file):
    return json.loads(_maintenance(cookie_file).read_text(encoding="utf-8"))


def _write_journal(cookie_file, *, last_background_at=None, background_error=False, history=()):
    _maintenance(cookie_file).write_text(
        json.dumps({
            "owner": str(OWNER),
            "last_background_at": (
                last_background_at.isoformat() if last_background_at is not None else None
            ),
            "background_error": background_error,
            "history": list(history),
        }),
        encoding="utf-8",
    )
    _maintenance(cookie_file).chmod(0o600)


def _event(at, *, action="check", source="manual", outcome="valid", reason=None):
    return {
        "at": at.isoformat(),
        "action": action,
        "source": source,
        "outcome": outcome,
        "reason": reason,
    }


def _next_planned(now):
    planned = now.replace(hour=now.hour - now.hour % 2, minute=17, second=0, microsecond=0)
    if planned <= now:
        planned += timedelta(hours=2)
    return planned


def test_maintenance_projection_scope_for_owner_other_admin_and_unconfigured(cookie_file, monkeypatch):
    owner = cookie_session.get_cookie_session(OWNER)
    assert owner.maintenance is not None
    assert owner.maintenance.health == "disabled"
    assert owner.maintenance.next_scheduled_at is None
    assert owner.maintenance.last_background_at is None
    assert owner.maintenance.history == []
    assert owner.auth_expires_at is None

    other = cookie_session.get_cookie_session(OTHER_ADMIN)
    assert other.owner_matches is False
    assert other.maintenance is None
    assert other.auth_expires_at is None

    monkeypatch.setattr(settings, "ZJW_COOKIE_OWNER_ID", "")
    unconfigured = cookie_session.get_cookie_session(OWNER)
    assert unconfigured.configured is False
    assert unconfigured.maintenance is None
    assert unconfigured.auth_expires_at is None


async def test_background_check_projects_expiry_and_records_health_history(
    cookie_file, network, monkeypatch,
):
    expiry = int(time.time()) + 3600
    cookie_file.write_text(json.dumps({"cookies": [
        {
            "domain": "zujuan.xkw.com", "path": "/", "name": "user_token",
            "value": ORIGINAL, "expires": expiry, "secure": True,
        },
        {
            "domain": "zujuan.xkw.com", "path": "/", "name": "zujuan-core",
            "value": "core-sentinel", "expires": expiry + 3600, "secure": True,
        },
    ]}), encoding="utf-8")
    cookie_file.chmod(0o600)
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    network.reply()

    assert await cookie_session.run_background_check(OWNER, source="startup") is None
    assert len(network.requests) == 1

    view = cookie_session.get_cookie_session(OWNER)
    assert view.status == "valid"
    assert view.auth_expires_at == datetime.fromtimestamp(expiry, UTC)
    maintenance = view.maintenance
    assert maintenance is not None
    assert maintenance.health == "healthy"
    assert maintenance.last_background_at is not None
    assert maintenance.next_scheduled_at is not None
    assert maintenance.next_scheduled_at > datetime.now(UTC)
    assert maintenance.next_scheduled_at.minute == 17
    assert maintenance.next_scheduled_at.hour % 2 == 0
    assert len(maintenance.history) == 1
    event = maintenance.history[0]
    assert (event.action, event.source, event.outcome) == ("check", "startup", "valid")
    assert event.reason is None
    assert event.at == maintenance.last_background_at

    journal_path = _maintenance(cookie_file)
    assert stat.S_IMODE(journal_path.stat().st_mode) == 0o600
    journal = json.loads(journal_path.read_text(encoding="utf-8"))
    assert set(journal) == {"owner", "last_background_at", "background_error", "history"}
    assert journal["owner"] == str(OWNER)
    assert journal["background_error"] is False
    assert len(journal["history"]) == 1
    assert set(journal["history"][0]) == {"at", "action", "source", "outcome", "reason"}
    for secret in (ORIGINAL, "core-sentinel", "private-profile-sentinel", str(cookie_file)):
        assert secret not in journal_path.read_text(encoding="utf-8")
        assert secret not in view.model_dump_json()


async def test_auth_expiry_is_projected_only_for_matching_cookie_version(
    cookie_file, network,
):
    expiry = int(time.time()) + 3600
    cookie_file.write_text(json.dumps({"cookies": [{
        "domain": "zujuan.xkw.com", "path": "/", "name": "user_token",
        "value": ORIGINAL, "expires": expiry, "secure": True,
    }]}), encoding="utf-8")
    cookie_file.chmod(0o600)
    network.reply()
    checked = await cookie_session.check_cookie_session(OWNER, force=True)
    assert checked.status == "valid"
    assert checked.auth_expires_at == datetime.fromtimestamp(expiry, UTC)

    changed = cookie_file.stat().st_mtime_ns + 2_000_000_000
    os.utime(cookie_file, ns=(changed, changed))
    stale = cookie_session.get_cookie_session(OWNER)
    assert stale.auth_expires_at is None
    assert stale.status == "pending"

    network.reply()
    refreshed = await cookie_session.check_cookie_session(OWNER, force=True)
    assert refreshed.status == "valid"
    assert refreshed.auth_expires_at == datetime.fromtimestamp(expiry, UTC)


async def test_background_check_dedupes_within_two_minutes_across_sources(
    cookie_file, network, monkeypatch,
):
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    network.reply()
    assert await cookie_session.run_background_check(OWNER, source="startup") is None
    first = _journal(cookie_file)
    assert len(network.requests) == 1
    assert len(first["history"]) == 1

    for source in ("scheduled", "wake"):
        assert await cookie_session.run_background_check(OWNER, source=source) is None
    assert len(network.requests) == 1
    assert _journal(cookie_file) == first

    journal = _journal(cookie_file)
    journal["last_background_at"] = (datetime.now(UTC) - timedelta(seconds=119)).isoformat()
    _maintenance(cookie_file).write_text(json.dumps(journal), encoding="utf-8")
    assert await cookie_session.run_background_check(OWNER, source="wake") is None
    assert len(network.requests) == 1

    journal["last_background_at"] = (datetime.now(UTC) - timedelta(seconds=121)).isoformat()
    _maintenance(cookie_file).write_text(json.dumps(journal), encoding="utf-8")
    network.reply()
    assert await cookie_session.run_background_check(OWNER, source="wake") is None
    assert len(network.requests) == 2
    latest = _journal(cookie_file)
    assert len(latest["history"]) == 2
    assert latest["history"][0]["source"] == "wake"
    times = [datetime.fromisoformat(item["at"]) for item in latest["history"]]
    assert times == sorted(times, reverse=True)


async def test_background_dedupe_is_scoped_to_cookie_path(cookie_file, network, monkeypatch):
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    network.reply()
    await cookie_session.run_background_check(OWNER, source="startup")
    assert len(network.requests) == 1

    other = cookie_file.with_name("other-session.json")
    other.write_text(cookie_file.read_text(encoding="utf-8"), encoding="utf-8")
    other.chmod(0o600)
    monkeypatch.setattr(settings, "ZJW_COOKIE_FILE", str(other))
    network.reply()
    await cookie_session.run_background_check(OWNER, source="scheduled")
    assert len(network.requests) == 2
    assert _maintenance(other).exists()
    assert len(_journal(cookie_file)["history"]) == 1


async def test_background_check_skips_while_interactive_login_lock_is_held(
    cookie_file, network, monkeypatch,
):
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    network.reply()
    await cookie_session.run_background_check(OWNER, source="startup")
    journal = _journal(cookie_file)
    journal["last_background_at"] = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    path = _maintenance(cookie_file)
    path.write_text(json.dumps(journal), encoding="utf-8")
    path.chmod(0o600)
    before = path.read_bytes()

    lock_path = cookie_file.with_name(cookie_file.name + ".login.lock")
    with open(lock_path, "wb") as handle:
        lock_path.chmod(0o600)
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert await cookie_session.run_background_check(OWNER, source="scheduled") is None
        assert len(network.requests) == 1
        assert path.read_bytes() == before

    network.reply()
    await cookie_session.run_background_check(OWNER, source="scheduled")
    assert len(network.requests) == 2
    assert _journal(cookie_file)["history"][0]["source"] == "scheduled"


def test_background_health_disabled_unknown_overdue_corrupt_and_error(
    cookie_file, monkeypatch,
):
    now = datetime.now(UTC)
    assert cookie_session.get_cookie_session(OWNER).maintenance.health == "disabled"

    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    view = cookie_session.get_cookie_session(OWNER)
    assert view.maintenance.health == "unknown"
    assert view.maintenance.last_background_at is None
    assert view.maintenance.next_scheduled_at == _next_planned(now)

    _write_journal(
        cookie_file,
        last_background_at=now - timedelta(hours=2, minutes=9, seconds=59),
    )
    assert cookie_session.get_cookie_session(OWNER).maintenance.health == "healthy"
    _write_journal(
        cookie_file,
        last_background_at=now - timedelta(hours=2, minutes=10, seconds=5),
    )
    assert cookie_session.get_cookie_session(OWNER).maintenance.health == "overdue"

    _write_journal(cookie_file, last_background_at=now, background_error=True)
    assert cookie_session.get_cookie_session(OWNER).maintenance.health == "error"

    path = _maintenance(cookie_file)
    path.write_text('{"history": "broken-sentinel"}', encoding="utf-8")
    path.chmod(0o600)
    corrupt = cookie_session.get_cookie_session(OWNER)
    assert corrupt.maintenance.health == "error"
    assert corrupt.maintenance.history == []
    assert "broken-sentinel" not in corrupt.model_dump_json()

    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", False)
    assert cookie_session.get_cookie_session(OWNER).maintenance.health == "disabled"


async def test_manual_check_history_does_not_change_background_health(
    cookie_file, network, monkeypatch,
):
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    assert cookie_session.get_cookie_session(OWNER).maintenance.health == "unknown"
    network.reply()
    checked = await cookie_session.check_cookie_session(OWNER, force=True)
    assert checked.status == "valid"
    view = cookie_session.get_cookie_session(OWNER)
    assert view.maintenance.health == "unknown"
    assert view.maintenance.last_background_at is None
    assert len(view.maintenance.history) == 1
    manual = view.maintenance.history[0]
    assert (manual.action, manual.source, manual.outcome) == ("check", "manual", "valid")
    assert manual.reason is None

    network.reply()
    await cookie_session.run_background_check(OWNER, source="scheduled")
    after = cookie_session.get_cookie_session(OWNER)
    assert after.maintenance.health == "healthy"
    assert len(after.maintenance.history) == 2
    assert after.maintenance.history[0].source == "scheduled"
    assert after.maintenance.history[1].source == "manual"
    last_background_at = after.maintenance.last_background_at

    network.reply()
    await cookie_session.check_cookie_session(OWNER, force=True)
    final = cookie_session.get_cookie_session(OWNER)
    assert final.maintenance.last_background_at == last_background_at
    assert len(final.maintenance.history) == 3
    assert final.maintenance.history[0].source == "manual"


async def test_history_retains_latest_thirty_newest_first(cookie_file, network, monkeypatch):
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    now = datetime.now(UTC)
    history = [
        _event(now - timedelta(minutes=index), source="manual", outcome="valid")
        for index in range(30)
    ]
    _write_journal(cookie_file, history=history)
    network.reply()
    await cookie_session.check_cookie_session(OWNER, force=True)
    view = cookie_session.get_cookie_session(OWNER)
    assert len(view.maintenance.history) == 30
    times = [item.at for item in view.maintenance.history]
    assert times == sorted(times, reverse=True)
    assert view.maintenance.history[0].source == "manual"
    assert view.maintenance.history[0].at > now
    assert view.maintenance.history[-1].at == now - timedelta(minutes=28)


async def test_maintenance_file_permissions_are_private(cookie_file, network, monkeypatch):
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    network.reply()
    await cookie_session.run_background_check(OWNER, source="startup")
    assert stat.S_IMODE(_maintenance(cookie_file).stat().st_mode) == 0o600
    assert not list(cookie_file.parent.glob(".zjw-*.tmp"))

    # 原子替换：已打开旧文件的读者仍看到旧内容，新路径上是新记录。
    with open(_maintenance(cookie_file), "rb") as snapshot:
        old = snapshot.read()
        network.reply()
        await cookie_session.check_cookie_session(OWNER, force=True)
        snapshot.seek(0)
        assert snapshot.read() == old
    assert _maintenance(cookie_file).read_bytes() != old
    assert stat.S_IMODE(_maintenance(cookie_file).stat().st_mode) == 0o600


def _send_zjw_worker_ready(sender, monkeypatch):
    from celery.signals import worker_ready
    import app.tasks.zjw_cookie_tasks as tasks

    receivers = [
        (key, receiver)
        for key, receiver in worker_ready.receivers
        if getattr(receiver, "__module__", "") == tasks.__name__
    ]
    assert len(receivers) == 1
    monkeypatch.setattr(worker_ready, "receivers", receivers)
    monkeypatch.setattr(worker_ready, "sender_receivers_cache", {})
    responses = worker_ready.send(sender=sender)
    assert all(not isinstance(response, BaseException) for _, response in responses)


class _FakeTimer:
    def __init__(self):
        self.calls = []

    def call_repeatedly(self, interval, callback):
        self.calls.append((interval, callback))


class _WorkerSender:
    def __init__(self, app, timer):
        self.app = app
        self.timer = timer


def test_worker_ready_dispatches_startup_and_wake_heartbeat(monkeypatch, cookie_file):
    from app.tasks.celery_app import celery_app
    import app.tasks.zjw_cookie_tasks as tasks

    dispatched = []
    monkeypatch.setattr(
        tasks.check_zjw_cookie_session_task,
        "delay",
        lambda *args, **kwargs: dispatched.append(
            kwargs["source"] if "source" in kwargs else args[0]
        ),
    )
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    clock = {"now": 1000.0}
    monkeypatch.setattr(tasks, "time", lambda: clock["now"])

    timer = _FakeTimer()
    _send_zjw_worker_ready(
        _WorkerSender(app=celery_app, timer=timer), monkeypatch,
    )
    assert dispatched == ["startup"]
    assert len(timer.calls) == 1
    interval, heartbeat = timer.calls[0]
    assert interval == 30

    clock["now"] += 119
    heartbeat()
    assert dispatched == ["startup"]
    clock["now"] += 1
    heartbeat()
    # 模拟启动任务未产出结果；派发两分钟后允许对同一待检文件再调度。
    assert dispatched == ["startup", "update"]
    clock["now"] += 120
    heartbeat()
    assert dispatched == ["startup", "update", "wake"]
    clock["now"] += 30
    heartbeat()
    assert dispatched == ["startup", "update", "wake"]


async def test_heartbeat_detects_each_new_cookie_once_and_after_source_recovery(cookie_file, network, monkeypatch):
    from app.services.zjw import source_gate
    from app.tasks.celery_app import celery_app
    import app.tasks.zjw_cookie_tasks as tasks

    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    dispatched = []
    monkeypatch.setattr(tasks.check_zjw_cookie_session_task, "delay", lambda *, source: dispatched.append(source))
    timer = _FakeTimer()
    source_gate.pause()
    _send_zjw_worker_ready(_WorkerSender(celery_app, timer), monkeypatch)
    _, heartbeat = timer.calls[0]
    heartbeat()
    assert dispatched == ["startup"]
    assert source_gate.resume()
    heartbeat()
    heartbeat()
    assert dispatched == ["startup", "update"]
    network.reply()
    await cookie_session.run_background_check(OWNER, source="update")
    heartbeat()
    assert cookie_session.get_cookie_session(OWNER).maintenance.health == "healthy"
    assert dispatched == ["startup", "update"]
    newer = cookie_file.stat().st_mtime_ns + 1_000_000_000
    os.utime(cookie_file, ns=(newer, newer))
    heartbeat()
    heartbeat()
    assert dispatched == ["startup", "update", "update"]
    assert len(network.requests) == 1
    network.reply()
    await cookie_session.run_background_check(OWNER, source="update")
    await cookie_session.run_background_check(OWNER, source="update")
    assert len(network.requests) == 2
    assert [h["source"] for h in _journal(cookie_file)["history"]] == ["update", "update"]


def test_worker_ready_skips_startup_and_timer_when_disabled_unconfigured_or_foreign(
    monkeypatch, cookie_file,
):
    from app.tasks.celery_app import celery_app
    import app.tasks.zjw_cookie_tasks as tasks

    dispatched = []
    monkeypatch.setattr(
        tasks.check_zjw_cookie_session_task,
        "delay",
        lambda *args, **kwargs: dispatched.append(kwargs.get("source", args[0] if args else None)),
    )
    timer = _FakeTimer()
    worker = _WorkerSender(app=celery_app, timer=timer)

    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", False)
    _send_zjw_worker_ready(worker, monkeypatch)
    assert dispatched == []
    assert timer.calls == []

    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    monkeypatch.setattr(settings, "ZJW_COOKIE_OWNER_ID", "not-a-uuid")
    _send_zjw_worker_ready(worker, monkeypatch)
    assert dispatched == []
    assert timer.calls == []

    monkeypatch.setattr(settings, "ZJW_COOKIE_OWNER_ID", str(OWNER))
    _send_zjw_worker_ready(_WorkerSender(app=object(), timer=timer), monkeypatch)
    assert dispatched == []
    assert timer.calls == []


def test_cookie_task_forwards_its_source_to_background_check(monkeypatch, cookie_file):
    import app.tasks.zjw_cookie_tasks as tasks

    calls = []

    async def fake_background_check(owner, *, source):
        calls.append((owner, source))

    monkeypatch.setattr(tasks, "run_background_check", fake_background_check)
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)

    tasks.check_zjw_cookie_session_task.run(source="startup")
    tasks.check_zjw_cookie_session_task.run(source="wake")
    tasks.check_zjw_cookie_session_task.run()
    tasks.check_zjw_cookie_session_task.run(source="update")
    assert calls == [(OWNER, "startup"), (OWNER, "wake"), (OWNER, "scheduled"), (OWNER, "update")]

    calls.clear()
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", False)
    tasks.check_zjw_cookie_session_task.run(source="wake")
    assert calls == []


async def test_background_policy_skip_is_recorded_as_a_skipped_run(
    cookie_file, network, monkeypatch,
):
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    network.reply(status=401)
    await cookie_session.run_background_check(OWNER, source="scheduled")
    assert _journal(cookie_file)["history"][0]["outcome"] == "expired"

    journal = _journal(cookie_file)
    journal["last_background_at"] = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    _maintenance(cookie_file).write_text(json.dumps(journal), encoding="utf-8")
    before = datetime.now(UTC)

    await cookie_session.run_background_check(OWNER, source="scheduled")
    view = cookie_session.get_cookie_session(OWNER)
    assert len(network.requests) == 1
    assert view.maintenance.health == "healthy"
    assert view.maintenance.last_background_at >= before
    latest = view.maintenance.history[0]
    assert (latest.action, latest.source, latest.outcome) == ("check", "scheduled", "skipped")
    assert latest.reason == "根据上次结果暂停检测，未发起在线请求。"


def test_repeated_skips_do_not_keep_old_background_check_healthy(cookie_file, monkeypatch):
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    now = datetime.now(UTC)
    history = [
        _event(now - timedelta(minutes=i), source="scheduled", outcome="skipped")
        for i in range(3)
    ]
    history.append(_event(now - timedelta(hours=4), source="scheduled"))
    _write_journal(cookie_file, last_background_at=now, history=history)
    assert cookie_session.get_cookie_session(OWNER).maintenance.health == "overdue"
    history[0] = _event(now, source="scheduled", outcome="valid")
    _write_journal(cookie_file, last_background_at=now, history=history)
    assert cookie_session.get_cookie_session(OWNER).maintenance.health == "healthy"


async def test_background_failure_marks_error_health_and_hides_details(
    cookie_file, network, monkeypatch,
):
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    cookie_file.chmod(0o644)
    await cookie_session.run_background_check(OWNER, source="startup")
    assert not network.requests
    view = cookie_session.get_cookie_session(OWNER)
    assert view.maintenance.health == "error"
    latest = view.maintenance.history[0]
    assert (latest.action, latest.source, latest.outcome) == ("check", "startup", "failed")
    assert latest.reason == "登录态文件不可用，未能完成操作。"
    journal = _journal(cookie_file)
    assert journal["background_error"] is True
    # 只在错误原因字段断言未回显权限细节，避免把时间戳里的 "644" 误判为泄漏。
    assert journal["history"][0]["reason"] == "登录态文件不可用，未能完成操作。"
    assert "644" not in journal["history"][0]["reason"]
    assert ORIGINAL not in _maintenance(cookie_file).read_text(encoding="utf-8")


async def test_background_renewal_only_happens_for_scheduled_source(
    cookie_file, network, monkeypatch,
):
    cookie_file.write_text(json.dumps({"cookies": [{
        "domain": "zujuan.xkw.com",
        "path": "/",
        "name": "user_token",
        "value": ORIGINAL,
        "expires": time.time() + 1800,
        "secure": True,
    }]}), encoding="utf-8")
    cookie_file.chmod(0o600)
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_RENEW_ENABLED", True)
    calls = []

    async def fake_renew(user_id, *, force, source="manual"):
        calls.append((user_id, force, source))
        return cookie_session.get_cookie_session(user_id)

    monkeypatch.setattr(cookie_session, "renew_cookie_session", fake_renew)

    for source in ("startup", "wake"):
        if source == "wake":
            journal = _journal(cookie_file)
            journal["last_background_at"] = (
                datetime.now(UTC) - timedelta(minutes=5)
            ).isoformat()
            _maintenance(cookie_file).write_text(json.dumps(journal), encoding="utf-8")
        network.reply()
        await cookie_session.run_background_check(OWNER, source=source)
        assert calls == []
        assert cookie_session.get_cookie_session(OWNER).maintenance.history[0].source == source

    journal = _journal(cookie_file)
    journal["last_background_at"] = (datetime.now(UTC) - timedelta(minutes=5)).isoformat()
    _maintenance(cookie_file).write_text(json.dumps(journal), encoding="utf-8")
    network.reply()
    await cookie_session.run_background_check(OWNER, source="scheduled")
    assert calls == [(OWNER, False, "scheduled")]


async def test_background_check_is_inert_when_disabled_or_not_owner(
    cookie_file, network, monkeypatch,
):
    await cookie_session.run_background_check(OWNER, source="startup")
    assert not network.requests
    assert not _maintenance(cookie_file).exists()

    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    await cookie_session.run_background_check(OTHER_ADMIN, source="startup")
    assert not network.requests
    assert not _maintenance(cookie_file).exists()


def test_maintenance_history_rejects_non_fixed_reason_text(cookie_file, monkeypatch):
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    now = datetime.now(UTC)
    _write_journal(
        cookie_file,
        last_background_at=now,
        history=[_event(now, reason="secret-english-reason")],
    )
    view = cookie_session.get_cookie_session(OWNER)
    assert view.maintenance.health == "error"
    assert view.maintenance.history == []
    assert "secret-english-reason" not in view.model_dump_json()


async def test_settings_projection_exposes_maintenance_read_only_to_owner_admin(
    cookie_file, network, monkeypatch,
):
    from app.main import app

    monkeypatch.setattr(settings, "AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)
    monkeypatch.setattr(settings, "JWT_SECRET", "cookie-session-test-signing-key-" * 3)
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)

    network.reply()
    await cookie_session.run_background_check(OWNER, source="startup")
    before = _maintenance(cookie_file).read_bytes()

    def bearer(user_id, role):
        return {"Authorization": f"Bearer {create_jwt_token(str(user_id), role)}"}

    base = "/api/v1/settings/zjw-session"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test",
    ) as client:
        assert (await client.get(base)).status_code == 401
        assert (await client.get(base, headers=bearer(OWNER, "user"))).status_code == 403
        other = await client.get(base, headers=bearer(OTHER_ADMIN, "admin"))
        assert other.status_code == 200
        assert other.json()["maintenance"] is None
        assert other.json()["auth_expires_at"] is None

        owner = await client.get(base, headers=bearer(OWNER, "admin"))
        assert owner.status_code == 200
        assert owner.headers["cache-control"] == "no-store"
        body = owner.json()
        assert body["maintenance"]["health"] == "healthy"
        assert body["maintenance"]["last_background_at"] is not None
        assert body["maintenance"]["history"][0]["action"] == "check"
        assert body["maintenance"]["history"][0]["source"] == "startup"
        assert body["maintenance"]["history"][0]["outcome"] == "valid"
        for path in (base, base + "/maintenance"):
            for method in ("post", "put", "patch", "delete"):
                response = await client.request(method, path, headers=bearer(OWNER, "admin"))
                assert response.status_code in (404, 405)
    assert _maintenance(cookie_file).read_bytes() == before


async def test_scheduled_entry_still_runs_when_background_sources_are_adjacent_or_overlapping(
    cookie_file, network, monkeypatch,
):
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_RENEW_ENABLED", True)
    scheduled_calls = []

    async def fake_scheduled(owner, *, force=False, source="manual"):
        scheduled_calls.append((owner, force, source))
        return cookie_session.get_cookie_session(owner)

    monkeypatch.setattr(
        cookie_session, "check_and_maybe_renew_cookie_session", fake_scheduled,
    )

    def age_background_timestamp():
        journal = _journal(cookie_file)
        journal["last_background_at"] = (
            datetime.now(UTC) - timedelta(minutes=5)
        ).isoformat()
        path = _maintenance(cookie_file)
        path.write_text(json.dumps(journal), encoding="utf-8")
        path.chmod(0o600)

    # 相邻：启动或唤醒刚结束，scheduled 仍进入原定时入口，不按 last_background_at 去重。
    for index, source in enumerate(("startup", "wake"), start=1):
        if index > 1:
            age_background_timestamp()
        network.reply()
        await cookie_session.run_background_check(OWNER, source=source)
        await cookie_session.run_background_check(OWNER, source="scheduled")
        assert scheduled_calls == [(OWNER, False, "scheduled")] * index
        assert len(network.requests) == index

    # 重叠：启动或唤醒正在检测时 scheduled 到达，等其完成后仍进入原定时入口。
    original_send = network.send
    for source in ("startup", "wake"):
        age_background_timestamp()
        started = asyncio.Event()
        release = asyncio.Event()

        async def blocked_send(request, started=started, release=release):
            started.set()
            await release.wait()
            return await original_send(request)

        monkeypatch.setattr(network, "send", blocked_send)
        network.reply()
        running = asyncio.create_task(
            cookie_session.run_background_check(OWNER, source=source),
        )
        await asyncio.wait_for(started.wait(), 2)
        waiting = asyncio.create_task(
            cookie_session.run_background_check(OWNER, source="scheduled"),
        )
        await asyncio.sleep(0)
        assert not waiting.done()
        release.set()
        await asyncio.wait_for(asyncio.gather(running, waiting), 2)
        assert scheduled_calls[-1] == (OWNER, False, "scheduled")

    assert scheduled_calls == [(OWNER, False, "scheduled")] * 4
    assert len(network.requests) == 4


async def test_maintenance_event_is_recorded_after_brief_lock_contention(
    cookie_file, network, monkeypatch,
):
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    lock_path = cookie_file.with_name(cookie_file.name + ".maintenance.json.lock")
    handle = open(lock_path, "wb")
    lock_path.chmod(0o600)
    released = False

    def release_lock(_seconds):
        nonlocal released
        if not released:
            released = True
            fcntl.flock(handle, fcntl.LOCK_UN)

    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        with monkeypatch.context() as patch:
            patch.setattr(cookie_session.time, "sleep", release_lock)
            network.reply()
            await cookie_session.run_background_check(OWNER, source="startup")
        assert released
    finally:
        handle.close()

    view = cookie_session.get_cookie_session(OWNER)
    assert view.status == "valid"
    assert view.maintenance is not None
    assert view.maintenance.health == "healthy"
    assert view.maintenance.last_background_at is not None
    latest = view.maintenance.history[0]
    assert (latest.action, latest.source, latest.outcome) == ("check", "startup", "valid")
    assert _journal(cookie_file)["history"][0]["outcome"] == "valid"
    assert not list(cookie_file.parent.glob(".zjw-*.tmp"))


def test_stale_running_login_repair_records_interrupted_history(cookie_file, monkeypatch):
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    login_file = cookie_file.with_name(cookie_file.name + ".login.json")
    login_file.write_text(json.dumps({
        "status": "running",
        "started_at": datetime.now(UTC).isoformat(),
        "finished_at": None,
        "reason": None,
        "run_id": "stale-run-1",
    }), encoding="utf-8")
    login_file.chmod(0o600)

    view = cookie_session.get_cookie_session(OWNER)
    assert view.interactive_login_status == "failed"
    assert view.interactive_login_reason == "登录窗口进程已中断，请重新点击「打开网页登录」。"
    assert view.maintenance.health == "unknown"
    assert view.maintenance.last_background_at is None
    latest = view.maintenance.history[0]
    assert (latest.action, latest.source, latest.outcome) == ("login", "manual", "failed")
    assert latest.reason == "登录窗口进程已中断，请重新点击「打开网页登录」。"
    assert json.loads(login_file.read_text(encoding="utf-8"))["status"] == "failed"

    # 重复只读查询不会重复追加中断记录。
    assert cookie_session.get_cookie_session(OWNER).interactive_login_status == "failed"
    assert len(_journal(cookie_file)["history"]) == 1


async def test_failed_renew_conflict_still_records_failure_history(cookie_file, network, monkeypatch):
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    network.reply()
    baseline = await cookie_session.check_cookie_session(OWNER, force=True)
    assert baseline.status == "valid"

    def conflicting_renewal(*, cookie_path, credentials_path, profile_dir):
        bumped = cookie_path.stat().st_mtime_ns + 2_000_000_000
        os.utime(cookie_path, ns=(bumped, bumped))
        return RenewalResult(outcome="failed", reason="renew_failed")

    monkeypatch.setattr(cookie_session, "run_zjw_cookie_renewal", conflicting_renewal)

    conflicted = await cookie_session.renew_cookie_session(OWNER, force=True)

    # 写回状态时发现 Cookie 版本已变化：不覆盖新版本，但失败事件仍保留在维护记录里。
    assert conflicted.status == "pending"
    assert conflicted.maintenance is not None
    latest = conflicted.maintenance.history[0]
    assert (latest.action, latest.source, latest.outcome) == ("renew", "manual", "failed")
    assert latest.reason == "自动续登未能完成，请在本机手动登录或稍后重试。"
    assert _journal(cookie_file)["history"][0]["action"] == "renew"
    assert _journal(cookie_file)["history"][0]["outcome"] == "failed"
