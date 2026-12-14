"""ASGI contract checks with fake authentication/limiter, not DB or Argon2 tests."""

from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID

import asyncio
import base64
import hashlib
import json

import pytest
from fastapi import FastAPI, HTTPException
from httpx import ASGITransport, AsyncClient
from sqlalchemy import Update
from starlette.requests import Request

from app.api import browser_auth
from app.auth import store
from app.auth.browser_security import settings, installation_family
from app.auth.login_limits import LoginLimiterUnavailable
from app.models.browser_auth import BrowserSession

ORIGIN = "http://127.0.0.1:3000"
TOKEN = "x" * 43
USER_ID = UUID("00000000-0000-0000-0000-000000000001")
INSTALLATION = base64.urlsafe_b64encode(hashlib.sha256(b"test-installation").digest()).decode().rstrip("=")
HEADERS = {"Origin": ORIGIN, "X-CSRF-Request": "1", "X-Browser-Installation": INSTALLATION}
LOGOUT_ID = "c10aa612-3479-4c4a-b3d2-96d574edaa3a"


def bound_headers(*, session=False):
    family_id, cookie = installation_family(Request({
        "type": "http", "headers": [(b"x-browser-installation", INSTALLATION.encode())],
    }))
    headers = {**HEADERS, "Cookie": f"math_family={cookie}"}
    if session:
        headers["Cookie"] += f"; math_session={TOKEN}"
    return family_id, headers



@pytest.fixture
def asgi_app(monkeypatch):
    monkeypatch.setattr(settings, "BROWSER_AUTH_ORIGIN", ORIGIN)
    monkeypatch.setattr(settings, "BROWSER_AUTH_ALLOW_LOCAL_HTTP", True)
    monkeypatch.setattr(settings, "ENV", "testing")
    monkeypatch.setattr(settings, "BROWSER_AUTH_FAMILY_KEY", "A" * 43)
    monkeypatch.setattr(browser_auth, "write_retry_after", AsyncMock(return_value=0))
    app = FastAPI()
    app.include_router(browser_auth.router, prefix="/api/v1")
    return app


def client(app):
    return AsyncClient(
        transport=ASGITransport(app=app, client=("127.0.0.1", 12345)),
        base_url="http://127.0.0.1:8000",
    )


@pytest.mark.asyncio
async def test_login_issues_cookie_only_after_authentication(asgi_app, monkeypatch):
    issued = SimpleNamespace(token=TOKEN, user_id=USER_ID, display_name="Tester", role="user",
                             expires_at=datetime(2030, 1, 1, tzinfo=timezone.utc))
    auth = AsyncMock(return_value=issued)
    limit = AsyncMock(return_value=0)
    monkeypatch.setattr(browser_auth, "_authenticate", auth)
    monkeypatch.setattr(browser_auth, "login_retry_after", limit)
    monkeypatch.setattr(browser_auth, "normalize_username", lambda value: value.casefold())
    async with client(asgi_app) as http:
        response = await http.post("/api/v1/auth/login", headers=bound_headers(session=True)[1],
                                   json={"username": "User", "password": "secret", "generation": "7"})
    assert response.status_code == 200
    assert response.json() == {"id": str(USER_ID), "display_name": "Tester", "role": "user",
                               "expires_at": "2030-01-01T00:00:00+00:00"}
    set_cookies = response.headers.get_list("set-cookie")
    assert len(set_cookies) == 2
    session_cookie = next(item for item in set_cookies if item.startswith(f"math_session={TOKEN};"))
    family_cookie = next(item for item in set_cookies if item.startswith("math_family="))
    for cookie in (session_cookie, family_cookie):
        assert "HttpOnly" in cookie and "SameSite=lax" in cookie
        assert "Path=/api/v1" in cookie and "Max-Age=2592000" in cookie
    assert TOKEN not in response.text
    assert auth.await_args.args[:4] == ("User", "secret", bound_headers()[0], 7)
    limit.assert_awaited_once_with("127.0.0.1", "user")


