"""共享题库身份契约测试。"""

import dataclasses
import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest

from app.api.dependencies import (
    Identity,
    UserRole,
    get_current_identity,
    require_admin,
)
from app.config import settings
from app.utils.errors import BusinessError, ErrorCode, http_status_for

USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
TEST_JWT_SECRET = "test-jwt-secret-at-least-64-bytes-long-for-all-hmac-algorithms-1234"


class _Request:
    def __init__(self, authorization: str | None = None) -> None:
        self.headers = {}
        if authorization is not None:
            self.headers["Authorization"] = authorization


def _encode(claims: dict, secret: str = TEST_JWT_SECRET) -> str:
    return jwt.encode(claims, secret, algorithm=settings.JWT_ALGORITHM)


@pytest.fixture(autouse=True)
def _jwt_secret(monkeypatch):
    monkeypatch.setattr(settings, "JWT_SECRET", TEST_JWT_SECRET)
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("role", "expected_role"),
    [("admin", UserRole.admin), ("user", UserRole.user)],
)
async def test_identity_contains_only_user_id_and_role(role, expected_role):
    token = _encode({"user_id": str(USER_ID), "role": role})

    identity = await get_current_identity(_Request(f"Bearer {token}"))

    assert identity == Identity(user_id=USER_ID, role=expected_role)
    assert {field.name for field in dataclasses.fields(identity)} == {"user_id", "role"}
    assert not hasattr(identity, "tenant_id")


@pytest.mark.asyncio
async def test_missing_role_defaults_to_user_for_legacy_token():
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
    token = _encode(claims)

    with pytest.raises(BusinessError) as exc_info:
        await get_current_identity(_Request(f"Bearer {token}"))

    assert exc_info.value.code == ErrorCode.INVALID_TOKEN
    assert http_status_for(exc_info.value.code) == 401


@pytest.mark.asyncio
async def test_expired_token_returns_invalid_token():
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
    token = _encode(
        {"user_id": str(USER_ID), "role": "user"},
        secret="different-test-secret-at-least-64-bytes-long-for-all-hmac-algorithms",
    )

    with pytest.raises(BusinessError) as exc_info:
        await get_current_identity(_Request(f"Bearer {token}"))

    assert exc_info.value.code == ErrorCode.INVALID_TOKEN


def test_require_admin_returns_same_admin_identity():
    identity = Identity(user_id=USER_ID, role=UserRole.admin)

    assert require_admin(identity) is identity


def test_require_admin_rejects_regular_user_with_403():
    identity = Identity(user_id=USER_ID, role=UserRole.user)

    with pytest.raises(BusinessError) as exc_info:
        require_admin(identity)

    assert exc_info.value.code == ErrorCode.PERMISSION_DENIED
    assert http_status_for(exc_info.value.code) == 403


@pytest.mark.asyncio
async def test_auth_bypass_strict_one_returns_fixed_admin(monkeypatch):
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "1")

    identity = await get_current_identity(_Request())

    assert identity.role == UserRole.admin
    assert identity.user_id == USER_ID


@pytest.mark.asyncio
@pytest.mark.parametrize("value", ["0", "false"])
async def test_auth_bypass_other_values_do_not_enable(monkeypatch, value):
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", value)

    with pytest.raises(BusinessError) as exc_info:
        await get_current_identity(_Request())

    assert exc_info.value.code == ErrorCode.INVALID_TOKEN


def test_weak_jwt_secret_rejected_in_production():
    from app.config import Settings, WEAK_JWT_SECRET

    with pytest.raises(ValueError) as exc_info:
        Settings(ENV="production", JWT_SECRET=WEAK_JWT_SECRET)

    assert "JWT_SECRET" in str(exc_info.value)


def test_weak_jwt_secret_allowed_in_development():
    from app.config import Settings, WEAK_JWT_SECRET

    development_settings = Settings(ENV="development", JWT_SECRET=WEAK_JWT_SECRET)

    assert development_settings.JWT_SECRET == WEAK_JWT_SECRET


def test_strong_jwt_secret_allowed_in_production():
    from app.config import Settings

    production_settings = Settings(ENV="production", JWT_SECRET=TEST_JWT_SECRET)

    assert production_settings.JWT_SECRET == TEST_JWT_SECRET
