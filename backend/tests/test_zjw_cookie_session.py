"""离线覆盖组卷网巡检、管理员接口及 Cookie 文件持久化。"""

import asyncio
from collections import deque
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
import fcntl
import json
import os
import stat
import time
import traceback
from uuid import UUID

import httpx
import pytest

from app.config import Settings, settings
from app.services.zjw import cookie_session, source_gate
from app.services.zjw.cookie_renew import RenewalResult
from app.services.zjw.question_cookie import ZjwCookieError, load_cookie_jar
from app.utils.security import create_jwt_token

OWNER = UUID("00000000-0000-0000-0000-000000000010")
OTHER_ADMIN = UUID("00000000-0000-0000-0000-000000000011")
PROBE_URL = "https://zujuan.xkw.com/zujuan-api/user"
ORIGINAL = "sample-original-value"
RENEWED = "sample-renewed-value"
PROFILE = b'var isvisitor = false, userinfo = {"UserID":42,"Label":"private-profile-sentinel"};'


@pytest.fixture
def cookie_file(tmp_path, monkeypatch):
    path = tmp_path / "private-session.json"
    path.write_text(f"user_token={ORIGINAL}; stale=old", encoding="utf-8")
    path.chmod(0o600)
    monkeypatch.setattr(settings, "ZJW_COOKIE_FILE", str(path))
    monkeypatch.setattr(settings, "ZJW_COOKIE_OWNER_ID", str(OWNER))
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", False)
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_RENEW_ENABLED", False)
    monkeypatch.setattr(settings, "ZJW_CREDENTIALS_FILE", "")
    monkeypatch.setattr(settings, "ZJW_BROWSER_PROFILE_DIR", "")
    monkeypatch.setattr(settings, "ZJW_COOKIE_RENEW_LEAD_MINUTES", 60)
    return path


def _state(cookie_file):
    return cookie_file.with_name(cookie_file.name + ".status.json")


async def _blocked_check_is_skipped_without_http(cookie_file, network, *, force=True):
    """来源受限期间巡检被准入挡下：记 skipped、不改状态与计数、不发 HTTP。"""
    before_state = _state(cookie_file).read_bytes() if _state(cookie_file).exists() else None
    before_requests = len(network.requests)
    blocked = await cookie_session.check_cookie_session(OWNER, force=force)
    recorded = cookie_session.get_cookie_session(OWNER).maintenance.history[0]
    assert (recorded.action, recorded.source, recorded.outcome) == ("check", "manual", "skipped")
    after_state = _state(cookie_file).read_bytes() if _state(cookie_file).exists() else None
    assert after_state == before_state
    assert len(network.requests) == before_requests
    return blocked


class _Body(httpx.AsyncByteStream):
    def __init__(self, *chunks):
        self.chunks = chunks
        self.read = 0

    async def __aiter__(self):
        for chunk in self.chunks:
            self.read += 1
            yield chunk


class _Network:
    def __init__(self, monkeypatch):
        self.address = "93.184.216.34"
        self.dns = []
        self.targets = []
        self.requests = []
        self.responses = deque()
        monkeypatch.setattr(cookie_session, "SystemPublicResolver", lambda: self)
        monkeypatch.setattr(cookie_session, "PinnedAsyncHTTPTransport", self.transport)

    async def resolve(self, host, port):
        self.dns.append((host, port))
        return (self.address,)

    def transport(self, target):
        self.targets.append(target)
        return httpx.MockTransport(self.send)

    async def send(self, request):
        self.requests.append(request)
        assert str(request.url) == PROBE_URL
        assert request.method == "GET"
        assert request.headers["accept"] == "*/*"
        assert request.headers["accept-encoding"] == "identity"
        assert request.headers["accept-language"] == "zh-CN,zh;q=0.9"
        assert request.headers["referer"] == "https://zujuan.xkw.com/"
        assert request.headers["user-agent"] == cookie_session.PROBE_USER_AGENT
        assert self.responses, "No second or redirected request was authorized in this test"
        response = self.responses.popleft()
        if isinstance(response, Exception):
            raise response
        return response

    def reply(self, body=PROFILE, *, status=200, headers=()):
        self.responses.append(httpx.Response(status, headers=headers, stream=_Body(body)))


@pytest.fixture
def network(monkeypatch):
    return _Network(monkeypatch)


async def test_valid_check_rotates_legacy_cookie_and_publishes_only_safe_state(cookie_file, network, caplog):
    previous_inode = cookie_file.stat().st_ino
    network.reply(headers=[
        ("Set-Cookie", f"user_token={RENEWED}; Path=/; Secure; HttpOnly"),
        ("Set-Cookie", "stale=gone; Path=/; Max-Age=0"),
        ("Set-Cookie", "unsafe=parent; Domain=.xkw.com; Path=/"),
        ("Set-Cookie", "unsafe_spaced=parent; Domain = .xkw.com; Path=/"),
        ("Set-Cookie", "unsafe=sibling; Domain=imzujuan.xkw.com; Path=/"),
        ("Set-Cookie", "unsafe=unrelated; Domain=example.test; Path=/"),
        ("Set-Cookie", "bad name=reject; Path=/"),
    ])

    checked = await cookie_session.check_cookie_session(OWNER, force=True)

    assert checked.status == "valid"
    assert checked.checked_at is not None and checked.refreshed_at is not None
    assert checked == cookie_session.get_cookie_session(OWNER)
    assert network.dns == [("zujuan.xkw.com", 443)]
    assert network.targets[0].addresses == (network.address,)
    assert network.requests[0].headers["cookie"] == f"user_token={ORIGINAL}; stale=old"
    assert len(network.requests) == 1
    assert cookie_file.stat().st_ino != previous_inode
    assert stat.S_IMODE(cookie_file.stat().st_mode) == 0o600
    assert stat.S_IMODE(_state(cookie_file).stat().st_mode) == 0o600
    assert stat.S_IMODE(cookie_file.with_name(cookie_file.name + ".lock").stat().st_mode) == 0o600
    assert load_cookie_jar(OWNER).header_for("zujuan.xkw.com") == f"user_token={RENEWED}"
    state_text = _state(cookie_file).read_text()
    state = json.loads(state_text)
    assert set(state) == {
        "status", "checked_at", "authenticated_at", "refreshed_at", "cookie_mtime", "reason",
        "consecutive_failures", "auth_expires_at", "cookie_version",
        "renew_attempted_at", "renew_consecutive_failures", "credentials_mtime",
    }
    assert state["cookie_mtime"] == cookie_file.stat().st_mtime_ns
    assert state["cookie_version"] == list(cookie_session.file_version(cookie_file.stat()))
    assert state["consecutive_failures"] == 0
    assert state["auth_expires_at"] is None
    for sentinel in (ORIGINAL, RENEWED, "private-profile-sentinel", str(cookie_file)):
        assert sentinel not in state_text
        assert sentinel not in checked.model_dump_json()
        assert sentinel not in caplog.text

    mtime = cookie_file.stat().st_mtime_ns
    network.reply(headers=[("Set-Cookie", f"user_token={RENEWED}; Path=/; Secure; HttpOnly")])
    unchanged = await cookie_session.check_cookie_session(OWNER, force=True)
    assert unchanged.refreshed_at == checked.refreshed_at
    assert cookie_file.stat().st_mtime_ns == mtime


async def test_browser_cookie_scope_and_expiry_are_respected(cookie_file, network):
    cookies = [
        ("zujuan.xkw.com", "/", "session", "root", -1),
        ("zujuan.xkw.com", "/zujuan-api/", "session", "specific", -1),
        ("zujuan.xkw.com", "/zujuan", "irrelevant", "other-path", -1),
        ("zujuan.xkw.com", "/", "stale", "past", 0),
        ("imzujuan.xkw.com", "/", "image", "isolated", -1),
    ]
    cookie_file.write_text(json.dumps({
        "cookies": [
            dict(domain=domain, path=path, name=name, value=value, expires=expires, secure=True)
            for domain, path, name, value, expires in cookies
        ],
    }))
    network.reply(headers=[
        ("Set-Cookie", "session=new-specific; Path=/zujuan-api/; Secure"),
        ("Set-Cookie", "scoped=default-path; Secure"),
    ])
    checked = await cookie_session.check_cookie_session(OWNER, force=True)
    assert checked.status == "valid"
    assert network.requests[0].headers["cookie"] == "session=specific; session=root"
    saved = json.loads(cookie_file.read_text())["cookies"]
    values = {(item["domain"], item["path"], item["name"]): item["value"] for item in saved}
    assert values[("zujuan.xkw.com", "/", "session")] == "root"
    assert values[("zujuan.xkw.com", "/zujuan-api/", "session")] == "new-specific"
    assert values[("zujuan.xkw.com", "/zujuan-api", "scoped")] == "default-path"
    assert values[("imzujuan.xkw.com", "/", "image")] == "isolated"
    assert load_cookie_jar(OWNER).header_for("zujuan.xkw.com") == "session=root"
    network.reply()
    assert (await cookie_session.check_cookie_session(OWNER, force=True)).status == "valid"
    assert set(network.requests[-1].headers["cookie"].split("; ")) == {
        "session=root", "session=new-specific", "scoped=default-path",
    }


@pytest.mark.parametrize(("status", "body", "location", "expected"), [
    (302, b"", "https://passport.xkw.com/login?secret=private-redirect-sentinel", "expired"),
    (307, b"", "https://example.test/unexpected", "restricted"),
    (401, b"", None, "expired"),
    (403, b"", None, "restricted"),
    (429, b"", None, "restricted"),
    (200, b"var isvisitor = true, userinfo = {};", None, "expired"),
    (200, "<html><body>请先登录</body></html>".encode(), None, "expired"),
    (200, "<html><body>请输入验证码</body></html>".encode(), None, "restricted"),
    (200, b"<html><script>function check(){document.cookie='x=1'}</script></html>", None, "restricted"),
    (200, b'<html><textarea hidden>acw_sc__v2</textarea></html>', None, "restricted"),
    (200, b"<html><body>Public homepage</body></html>", None, "pending"),
    (200, b'var isvisitor = false, userinfo = {"UserID":0};', None, "pending"),
])
async def test_non_authenticated_responses_never_write_cookies(
    cookie_file, network, status, body, location, expected,
):
    initial = cookie_file.read_bytes()
    initial_mtime = cookie_file.stat().st_mtime_ns
    headers = [("Set-Cookie", f"user_token={RENEWED}; Path=/")]
    if location is not None:
        headers.append(("Location", location))
    network.reply(body, status=status, headers=headers)

    checked = await cookie_session.check_cookie_session(OWNER, force=True)

    assert checked.status == expected
    assert checked.reason
    assert "private-redirect-sentinel" not in checked.reason
    assert checked.refreshed_at is None
    assert cookie_file.read_bytes() == initial
    assert cookie_file.stat().st_mtime_ns == initial_mtime
    assert len(network.requests) == 1


@pytest.mark.parametrize(("body", "expected"), [
    ("<body><p>请先登录！</p></body>", ("expired", "login_required")),
    ("<body>请输入验证码。</body>", ("restricted", "captcha_required")),
    ("<body>例题中出现了「请输入验证码」</body>", ("pending", "unconfirmed")),
    ("<body>这不是登录提示，请先登录只是示例。</body>", ("pending", "unconfirmed")),
    ("<body><p>登录成功</p></body>", ("pending", "unconfirmed")),
    ("<body><script>function check(){return true}</script></body>", ("pending", "unconfirmed")),
])
def test_probe_html_only_recognizes_standalone_prompts(body, expected):
    assert cookie_session._classify_probe_html(body) == expected


@pytest.mark.parametrize("failed_status", [401, 403])
async def test_beat_pauses_failed_version_manual_runs_and_changed_mtime_resumes(
    cookie_file, network, failed_status,
):
    network.reply(status=failed_status)
    failed = await cookie_session.check_cookie_session(OWNER, force=False)
    paused = await cookie_session.check_cookie_session(OWNER, force=False)
    assert paused.model_dump(exclude={"maintenance"}) == failed.model_dump(exclude={"maintenance"})
    assert paused.maintenance.history[0].action == "check"
    assert paused.maintenance.history[0].source == "manual"
    assert paused.maintenance.history[0].outcome == "skipped"
    assert paused.maintenance.history[1:] == failed.maintenance.history
    assert len(network.requests) == 1
    # 只有 403 这类来源受限答复才全局暂停来源；401 判为登录过期，不暂停。
    restricted_source = failed_status == 403
    assert source_gate.status().reason == ("restricted" if restricted_source else None)

    if restricted_source:
        # 受限已全局停止来源：强制巡检同样被准入挡下，记 skipped 且不推进计数、不发 HTTP。
        blocked = await _blocked_check_is_skipped_without_http(cookie_file, network, force=True)
        assert blocked.status == failed.status
        assert blocked.model_dump(exclude={"maintenance"}) == failed.model_dump(exclude={"maintenance"})
        assert json.loads(_state(cookie_file).read_text())["consecutive_failures"] == 1
        # 人工确认来源恢复后原序列继续：强制巡检累计第 2 次失败。
        assert source_gate.resume()

    network.reply(status=failed_status)
    forced = await cookie_session.check_cookie_session(OWNER, force=True)
    assert forced.status == failed.status
    assert json.loads(_state(cookie_file).read_text())["consecutive_failures"] == 2
    assert len(network.requests) == 2
    assert source_gate.status().reason == ("restricted" if restricted_source else None)

    changed = cookie_file.stat().st_mtime_ns + 2_000_000_000
    os.utime(cookie_file, ns=(changed, changed))
    assert cookie_session.get_cookie_session(OWNER).status == "pending"
    if restricted_source:
        assert source_gate.resume()
    network.reply()
    resumed = await cookie_session.check_cookie_session(OWNER, force=False)
    assert resumed.status == "valid"
    assert json.loads(_state(cookie_file).read_text())["consecutive_failures"] == 0
    assert len(network.requests) == 3