@pytest.mark.asyncio
async def test_cancelled_login_releases_slot_without_logging_credential(asgi_app, monkeypatch, caplog):
    started = asyncio.Event()
    release_authentication = asyncio.Event()
    slots = asyncio.Semaphore(1)
    abandoned_requests = []
    password = "synthetic-login-secret"

    async def fail_after_cancellation(_username, password, _family_id, _generation, abandoned):
        started.set()
        await release_authentication.wait()
        abandoned_requests.append(abandoned.is_set())
        raise RuntimeError(password)

    monkeypatch.setattr(browser_auth, "_login_slots", slots)
    monkeypatch.setattr(browser_auth, "_authenticate", fail_after_cancellation)
    monkeypatch.setattr(browser_auth, "login_retry_after", AsyncMock(return_value=0))
    async with client(asgi_app) as http:
        request = asyncio.create_task(http.post(
            "/api/v1/auth/login", headers=bound_headers()[1],
            json={"username": "user", "password": password, "generation": "7"},
        ))
        try:
            await asyncio.wait_for(started.wait(), timeout=3)
            request.cancel()
            with pytest.raises(asyncio.CancelledError):
                await asyncio.wait_for(request, timeout=3)
            assert slots.locked()
        finally:
            release_authentication.set()
        await asyncio.wait_for(slots.acquire(), timeout=3)

    assert abandoned_requests == [True]
    assert password not in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize("headers, status", [({}, 403), ({"Origin": ORIGIN}, 403),
                                                ({"Origin": "http://evil.example", "X-CSRF-Request": "1"}, 403),
                                                ({**HEADERS, "Authorization": "Bearer token"}, 401)])
async def test_login_rejects_missing_csrf_or_bearer_before_auth(asgi_app, monkeypatch, headers, status):
    auth = AsyncMock()
    monkeypatch.setattr(browser_auth, "_authenticate", auth)
    async with client(asgi_app) as http:
        response = await http.post("/api/v1/auth/login", headers=headers,
                                   json={"username": "user", "password": "secret", "generation": "7"})
    assert response.status_code == status
    assert "set-cookie" not in response.headers
    auth.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("result, status", [(3, 429), (LoginLimiterUnavailable(), 503)])
async def test_limiter_failure_never_invokes_auth(asgi_app, monkeypatch, result, status):
    limit = AsyncMock(side_effect=result) if isinstance(result, Exception) else AsyncMock(return_value=result)
    auth = AsyncMock()
    monkeypatch.setattr(browser_auth, "login_retry_after", limit)
    monkeypatch.setattr(browser_auth, "_authenticate", auth)
    monkeypatch.setattr(browser_auth, "normalize_username", lambda value: value)
    async with client(asgi_app) as http:
        response = await http.post("/api/v1/auth/login", headers=bound_headers()[1],
                                   json={"username": "user", "password": "secret", "generation": "7"})
    assert response.status_code == status
    if status == 429:
        assert response.headers["retry-after"] == "3"
    assert "set-cookie" not in response.headers
    auth.assert_not_awaited()


@pytest.mark.asyncio
async def test_me_uses_current_session_and_does_not_accept_bearer(asgi_app, monkeypatch):
    session = AsyncMock()
    session.__aenter__.return_value = session
    monkeypatch.setattr(browser_auth, "AsyncSessionLocal", lambda: session)
    user = SimpleNamespace(id=USER_ID, display_name="Tester", role="user")
    browser_session = SimpleNamespace(
        created_at=datetime(2029, 12, 2, tzinfo=timezone.utc),
        expires_at=datetime(2030, 1, 1, tzinfo=timezone.utc),
    )
    get_session = AsyncMock(return_value=(user, browser_session))
    monkeypatch.setattr(browser_auth, "get_session_user", get_session)
    async with client(asgi_app) as http:
        no_cookie = await http.get("/api/v1/auth/me", headers=HEADERS)
        with_cookie = await http.get("/api/v1/auth/me", headers=bound_headers(session=True)[1])
        bearer = await http.get("/api/v1/auth/me", headers={"Authorization": "Bearer token"})
    assert no_cookie.status_code == 401
    assert bearer.status_code == 401
    assert with_cookie.status_code == 200
    assert with_cookie.json()["role"] == "user"
    assert "set-cookie" not in with_cookie.headers
    session.commit.assert_not_awaited()
    get_session.assert_awaited_once_with(session, TOKEN, bound_headers()[0])


