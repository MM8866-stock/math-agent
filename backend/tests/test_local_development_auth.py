"""ASGI coverage for the local development identity and its request boundary."""

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock
from uuid import UUID

import pytest
from fastapi import Depends, FastAPI, Request
from fastapi.responses import JSONResponse
from httpx import ASGITransport, AsyncClient

from app.api import browser_auth, dependencies
from app.auth import local_development
from app.models.browser_auth import User
from app.utils.errors import BusinessError, ErrorCode


OWNER_ID = UUID("6ed6bb12-daa1-4044-949f-e7d7f7b834a2")
ORIGIN = "http://127.0.0.1:3000"
SAME_ORIGIN = {
    "Sec-Fetch-Site": "same-origin",
    "Referer": ORIGIN + "/questions",
    "X-Browser-Installation": "A" * 43,
}


@pytest.fixture
def local_app(monkeypatch, tmp_path):
    settings = local_development.settings
    monkeypatch.setattr(settings, "ENV", "development")
    monkeypatch.setattr(settings, "BROWSER_AUTH_ORIGIN", ORIGIN)
    monkeypatch.setattr(settings, "BROWSER_AUTH_ALLOW_LOCAL_HTTP", True)
    monkeypatch.setattr(settings, "BROWSER_AUTH_FAMILY_KEY", "A" * 43)
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)
    monkeypatch.setattr(settings, "AUTH_BYPASS_FOR_TEST", "0")
    marker = tmp_path / "local-development-access"
    marker.write_text(f"{OWNER_ID}\n", encoding="ascii")
    marker.chmod(0o600)
    monkeypatch.setattr(local_development, "ACCESS_FILE", marker)
    user = SimpleNamespace(id=OWNER_ID, display_name="本机用户", enabled=True, role="user")
    db = AsyncMock()
    db.__aenter__.return_value = db
    db.get.return_value = user
    monkeypatch.setattr(local_development, "AsyncSessionLocal", lambda: db)

    app = FastAPI()
    app.include_router(browser_auth.router, prefix="/api/v1")

    @app.exception_handler(BusinessError)
    async def auth_error(_request: Request, error: BusinessError):
        status = 403 if error.code == ErrorCode.PERMISSION_DENIED else 401
        return JSONResponse(status_code=status, content={})

    @app.api_route("/identity", methods=["GET", "POST"])
    async def identity(user=Depends(dependencies.get_current_identity)):
        return {"id": str(user.user_id), "role": user.role}

    @app.get("/admin")
    async def admin(_user=Depends(dependencies.require_admin)):
        return {}

    return SimpleNamespace(app=app, marker=marker, db=db, user=user, settings=settings)


def client(local_app, remote="127.0.0.1"):
    return AsyncClient(
        transport=ASGITransport(app=local_app.app, client=(remote, 12345)),
        base_url="http://127.0.0.1:8000",
        headers=SAME_ORIGIN,
    )


