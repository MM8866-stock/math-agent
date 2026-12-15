"""共享题库身份契约测试。"""

import dataclasses
import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient
from starlette.datastructures import Headers

from app.api.dependencies import (
    Identity,
    UserRole,
    get_current_identity,
    require_admin,
)
from app.config import settings
from app.main import business_error_handler
from app.utils.errors import BusinessError, ErrorCode, http_status_for

USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
TEST_JWT_SECRET = "test-jwt-secret-at-least-64-bytes-long-for-all-hmac-algorithms-1234"


class _Request:
    def __init__(self, authorization: str | None = None) -> None:
        self.headers = Headers({"Authorization": authorization} if authorization is not None else {})
        self.method = "GET"


def _encode(claims: dict, secret: str = TEST_JWT_SECRET) -> str:
    payload = {
        "exp": datetime.now(timezone.utc) + timedelta(hours=1),
        **claims,
    }
    return jwt.encode(payload, secret, algorithm=settings.JWT_ALGORITHM)


@pytest.fixture(autouse=True)
def _jwt_secret(monkeypatch):
    monkeypatch.setattr(settings, "JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.setitem(settings.__dict__, "AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("role", "expected_role"),
    [("admin", UserRole.admin), ("user", UserRole.user)],
)
async def test_identity_contains_only_user_id_and_role(role, expected_role):
    """校验解析出的身份只含 user_id 与 role，不附带 tenant 等额外字段。"""
    token = _encode({"user_id": str(USER_ID), "role": role})

    identity = await get_current_identity(_Request(f"Bearer {token}"))

    assert identity == Identity(user_id=USER_ID, role=expected_role)
    assert {field.name for field in dataclasses.fields(identity)} == {"user_id", "role"}
    assert not hasattr(identity, "tenant_id")


@pytest.mark.asyncio
async def test_missing_role_defaults_to_user_for_legacy_token():
    """校验旧版无 role 声明的 token 按 user 角色处理。"""
    token = _encode({"user_id": str(USER_ID)})

    identity = await get_current_identity(_Request(f"Bearer {token}"))

    assert identity == Identity(user_id=USER_ID, role=UserRole.user)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "dummy_request",
    [
        _Request(),
        _Request(""),
        _Request("Token abc"),
        _Request("Bearer "),
    ],
)
async def test_missing_or_empty_bearer_token_returns_invalid_token(dummy_request):
    """校验缺失或空 Bearer 头返回 INVALID_TOKEN（401）。"""
    with pytest.raises(BusinessError) as exc_info:
        await get_current_identity(dummy_request)

    assert exc_info.value.code == ErrorCode.INVALID_TOKEN
    assert http_status_for(exc_info.value.code) == 401


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "claims",
    [
        {"role": "user"},
        {"user_id": "not-a-uuid", "role": "user"},
        {"user_id": str(USER_ID), "role": "owner"},
    ],
)
async def test_invalid_identity_claims_return_invalid_token(claims):
    """校验非法身份声明的 token 被拒绝为 INVALID_TOKEN（401）。"""
    token = _encode(claims)

    with pytest.raises(BusinessError) as exc_info:
        await get_current_identity(_Request(f"Bearer {token}"))

    assert exc_info.value.code == ErrorCode.INVALID_TOKEN
    assert http_status_for(exc_info.value.code) == 401


@pytest.mark.asyncio
async def test_expired_token_returns_invalid_token():
    """校验已过期 token 返回 INVALID_TOKEN。"""
    token = _encode(
        {
            "user_id": str(USER_ID),
            "role": "user",
            "exp": datetime.now(timezone.utc) - timedelta(seconds=1),
        }
    )

    with pytest.raises(BusinessError) as exc_info:
        await get_current_identity(_Request(f"Bearer {token}"))

    assert exc_info.value.code == ErrorCode.INVALID_TOKEN


@pytest.mark.asyncio
async def test_bad_signature_returns_invalid_token():
    """校验签名不匹配的 token 返回 INVALID_TOKEN。"""
    token = _encode(
        {"user_id": str(USER_ID), "role": "user"},
        secret="different-test-secret-at-least-64-bytes-long-for-all-hmac-algorithms",
    )

    with pytest.raises(BusinessError) as exc_info:
        await get_current_identity(_Request(f"Bearer {token}"))

    assert exc_info.value.code == ErrorCode.INVALID_TOKEN


def test_require_admin_returns_same_admin_identity():
    """校验管理员身份通过 require_admin 时原样返回。"""
    identity = Identity(user_id=USER_ID, role=UserRole.admin)

    assert require_admin(identity) is identity


def test_require_admin_rejects_regular_user_with_403():
    """校验普通用户走管理员依赖时抛 PERMISSION_DENIED（403）。"""
    identity = Identity(user_id=USER_ID, role=UserRole.user)

    with pytest.raises(BusinessError) as exc_info:
        require_admin(identity)

    assert exc_info.value.code == ErrorCode.PERMISSION_DENIED
    assert http_status_for(exc_info.value.code) == 403