@pytest.mark.asyncio
async def test_me_renews_active_session_and_refreshes_both_cookies(asgi_app, monkeypatch):
    session = AsyncMock()
    session.__aenter__.return_value = session
    monkeypatch.setattr(browser_auth, "AsyncSessionLocal", lambda: session)
    user = SimpleNamespace(id=USER_ID, display_name="Tester", role="user")
    browser_session = SimpleNamespace(
        created_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
        expires_at=datetime(2026, 12, 31, tzinfo=timezone.utc),
    )
    renewed_at = datetime(2027, 1, 14, tzinfo=timezone.utc)
    events = []

    async def mark_commit():
        events.append("commit")

    session.commit.side_effect = mark_commit
    original_set_cookie = browser_auth._set_auth_cookie

    def spy_set_cookie(response, name, value, *, secure):
        events.append(f"cookie:{name}")
        original_set_cookie(response, name, value, secure=secure)

    monkeypatch.setattr(browser_auth, "get_session_user", AsyncMock(return_value=(user, browser_session)))
    monkeypatch.setattr(browser_auth, "renew_session_if_needed", AsyncMock(return_value=renewed_at))
    monkeypatch.setattr(browser_auth, "_set_auth_cookie", spy_set_cookie)
    async with client(asgi_app) as http:
        response = await http.get("/api/v1/auth/me", headers=bound_headers(session=True)[1])
    assert response.status_code == 200
    assert response.json()["expires_at"] == renewed_at.isoformat()
    assert events == ["commit", "cookie:math_session", "cookie:math_family"]
    session.rollback.assert_not_awaited()
    set_cookies = response.headers.get_list("set-cookie")
    assert len(set_cookies) == 2
    session_cookie = next(item for item in set_cookies if item.startswith(f"math_session={TOKEN};"))
    family_cookie = next(item for item in set_cookies if item.startswith("math_family="))
    for cookie in (session_cookie, family_cookie):
        assert "HttpOnly" in cookie and "SameSite=lax" in cookie
        assert "Path=/api/v1" in cookie and "Max-Age=2592000" in cookie


@pytest.mark.asyncio
async def test_me_rolls_back_and_omits_cookie_when_renewal_commit_fails(asgi_app, monkeypatch):
    session = AsyncMock()
    session.__aenter__.return_value = session
    session.commit.side_effect = RuntimeError("commit failed")
    monkeypatch.setattr(browser_auth, "AsyncSessionLocal", lambda: session)
    user = SimpleNamespace(id=USER_ID, display_name="Tester", role="user")
    browser_session = SimpleNamespace(
        created_at=datetime(2026, 12, 1, tzinfo=timezone.utc),
        expires_at=datetime(2026, 12, 31, tzinfo=timezone.utc),
    )
    renewed_at = datetime(2027, 1, 14, tzinfo=timezone.utc)
    monkeypatch.setattr(browser_auth, "get_session_user", AsyncMock(return_value=(user, browser_session)))
    monkeypatch.setattr(browser_auth, "renew_session_if_needed", AsyncMock(return_value=renewed_at))
    async with client(asgi_app) as http:
        response = await http.get("/api/v1/auth/me", headers=bound_headers(session=True)[1])
    assert response.status_code == 503
    assert "set-cookie" not in response.headers
    session.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_logout_invalidates_family_then_commits_without_cookie_mutation(asgi_app, monkeypatch):
    session = AsyncMock()
    session.__aenter__.return_value = session
    monkeypatch.setattr(browser_auth, "AsyncSessionLocal", lambda: session)
    events = []
    async def mark_revoke(*args):
        events.append("revoke")
        return True
    async def mark_commit():
        events.append("commit")
    revoke = AsyncMock(side_effect=mark_revoke)
    session.commit.side_effect = mark_commit
    monkeypatch.setattr(browser_auth, "logout_family", revoke)
    async with client(asgi_app) as http:
        response = await http.post("/api/v1/auth/logout", headers=bound_headers(session=True)[1],
                                   json={"request_id": LOGOUT_ID})
    assert response.status_code == 204
    revoke.assert_awaited_once_with(session, bound_headers()[0], UUID(LOGOUT_ID))
    session.commit.assert_awaited_once()
    assert events == ["revoke", "commit"]
    assert "set-cookie" not in response.headers