async def test_probe_rejects_non_public_dns_before_opening_transport(cookie_file, network):
    network.address = "127.0.0.1"
    checked = await cookie_session.check_cookie_session(OWNER, force=True)
    assert checked.status == "pending"
    assert checked.reason
    assert network.dns == [("zujuan.xkw.com", 443)]
    assert not network.targets
    assert not network.requests


@pytest.mark.parametrize("headers", [
    (),
    (("Content-Length", str(1024 * 1024)),),
    (("Content-Encoding", "gzip"),),
])
async def test_oversized_or_encoded_body_never_reaches_login_parser(cookie_file, network, headers):
    stream = _Body(PROFILE, b" " * (256 * 1024), b"should not be read")
    network.responses.append(httpx.Response(200, headers=headers, stream=stream))
    before = cookie_file.read_bytes()
    checked = await cookie_session.check_cookie_session(OWNER, force=True)
    assert checked.status == "pending"
    assert checked.reason
    assert stream.read < len(stream.chunks)
    assert cookie_file.read_bytes() == before


async def test_transport_failure_does_not_expose_remote_error(cookie_file, network, caplog):
    hidden = "test-only-remote-secret"
    network.responses.append(httpx.ReadTimeout(hidden))
    checked = await cookie_session.check_cookie_session(OWNER, force=True)
    assert checked.status == "pending"
    assert checked.reason
    assert hidden not in checked.model_dump_json()
    assert hidden not in _state(cookie_file).read_text()
    assert hidden not in caplog.text


@pytest.mark.parametrize("unsafe_entry", ["cookie-symlink", "cookie-mode", "status-symlink", "lock-symlink"])
async def test_unsafe_local_entries_do_not_trigger_network_or_mutate_referent(cookie_file, network, unsafe_entry):
    referent = cookie_file.with_name("original.json")
    referent.write_bytes(cookie_file.read_bytes())
    referent.chmod(0o600)
    before = referent.read_bytes()
    if unsafe_entry == "cookie-symlink":
        cookie_file.unlink()
        cookie_file.symlink_to(referent)
    elif unsafe_entry == "cookie-mode":
        cookie_file.chmod(0o644)
    elif unsafe_entry == "status-symlink":
        _state(cookie_file).symlink_to(referent)
    else:
        cookie_file.with_name(cookie_file.name + ".lock").symlink_to(referent)

    checked = await cookie_session.check_cookie_session(OWNER, force=True)

    assert checked.status == "pending"
    assert checked.reason and str(cookie_file) not in checked.reason
    assert not network.requests
    assert not network.dns
    assert referent.read_bytes() == before


async def test_missing_file_never_exposes_the_local_path(cookie_file, network):
    cookie_file.unlink()
    with pytest.raises(ZjwCookieError) as raised:
        load_cookie_jar(OWNER)
    assert str(cookie_file) not in "".join(traceback.format_exception(raised.value))

    for result in (
        cookie_session.get_cookie_session(OWNER),
        await cookie_session.check_cookie_session(OWNER, force=True),
    ):
        assert result.configured is True
        assert result.status == "pending"
        assert result.cookie_updated_at is None
        assert result.reason and str(cookie_file) not in result.reason
    assert not network.dns


async def test_flock_blocks_an_overlapping_check_without_waiting(cookie_file, network):
    lock_file = cookie_file.with_name(cookie_file.name + ".lock")
    lock_file.touch(mode=0o600)
    with lock_file.open("rb+") as descriptor:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = await asyncio.wait_for(cookie_session.check_cookie_session(OWNER, force=True), timeout=1)
        assert result.status == "pending"
        assert "正在" in result.reason
        assert not network.requests
        assert not _state(cookie_file).exists()

    network.reply()
    assert (await cookie_session.check_cookie_session(OWNER, force=True)).status == "valid"


async def test_file_replaced_during_probe_is_not_overwritten(cookie_file, network):
    class _ReplacingBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            manual = cookie_file.with_name("manual-refresh.json")
            manual.write_text("user_token=manual-value")
            manual.chmod(0o600)
            manual.replace(cookie_file)
            yield PROFILE

    network.responses.append(httpx.Response(
        200,
        headers=[("Set-Cookie", f"user_token={RENEWED}; Path=/")],
        stream=_ReplacingBody(),
    ))
    result = await cookie_session.check_cookie_session(OWNER, force=True)
    assert result.status == "pending"
    assert cookie_file.read_text() == "user_token=manual-value"
    assert not _state(cookie_file).exists()


