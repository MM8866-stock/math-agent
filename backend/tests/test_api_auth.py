"""共享题库身份契约测试。"""

import dataclasses
import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from cryptography.fernet import Fernet
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient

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
        self.headers = {}
        if authorization is not None:
            self.headers["Authorization"] = authorization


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
async def test_auth_bypass_does_not_override_explicit_regular_user_token(monkeypatch):
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "1")
    token = _encode({"user_id": str(USER_ID), "role": "user"})

    identity = await get_current_identity(_Request(f"Bearer {token}"))

    assert identity == Identity(user_id=USER_ID, role=UserRole.user)
    with pytest.raises(BusinessError) as exc_info:
        require_admin(identity)
    assert exc_info.value.code == ErrorCode.PERMISSION_DENIED
    assert http_status_for(exc_info.value.code) == 403


@pytest.mark.asyncio
async def test_auth_bypass_falls_back_to_settings_when_process_env_is_absent(
    monkeypatch,
):
    monkeypatch.setitem(settings.__dict__, "AUTH_BYPASS_FOR_TEST", "1")
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)

    identity = await get_current_identity(_Request())

    assert identity.role == UserRole.admin
    assert identity.user_id == USER_ID


@pytest.mark.asyncio
async def test_process_env_explicitly_disables_settings_auth_bypass(monkeypatch):
    monkeypatch.setitem(settings.__dict__, "AUTH_BYPASS_FOR_TEST", "1")
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "0")

    with pytest.raises(BusinessError) as exc_info:
        await get_current_identity(_Request())

    assert exc_info.value.code == ErrorCode.INVALID_TOKEN


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "environment",
    ["production", "Production", "PRODUCTION", " production "],
)
async def test_auth_bypass_never_enables_in_production(monkeypatch, environment):
    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "1")
    monkeypatch.setattr(settings, "ENV", environment)

    with pytest.raises(BusinessError) as exc_info:
        await get_current_identity(_Request())

    assert exc_info.value.code == ErrorCode.INVALID_TOKEN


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


@pytest.mark.parametrize("secret", ["", "   ", "short-secret"])
def test_empty_or_short_jwt_secret_rejected_in_production(secret):
    from app.config import Settings

    with pytest.raises(ValueError) as exc_info:
        Settings(
            _env_file=None,
            ENV="production",
            JWT_SECRET=secret,
            MODEL_SECRET_ENCRYPTION_KEY=Fernet.generate_key().decode(),
        )

    assert "JWT_SECRET" in str(exc_info.value)


def test_weak_jwt_secret_allowed_in_development():
    from app.config import Settings, WEAK_JWT_SECRET

    development_settings = Settings(ENV="development", JWT_SECRET=WEAK_JWT_SECRET)

    assert development_settings.JWT_SECRET == WEAK_JWT_SECRET


def test_strong_jwt_secret_allowed_in_production():
    from app.config import Settings

    production_settings = Settings(
        ENV="production",
        JWT_SECRET=TEST_JWT_SECRET,
        MODEL_SECRET_ENCRYPTION_KEY=Fernet.generate_key().decode(),
    )

    assert production_settings.JWT_SECRET == TEST_JWT_SECRET


def test_settings_accept_complete_native_env_without_extra_fields(tmp_path, monkeypatch):
    from app.config import Settings

    for key in (
        "POSTGRES_USER",
        "POSTGRES_PASSWORD",
        "POSTGRES_DB",
        "DATABASE_URL_ASYNC",
        "DATABASE_URL_SYNC",
        "REDIS_URL",
        "AUTH_BYPASS_FOR_TEST",
        "MINERU_TOKEN",
        "SILICONFLOW_API_KEY",
        "LLM_ANALYZER_API_KEY",
        "MODEL_SECRET_ENCRYPTION_KEY",
    ):
        monkeypatch.delenv(key, raising=False)

    env_path = tmp_path / ".env"
    env_path.write_text(
        "POSTGRES_USER=postgres\n"
        "POSTGRES_PASSWORD=fixture-password\n"
        "POSTGRES_DB=questionbank\n"
        "DATABASE_URL_ASYNC=postgresql+asyncpg://postgres:fixture-password@127.0.0.1:5432/questionbank\n"
        "DATABASE_URL_SYNC=postgresql+psycopg2://postgres:fixture-password@127.0.0.1:5432/questionbank\n"
        "REDIS_URL=redis://127.0.0.1:6379/0\n"
        "AUTH_BYPASS_FOR_TEST=1\n"
        "MINERU_TOKEN=fixture-mineru\n"
        "SILICONFLOW_API_KEY=fixture-siliconflow\n"
        "LLM_ANALYZER_API_KEY=fixture-siliconflow\n"
        f"MODEL_SECRET_ENCRYPTION_KEY={Fernet.generate_key().decode()}\n",
        encoding="utf-8",
    )

    native_settings = Settings(_env_file=env_path)

    assert native_settings.POSTGRES_USER == "postgres"
    assert native_settings.POSTGRES_PASSWORD == "fixture-password"
    assert native_settings.POSTGRES_DB == "questionbank"
    assert native_settings.AUTH_BYPASS_FOR_TEST == "1"
    assert native_settings.SILICONFLOW_API_KEY == "fixture-siliconflow"


def test_settings_still_reject_unknown_env_keys(tmp_path):
    from app.config import Settings

    env_path = tmp_path / ".env"
    env_path.write_text("MISSPELLED_DATABASE_SETTING=value\n", encoding="utf-8")

    with pytest.raises(ValueError):
        Settings(_env_file=env_path)


@pytest.fixture
def auth_test_app() -> FastAPI:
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