@pytest.mark.asyncio
async def test_logout_does_not_clear_cookie_when_commit_fails(asgi_app, monkeypatch):
    session = AsyncMock()
    session.__aenter__.return_value = session
    session.commit.side_effect = RuntimeError("failure")
    monkeypatch.setattr(browser_auth, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(browser_auth, "logout_family", AsyncMock(return_value=True))
    async with client(asgi_app) as http:
        response = await http.post("/api/v1/auth/logout", headers=bound_headers(session=True)[1],
                                   json={"request_id": LOGOUT_ID})
    assert response.status_code == 503
    assert "set-cookie" not in response.headers
    session.rollback.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("result, abandoned, expected_commit", [(object(), False, True), (None, False, False), (object(), True, False)])
async def test_authentication_commits_before_return_or_rolls_back(monkeypatch, result, abandoned, expected_commit):
    session = AsyncMock()
    session.__aenter__.return_value = session
    monkeypatch.setattr(browser_auth, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(browser_auth, "authenticate_and_create_session", AsyncMock(return_value=result))
    abandoned_event = asyncio.Event()
    if abandoned:
        abandoned_event.set()
    value = await browser_auth._authenticate("user", "password", "family", 7, abandoned_event)
    if expected_commit:
        session.commit.assert_awaited_once()
        session.rollback.assert_not_awaited()
        assert value is result
    else:
        session.rollback.assert_awaited_once()
        session.commit.assert_not_awaited()
        assert value is None


@pytest.mark.asyncio
async def test_authentication_rolls_back_on_commit_failure(monkeypatch):
    session = AsyncMock()
    session.__aenter__.return_value = session
    session.commit.side_effect = RuntimeError("commit failed")
    monkeypatch.setattr(browser_auth, "AsyncSessionLocal", lambda: session)
    monkeypatch.setattr(browser_auth, "authenticate_and_create_session", AsyncMock(return_value=object()))
    with pytest.raises(RuntimeError, match="commit failed"):
        await browser_auth._authenticate("user", "password", "family", 7, asyncio.Event())
    session.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_invalid_credentials_never_issue_cookie(asgi_app, monkeypatch):
    monkeypatch.setattr(browser_auth, "login_retry_after", AsyncMock(return_value=0))
    monkeypatch.setattr(browser_auth, "_authenticate", AsyncMock(return_value=None))
    monkeypatch.setattr(browser_auth, "normalize_username", lambda value: value)
    async with client(asgi_app) as http:
        response = await http.post("/api/v1/auth/login", headers=bound_headers()[1],
                                   json={"username": "user", "password": "wrong", "generation": "7"})
    assert response.status_code == 401
    assert "set-cookie" not in response.headers


def credential_request(headers, chunks):
    """Construct an in-memory ASGI stream; never connect to a server."""
    stream = iter(chunks)

    async def receive():
        chunk = next(stream)
        return {"type": "http.request", "body": chunk[0], "more_body": chunk[1]}

    return Request({
        "type": "http", "method": "POST", "path": "/api/v1/auth/login",
        "headers": [(key.encode(), value.encode()) for key, value in headers],
        "query_string": b"",
    }, receive)


@pytest.mark.asyncio
async def test_credentials_accept_streamed_json_without_declared_length():
    request = credential_request(
        [("content-type", "application/json; charset=utf-8")],
        [(b'{"username":"user",', True), (b'"password":"secret","generation":"7"}', False)],
    )
    assert await browser_auth._json_body(request, {"username", "password", "generation"}) == {"username": "user", "password": "secret", "generation": "7"}


@pytest.mark.asyncio
@pytest.mark.parametrize(("headers", "chunks", "status"), [
    ([], [(b"{}", False)], 415),
    ([("content-type", "text/plain")], [(b"{}", False)], 415),
    ([("content-type", "application/json"), ("content-type", "application/json")], [(b"{}", False)], 415),
    ([("content-type", "application/json"), ("content-length", "2"), ("content-length", "2")], [(b"{}", False)], 400),
    ([("content-type", "application/json"), ("content-length", "-1")], [(b"{}", False)], 400),
    ([("content-type", "application/json"), ("content-length", "4097")], [(b"{}", False)], 413),
    ([("content-type", "application/json")], [(b"x" * 4096, True), (b"x", False)], 413),
    ([("content-type", "application/json")], [(b"[1]", False)], 400),
    ([("content-type", "application/json")], [(b'{"username":"user","password":"secret","extra":1}', False)], 400),
    ([("content-type", "application/json")], [(b'{"username":"user","password":123}', False)], 400),
    ([("content-type", "application/json")], [(b'{"username":"user","password":"\\ud800"}', False)], 400),
])
async def test_credentials_reject_ambiguous_or_oversized_inputs(headers, chunks, status):
    with pytest.raises(HTTPException) as caught:
        await browser_auth._json_body(credential_request(headers, chunks), {"username", "password", "generation"})
    assert caught.value.status_code == status


@pytest.mark.parametrize('value', [None, 0, True, '', '-1', '01', '1.0', '1e3', ' 1', '١', '9223372036854775807'])
def test_generation_rejects_noncanonical_or_overflow(value):
    with pytest.raises(HTTPException) as caught:
        browser_auth._generation(value)
    assert caught.value.status_code == 400


@pytest.mark.parametrize('value', ['0', '7', '9223372036854775806'])
def test_generation_accepts_exact_decimal_strings(value):
    assert browser_auth._generation(value) == int(value)


@pytest.mark.asyncio
async def test_stale_login_generation_returns_conflict_without_cookie(asgi_app, monkeypatch):
    monkeypatch.setattr(browser_auth, 'login_retry_after', AsyncMock(return_value=0))
    auth = AsyncMock(side_effect=browser_auth.FamilyConflict())
    monkeypatch.setattr(browser_auth, '_authenticate', auth)
    async with client(asgi_app) as http:
        result = await http.post('/api/v1/auth/login', headers=bound_headers()[1],
                                 json={'username': 'user', 'password': 'secret', 'generation': '7'})
    assert result.status_code == 409
    assert 'set-cookie' not in result.headers
    assert auth.await_args.args[3] == 7


@pytest.mark.asyncio
async def test_bootstrap_cookie_is_deterministic_separate_and_committed(asgi_app, monkeypatch):
    session = AsyncMock()
    session.__aenter__.return_value = session
    monkeypatch.setattr(browser_auth, 'AsyncSessionLocal', lambda: session)
    create = AsyncMock()
    monkeypatch.setattr(browser_auth, 'bootstrap_family', create)
    async with client(asgi_app) as http:
        first = await http.post('/api/v1/auth/bootstrap', headers=HEADERS)
        second = await http.post('/api/v1/auth/bootstrap', headers=HEADERS)
    assert first.status_code == second.status_code == 204
    assert first.headers['set-cookie'] == second.headers['set-cookie']
    cookie = first.headers['set-cookie']
    assert 'math_family=' in cookie and 'math_session=' not in cookie
    assert 'HttpOnly' in cookie and 'Path=/api/v1' in cookie and 'SameSite=lax' in cookie
    assert 'Max-Age=2592000' in cookie
    assert session.commit.await_count == 2
    assert create.await_args.args == (session, bound_headers()[0])


@pytest.mark.asyncio
async def test_bootstrap_does_not_issue_cookie_when_commit_failed(asgi_app, monkeypatch):
    session = AsyncMock()
    session.__aenter__.return_value = session
    session.commit.side_effect = RuntimeError('commit failed')
    monkeypatch.setattr(browser_auth, 'AsyncSessionLocal', lambda: session)
    monkeypatch.setattr(browser_auth, 'bootstrap_family', AsyncMock())
    async with client(asgi_app) as http:
        result = await http.post('/api/v1/auth/bootstrap', headers=HEADERS)
    assert result.status_code == 503
    assert 'set-cookie' not in result.headers
    session.rollback.assert_awaited_once()


@pytest.mark.asyncio
async def test_context_requires_installation_cookie_roundtrip(asgi_app, monkeypatch):
    session = AsyncMock()
    session.__aenter__.return_value = session
    monkeypatch.setattr(browser_auth, 'AsyncSessionLocal', lambda: session)
    generation = AsyncMock(return_value=123)
    monkeypatch.setattr(browser_auth, 'family_generation', generation)
    async with client(asgi_app) as http:
        missing = await http.get('/api/v1/auth/context', headers=HEADERS)
        correct = await http.get('/api/v1/auth/context', headers=bound_headers()[1])
    assert missing.status_code == 401
    assert correct.status_code == 200 and correct.json() == {'generation': '123'}
    generation.assert_awaited_once_with(session, bound_headers()[0])


@pytest.mark.asyncio
@pytest.mark.parametrize('body', [
    {}, {'request_id': 1}, {'request_id': LOGOUT_ID.upper()},
    {'request_id': str(USER_ID)}, {'request_id': LOGOUT_ID, 'extra': True},
])
async def test_logout_rejects_invalid_request_ids_before_store(asgi_app, monkeypatch, body):
    store = AsyncMock()
    monkeypatch.setattr(browser_auth, 'logout_family', store)
    async with client(asgi_app) as http:
        result = await http.post('/api/v1/auth/logout', headers=bound_headers()[1], json=body)
    assert result.status_code == 400
    assert 'set-cookie' not in result.headers
    store.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize('body', [
    {'username': 'user', 'password': 123, 'generation': '0'},
    {'username': 'user', 'password': '\ud800', 'generation': '0'},
    {'username': 'user', 'password': 'x' * 1025, 'generation': '0'},
    {'username': 'user', 'password': 'secret', 'generation': 0},
])
async def test_login_rejects_malformed_values_before_auth(asgi_app, monkeypatch, body):
    auth = AsyncMock()
    monkeypatch.setattr(browser_auth, '_authenticate', auth)
    async with client(asgi_app) as http:
        result = await http.post('/api/v1/auth/login', headers={**bound_headers()[1], 'Content-Type': 'application/json'},
                                 content=json.dumps(body).encode())
    assert result.status_code == 400
    auth.assert_not_awaited()


def test_should_renew_session_throttles_and_skips_short_sessions():
    base = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    long_session = BrowserSession(
        token_digest="a" * 64, user_id=USER_ID, family_id="f" * 64, generation=1,
        created_at=base, expires_at=base + store.SESSION_LIFETIME,
    )
    assert not store.should_renew_session(long_session, base + timedelta(hours=11, minutes=59))
    assert store.should_renew_session(long_session, base + timedelta(hours=12))

    renewed_session = BrowserSession(
        token_digest="a" * 64, user_id=USER_ID, family_id="f" * 64, generation=1,
        created_at=base, expires_at=base + timedelta(hours=12) + store.SESSION_LIFETIME,
    )
    assert not store.should_renew_session(renewed_session, base + timedelta(hours=23, minutes=59))
    assert store.should_renew_session(renewed_session, base + timedelta(hours=24))

    short_session = BrowserSession(
        token_digest="b" * 64, user_id=USER_ID, family_id="f" * 64, generation=1,
        created_at=base, expires_at=base + timedelta(seconds=15),
    )
    assert not store.should_renew_session(short_session, base + timedelta(seconds=10))


@pytest.mark.asyncio
async def test_renew_session_if_needed_skips_or_executes_guarded_update(monkeypatch):
    base = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    browser_session = BrowserSession(
        token_digest="a" * 64, user_id=USER_ID, family_id="f" * 64, generation=3,
        created_at=base, expires_at=base + store.SESSION_LIFETIME,
    )
    db = AsyncMock()

    monkeypatch.setattr(store, "_now", lambda: base + timedelta(hours=2))
    assert await store.renew_session_if_needed(db, browser_session) is None
    db.execute.assert_not_awaited()

    now = base + timedelta(days=2)
    expected_expiry = now + store.SESSION_LIFETIME
    monkeypatch.setattr(store, "_now", lambda: now)

    hit_result = MagicMock()
    hit_result.scalar_one_or_none.return_value = expected_expiry
    db.execute.return_value = hit_result
    assert await store.renew_session_if_needed(db, browser_session) == expected_expiry
    db.execute.assert_awaited_once()
    stmt = db.execute.await_args.args[0]
    assert isinstance(stmt, Update)
    sql = str(stmt)
    assert "browser_sessions.revoked_at IS NULL" in sql
    assert "browser_sessions.expires_at >" in sql
    assert "browser_sessions.expires_at <" in sql
    assert "browser_families" in sql and "users" in sql

    db.execute.reset_mock()
    miss_result = MagicMock()
    miss_result.scalar_one_or_none.return_value = None
    db.execute.return_value = miss_result
    assert await store.renew_session_if_needed(db, browser_session) is None
    db.execute.assert_awaited_once()