async def test_settings_endpoints_enforce_admin_and_owner_and_do_not_cache_or_leak(
    cookie_file, network, monkeypatch,
):
    from app.main import app

    monkeypatch.setattr(settings, "AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)
    monkeypatch.setattr(settings, "JWT_SECRET", "cookie-session-test-signing-key-" * 3)

    def bearer(user_id, role):
        return {"Authorization": f"Bearer {create_jwt_token(str(user_id), role)}"}

    base = "/api/v1/settings/zjw-session"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        for method, path in [("GET", base), ("POST", base + "/check")]:
            assert (await client.request(method, path)).status_code == 401
            response = await client.request(method, path, headers=bearer(OWNER, "user"))
            assert response.status_code == 403
            response = await client.request(method, path, headers=bearer(OTHER_ADMIN, "admin"))
            assert response.status_code in (200, 403)
            if response.status_code == 200:
                assert response.json()["owner_matches"] is False
                assert response.json()["cookie_updated_at"] is None
        assert not network.requests
        assert not _state(cookie_file).exists()

        headers = bearer(OWNER, "admin")
        response = await client.get(base, headers=headers)
        assert response.json()["status"] == "pending"
        assert not network.requests
        network.reply(headers=[("Set-Cookie", f"user_token={RENEWED}; Path=/")])
        response = await client.post(base + "/check", headers=headers)
        snapshot = await client.get(base, headers=headers)
        for result in (response, snapshot):
            assert result.status_code == 200
            assert result.headers["cache-control"] == "no-store"
            assert set(result.json()) == {
                "configured", "owner_matches", "status", "reason", "checked_at", "refreshed_at",
                "cookie_updated_at", "login_command",
                "auto_check_enabled", "auto_renew_enabled", "credentials_configured",
                "renew_attempted_at",
                "interactive_login_status", "interactive_login_reason",
                "interactive_login_started_at", "interactive_login_finished_at",
                "auth_expires_at", "maintenance",
            }
            assert result.json()["configured"] is True
            assert result.json()["owner_matches"] is True
            assert result.json()["status"] == "valid"
            assert result.json()["auto_check_enabled"] is False
            assert result.json()["auto_renew_enabled"] is False
            assert result.json()["credentials_configured"] is False
            assert result.json()["renew_attempted_at"] is None
            assert result.json()["interactive_login_status"] == "idle"
            assert result.json()["interactive_login_reason"] is None
            assert result.json()["interactive_login_started_at"] is None
            assert result.json()["interactive_login_finished_at"] is None
            assert result.json()["login_command"] == "node scripts/zjw/login-cookie.mjs"
            for hidden in (ORIGINAL, RENEWED, "private-profile-sentinel", str(cookie_file)):
                assert hidden not in result.text
        assert response.json() == snapshot.json()
        assert len(network.requests) == 1


def test_registered_beat_task_obeys_owner_and_disabled_configuration(monkeypatch, network, cookie_file):
    from app.tasks.celery_app import build_beat_schedule, celery_app
    from app.tasks.zjw_cookie_tasks import check_zjw_cookie_session_task

    name = check_zjw_cookie_session_task.name
    assert "app.tasks.zjw_cookie_tasks" in celery_app.conf.include
    assert check_zjw_cookie_session_task.ignore_result is True
    assert Settings.model_fields["ZJW_COOKIE_AUTO_CHECK_ENABLED"].default is False
    assert Settings.model_fields["ZJW_COOKIE_AUTO_RENEW_ENABLED"].default is False
    disabled_schedule = build_beat_schedule(zjw_cookie_auto_check_enabled=False)
    assert all(item["task"] != name for item in disabled_schedule.values())

    monkeypatch.setattr(settings, "ZJW_COOKIE_OWNER_ID", str(OWNER))
    check_zjw_cookie_session_task.run()
    assert not network.requests
    assert not _state(cookie_file).exists()

    enabled_schedule = build_beat_schedule(zjw_cookie_auto_check_enabled=True)
    entry = next(item for item in enabled_schedule.values() if item["task"] == name)
    assert entry["schedule"].minute == {17}
    assert entry["schedule"].hour == set(range(0, 24, 2))

    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    monkeypatch.setattr(settings, "ZJW_COOKIE_OWNER_ID", "not-a-uuid")
    check_zjw_cookie_session_task.run()
    assert not network.requests
    assert not _state(cookie_file).exists()
    monkeypatch.setattr(settings, "ZJW_COOKIE_OWNER_ID", str(OWNER))
    network.reply(status=403)
    check_zjw_cookie_session_task.run()
    check_zjw_cookie_session_task.run()
    assert len(network.requests) == 1
    assert json.loads(_state(cookie_file).read_text())["status"] == "restricted"


async def test_transient_restricted_retries_after_cooldown_and_caps_at_three_attempts(
    cookie_file, network,
):
    network.reply(status=403)
    first = await cookie_session.check_cookie_session(OWNER, force=False)
    assert first.status == "restricted"
    assert len(network.requests) == 1

    # 冷却期内重复定时触发不重复请求组卷网。
    paused = await cookie_session.check_cookie_session(OWNER, force=False)
    assert paused.model_dump(exclude={"maintenance"}) == first.model_dump(exclude={"maintenance"})
    assert paused.maintenance.history[0].outcome == "skipped"
    assert paused.maintenance.history[1:] == first.maintenance.history
    assert len(network.requests) == 1

    # 冷却期结束后自动重探；仍受限时累计到第 3 次后熔断。
    # 来源受限已全局停止：冷却到期的定时巡检也先被挡成 skipped 不消耗请求，人工恢复后才真正重探。
    for attempt in (2, 3):
        state = json.loads(_state(cookie_file).read_text())
        state["checked_at"] = (datetime.now(UTC) - timedelta(minutes=95)).isoformat()
        _state(cookie_file).write_text(json.dumps(state))
        blocked = await _blocked_check_is_skipped_without_http(cookie_file, network, force=False)
        assert blocked.status == "restricted"
        assert source_gate.resume()
        network.reply(status=429)
        retried = await cookie_session.check_cookie_session(OWNER, force=False)
        assert retried.status == "restricted"
        assert len(network.requests) == attempt

    state = json.loads(_state(cookie_file).read_text())
    assert state["consecutive_failures"] == 3
    state["checked_at"] = (datetime.now(UTC) - timedelta(hours=3)).isoformat()
    _state(cookie_file).write_text(json.dumps(state))
    paused = await cookie_session.check_cookie_session(OWNER, force=False)
    assert paused.status == "restricted"
    assert len(network.requests) == 3

    # 人工验证码需本机操作，第 1 次即暂停定时重试；而瞬时受限在冷却后通过定时巡检即可自愈。
    assert source_gate.resume()
    network.reply("<html><body>请输入验证码</body></html>".encode(), status=200)
    captcha = await cookie_session.check_cookie_session(OWNER, force=True)
    assert captcha.status == "restricted"
    assert len(network.requests) == 4
    state = json.loads(_state(cookie_file).read_text())
    state["checked_at"] = (datetime.now(UTC) - timedelta(hours=3)).isoformat()
    state["consecutive_failures"] = 1
    _state(cookie_file).write_text(json.dumps(state))
    assert source_gate.resume()
    assert (await cookie_session.check_cookie_session(OWNER, force=False)).status == "restricted"
    assert len(network.requests) == 4

    network.reply(status=429)
    await cookie_session.check_cookie_session(OWNER, force=True)
    state = json.loads(_state(cookie_file).read_text())
    state["checked_at"] = (datetime.now(UTC) - timedelta(minutes=95)).isoformat()
    state["consecutive_failures"] = 1
    _state(cookie_file).write_text(json.dumps(state))
    network.reply()
    assert source_gate.resume()
    recovered = await cookie_session.check_cookie_session(OWNER, force=False)
    assert recovered.status == "valid"
    assert json.loads(_state(cookie_file).read_text())["consecutive_failures"] == 0
    assert len(network.requests) == 6


@pytest.mark.parametrize("source", ["manual", "login", "renew", "scheduled", "startup", "wake"])
async def test_retry_after_skips_probe_before_dns_http_and_state_write(cookie_file, network, source):
    source_gate.pause("300")
    network.reply()

    blocked = await cookie_session.check_cookie_session(OWNER, force=True, source=source)

    assert blocked.maintenance.history[0].action == "check"
    assert blocked.maintenance.history[0].source == source
    assert blocked.maintenance.history[0].outcome == "skipped"
    # 暂停期间不解析目标、不发 HTTP，也不落盘任何巡检状态。
    assert not network.dns
    assert not network.requests
    assert not _state(cookie_file).exists()


async def test_retry_after_prevents_browser_launch_and_releases_locks(cookie_file, monkeypatch):
    from app.utils.errors import BusinessError, ErrorCode

    def no_browser(*args, **kwargs):
        pytest.fail("等待期内不得启动浏览器")

    monkeypatch.setattr(cookie_session, "run_zjw_cookie_renewal", no_browser)
    monkeypatch.setattr(cookie_session, "start_zjw_interactive_login_process", no_browser)
    source_gate.pause("180")
    for force in (True, False):
        result = await cookie_session.renew_cookie_session(OWNER, force=force)
        assert result.maintenance.history[0].outcome == "skipped"
        assert result.status == "pending"
        assert "等待" in result.reason
    with pytest.raises(BusinessError) as err:
        await cookie_session.start_interactive_login(OWNER)
    assert err.value.code == ErrorCode.RESOURCE_IN_USE
    assert not _state(cookie_file).exists()
    with cookie_session._open_directory(cookie_file) as directory:
        for lock in (cookie_file.name + ".renew.lock", cookie_session._login_lock_name(cookie_file.name)):
            assert not cookie_session._is_named_lock_held(directory, lock)


@pytest.mark.parametrize("already_paused", [True, False])
async def test_pause_while_probe_waits_for_a_slot_is_skipped_without_http_or_state_change(
    cookie_file, network, already_paused,
):
    holding = asyncio.Event()
    release = asyncio.Event()
    admitted: list[str] = []

    async def hold(kind):
        async with source_gate.request_slot(kind):
            admitted.append(kind)
            if len(admitted) == 6:
                holding.set()
            await release.wait()

    holders = [
        asyncio.create_task(hold(kind))
        for kind in ("image", "image", "image", "image", "json", "json")
    ]
    check = None
    try:
        await asyncio.wait_for(holding.wait(), timeout=20)
        if already_paused:
            source_gate.pause()
        network.reply()
        check = asyncio.create_task(cookie_session.check_cookie_session(OWNER, force=True))
        # 探测已越过暂停早退检查并解析出目标，此刻排在占满的 6 个在途名额之后。
        deadline = time.monotonic() + 10
        while not network.dns and time.monotonic() < deadline:
            await asyncio.sleep(0.01)
        assert network.dns == [("zujuan.xkw.com", 443)]
        assert not network.requests

        source_gate.pause()
        blocked = await asyncio.wait_for(check, timeout=10)
        assert blocked.maintenance.history[0].outcome == "skipped"
        assert not network.requests
        assert not _state(cookie_file).exists()
    finally:
        if check is not None and not check.done():
            check.cancel()
            await asyncio.gather(check, return_exceptions=True)
        release.set()
        await asyncio.gather(*holders)

async def test_expired_required_user_token_marks_session_expired_even_if_probe_returns_200(
    cookie_file, network,
):
    now = time.time()
    cookie_file.write_text(json.dumps({
        "cookies": [
            {
                "domain": "zujuan.xkw.com",
                "path": "/",
                "name": "user_token",
                "value": ORIGINAL,
                "expires": now - 60,
                "secure": False,
            },
            {
                "domain": "zujuan.xkw.com",
                "path": "/",
                "name": "zujuan-core",
                "value": "core-token",
                "expires": now + 3600,
                "secure": True,
            },
        ],
    }))
    initial = cookie_file.read_bytes()
    network.reply(headers=[("Set-Cookie", "zujuan-core=core-renewed; Path=/; Max-Age=43200; Secure")])

    checked = await cookie_session.check_cookie_session(OWNER, force=True)

    assert checked.status == "expired"
    assert checked.reason == "组卷网登录态已失效，请在本机重新登录。"
    assert checked.refreshed_at is None
    assert cookie_file.read_bytes() == initial


async def test_projection_turns_valid_to_pending_when_local_auth_expiry_passes(
    cookie_file, network,
):
    now = time.time()
    cookie_file.write_text(json.dumps({
        "cookies": [
            {
                "domain": "zujuan.xkw.com",
                "path": "/",
                "name": "user_token",
                "value": ORIGINAL,
                "expires": now + 86400,
                "secure": False,
            },
            {
                "domain": "zujuan.xkw.com",
                "path": "/",
                "name": "zujuan-core",
                "value": "core-token",
                "expires": now + 3600,
                "secure": True,
            },
        ],
    }))
    network.reply()
    checked = await cookie_session.check_cookie_session(OWNER, force=True)
    assert checked.status == "valid"

    state = json.loads(_state(cookie_file).read_text())
    assert state["auth_expires_at"] is not None
    state["auth_expires_at"] = (datetime.now(UTC) - timedelta(seconds=10)).isoformat()
    _state(cookie_file).write_text(json.dumps(state))

    projected = cookie_session.get_cookie_session(OWNER)
    assert projected.status == "pending"
    assert projected.reason and "预计有效期" in projected.reason


async def test_replaced_cookie_file_clears_stale_refreshed_at_when_no_set_cookie_returned(
    cookie_file, network,
):
    network.reply(headers=[("Set-Cookie", f"user_token={RENEWED}; Path=/; Secure")])
    first = await cookie_session.check_cookie_session(OWNER, force=True)
    assert first.refreshed_at is not None

    cookie_file.write_text(f"user_token={ORIGINAL}-new", encoding="utf-8")
    changed = cookie_file.stat().st_mtime_ns + 2_000_000_000
    os.utime(cookie_file, ns=(changed, changed))
    network.reply()
    second = await cookie_session.check_cookie_session(OWNER, force=True)
    assert second.status == "valid"
    assert second.refreshed_at is None


async def test_auto_renew_triggers_within_lead_window_and_skips_when_not_expiring_soon(
    cookie_file, network, monkeypatch,
):
    now = time.time()
    cookie_file.write_text(
        json.dumps({
            "cookies": [{
                "domain": "zujuan.xkw.com",
                "path": "/",
                "name": "user_token",
                "value": ORIGINAL,
                "expires": now + 1800,
                "secure": True,
            }],
        }),
        encoding="utf-8",
    )
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_RENEW_ENABLED", True)
    monkeypatch.setattr(settings, "ZJW_COOKIE_RENEW_LEAD_MINUTES", 60)

    calls = 0

    def fake_renew(*, cookie_path, credentials_path, profile_dir):
        nonlocal calls
        calls += 1
        cookie_path.write_text(
            json.dumps({
                "cookies": [{
                    "domain": "zujuan.xkw.com",
                    "path": "/",
                    "name": "user_token",
                    "value": RENEWED,
                    "expires": time.time() + 86400,
                    "secure": True,
                }],
            }),
            encoding="utf-8",
        )
        cookie_path.chmod(0o600)
        bumped = cookie_path.stat().st_mtime_ns + 2_000_000_000
        os.utime(cookie_path, ns=(bumped, bumped))
        return RenewalResult(outcome="renewed_from_profile")

    monkeypatch.setattr(cookie_session, "run_zjw_cookie_renewal", fake_renew)

    # 30 分钟内过期 <= 60 分钟提前窗口 -> 自动续登。
    network.reply()
    network.reply()
    first = await cookie_session.check_and_maybe_renew_cookie_session(OWNER, force=False)
    assert calls == 1
    assert first.status == "valid"
    assert [(event.action, event.source, event.outcome)
            for event in first.maintenance.history[:3]] == [
        ("renew", "manual", "valid"),
        ("check", "renew", "valid"),
        ("check", "manual", "valid"),
    ]
    assert first.maintenance.history[0].reason is None

    # 新 Cookie 有效期 24 小时 > 60 分钟窗口 -> 再次检查不重复续登。
    network.reply()
    second = await cookie_session.check_and_maybe_renew_cookie_session(OWNER, force=False)
    assert calls == 1
    assert second.status == "valid"
    assert (second.maintenance.history[0].action, second.maintenance.history[0].source,
            second.maintenance.history[0].outcome) == ("check", "manual", "valid")
    assert len(second.maintenance.history) == 4


async def test_restricted_session_never_triggers_auto_renew(cookie_file, network, monkeypatch):
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_RENEW_ENABLED", True)
    called = False

    def fail_if_called(**kwargs):
        nonlocal called
        called = True
        return RenewalResult(outcome="failed", reason="renew_failed")

    monkeypatch.setattr(cookie_session, "run_zjw_cookie_renewal", fail_if_called)

    for status, body in (
        (403, b""),
        (429, b""),
        (200, "<html><body>请输入验证码</body></html>".encode()),
    ):
        network.reply(body, status=status)
        res = await cookie_session.check_and_maybe_renew_cookie_session(OWNER, force=True)
        assert res.status == "restricted"
        # 来源受限已全局暂停：人工确认来源恢复后，下一轮才真的发出探测并按新答复分类。
        assert source_gate.status().reason == "restricted"
        assert source_gate.resume()
    assert called is False
    assert len(network.requests) == 3


async def test_paused_source_keeps_persisted_expiring_and_elapsed_history_without_renewal(
    cookie_file, network, monkeypatch,
):
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_RENEW_ENABLED", True)
    monkeypatch.setattr(settings, "ZJW_COOKIE_RENEW_LEAD_MINUTES", 60)
    calls = []

    def fake_renew(*, cookie_path, credentials_path, profile_dir):
        calls.append(cookie_path)
        cookie_path.write_text(
            json.dumps({
                "cookies": [{
                    "domain": "zujuan.xkw.com",
                    "path": "/",
                    "name": "user_token",
                    "value": RENEWED,
                    "expires": time.time() + 86400,
                    "secure": True,
                }],
            }),
            encoding="utf-8",
        )
        cookie_path.chmod(0o600)
        bumped = cookie_path.stat().st_mtime_ns + 2_000_000_000
        os.utime(cookie_path, ns=(bumped, bumped))
        return RenewalResult(outcome="renewed_from_profile")

    monkeypatch.setattr(cookie_session, "run_zjw_cookie_renewal", fake_renew)

    cookie_file.write_text(
        json.dumps({
            "cookies": [{
                "domain": "zujuan.xkw.com",
                "path": "/",
                "name": "user_token",
                "value": ORIGINAL,
                "expires": time.time() + 1800,
                "secure": True,
            }],
        }),
        encoding="utf-8",
    )
    cookie_file.chmod(0o600)
    bumped = cookie_file.stat().st_mtime_ns + 2_000_000_000
    os.utime(cookie_file, ns=(bumped, bumped))

    # 先落一份“历史有效且在提前窗口内”的巡检状态。
    network.reply()
    seeded = await cookie_session.check_cookie_session(OWNER, force=True)
    assert seeded.status == "valid"
    assert seeded.auth_expires_at is not None
    state = json.loads(_state(cookie_file).read_text())
    assert state["status"] == "valid"

    # 暂停来源：历史临期状态不再续登，不发 HTTP，也不改写落盘状态。
    network.requests.clear()
    source_gate.pause("300")
    before = _state(cookie_file).read_bytes()
    blocked = await cookie_session.check_and_maybe_renew_cookie_session(OWNER, force=True)
    assert calls == []
    assert not network.requests
    assert blocked.status == "pending"
    assert blocked.maintenance.history[0].outcome == "skipped"
    assert _state(cookie_file).read_bytes() == before

    # 历史落盘的有效期已过：投影判为 pending，暂停期间同样不续登。
    state["auth_expires_at"] = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    _state(cookie_file).write_text(json.dumps(state))
    elapsed = await cookie_session.check_and_maybe_renew_cookie_session(OWNER, force=True)
    assert calls == []
    assert not network.requests
    assert elapsed.status == "pending"
    assert elapsed.maintenance.history[0].outcome == "skipped"
    assert source_gate.status().reason == "restricted"

    # 恢复来源并把历史有效期放回临期区间：同一路径仍按原策略续登一次。
    monkeypatch.setattr(source_gate, "_now", lambda: time.time() + 310)
    assert source_gate.resume()
    state["auth_expires_at"] = (datetime.now(UTC) + timedelta(minutes=30)).isoformat()
    _state(cookie_file).write_text(json.dumps(state))
    network.reply()
    network.reply()
    renewed = await cookie_session.check_and_maybe_renew_cookie_session(OWNER, force=True)
    assert calls == [cookie_file]
    assert renewed.status == "valid"

async def test_paused_source_blocks_auto_renew_for_expiring_and_expired_cookie(
    cookie_file, network, monkeypatch,
):
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_RENEW_ENABLED", True)
    monkeypatch.setattr(settings, "ZJW_COOKIE_RENEW_LEAD_MINUTES", 60)
    calls = []

    def fake_renew(*, cookie_path, credentials_path, profile_dir):
        calls.append(cookie_path)
        cookie_path.write_text(
            json.dumps({
                "cookies": [{
                    "domain": "zujuan.xkw.com",
                    "path": "/",
                    "name": "user_token",
                    "value": RENEWED,
                    "expires": time.time() + 86400,
                    "secure": True,
                }],
            }),
            encoding="utf-8",
        )
        cookie_path.chmod(0o600)
        bumped = cookie_path.stat().st_mtime_ns + 2_000_000_000
        os.utime(cookie_path, ns=(bumped, bumped))
        return RenewalResult(outcome="renewed_from_profile")

    monkeypatch.setattr(cookie_session, "run_zjw_cookie_renewal", fake_renew)

    def write_cookie(expires):
        cookie_file.write_text(
            json.dumps({
                "cookies": [{
                    "domain": "zujuan.xkw.com",
                    "path": "/",
                    "name": "user_token",
                    "value": ORIGINAL,
                    "expires": expires,
                    "secure": True,
                }],
            }),
            encoding="utf-8",
        )
        cookie_file.chmod(0o600)
        bumped = cookie_file.stat().st_mtime_ns + 2_000_000_000
        os.utime(cookie_file, ns=(bumped, bumped))

    # 临期（30 分钟后过期，落在 60 分钟提前窗口内）：暂停期间不探测、不续登。
    write_cookie(time.time() + 1800)
    source_gate.pause("300")
    blocked = await cookie_session.check_and_maybe_renew_cookie_session(OWNER, force=True)
    assert calls == []
    assert not network.requests
    assert blocked.maintenance.history[0].outcome == "skipped"
    assert source_gate.status().reason == "restricted"
    monkeypatch.setattr(source_gate, "_now", lambda: time.time() + 310)
    assert source_gate.resume()

    # 已过期登录态：暂停期间同样不续登。
    write_cookie(time.time() - 60)
    source_gate.pause("300")
    blocked = await cookie_session.check_and_maybe_renew_cookie_session(OWNER, force=True)
    assert calls == []
    assert not network.requests
    assert blocked.maintenance.history[0].outcome == "skipped"
    monkeypatch.setattr(source_gate, "_now", lambda: time.time() + 620)
    assert source_gate.resume()

    # 恢复后同一已过期状态仍按原策略触发一次续登，证明上面的“不续登”来自暂停拦截。
    network.reply()
    recovered = await cookie_session.check_and_maybe_renew_cookie_session(OWNER, force=True)
    assert calls == [cookie_file]
    assert recovered.status == "valid"
    assert load_cookie_jar(OWNER).header_for("zujuan.xkw.com") == f"user_token={RENEWED}"

async def test_captcha_or_invalid_credentials_fence_scheduled_retries(
    cookie_file, network, monkeypatch, tmp_path,
):
    cred_file = tmp_path / "cred.json"
    cred_file.write_text(json.dumps({"username": "u", "password": "bad"}), encoding="utf-8")
    cred_file.chmod(0o600)
    monkeypatch.setattr(settings, "ZJW_CREDENTIALS_FILE", str(cred_file))
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_RENEW_ENABLED", True)

    outcomes = deque([
        RenewalResult(outcome="manual_required", reason="captcha_required"),
    ])
    calls = 0

    def fake_renew(**kwargs):
        nonlocal calls
        calls += 1
        return outcomes.popleft()

    monkeypatch.setattr(cookie_session, "run_zjw_cookie_renewal", fake_renew)

    # 1) 续登遇极验 -> 立即置为 restricted/captcha_required，后续定时直接跳过。
    res = await cookie_session.renew_cookie_session(OWNER, force=False)
    assert res.status == "restricted"
    assert "人工" in (res.reason or "")
    assert calls == 1
    assert res.maintenance.history[0].action == "renew"
    assert res.maintenance.history[0].source == "manual"
    assert res.maintenance.history[0].outcome == "restricted"
    assert res.maintenance.history[0].reason == "组卷网要求人工完成验证。"
    res_again = await cookie_session.check_and_maybe_renew_cookie_session(OWNER, force=False)
    assert res_again.status == "restricted"
    assert calls == 1
    assert res_again.maintenance.history[0].outcome == "skipped"
    assert not source_gate.restricted()
    forced = await cookie_session.renew_cookie_session(OWNER, force=True)
    assert calls == 1
    assert forced.status == "restricted"
    assert forced.maintenance.history[0].outcome == "skipped"
    assert "人工" in forced.reason

    # 2) 手动更新 Cookie 改变 mtime 后，若失效且账号密码错误 -> 暂停定时续登直到凭据 mtime 变更。
    changed = cookie_file.stat().st_mtime_ns + 2_000_000_000
    os.utime(cookie_file, ns=(changed, changed))
    network.reply(status=401)
    outcomes.append(RenewalResult(outcome="failed", reason="credentials_invalid"))
    bad_cred_res = await cookie_session.check_and_maybe_renew_cookie_session(OWNER, force=False)
    assert bad_cred_res.status == "expired"
    assert "账号或密码" in (bad_cred_res.reason or "")
    assert calls == 2
    assert bad_cred_res.maintenance.history[0].action == "renew"
    assert bad_cred_res.maintenance.history[0].outcome == "failed"
    assert "账号或密码" in (bad_cred_res.maintenance.history[0].reason or "")

    # 凭据未修改前，再次定时触发被拦截不调用脚本。
    await cookie_session.check_and_maybe_renew_cookie_session(OWNER, force=False)
    assert calls == 2

    # 更新凭据 mtime 后，重新允许自动续登；若连续普通失败 renew_failed 则遵守 6 小时冷却和 2 次熔断。
    new_cred_mtime = cred_file.stat().st_mtime_ns + 2_000_000_000
    os.utime(cred_file, ns=(new_cred_mtime, new_cred_mtime))
    outcomes.append(RenewalResult(outcome="failed", reason="renew_failed"))
    await cookie_session.check_and_maybe_renew_cookie_session(OWNER, force=False)
    assert calls == 3

    # 冷却期内不重试。
    await cookie_session.check_and_maybe_renew_cookie_session(OWNER, force=False)
    assert calls == 3

    # 越过 6 小时冷却后可第 2 次重试，第 2 次失败后达到上限 2 次熔断。
    state = json.loads(_state(cookie_file).read_text())
    state["renew_attempted_at"] = (datetime.now(UTC) - timedelta(hours=7)).isoformat()
    _state(cookie_file).write_text(json.dumps(state))
    outcomes.append(RenewalResult(outcome="failed", reason="renew_failed"))
    await cookie_session.check_and_maybe_renew_cookie_session(OWNER, force=False)
    assert calls == 4

    state = json.loads(_state(cookie_file).read_text())
    assert state["renew_consecutive_failures"] == 2
    state["renew_attempted_at"] = (datetime.now(UTC) - timedelta(hours=8)).isoformat()
    _state(cookie_file).write_text(json.dumps(state))
    await cookie_session.check_and_maybe_renew_cookie_session(OWNER, force=False)
    assert calls == 4


async def test_renew_lock_blocks_overlapping_renewal_without_waiting(cookie_file, monkeypatch):
    called = False

    def fail_if_called(**kwargs):
        nonlocal called
        called = True
        return RenewalResult(outcome="failed", reason="renew_failed")

    monkeypatch.setattr(cookie_session, "run_zjw_cookie_renewal", fail_if_called)
    lock_file = cookie_file.with_name(cookie_file.name + ".renew.lock")
    lock_file.touch(mode=0o600)
    with lock_file.open("rb+") as descriptor:
        fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        result = await asyncio.wait_for(
            cookie_session.renew_cookie_session(OWNER, force=True),
            timeout=1,
        )
    assert called is False
    assert "自动续登" in (result.reason or "")


async def test_renew_endpoint_enforces_owner_and_sanitizes_output(
    cookie_file, network, monkeypatch, tmp_path,
):
    from app.main import app

    secret_user = "hidden-zjw-account"
    secret_pass = "hidden-zjw-password"
    cred_file = tmp_path / "cred-secret.json"
    cred_file.write_text(
        json.dumps({"username": secret_user, "password": secret_pass}),
        encoding="utf-8",
    )
    cred_file.chmod(0o600)
    monkeypatch.setattr(settings, "ZJW_CREDENTIALS_FILE", str(cred_file))
    monkeypatch.setattr(settings, "AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)
    monkeypatch.setattr(settings, "JWT_SECRET", "cookie-session-test-signing-key-" * 3)

    called = 0

    def fake_renew(*, cookie_path, credentials_path, profile_dir):
        nonlocal called
        called += 1
        cookie_path.write_text(f"user_token={RENEWED}", encoding="utf-8")
        cookie_path.chmod(0o600)
        bumped = cookie_path.stat().st_mtime_ns + 2_000_000_000
        os.utime(cookie_path, ns=(bumped, bumped))
        return RenewalResult(outcome="renewed_by_password")

    monkeypatch.setattr(cookie_session, "run_zjw_cookie_renewal", fake_renew)

    def bearer(user_id, role):
        return {"Authorization": f"Bearer {create_jwt_token(str(user_id), role)}"}

    base = "/api/v1/settings/zjw-session"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        assert (await client.post(base + "/renew")).status_code == 401
        assert (await client.post(base + "/renew", headers=bearer(OWNER, "user"))).status_code == 403
        other_resp = await client.post(base + "/renew", headers=bearer(OTHER_ADMIN, "admin"))
        assert other_resp.status_code == 200
        assert other_resp.json()["owner_matches"] is False
        assert other_resp.json()["credentials_configured"] is False
        assert called == 0

        network.reply()
        owner_resp = await client.post(base + "/renew", headers=bearer(OWNER, "admin"))
        assert owner_resp.status_code == 200
        assert owner_resp.headers["cache-control"] == "no-store"
        body = owner_resp.json()
        assert body["status"] == "valid"
        assert body["credentials_configured"] is True
        assert body["renew_attempted_at"] is not None
        assert called == 1
        for hidden in (secret_user, secret_pass, RENEWED, str(cred_file), str(cookie_file)):
            assert hidden not in owner_resp.text


def test_credentials_status_and_renewal_runner_security(tmp_path, monkeypatch):
    from app.services.zjw import cookie_renew

    cred_file = tmp_path / "cred.json"
    cred_file.write_text(json.dumps({"username": "u", "password": "p"}), encoding="utf-8")
    cred_file.chmod(0o600)
    monkeypatch.setattr(settings, "ZJW_CREDENTIALS_FILE", str(cred_file))
    ok, mtime, resolved = cookie_renew.credentials_status()
    assert ok is True and isinstance(mtime, int) and resolved == cred_file

    cred_file.chmod(0o644)
    assert cookie_renew.credentials_status() == (False, None, None)
    cred_file.chmod(0o600)

    linked = tmp_path / "linked-cred.json"
    linked.symlink_to(cred_file)
    monkeypatch.setattr(settings, "ZJW_CREDENTIALS_FILE", str(linked))
    assert cookie_renew.credentials_status() == (False, None, None)

    monkeypatch.setenv("JWT_SECRET", "super-secret-jwt-should-not-leak")
    env = cookie_renew._minimal_subprocess_env()
    assert "JWT_SECRET" not in env
    assert cookie_renew._parse_renewal_stdout(
        '{"outcome": "manual_required", "reason": "captcha_required"}',
    ) == cookie_renew.RenewalResult(outcome="manual_required", reason="captcha_required")
    assert cookie_renew._parse_renewal_stdout("not-json") == cookie_renew.RenewalResult(
        outcome="failed", reason="renew_failed",
    )


@pytest.mark.offline_e2e
async def test_interactive_login_lifecycle_auth_and_single_flight(
    cookie_file, network, monkeypatch,
):
    import shutil
    import subprocess
    import threading
    from app.main import app
    from app.services.zjw.cookie_renew import InteractiveLoginResult

    monkeypatch.setattr(settings, "AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)
    monkeypatch.setattr(settings, "JWT_SECRET", "cookie-session-test-signing-key-" * 3)
    monkeypatch.setattr(settings, "BROWSER_AUTH_ORIGIN", "http://127.0.0.1:3000")
    monkeypatch.setattr(settings, "BROWSER_AUTH_ALLOW_LOCAL_HTTP", True)
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_RENEW_ENABLED", True)

    # 先制造一个带有 captcha_required 熔断标记的失效状态，验证网页登录成功后会自动清除。
    network.reply("<html><body>请输入验证码</body></html>".encode(), status=200)
    restricted = await cookie_session.check_cookie_session(OWNER, force=True)
    assert restricted.status == "restricted"
    # 验证码受限已全局暂停来源；人工确认来源恢复（本用例模拟的操作员动作）后，
    # 网页登录成功后的强制复核才能发出探测并收敛为 valid。
    assert source_gate.status().reason == "restricted"
    assert source_gate.resume()

    class _FakeProc:
        def __init__(self, pid):
            self.pid = pid

        def poll(self):
            return 0

    spawned = []
    release = threading.Event()
    next_result = InteractiveLoginResult(outcome="authenticated", reason=None)

    def fake_start(*, cookie_path, profile_dir):
        proc = _FakeProc(999_001)
        spawned.append((cookie_path, profile_dir, proc))
        return proc

    def fake_wait(proc, *, profile_dir=None, on_frame=None):
        assert proc.pid == 999_001
        release.wait(timeout=5)
        if next_result.outcome == "authenticated":
            cookie_file.write_text(
                json.dumps({
                    "cookies": [{
                        "domain": "zujuan.xkw.com",
                        "path": "/",
                        "name": "user_token",
                        "value": RENEWED,
                        "expires": time.time() + 7200,
                        "secure": True,
                    }],
                }),
                encoding="utf-8",
            )
            cookie_file.chmod(0o600)
            bumped = cookie_file.stat().st_mtime_ns + 2_000_000_000
            os.utime(cookie_file, ns=(bumped, bumped))
        return next_result

    monkeypatch.setattr(cookie_session, "start_zjw_interactive_login_process", fake_start)
    monkeypatch.setattr(cookie_session, "wait_zjw_interactive_login_process", fake_wait)
    monkeypatch.setattr(
        cookie_session,
        "terminate_zjw_interactive_login_process",
        lambda proc, *, profile_dir=None: None,
    )

    def bearer(user_id, role):
        return {"Authorization": f"Bearer {create_jwt_token(str(user_id), role)}"}

    base = "/api/v1/settings/zjw-session"
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 12345)),
            base_url="http://127.0.0.1:8000",
        ) as client:
            assert (await client.post(base + "/login")).status_code == 401
            assert (await client.post(base + "/login", headers=bearer(OWNER, "user"))).status_code == 403
            other = await client.post(base + "/login", headers=bearer(OTHER_ADMIN, "admin"))
            assert other.status_code == 403
            assert other.headers["cache-control"] == "no-store"

            # 非回环来源或伪造 Origin 必须被拒绝。
            bad_origin = await client.post(
                base + "/login",
                headers={**bearer(OWNER, "admin"), "Origin": "https://evil.example", "X-CSRF-Request": "1"},
            )
            assert bad_origin.status_code == 403
            assert not spawned

            # 首次拉起立即返回 202，不阻塞等待用户登录。
            started = await asyncio.wait_for(
                client.post(base + "/login", headers=bearer(OWNER, "admin")),
                timeout=2,
            )
            assert started.status_code == 202
            assert started.headers["cache-control"] == "no-store"
            assert started.json()["interactive_login_status"] == "running"
            assert len(spawned) == 1

            # 运行中重复触发保持单飞，不启动第二个浏览器；同时 Beat/手动续登也会被互斥拦截。
            duplicate = await client.post(base + "/login", headers=bearer(OWNER, "admin"))
            assert duplicate.status_code == 202
            assert duplicate.json()["interactive_login_status"] == "running"
            assert len(spawned) == 1

            renew_blocked = await cookie_session.renew_cookie_session(OWNER, force=True)
            assert "网页登录" in (renew_blocked.reason or "")

            # 放行完成登录后，自动写入 Cookie、触发 force=True 复核、清除受限标记并收敛为 valid。
            network.reply()
            release.set()
            for _ in range(40):
                snapshot = (await client.get(base, headers=bearer(OWNER, "admin"))).json()
                if snapshot["interactive_login_status"] != "running":
                    break
                await asyncio.sleep(0.05)
            assert snapshot["interactive_login_status"] == "succeeded"
            assert snapshot["status"] == "valid"
            assert snapshot["reason"] is None
            assert load_cookie_jar(OWNER).header_for("zujuan.xkw.com") == f"user_token={RENEWED}"
            state = json.loads(_state(cookie_file).read_text())
            assert state["consecutive_failures"] == 0
            assert state["reason"] is None
            assert state["renew_consecutive_failures"] == 0
            history = snapshot["maintenance"]["history"]
            assert [(entry["action"], entry["source"], entry["outcome"])
                    for entry in history[:3]] == [
                ("login", "manual", "valid"),
                ("check", "login", "valid"),
                ("check", "manual", "restricted"),
            ]
            assert history[0]["reason"] is None
            assert history[1]["reason"] is None
            assert history[2]["reason"]

            # 窗口被关闭 / 超时场景应清晰反馈原因并解锁。
            for outcome, reason, expected_status in (
                ("cancelled", "window_closed", "cancelled"),
                ("timeout", "login_timeout", "timeout"),
            ):
                release.clear()
                next_result = InteractiveLoginResult(outcome=outcome, reason=reason)
                resp = await client.post(base + "/login", headers=bearer(OWNER, "admin"))
                assert resp.status_code == 202
                release.set()
                for _ in range(40):
                    polled = (await client.get(base, headers=bearer(OWNER, "admin"))).json()
                    if polled["interactive_login_status"] != "running":
                        break
                    await asyncio.sleep(0.05)
                assert polled["interactive_login_status"] == expected_status
                assert polled["interactive_login_reason"]
                assert (polled["maintenance"]["history"][0]["action"],
                        polled["maintenance"]["history"][0]["source"],
                        polled["maintenance"]["history"][0]["outcome"]) == (
                            "login", "manual", expected_status,
                        )
                assert polled["maintenance"]["history"][0]["reason"]
    finally:
        release.set()
        await cookie_session.shutdown_interactive_logins()

    # 校验远程 IP 拦截与无登录态进程组超时清理。
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("192.0.2.55", 12345)),
        base_url="http://127.0.0.1:8000",
    ) as remote_client:
        remote_resp = await remote_client.post(base + "/login", headers=bearer(OWNER, "admin"))
        assert remote_resp.status_code == 403

    from app.services.zjw import cookie_renew
    python_bin = shutil.which("python3") or "python3"
    proc = subprocess.Popen(
        [python_bin, "-c", "import time; time.sleep(30)"],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    timed_out = cookie_renew.wait_zjw_interactive_login_process(proc, timeout_seconds=0.1)
    assert timed_out == InteractiveLoginResult(outcome="timeout", reason="login_timeout")
    assert proc.poll() is not None


@pytest.mark.offline_e2e
async def test_credentials_endpoints_enforce_security_atomicity_and_node_interop(
    cookie_file, network, monkeypatch, tmp_path, caplog,
):
    import shutil
    import subprocess
    from app.main import app

    cred_file = tmp_path / "private" / "zjw-credentials.json"
    profile_dir = tmp_path / "profile"
    monkeypatch.setattr(settings, "ZJW_CREDENTIALS_FILE", str(cred_file))
    monkeypatch.setattr(settings, "ZJW_BROWSER_PROFILE_DIR", str(profile_dir))
    monkeypatch.setattr(settings, "AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)
    monkeypatch.setattr(settings, "JWT_SECRET", "cookie-session-test-signing-key-" * 3)
    monkeypatch.setattr(settings, "BROWSER_AUTH_ORIGIN", "http://127.0.0.1:3000")
    monkeypatch.setattr(settings, "BROWSER_AUTH_ALLOW_LOCAL_HTTP", True)

    secret_user = "teacher-account-sentinel"
    secret_pass = "Teacher!Secret#2026"
    secret_pass_v2 = "Updated!Secret#2026"

    def bearer(user_id, role):
        return {"Authorization": f"Bearer {create_jwt_token(str(user_id), role)}"}

    base = "/api/v1/settings/zjw-session/credentials"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 12345)),
        base_url="http://127.0.0.1:8000",
    ) as client:
        # 未认证、普通用户、非归属管理员、远程 IP、非法 Origin / CSRF 一律拒绝。
        for method in ("PUT", "DELETE"):
            assert (await client.request(method, base)).status_code == 401
            assert (await client.request(method, base, headers=bearer(OWNER, "user"))).status_code == 403
            assert (await client.request(method, base, headers=bearer(OTHER_ADMIN, "admin"))).status_code == 403
            bad_origin = await client.request(
                method,
                base,
                headers={**bearer(OWNER, "admin"), "Origin": "https://evil.example", "X-CSRF-Request": "1"},
            )
            assert bad_origin.status_code == 403
            missing_csrf = await client.request(
                method,
                base,
                headers={**bearer(OWNER, "admin"), "Origin": "http://127.0.0.1:3000"},
            )
            assert missing_csrf.status_code == 403
        assert not cred_file.exists()

        # 严格校验失败（空值、控制字符、额外字段、非字符串、超长、畸形 JSON）且绝不回显输入。
        for bad_payload in (
            {"username": "   ", "password": secret_pass},
            {"username": secret_user, "password": "   "},
            {"username": f"{secret_user}\n", "password": secret_pass},
            {"username": secret_user, "password": f"{secret_pass}\x00"},
            {"username": secret_user, "password": secret_pass, "extra": "nope"},
            {"username": 12345, "password": secret_pass},
            {"username": secret_user, "password": "x" * 1025},
        ):
            bad_resp = await client.put(base, headers=bearer(OWNER, "admin"), json=bad_payload)
            assert bad_resp.status_code == 422
            assert bad_resp.headers["cache-control"] == "no-store"
            assert secret_user not in bad_resp.text
            assert secret_pass not in bad_resp.text

        malformed = await client.put(
            base,
            headers={**bearer(OWNER, "admin"), "Content-Type": "application/json"},
            content=f'{{"username": "{secret_user}", "password": "{secret_pass}"'.encode(),
        )
        assert malformed.status_code == 422
        assert malformed.headers["cache-control"] == "no-store"
        assert secret_user not in malformed.text
        assert secret_pass not in malformed.text

        # 安全写入 0600 凭据文件（不返回明文、不入日志）。
        saved = await client.put(
            base,
            headers=bearer(OWNER, "admin"),
            json={"username": f" {secret_user} ", "password": secret_pass},
        )
        assert saved.status_code == 200
        assert saved.headers["cache-control"] == "no-store"
        assert saved.json()["credentials_configured"] is True
        assert secret_user not in saved.text
        assert secret_pass not in saved.text
        assert secret_user not in caplog.text
        assert secret_pass not in caplog.text
        assert stat.S_IMODE(cred_file.stat().st_mode) == 0o600

        # 验证与 Python credentials_status 和 Node session-files.mjs 完全互通。
        from app.services.zjw.cookie_renew import credentials_status
        cred_ok, first_mtime, resolved = credentials_status()
        assert cred_ok is True and isinstance(first_mtime, int) and resolved == cred_file
        node_bin = shutil.which("node")
        if node_bin:
            node_out = subprocess.run(
                [
                    node_bin,
                    "--input-type=module",
                    "-e",
                    (
                        "import { readCredentialsFile } from './scripts/zjw/session-files.mjs';"
                        f"console.log(JSON.stringify(readCredentialsFile({json.dumps(str(cred_file))})));"
                    ),
                ],
                cwd=str(cookie_session._backend_relative_path("..")),
                capture_output=True,
                text=True,
                check=True,
            )
            assert json.loads(node_out.stdout) == {"username": secret_user, "password": secret_pass}

        # 模拟凭据失效暂停后，通过网页端更新凭据可恢复自动续登；清除凭据后恢复跳过保护。
        monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_RENEW_ENABLED", True)
        outcomes = deque([
            RenewalResult(outcome="failed", reason="credentials_invalid"),
            RenewalResult(outcome="renewed_by_password"),
        ])
        renew_calls = 0

        def fake_renew(*, cookie_path, credentials_path, profile_dir):
            nonlocal renew_calls
            renew_calls += 1
            out = outcomes.popleft()
            if out.outcome == "renewed_by_password":
                cookie_path.write_text(f"user_token={RENEWED}", encoding="utf-8")
                cookie_path.chmod(0o600)
                bumped = cookie_path.stat().st_mtime_ns + 2_000_000_000
                os.utime(cookie_path, ns=(bumped, bumped))
            return out

        monkeypatch.setattr(cookie_session, "run_zjw_cookie_renewal", fake_renew)
        network.reply(status=401)
        failed_res = await cookie_session.check_and_maybe_renew_cookie_session(OWNER, force=False)
        assert failed_res.status == "expired"
        assert renew_calls == 1

        # 未修改凭据前自动巡检跳过续登。
        await cookie_session.check_and_maybe_renew_cookie_session(OWNER, force=False)
        assert renew_calls == 1

        # 先验证清除凭据会把原因收敛为 credentials_unconfigured 并更新配置状态。
        cleared_mid = await client.delete(base, headers=bearer(OWNER, "admin"))
        assert cleared_mid.status_code == 200
        assert cleared_mid.json()["credentials_configured"] is False
        assert "未配置本机组卷网账号凭据" in (cleared_mid.json()["reason"] or "")
        assert not cred_file.exists()
        await cookie_session.check_and_maybe_renew_cookie_session(OWNER, force=False)
        assert renew_calls == 1

        # 重新通过接口录入新密码 -> mtime 更新 -> 自动续登恢复执行。
        updated = await client.put(
            base,
            headers=bearer(OWNER, "admin"),
            json={"username": secret_user, "password": secret_pass_v2},
        )
        assert updated.status_code == 200
        assert updated.json()["credentials_configured"] is True
        network.reply()
        recovered = await cookie_session.check_and_maybe_renew_cookie_session(OWNER, force=False)
        assert renew_calls == 2
        assert recovered.status == "valid"

        # 再次清除并验证幂等性；符号链接路径拒绝覆盖和删除。
        deleted = await client.delete(base, headers=bearer(OWNER, "admin"))
        assert deleted.status_code == 200
        assert deleted.json()["credentials_configured"] is False
        deleted_again = await client.delete(base, headers=bearer(OWNER, "admin"))
        assert deleted_again.status_code == 200
        assert deleted_again.json()["credentials_configured"] is False

        victim = tmp_path / "victim.json"
        victim.write_text("do-not-touch", encoding="utf-8")
        victim.chmod(0o600)
        cred_file.symlink_to(victim)
        sym_put = await client.put(
            base,
            headers=bearer(OWNER, "admin"),
            json={"username": secret_user, "password": secret_pass},
        )
        assert sym_put.status_code == 503
        sym_del = await client.delete(base, headers=bearer(OWNER, "admin"))
        assert sym_del.status_code == 503
        assert victim.read_text(encoding="utf-8") == "do-not-touch"


