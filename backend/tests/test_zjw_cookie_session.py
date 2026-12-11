"""离线覆盖组卷网巡检、管理员接口及 Cookie 文件持久化。"""

import asyncio
from collections import deque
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

from app.config import settings
from app.services.zjw import cookie_session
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
    return path


def _state(cookie_file):
    return cookie_file.with_name(cookie_file.name + ".status.json")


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
        "status", "checked_at", "refreshed_at", "cookie_mtime", "reason",
        "consecutive_failures", "auth_expires_at",
    }
    assert state["cookie_mtime"] == cookie_file.stat().st_mtime_ns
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


@pytest.mark.parametrize("failed_status", [401, 403])
async def test_beat_pauses_failed_version_manual_runs_and_changed_mtime_resumes(
    cookie_file, network, failed_status,
):
    network.reply(status=failed_status)
    failed = await cookie_session.check_cookie_session(OWNER, force=False)
    assert await cookie_session.check_cookie_session(OWNER, force=False) == failed
    assert len(network.requests) == 1

    network.reply(status=failed_status)
    forced = await cookie_session.check_cookie_session(OWNER, force=True)
    assert forced.status == failed.status
    assert json.loads(_state(cookie_file).read_text())["consecutive_failures"] == 2
    assert len(network.requests) == 2

    changed = cookie_file.stat().st_mtime_ns + 2_000_000_000
    os.utime(cookie_file, ns=(changed, changed))
    assert cookie_session.get_cookie_session(OWNER).status == "pending"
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
            }
            assert result.json()["configured"] is True
            assert result.json()["owner_matches"] is True
            assert result.json()["status"] == "valid"
            assert result.json()["login_command"] == "node scripts/zjw/login-cookie.mjs"
            for hidden in (ORIGINAL, RENEWED, "private-profile-sentinel", str(cookie_file)):
                assert hidden not in result.text
        assert response.json() == snapshot.json()
        assert len(network.requests) == 1


def test_registered_beat_task_obeys_owner_and_disabled_configuration(monkeypatch, network, cookie_file):
    from app.tasks.celery_app import celery_app
    from app.tasks.zjw_cookie_tasks import check_zjw_cookie_session_task

    name = check_zjw_cookie_session_task.name
    assert "app.tasks.zjw_cookie_tasks" in celery_app.conf.include
    assert check_zjw_cookie_session_task.ignore_result is True
    entry = next(item for item in celery_app.conf.beat_schedule.values() if item["task"] == name)
    assert entry["schedule"].minute == {17}
    assert entry["schedule"].hour == set(range(0, 24, 2))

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
    assert (await cookie_session.check_cookie_session(OWNER, force=False)) == first
    assert len(network.requests) == 1

    # 冷却期结束后自动重探；仍受限时累计到第 3 次后熔断。
    for attempt in (2, 3):
        state = json.loads(_state(cookie_file).read_text())
        state["checked_at"] = (datetime.now(UTC) - timedelta(minutes=95)).isoformat()
        _state(cookie_file).write_text(json.dumps(state))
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
    network.reply("<html><body>请输入验证码</body></html>".encode(), status=200)
    captcha = await cookie_session.check_cookie_session(OWNER, force=True)
    assert captcha.status == "restricted"
    assert len(network.requests) == 4
    state = json.loads(_state(cookie_file).read_text())
    state["checked_at"] = (datetime.now(UTC) - timedelta(hours=3)).isoformat()
    state["consecutive_failures"] = 1
    _state(cookie_file).write_text(json.dumps(state))
    assert (await cookie_session.check_cookie_session(OWNER, force=False)).status == "restricted"
    assert len(network.requests) == 4

    network.reply(status=429)
    await cookie_session.check_cookie_session(OWNER, force=True)
    state = json.loads(_state(cookie_file).read_text())
    state["checked_at"] = (datetime.now(UTC) - timedelta(minutes=95)).isoformat()
    state["consecutive_failures"] = 1
    _state(cookie_file).write_text(json.dumps(state))
    network.reply()
    recovered = await cookie_session.check_cookie_session(OWNER, force=False)
    assert recovered.status == "valid"
    assert json.loads(_state(cookie_file).read_text())["consecutive_failures"] == 0
    assert len(network.requests) == 6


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