@pytest.mark.asyncio
async def test_auth_bypass_strict_one_returns_fixed_admin(monkeypatch):
    """校验 AUTH_BYPASS_FOR_TEST=1 时直接返回固定管理员身份。"""
    monkeypatch.setattr("app.api.dependencies.isolated_settings", lambda: None)
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "1")

    identity = await get_current_identity(_Request())

    assert identity.role == UserRole.admin
    assert identity.user_id == USER_ID


@pytest.mark.asyncio
async def test_auth_bypass_falls_back_to_settings_when_process_env_is_absent(
    monkeypatch,
):
    """校验进程环境变量缺失时回落到 settings 中的 AUTH_BYPASS_FOR_TEST。"""
    monkeypatch.setitem(settings.__dict__, "AUTH_BYPASS_FOR_TEST", "1")
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)

    identity = await get_current_identity(_Request())

    assert identity.role == UserRole.admin
    assert identity.user_id == USER_ID


@pytest.mark.asyncio
async def test_process_env_explicitly_disables_settings_auth_bypass(monkeypatch):
    """校验进程环境变量为 0 时显式关闭 settings 里的绕过开关。"""
    monkeypatch.setattr("app.api.dependencies.isolated_settings", lambda: None)
    monkeypatch.setitem(settings.__dict__, "AUTH_BYPASS_FOR_TEST", "1")
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "0")

    with pytest.raises(BusinessError) as exc_info:
        await get_current_identity(_Request())

    assert exc_info.value.code == ErrorCode.INVALID_TOKEN


@pytest.mark.asyncio
async def test_isolated_auth_ignores_process_bypass(monkeypatch):
    monkeypatch.setattr("app.api.dependencies.isolated_settings", lambda: {})
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "1")
    with pytest.raises(BusinessError) as exc_info:
        await get_current_identity(_Request())
    assert exc_info.value.code == ErrorCode.INVALID_TOKEN


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "environment",
    ["production", "Production", "PRODUCTION", " production "],
)
async def test_auth_bypass_never_enables_in_production(monkeypatch, environment):
    """校验生产环境即使开启绕过开关也仍要求合法 token。"""
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "1")
    monkeypatch.setattr(settings, "ENV", environment)

    with pytest.raises(BusinessError) as exc_info:
        await get_current_identity(_Request())

    assert exc_info.value.code == ErrorCode.INVALID_TOKEN


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["0", "false"])
async def test_auth_bypass_other_values_do_not_enable(monkeypatch, value):
    """校验 "0"/"false" 等取值不会启用鉴权绕过。"""
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", value)

    with pytest.raises(BusinessError) as exc_info:
        await get_current_identity(_Request())

    assert exc_info.value.code == ErrorCode.INVALID_TOKEN


@pytest.mark.asyncio
async def test_explicit_invalid_or_ambiguous_authorization_never_falls_back(monkeypatch):
    """显式无效或重复 Authorization 不能降级 Cookie 或测试旁路。"""
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "1")
    request = _Request()
    for raw_headers in (
        [(b"authorization", b"Token malformed"), (b"cookie", b"math_session=opaque")],
        [(b"authorization", b"Bearer first"), (b"authorization", b"Bearer second")],
    ):
        request.headers = Headers(raw=raw_headers)
        with pytest.raises(BusinessError) as exc_info:
            await get_current_identity(request)
        assert exc_info.value.code == ErrorCode.INVALID_TOKEN


@pytest.fixture
def auth_test_app() -> FastAPI:
    """构造带 /identity 与 /admin 路由的测试应用，用于验证鉴权接线。"""
    app = FastAPI()
    app.add_exception_handler(BusinessError, business_error_handler)

    @app.get("/identity")
    async def identity_route(identity: Identity = Depends(get_current_identity)):
        return {"user_id": str(identity.user_id), "role": identity.role.value}

    @app.get("/admin")
    async def admin_route(identity: Identity = Depends(require_admin)):
        return {"user_id": str(identity.user_id), "role": identity.role.value}

    return app


@pytest.mark.asyncio
async def test_http_auth_wiring_returns_401_403_and_200(auth_test_app):
    """校验 HTTP 层匿名 401、普通用户 403、管理员 200 的完整鉴权链路。"""
    transport = ASGITransport(app=auth_test_app)
    user_token = _encode({"user_id": str(USER_ID), "role": "user"})
    admin_token = _encode({"user_id": str(USER_ID), "role": "admin"})

    async with AsyncClient(transport=transport, base_url="http://test") as client:
        anonymous_response = await client.get("/identity")
        user_response = await client.get(
            "/admin", headers={"Authorization": f"Bearer {user_token}"}
        )
        admin_response = await client.get(
            "/admin", headers={"Authorization": f"Bearer {admin_token}"}
        )

    assert anonymous_response.status_code == 401
    assert anonymous_response.json()["error"]["code"] == "INVALID_TOKEN"
    assert user_response.status_code == 403
    assert user_response.json()["error"]["code"] == "PERMISSION_DENIED"
    assert admin_response.status_code == 200
    assert admin_response.json() == {"user_id": str(USER_ID), "role": "admin"}
    assert auth_test_app.dependency_overrides == {}