@pytest.mark.offline_e2e
async def test_interactive_login_conflicts_with_renew_lock_and_recovers_stale_running(
    cookie_file, monkeypatch,
):
    from app.main import app

    monkeypatch.setattr(settings, "AUTH_BYPASS_FOR_TEST", "1")
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "1")
    monkeypatch.setattr(settings, "ZJW_COOKIE_OWNER_ID", "00000000-0000-0000-0000-000000000001")
    monkeypatch.setattr(settings, "BROWSER_AUTH_ORIGIN", "http://127.0.0.1:3000")
    monkeypatch.setattr(settings, "BROWSER_AUTH_ALLOW_LOCAL_HTTP", True)

    base = "/api/v1/settings/zjw-session"
    lock_file = cookie_file.with_name(cookie_file.name + ".renew.lock")
    lock_file.touch(mode=0o600)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 12345)),
        base_url="http://127.0.0.1:8000",
    ) as client:
        # 即便 AUTH_BYPASS_FOR_TEST=1，未带同源 Origin 与 X-CSRF-Request 也必须被拦截。
        bypass_no_csrf = await client.post(base + "/login")
        assert bypass_no_csrf.status_code == 403

        csrf_headers = {"Origin": "http://127.0.0.1:3000", "X-CSRF-Request": "1"}
        # 自动续登持有 .renew.lock 时，打开网页登录应返回 409 RESOURCE_IN_USE 而不是并发弹窗。
        with lock_file.open("rb+") as descriptor:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            conflict = await client.post(base + "/login", headers=csrf_headers)
            assert conflict.status_code == 409
            assert conflict.headers["cache-control"] == "no-store"

        # 模拟进程意外退出后遗留的 running 状态，GET 应识别锁已释放并恢复为 failed。
        login_file = cookie_file.with_name(cookie_file.name + ".login.json")
        login_file.write_text(
            json.dumps({
                "status": "running",
                "started_at": datetime.now(UTC).isoformat(),
                "finished_at": None,
                "reason": None,
            }),
            encoding="utf-8",
        )
        login_file.chmod(0o600)
        stale_view = await client.get(base)
        assert stale_view.status_code == 200
        assert stale_view.json()["interactive_login_status"] == "failed"
        assert "中断" in (stale_view.json()["interactive_login_reason"] or "")