@pytest.mark.asyncio
async def test_valid_browser_cookie_resumes_after_local_mode_is_disabled(local_app, monkeypatch):
    _, family_cookie = browser_auth.installation_family(Request({
        "type": "http", "headers": [(b"x-browser-installation", b"A" * 43)],
    }))
    admin_id = UUID("ac536aa9-46c5-46f7-b4ff-f60d171ec1aa")
    admin_user = SimpleNamespace(id=admin_id, display_name="管理员", role="admin")
    expires = SimpleNamespace(
        created_at=datetime(2029, 12, 2, tzinfo=timezone.utc),
        expires_at=datetime(2030, 1, 1, tzinfo=timezone.utc),
    )
    valid_cookie = AsyncMock(return_value=(admin_user, expires))
    session = AsyncMock()
    session.__aenter__.return_value = session
    for module in (browser_auth, dependencies):
        monkeypatch.setattr(module, "AsyncSessionLocal", lambda: session)
        monkeypatch.setattr(module, "get_session_user", valid_cookie)

    headers = {"Cookie": f"math_family={family_cookie}; math_session={'B' * 43}"}
    async with client(local_app) as http:
        me = await http.get("/api/v1/auth/me", headers=headers)
        resource = await http.get("/identity", headers=headers)
        admin = await http.get("/admin", headers=headers)
        valid_cookie.assert_not_awaited()
        local_app.marker.unlink()
        normal_me = await http.get("/api/v1/auth/me", headers=headers)
        normal_resource = await http.get("/identity", headers=headers)

    assert me.status_code == resource.status_code == 200
    assert me.json() == {
        "id": str(OWNER_ID), "display_name": "本机用户", "role": "user",
        "expires_at": None, "local_development": True,
    }
    assert me.headers["cache-control"] == "no-store"
    assert "set-cookie" not in me.headers
    assert resource.json() == {"id": str(OWNER_ID), "role": "user"}
    assert admin.status_code == 403
    assert normal_me.json()["id"] == str(admin_id)
    assert "local_development" not in normal_me.json()
    assert normal_resource.json() == {"id": str(admin_id), "role": "admin"}
    local_app.db.get.assert_awaited_with(User, OWNER_ID)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "headers,remote,status",
    [
        ({"Sec-Fetch-Site": "cross-site"}, "127.0.0.1", 401),
        ({"Sec-Fetch-Site": "same-site"}, "127.0.0.1", 401),
        ({"Sec-Fetch-Site": "none"}, "127.0.0.1", 401),
        ({"Sec-Fetch-Site": ""}, "127.0.0.1", 401),
        ({"Origin": "http://localhost:3000"}, "127.0.0.1", 401),
        ({"Referer": "http://127.0.0.1:8000/api/docs"}, "127.0.0.1", 401),
        ({"Referer": ""}, "127.0.0.1", 401),
        ({"Host": "example.invalid"}, "127.0.0.1", 403),
        ({"X-Forwarded-For": "127.0.0.1"}, "192.0.2.10", 401),
        ({"Authorization": "Bearer bad-token"}, "127.0.0.1", 401),
    ],
)
async def test_ineligible_requests_do_not_resolve_the_local_account(local_app, headers, remote, status):
    async with client(local_app, remote) as http:
        response = await http.get("/identity", headers=headers)
    assert response.status_code == status
    local_app.db.get.assert_not_awaited()


@pytest.mark.asyncio
async def test_local_write_keeps_the_existing_csrf_boundary(local_app):
    async with client(local_app) as http:
        no_csrf = await http.post("/identity", headers={"Origin": ORIGIN})
        no_origin = await http.post("/identity", headers={"X-CSRF-Request": "1"})
        same_origin = await http.post("/identity", headers={"Origin": ORIGIN, "X-CSRF-Request": "1"})
    assert no_csrf.status_code == no_origin.status_code == 403
    assert same_origin.status_code == 200
    local_app.db.get.assert_awaited_once_with(User, OWNER_ID)


@pytest.mark.asyncio
async def test_remove_marker_revokes_password_free_access_on_the_next_request(local_app):
    async with client(local_app) as http:
        assert (await http.get("/identity")).status_code == 200
        local_app.marker.unlink()
        assert (await http.get("/identity")).status_code == 401
        assert (await http.get("/api/v1/auth/me")).status_code == 401
    local_app.db.get.assert_awaited_once_with(User, OWNER_ID)


@pytest.mark.asyncio
@pytest.mark.parametrize("condition", ["production", "test", "unsafe_mode", "bad_marker", "symlink"])
async def test_marker_is_not_enough_without_the_local_development_conditions(local_app, condition):
    if condition in {"production", "test"}:
        local_app.settings.ENV = condition
    elif condition == "unsafe_mode":
        local_app.marker.chmod(0o644)
    elif condition == "bad_marker":
        local_app.marker.write_text("invalid", encoding="ascii")
    else:
        target = local_app.marker.with_name("external-grant")
        local_app.marker.rename(target)
        local_app.marker.symlink_to(target)
    async with client(local_app) as http:
        assert (await http.get("/identity")).status_code == 401
    local_app.db.get.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled,role", [(False, "user"), (True, "admin")])
async def test_disabled_or_promoted_account_does_not_get_local_access(local_app, enabled, role):
    local_app.user.enabled = enabled
    local_app.user.role = role
    async with client(local_app) as http:
        assert (await http.get("/identity")).status_code == 401
        assert (await http.get("/api/v1/auth/me")).status_code == 401