@pytest.mark.offline_e2e
async def test_codex_backend_fixes_locks_cleanup_validation_and_paths(
    cookie_file, network, monkeypatch, tmp_path,
):
    import shutil
    import subprocess
    import threading
    import uuid
    from app.main import app
    from app.services.zjw import cookie_renew
    from app.services.zjw.cookie_renew import InteractiveLoginResult, RenewalResult
    from app.services.zjw.question_cookie import load_cookie_jar

    monkeypatch.setattr(settings, "AUTH_BYPASS_FOR_TEST", "1")
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "1")
    monkeypatch.setattr(settings, "ZJW_COOKIE_OWNER_ID", "00000000-0000-0000-0000-000000000001")
    monkeypatch.setattr(settings, "BROWSER_AUTH_ORIGIN", "http://127.0.0.1:3000")
    monkeypatch.setattr(settings, "BROWSER_AUTH_ALLOW_LOCAL_HTTP", True)

    cred_file = tmp_path / "private" / "zjw-credentials.json"
    monkeypatch.setattr(settings, "ZJW_CREDENTIALS_FILE", str(cred_file))

    # P1-1: .renew.lock 被占用时，遗留的 running .login.json（无 .login.lock）仍能被识别为中断并安全修复落盘。
    renew_lock = cookie_file.with_name(cookie_file.name + ".renew.lock")
    login_file = cookie_file.with_name(cookie_file.name + ".login.json")
    renew_lock.touch(mode=0o600)
    login_file.write_text(
        json.dumps({
            "status": "running",
            "started_at": datetime.now(UTC).isoformat(),
            "finished_at": None,
            "reason": None,
            "run_id": "stale-run-1",
        }),
        encoding="utf-8",
    )
    login_file.chmod(0o600)

    base = "/api/v1/settings/zjw-session"
    csrf_headers = {"Origin": "http://127.0.0.1:3000", "X-CSRF-Request": "1"}
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 12345)),
        base_url="http://127.0.0.1:8000",
    ) as client:
        with renew_lock.open("rb+") as descriptor:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            repaired_view = await client.get(base)
            assert repaired_view.status_code == 200
            assert repaired_view.json()["interactive_login_status"] == "failed"
            assert "中断" in (repaired_view.json()["interactive_login_reason"] or "")
            assert json.loads(login_file.read_text(encoding="utf-8"))["status"] == "failed"

            conflict = await client.post(base + "/login", headers=csrf_headers)
            assert conflict.status_code == 409

        # P1-7: 422 校验错误不得回显未知 extra 键名与输入值。
        secret_field = "secret_extra_key_name"
        secret_value = "secret_extra_value_99"
        bad_extra = await client.put(
            base + "/credentials",
            headers=csrf_headers,
            json={"username": "teacher", "password": "pw", secret_field: secret_value},
        )
        assert bad_extra.status_code == 422
        assert secret_field not in bad_extra.text
        assert secret_value not in bad_extra.text
        assert bad_extra.json()["detail"][0]["loc"] == ["body"]

        # P2-3: 4096 字节紧凑 JSON 边界与 Node 读取互通。
        prefix_len = len(
            (
                json.dumps({"username": "u", "password": ""}, ensure_ascii=False, separators=(",", ":"))
                + "\n"
            ).encode("utf-8")
        )
        remaining = 4096 - prefix_len
        boundary_password = ("\U0001f511" * (remaining // 4)) + ("p" * (remaining % 4))
        assert len(boundary_password) <= 1024
        raw_boundary_body = json.dumps(
            {"username": "u", "password": boundary_password},
            ensure_ascii=False,
            separators=(",", ":"),
        ).encode("utf-8")
        boundary_resp = await client.put(
            base + "/credentials",
            headers={**csrf_headers, "Content-Type": "application/json"},
            content=raw_boundary_body,
        )
        assert boundary_resp.status_code == 200
        assert cred_file.stat().st_size == 4096

        # P1-8: 并发清除/更新凭据遇到失败续登时不得覆盖终态或跳过新凭据。
        renew_started = threading.Event()
        renew_release = threading.Event()

        def fake_concurrent_delete(*, cookie_path, credentials_path, profile_dir):
            renew_started.set()
            renew_release.wait(timeout=5)
            return RenewalResult(outcome="failed", reason="credentials_invalid")

        local_owner = uuid.UUID("00000000-0000-0000-0000-000000000001")
        monkeypatch.setattr(cookie_session, "run_zjw_cookie_renewal", fake_concurrent_delete)
        renew_task = asyncio.create_task(cookie_session.renew_cookie_session(local_owner, force=True))
        await asyncio.to_thread(renew_started.wait, 5)
        await client.delete(base + "/credentials", headers=csrf_headers)
        renew_release.set()
        after_delete = await renew_task
        assert after_delete.credentials_configured is False
        assert "失效" not in (after_delete.reason or "")
        conflict_history = json.loads(
            cookie_file.with_name(cookie_file.name + ".maintenance.json").read_text(encoding="utf-8")
        )["history"]
        assert (
            conflict_history[0]["action"], conflict_history[0]["source"], conflict_history[0]["outcome"],
        ) == ("renew", "manual", "failed")
        assert conflict_history[0]["reason"] == "组卷网账号或密码校验失败，请重新核对本机凭据后重试。"

        await client.put(
            base + "/credentials",
            headers=csrf_headers,
            json={"username": "u", "password": "old-password"},
        )
        renew_started.clear()
        renew_release.clear()
        renew_task2 = asyncio.create_task(cookie_session.renew_cookie_session(local_owner, force=True))
        await asyncio.to_thread(renew_started.wait, 5)
        await client.put(
            base + "/credentials",
            headers=csrf_headers,
            json={"username": "u", "password": "new-password-updated"},
        )
        bumped = cred_file.stat().st_mtime_ns + 5_000_000
        os.utime(cred_file, ns=(bumped, bumped))
        renew_release.set()
        after_update = await renew_task2
        assert after_update.credentials_configured is True
        recorded = json.loads(
            cookie_file.with_name(cookie_file.name + ".status.json").read_text(encoding="utf-8")
        )
        assert recorded["credentials_mtime"] != cred_file.stat().st_mtime_ns
        updated_history = json.loads(
            cookie_file.with_name(cookie_file.name + ".maintenance.json").read_text(encoding="utf-8")
        )["history"]
        assert (updated_history[0]["action"], updated_history[0]["outcome"]) == ("renew", "failed")
        assert updated_history[0]["reason"] == "组卷网账号或密码校验失败，请重新核对本机凭据后重试。"
        assert sum(item["action"] == "renew" for item in updated_history) == 2

    # P1-2: 真实独立进程组浏览器存根按精确 argv profile_dir 清理，不误伤前缀或含空格相邻目录进程。
    assert cookie_renew._argv_matches_profile_dir(
        ["chromium", "--user-data-dir=/tmp/profile", "--flag"], ("/tmp/profile",),
    ) is True
    assert cookie_renew._argv_matches_profile_dir(
        ["chromium", "--user-data-dir", "/tmp/profile"], ("/tmp/profile",),
    ) is True
    assert cookie_renew._argv_matches_profile_dir(
        ["chromium", "--user-data-dir=/tmp/profile backup", "--flag"], ("/tmp/profile",),
    ) is False
    assert cookie_renew._argv_matches_profile_dir(
        ["chromium", "--user-data-dir", "/tmp/profile backup"], ("/tmp/profile",),
    ) is False
    assert cookie_renew._argv_matches_profile_dir(
        ["chromium", "--user-data-dir=/tmp/profile backup", "--flag"], ("/tmp/profile backup",),
    ) is True

    python_bin = shutil.which("python3") or "python3"
    if shutil.which("ps") is None and os.path.isdir("/proc"):
        # 精简 Linux 容器未预装 procps 时，提供仅基于 /proc 的最小 ps 替身，保持真实进程组匹配与清理断言。
        shim_dir = tmp_path / "shim-bin"
        shim_dir.mkdir(exist_ok=True)
        ps_shim = shim_dir / "ps"
        ps_shim.write_text(
            f"#!{python_bin}\n"
            "import os\n"
            "from pathlib import Path\n"
            "for entry in Path('/proc').iterdir():\n"
            "    if not entry.name.isdigit():\n"
            "        continue\n"
            "    try:\n"
            "        stat_text = (entry / 'stat').read_text(encoding='utf-8', errors='replace')\n"
            "        rest = stat_text[stat_text.rfind(')') + 2:].split()\n"
            "        pgid = int(rest[2])\n"
            "        raw = (entry / 'cmdline').read_bytes()\n"
            "    except (OSError, ValueError, IndexError):\n"
            "        continue\n"
            "    args = ' '.join(p.decode('utf-8', errors='replace') for p in raw.split(b'\\x00') if p)\n"
            "    if args:\n"
            "        print(f'{entry.name} {pgid} {args}')\n",
            encoding="utf-8",
        )
        ps_shim.chmod(0o755)
        monkeypatch.setenv("PATH", f"{shim_dir}{os.pathsep}{os.environ.get('PATH', '')}")
    target_profile = tmp_path / "profile"
    neighbor_profile = tmp_path / "profile2"
    spaced_neighbor_profile = tmp_path / "profile backup"
    target_profile.mkdir()
    neighbor_profile.mkdir()
    spaced_neighbor_profile.mkdir()
    detached_target = subprocess.Popen(
        [python_bin, "-c", "import time; time.sleep(30)", "--chrome-stub", f"--user-data-dir={target_profile}"],
        start_new_session=True,
    )
    detached_neighbor = subprocess.Popen(
        [python_bin, "-c", "import time; time.sleep(30)", "--chrome-stub", f"--user-data-dir={neighbor_profile}"],
        start_new_session=True,
    )
    detached_spaced_neighbor = subprocess.Popen(
        [
            python_bin,
            "-c",
            "import time; time.sleep(30)",
            "--chrome-stub",
            f"--user-data-dir={spaced_neighbor_profile}",
            "--flag",
        ],
        start_new_session=True,
    )
    parent_proc = subprocess.Popen(
        [
            python_bin,
            "-c",
            "import sys, time; sys.stdin.read(); time.sleep(10)",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        start_new_session=True,
    )
    try:
        timed_out = cookie_renew.wait_zjw_interactive_login_process(
            parent_proc,
            profile_dir=target_profile,
            timeout_seconds=0.15,
        )
        assert timed_out == InteractiveLoginResult(outcome="timeout", reason="login_timeout")
        assert parent_proc.poll() is not None
        assert detached_target.wait(timeout=3.0) is not None
        assert detached_neighbor.poll() is None
        assert detached_spaced_neighbor.poll() is None
    finally:
        for proc in (detached_target, detached_neighbor, detached_spaced_neighbor, parent_proc):
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=2.0)

    # P1-4: credentials_path=None 时必须显式传入 --no-credentials。
    captured_cmds: list[list[str]] = []

    class _FakeRenewProc:
        returncode = 0

        def communicate(self, timeout=None):
            return (json.dumps({"outcome": "failed", "reason": "credentials_unconfigured"}), "")

    def fake_popen(cmd, **kwargs):
        captured_cmds.append(list(cmd))
        return _FakeRenewProc()

    monkeypatch.setattr(cookie_renew.subprocess, "Popen", fake_popen)
    res_no_cred = cookie_renew.run_zjw_cookie_renewal(
        cookie_path=cookie_file,
        credentials_path=None,
        profile_dir=target_profile,
    )
    assert res_no_cred == RenewalResult(outcome="failed", reason="credentials_unconfigured")
    assert "--no-credentials" in captured_cmds[-1]
    assert "--credentials-file" not in captured_cmds[-1]

    # P2-4: 工作目录变化时，load_cookie_jar 与 cookie_session 对相对 ZJW_COOKIE_FILE 解析一致。
    rel_name = os.path.relpath(cookie_file, cookie_session._backend_relative_path("."))
    monkeypatch.setattr(settings, "ZJW_COOKIE_FILE", rel_name)
    monkeypatch.chdir(tmp_path)
    jar = load_cookie_jar(local_owner)
    assert "user_token=" in (jar.header_for("zujuan.xkw.com") or "")


@pytest.mark.offline_e2e
async def test_interactive_login_frame_streaming_input_and_cancel(
    cookie_file, monkeypatch, tmp_path, caplog,
):
    import base64
    import io
    import shutil
    import subprocess
    import threading
    from app.main import app
    from app.services.zjw import cookie_renew
    from app.services.zjw.cookie_renew import InteractiveLoginResult

    monkeypatch.setattr(settings, "AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)
    monkeypatch.setattr(settings, "JWT_SECRET", "cookie-session-test-signing-key-" * 3)
    monkeypatch.setattr(settings, "BROWSER_AUTH_ORIGIN", "http://127.0.0.1:3000")
    monkeypatch.setattr(settings, "BROWSER_AUTH_ALLOW_LOCAL_HTTP", True)

    def bearer(user_id, role):
        return {"Authorization": f"Bearer {create_jwt_token(str(user_id), role)}"}

    class _StreamFakeProc:
        def __init__(self, pid):
            self.pid = pid
            self.stdin = io.StringIO()
            self._alive = True

        def poll(self):
            return None if self._alive else 0

    release = threading.Event()
    cancelled = False

    def fake_start(*, cookie_path, profile_dir):
        return _StreamFakeProc(999_123)

    def fake_wait(proc, *, profile_dir=None, on_frame=None):
        if on_frame is not None:
            on_frame(b"\xff\xd8\xff\xe0MOCKJPEG", 1024, 700)
        release.wait(timeout=5)
        if cancelled:
            return InteractiveLoginResult(outcome="cancelled", reason="window_closed")
        return InteractiveLoginResult(outcome="failed", reason="login_failed")

    def fake_terminate(proc, *, profile_dir=None):
        nonlocal cancelled
        cancelled = True
        proc._alive = False
        release.set()

    def fake_send_cmd(proc, command):
        nonlocal cancelled
        line = json.dumps(command, ensure_ascii=False, separators=(",", ":")) + "\n"
        proc.stdin.write(line)
        if command.get("type") == "cancel":
            cancelled = True
            proc._alive = False
            release.set()
        return True

    monkeypatch.setattr(cookie_session, "start_zjw_interactive_login_process", fake_start)
    monkeypatch.setattr(cookie_session, "wait_zjw_interactive_login_process", fake_wait)
    monkeypatch.setattr(cookie_session, "terminate_zjw_interactive_login_process", fake_terminate)
    monkeypatch.setattr(cookie_session, "send_zjw_interactive_login_command", fake_send_cmd)

    base = "/api/v1/settings/zjw-session"
    proc_ref = None
    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app, client=("127.0.0.1", 12345)),
            base_url="http://127.0.0.1:8000",
        ) as client:
            # 未启动登录前，非管理员/非归属管理员拒绝，归属管理员拿 204 inactive。
            assert (await client.get(base + "/login/frame")).status_code == 401
            assert (await client.get(base + "/login/frame", headers=bearer(OTHER_ADMIN, "admin"))).status_code == 403
            idle_frame = await client.get(base + "/login/frame", headers=bearer(OWNER, "admin"))
            assert idle_frame.status_code == 204
            assert idle_frame.headers["cache-control"] == "no-store"
            assert idle_frame.headers["x-zjw-login-active"] == "0"

            started = await client.post(base + "/login", headers=bearer(OWNER, "admin"))
            assert started.status_code == 202
            proc_ref = next(iter(cookie_session._ACTIVE_LOGINS.values())).proc

            # GET /login/frame 返回 JPEG 首帧及序号头；带 since=1 返回 204。
            frame_resp = await client.get(base + "/login/frame?since=0", headers=bearer(OWNER, "admin"))
            assert frame_resp.status_code == 200
            assert frame_resp.headers["content-type"] == "image/jpeg"
            assert frame_resp.headers["cache-control"] == "no-store"
            assert frame_resp.headers["x-zjw-frame-seq"] == "1"
            assert frame_resp.headers["x-zjw-viewport"] == "1024x700"
            assert frame_resp.headers["x-zjw-login-active"] == "1"
            assert frame_resp.content == b"\xff\xd8\xff\xe0MOCKJPEG"

            # POST /login/input 权限与 422 脱敏校验（不回显 secret text 与未知键名）。
            bad_origin = await client.post(
                base + "/login/input",
                headers={**bearer(OWNER, "admin"), "Origin": "https://evil.example", "X-CSRF-Request": "1"},
                json={"events": [{"type": "reload"}]},
            )
            assert bad_origin.status_code == 403

            secret_input = "TopSecretInput#99"
            bad_input = await client.post(
                base + "/login/input",
                headers=bearer(OWNER, "admin"),
                json={"events": [{"type": "insert_text", "text": f"{secret_input}\n", "unknownKey": 1}]},
            )
            assert bad_input.status_code == 422
            assert secret_input not in bad_input.text
            assert "unknownKey" not in bad_input.text

            good_input = await client.post(
                base + "/login/input",
                headers=bearer(OWNER, "admin"),
                json={
                    "events": [
                        {"type": "mouse_down", "x": 120, "y": 240, "button": "left"},
                        {"type": "insert_text", "text": secret_input},
                        {"type": "key_press", "key": "Enter"},
                    ]
                },
            )
            assert good_input.status_code == 200
            assert good_input.json() == {"accepted": True}
            assert secret_input not in caplog.text
            written_cmds = [json.loads(line) for line in proc_ref.stdin.getvalue().splitlines() if line.strip()]
            assert written_cmds == [
                {"type": "mouse_down", "x": 120.0, "y": 240.0, "button": "left"},
                {"type": "insert_text", "text": secret_input},
                {"type": "key_press", "key": "Enter"},
            ]

            # DELETE /login 主动取消登录并收敛为 cancelled。
            cancel_resp = await client.delete(base + "/login", headers=bearer(OWNER, "admin"))
            assert cancel_resp.status_code == 200
            assert cancel_resp.headers["cache-control"] == "no-store"
            assert cancel_resp.json()["interactive_login_status"] == "cancelled"
    finally:
        release.set()
        await cookie_session.shutdown_interactive_logins()

    # 测试真实流式进程解析（仅接收合法 JPEG 帧，忽略无效帧，并在超时时通过看门狗终止）。
    python_bin = shutil.which("python3") or "python3"
    valid_b64 = base64.b64encode(b"\xff\xd8\xff\xe0REALJPEG").decode("ascii")
    invalid_b64 = base64.b64encode(b"NOTJPEG").decode("ascii")
    script_lines = (
        "import json; "
        f"print(json.dumps({{'type': 'frame', 'width': 1024, 'height': 700, 'data': {invalid_b64!r}}}), flush=True); "
        f"print(json.dumps({{'type': 'frame', 'width': 1024, 'height': 700, 'data': {valid_b64!r}}}), flush=True); "
        "print(json.dumps({'type': 'result', 'outcome': 'authenticated', 'reason': None}), flush=True)"
    )
    stream_proc = subprocess.Popen(
        [python_bin, "-c", script_lines],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        bufsize=1,
        start_new_session=True,
    )
    frames: list[tuple[bytes, int, int]] = []
    stream_res = cookie_renew.wait_zjw_interactive_login_process(
        stream_proc,
        on_frame=lambda data, w, h: frames.append((data, w, h)),
        timeout_seconds=3.0,
    )
    assert stream_res == InteractiveLoginResult(outcome="authenticated", reason=None)
    assert frames == [(b"\xff\xd8\xff\xe0REALJPEG", 1024, 700)]

    hang_proc = subprocess.Popen(
        [python_bin, "-c", "import time; time.sleep(30)"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        bufsize=1,
        start_new_session=True,
    )
    try:
        hang_res = cookie_renew.wait_zjw_interactive_login_process(
            hang_proc,
            on_frame=lambda _d, _w, _h: None,
            timeout_seconds=0.15,
        )
        assert hang_res == InteractiveLoginResult(outcome="timeout", reason="login_timeout")
        assert hang_proc.poll() is not None
    finally:
        if hang_proc.poll() is None:
            hang_proc.kill()
            hang_proc.wait(timeout=2.0)


@pytest.mark.parametrize("source", ["login", "renew", "manual", "scheduled"])
async def test_restricted_source_verifies_new_cookie_without_resuming_imports(cookie_file, network, source):
    network.reply()
    await cookie_session.check_cookie_session(OWNER, force=True)
    cookie_file.write_text(f"user_token={RENEWED}", encoding="utf-8")
    newer = cookie_file.stat().st_mtime_ns + 2_000_000_000
    os.utime(cookie_file, ns=(newer, newer))
    source_gate.pause()
    paused = source_gate.status()
    assert cookie_session.get_cookie_session(OWNER).status == "pending"
    network.reply()
    checked = await cookie_session.check_cookie_session(OWNER, force=source != "scheduled", source=source)
    assert checked.status == "valid"
    assert len(network.requests) == 2
    assert network.requests[-1].headers["cookie"] == f"user_token={RENEWED}"
    assert source_gate.status() == paused
    assert cookie_session.required_student_cookie_jar(OWNER).header_for("zujuan.xkw.com") == f"user_token={RENEWED}"
    for kind in ("page", "image", "json", "probe"):
        with pytest.raises(source_gate.SourcePaused):
            async with source_gate.request_slot(kind, interval=0):
                pytest.fail("验证登录态不得顺便解锁采集")
    await cookie_session.check_cookie_session(OWNER, force=False, source="scheduled")
    assert len(network.requests) == 2


@pytest.mark.parametrize("source", ["startup", "wake"])
async def test_restricted_source_does_not_probe_on_worker_restart(cookie_file, network, source):
    source_gate.pause()
    checked = await cookie_session.check_cookie_session(OWNER, force=False, source=source)
    assert checked.maintenance.history[0].outcome == "skipped"
    assert not network.dns and not network.requests


async def test_recovery_probe_respects_new_retry_after(cookie_file, network):
    source_gate.pause()
    network.reply(status=429, headers=[("Retry-After", "120")])
    checked = await cookie_session.check_cookie_session(OWNER, force=True)
    assert checked.status == "restricted"
    assert source_gate.status().retry_after_seconds > 0
    await _blocked_check_is_skipped_without_http(cookie_file, network)
    assert len(network.dns) == 1


@pytest.mark.parametrize("source", ["login", "renew"])
async def test_student_cookie_tracks_verified_file_and_real_expiry(cookie_file, network, source):
    def optional():
        return cookie_session.student_cookie_jar(OWNER)

    assert optional() is None
    network.reply()
    await cookie_session.check_cookie_session(OWNER, force=True)
    assert optional() is not None
    network.reply()
    await cookie_session.check_cookie_session(OWNER, force=True, source=source)
    assert optional().header_for("zujuan.xkw.com") == f"user_token={ORIGINAL}; stale=old"
    assert cookie_session.student_cookie_jar(OTHER_ADMIN) is None
    state = json.loads(_state(cookie_file).read_text())
    state["authenticated_at"] = (datetime.now(UTC) - timedelta(hours=6)).isoformat()
    _state(cookie_file).write_text(json.dumps(state))
    network.reply(headers=[("Set-Cookie", "stale=new; Path=/; Secure")])
    assert (await cookie_session.check_cookie_session(OWNER, force=True)).status == "valid"
    assert optional().header_for("zujuan.xkw.com") == f"user_token={ORIGINAL}; stale=new"
    state = json.loads(_state(cookie_file).read_text())
    state["checked_at"] = (datetime.now(UTC) - timedelta(hours=7)).isoformat()
    state["auth_expires_at"] = (datetime.now(UTC) + timedelta(hours=1)).isoformat()
    _state(cookie_file).write_text(json.dumps(state))
    assert optional() is not None
    state["auth_expires_at"] = None
    _state(cookie_file).write_text(json.dumps(state))
    assert optional() is None
    state["auth_expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    _state(cookie_file).write_text(json.dumps(state))
    assert optional() is None
    network.reply()
    await cookie_session.check_cookie_session(OWNER, force=True, source=source)
    assert optional() is not None
    network.reply(status=401)
    await cookie_session.check_cookie_session(OWNER, force=True)
    assert optional() is None
    with pytest.raises(ZjwCookieError):
        cookie_session.required_student_cookie_jar(OWNER)


async def test_student_request_can_read_verified_session_during_check(cookie_file, network):
    from app.services.zjw import question_llm

    network.reply()
    await cookie_session.check_cookie_session(OWNER, force=True)
    with cookie_session._open_directory(cookie_file) as directory, cookie_session._session_lock(
        directory, cookie_file.name,
    ):
        jar = question_llm._student_cookie_for(OWNER)
        assert jar.header_for("zujuan.xkw.com") == f"user_token={ORIGINAL}; stale=old"
    network.reply(headers=[("Set-Cookie", f"user_token={RENEWED}; Path=/; Secure")])
    await cookie_session.check_cookie_session(OWNER, force=True)
    assert f"user_token={RENEWED}" in question_llm._student_cookie_for(OWNER).header_for("zujuan.xkw.com")


@pytest.mark.parametrize("changed_file", ["cookie", "status"])
async def test_student_never_sends_replaced_cookie_with_old_check(cookie_file, network, monkeypatch, changed_file):
    network.reply()
    await cookie_session.check_cookie_session(OWNER, force=True)
    read = cookie_session.read_private_file
    changed = False

    def change_after_read(name, **kwargs):
        nonlocal changed
        result = read(name, **kwargs)
        if name == cookie_file.name and not changed:
            changed = True
            if changed_file == "cookie":
                cookie_file.write_text(f"user_token={RENEWED}", encoding="utf-8")
                newer = cookie_file.stat().st_mtime_ns + 2_000_000_000
                os.utime(cookie_file, ns=(newer, newer))
            else:
                state = json.loads(_state(cookie_file).read_text())
                state.update(status="expired", reason="login_required")
                _state(cookie_file).write_text(json.dumps(state))
        return result

    monkeypatch.setattr(cookie_session, "read_private_file", change_after_read)
    with pytest.raises(ZjwCookieError):
        cookie_session.required_student_cookie_jar(OWNER)
    assert changed


def test_pending_owner_cannot_silently_downgrade_to_anonymous(cookie_file, monkeypatch):
    from app.services.zjw import question_llm

    with pytest.raises(question_llm.ImportStageError) as error:
        question_llm._student_cookie_for(OWNER)
    assert error.value.code == "ZJW_COOKIE_UNAVAILABLE"
    assert not error.value.retryable
    assert ORIGINAL not in str(error.value)
    assert question_llm._student_cookie_for(OTHER_ADMIN) is None
    monkeypatch.setattr(settings, "ZJW_COOKIE_FILE", "")
    assert question_llm._student_cookie_for(OWNER) is None


def _publish_new_cookie(path, value=RENEWED):
    newer = path.stat().st_mtime_ns + 2_000_000_000
    path.write_text(f"user_token={value}", encoding="utf-8")
    os.utime(path, ns=(newer, newer))


async def test_import_and_background_share_one_check_for_new_version(cookie_file, network, monkeypatch):
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_RENEW_ENABLED", True)
    network.reply()
    await cookie_session.run_background_check(OWNER, source="startup")
    _publish_new_cookie(cookie_file)
    assert cookie_session.pending_cookie_update() is not None
    entered, release = asyncio.Event(), asyncio.Event()
    original = network.send

    async def slow_probe(request):
        entered.set()
        await release.wait()
        return await original(request)

    monkeypatch.setattr(network, "send", slow_probe)
    network.reply(headers=[("Set-Cookie", "user_token=rotated; Path=/; Secure")])
    first = asyncio.create_task(cookie_session.ensure_current_cookie_checked(OWNER))
    try:
        await asyncio.wait_for(entered.wait(), 5)
        others = [asyncio.create_task(cookie_session.ensure_current_cookie_checked(OWNER)) for _ in range(5)]
        others.append(asyncio.create_task(cookie_session.run_background_check(OWNER, source="update")))
        await asyncio.sleep(0)
        assert not any(task.done() for task in others)
    finally:
        release.set()
    await asyncio.wait_for(asyncio.gather(first, *others), 5)
    await cookie_session.run_background_check(OWNER, source="scheduled")
    assert len(network.requests) == 2
    assert network.requests[-1].headers["cookie"] == f"user_token={RENEWED}"
    assert cookie_session.required_student_cookie_jar(OWNER).header_for("zujuan.xkw.com") == "user_token=rotated"
    assert cookie_session.pending_cookie_update() is None
    checks = [h for h in cookie_session.get_cookie_session(OWNER).maintenance.history if h.source == "update"]
    assert [(h.action, h.outcome) for h in checks] == [("check", "valid")]


@pytest.mark.parametrize(("status", "expected"), [(401, "expired"), (503, "pending"), (429, "restricted")])
async def test_import_checks_each_failed_version_once_without_renewal(cookie_file, network, monkeypatch, status, expected):
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_RENEW_ENABLED", True)
    monkeypatch.setattr(cookie_session, "run_zjw_cookie_renewal", lambda **kw: pytest.fail("不应触发密码续登"))
    network.reply(status=status)
    for _ in range(3):
        await cookie_session.ensure_current_cookie_checked(OWNER)
        with pytest.raises(ZjwCookieError):
            cookie_session.required_student_cookie_jar(OWNER)
    assert len(network.requests) == 1
    assert cookie_session.get_cookie_session(OWNER).status == expected
    assert cookie_session.pending_cookie_update() is None
    assert source_gate.restricted() == (status == 429)


async def test_update_check_respects_scope_switch_and_restriction(cookie_file, network, monkeypatch):
    await cookie_session.ensure_current_cookie_checked(OWNER)
    assert cookie_session.pending_cookie_update() is None
    reason = cookie_session.get_cookie_session(OWNER).reason
    assert "自动检测已关闭" in reason and "立即检测" in reason
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    reason = cookie_session.get_cookie_session(OWNER).reason
    assert "将自动核验" in reason and "导入前也会检查" in reason
    await cookie_session.ensure_current_cookie_checked(OTHER_ADMIN)
    await cookie_session.ensure_current_cookie_checked(None)
    source_gate.pause("120")
    paused = source_gate.status()
    await cookie_session.ensure_current_cookie_checked(OWNER)
    assert cookie_session.pending_cookie_update() is None
    reason = cookie_session.get_cookie_session(OWNER).reason
    assert "自动补检暂缓" in reason and "等待期结束" in reason
    assert source_gate.status().revision == paused.revision
    assert not network.dns and not network.requests and not _state(cookie_file).exists()
    monkeypatch.setattr(source_gate, "_now", lambda: time.time() + 130)
    await cookie_session.ensure_current_cookie_checked(OWNER)
    reason = cookie_session.get_cookie_session(OWNER).reason
    assert "检测登录态不会恢复采集" in reason and "等待期结束" not in reason
    assert not network.dns and source_gate.restricted()
    assert source_gate.resume()
    network.reply()
    await cookie_session.ensure_current_cookie_checked(OWNER)
    assert len(network.requests) == 1
    assert cookie_session.required_student_cookie_jar(OWNER) is not None


async def test_new_cookie_after_captcha_still_needs_human_confirmation(cookie_file, network, monkeypatch):
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    network.reply("<html><body>请输入验证码</body></html>".encode())
    await cookie_session.ensure_current_cookie_checked(OWNER)
    assert source_gate.restricted()
    _publish_new_cookie(cookie_file)
    assert source_gate.resume()
    await cookie_session.ensure_current_cookie_checked(OWNER)
    assert "人工完成验证" in cookie_session.get_cookie_session(OWNER).reason
    assert cookie_session.pending_cookie_update() is None
    assert cookie_session.student_cookie_jar(OWNER) is None
    assert len(network.requests) == 1


@pytest.mark.parametrize("legacy", [False, True])
async def test_replaced_cookie_cannot_inherit_old_validity_even_at_same_mtime(cookie_file, network, monkeypatch, legacy):
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    network.reply()
    await cookie_session.ensure_current_cookie_checked(OWNER)
    if legacy:
        old = json.loads(_state(cookie_file).read_text())
        del old["cookie_version"]
        _state(cookie_file).write_text(json.dumps(old))
    stamp = cookie_file.stat().st_mtime_ns
    replacement = cookie_file.with_suffix(".new")
    replacement.write_text(f"user_token={RENEWED}")
    replacement.chmod(0o600)
    os.utime(replacement, ns=(stamp, stamp))
    replacement.replace(cookie_file)
    assert cookie_session.student_cookie_jar(OWNER) is None
    assert cookie_session.pending_cookie_update() is not None
    network.reply()
    await cookie_session.ensure_current_cookie_checked(OWNER)
    assert len(network.requests) == 2
    assert network.requests[-1].headers["cookie"] == f"user_token={RENEWED}"
    assert cookie_session.pending_cookie_update() is None


@pytest.mark.parametrize("rotate_at", ["before_check", "probe_slot", "after_check", "page_slot", "twice"])
async def test_student_page_only_sends_verified_version_outside_probe_slot(
    cookie_file, network, monkeypatch, rotate_at,
):
    from app.services.zjw import question_fetch, question_llm
    from tests.test_zjw_fetch_resilience import _FakeResolver

    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    slot = source_gate.request_slot
    pages = 0
    inside = []
    seen = []
    checks = 0
    if rotate_at != "probe_slot":
        network.reply()
        await cookie_session.ensure_current_cookie_checked(OWNER)
        network.requests.clear()
    if rotate_at == "before_check":
        _publish_new_cookie(cookie_file)

    @asynccontextmanager
    async def rotate_in_slot(kind, **kwargs):
        nonlocal pages
        async with slot(kind, **kwargs):
            assert not inside
            inside.append(kind)
            try:
                if kind == "page":
                    pages += 1
                    if rotate_at == "twice" or (rotate_at == "page_slot" and pages == 1):
                        _publish_new_cookie(cookie_file, RENEWED if pages == 1 else "third")
                if kind == "probe" and rotate_at == "probe_slot" and cookie_file.read_text().startswith(f"user_token={ORIGINAL}"):
                    _publish_new_cookie(cookie_file)
                yield
            finally:
                inside.pop()

    async def check():
        nonlocal checks
        checks += 1
        assert not inside
        await cookie_session.ensure_current_cookie_checked(OWNER)
        if rotate_at == "after_check" and checks == 1:
            _publish_new_cookie(cookie_file)

    def page(request):
        seen.append(request.headers.get("cookie"))
        return httpx.Response(200, text='<div class="tk-quest-item">1. 题目</div>', headers={"content-type": "text/html"})

    monkeypatch.setattr(source_gate, "request_slot", rotate_in_slot)
    network.reply()
    fetcher = question_fetch.QuestionFetcher(
        resolver=_FakeResolver(), transport=httpx.MockTransport(page),
        page_interval=lambda: 0, share_challenge_cookies=False,
    )
    fetcher.student_cookie_check = check
    fetcher.student_cookie_reader = lambda: question_llm._student_cookie_for(OWNER)
    request = fetcher._html("https://zujuan.xkw.com/11p12345.html", None, paper=True)
    if rotate_at == "twice":
        with pytest.raises(question_llm.ImportStageError) as exc:
            await request
        assert exc.value.code == "ZJW_COOKIE_UNAVAILABLE"
        assert not seen and pages == 2
    else:
        await request
        assert seen == [f"user_token={RENEWED}"]
    assert len(network.requests) == 1
    assert network.requests[0].headers["cookie"] == f"user_token={RENEWED}"
    assert not inside and not source_gate.paused()


def test_student_image_check_scoped_to_real_main_host_requests(cookie_file, network, monkeypatch):
    from app.services.zjw import question_fetch, question_llm
    from tests.test_zjw_fetch_resilience import _FakeResolver, _PNG_1X1

    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", True)
    seen = []
    checks = []

    def image(request):
        seen.append((request.url.host, request.headers.get("cookie")))
        return httpx.Response(200, content=_PNG_1X1, headers={"content-type": "image/png"})

    async def check():
        checks.append(True)
        await cookie_session.ensure_current_cookie_checked(OWNER)

    fetcher = question_fetch.QuestionFetcher(resolver=_FakeResolver(), transport=httpx.MockTransport(image))
    fetcher.student_cookie_check = check
    fetcher.student_cookie_reader = lambda: question_llm._student_cookie_for(OWNER)
    cdn = "https://staticzujuan.xkw.com/quesimg/Upload/formula/cached.png"
    assert fetcher.fetch_image(cdn, None) == _PNG_1X1
    assert fetcher.fetch_image(cdn, None) == _PNG_1X1
    assert not checks and not network.requests
    assert seen == [("staticzujuan.xkw.com", None)]
    network.reply()
    assert fetcher.fetch_image("https://zujuan.xkw.com/a.png", None) == _PNG_1X1
    assert len(network.requests) == len(checks) == 1
    assert seen[-1] == ("zujuan.xkw.com", f"user_token={ORIGINAL}; stale=old")


@pytest.mark.parametrize("expire_at", ["admission", "retry"])
async def test_student_credentials_are_rechecked_after_page_wait(cookie_file, network, monkeypatch, expire_at):
    from types import SimpleNamespace
    from app.services.zjw import collector, question_fetch, question_llm
    from app.services.zjw.javascript_challenge import ChallengeCookie, JavaScriptChallengeResult
    from tests.test_zjw_fetch_resilience import _FakeResolver, _waf_challenge_html

    network.reply()
    await cookie_session.check_cookie_session(OWNER, force=True, source="login")
    assert cookie_session.student_cookie_jar(OWNER) is not None
    seen = []

    async def check_page():
        if (not seen and expire_at == "admission") or (seen and expire_at == "retry"):
            state = json.loads(_state(cookie_file).read_text())
            state["auth_expires_at"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
            _state(cookie_file).write_text(json.dumps(state))

    def handler(request):
        seen.append(request.headers.get("cookie", ""))
        return httpx.Response(
            200, text=_waf_challenge_html() if len(seen) == 1 else "<p>ok</p>", headers={"content-type": "text/html"},
        )

    monkeypatch.setattr(collector, "MIN_CHALLENGE_RETRY_INTERVAL_SECONDS", 0)
    fetcher = question_fetch.QuestionFetcher(
        resolver=_FakeResolver(), transport=httpx.MockTransport(handler), check_page=check_page,
        page_interval=lambda: 0, share_challenge_cookies=False,
        challenge_runner=SimpleNamespace(resolve=lambda **_: JavaScriptChallengeResult((ChallengeCookie("acw_tc", "ok"),))),
    )
    fetcher.student_cookie_reader = lambda: question_llm._student_cookie_for(OWNER)
    with pytest.raises(question_llm.ImportStageError) as error:
        await fetcher._html("https://zujuan.xkw.com/11p12345.html", None, paper=True)
    assert error.value.code == "ZJW_COOKIE_UNAVAILABLE"
    assert not source_gate.paused()
    assert len(seen) == (1 if expire_at == "retry" else 0)
    if seen:
        assert ORIGINAL in seen[0]
    assert ORIGINAL not in fetcher.page_cookie
