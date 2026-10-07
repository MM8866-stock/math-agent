"""共享题库 JWT 签发与解码安全测试。"""

import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest

from app.config import settings
from app.utils.errors import BusinessError, ErrorCode
from app.utils.security import create_jwt_token, decode_jwt_token

USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
TEST_JWT_SECRET = "test-jwt-secret-at-least-64-bytes-long-for-all-hmac-algorithms-1234"


@pytest.fixture(autouse=True)
def _jwt_secret(monkeypatch):
    monkeypatch.setattr(settings, "JWT_SECRET", TEST_JWT_SECRET)


@pytest.mark.parametrize("role", ["admin", "user"])
def test_create_token_contains_only_shared_identity_and_exp(role):
    """校验签发的 token 只含 user_id、role 与 exp，不含租户信息。"""
    token = create_jwt_token(str(USER_ID), role)

    payload = decode_jwt_token(token)

    assert payload["user_id"] == str(USER_ID)
    assert payload["role"] == role
    assert "exp" in payload
    assert "tenant_id" not in payload
    assert set(payload) == {"user_id", "role", "exp"}


@pytest.mark.parametrize(
    "claims",
    [
        {"user_id": str(USER_ID), "role": "user"},
        {"user_id": str(USER_ID), "role": "user", "exp": "not-a-timestamp"},
        {"user_id": str(USER_ID), "role": "user", "exp": None},
    ],
)
def test_decode_requires_valid_exp_claim(claims):
    """校验缺少合法 exp 声明的 token 被拒绝。"""
    token = jwt.encode(claims, TEST_JWT_SECRET, algorithm=settings.JWT_ALGORITHM)

    with pytest.raises(BusinessError) as exc_info:
        decode_jwt_token(token)

    assert exc_info.value.code == ErrorCode.INVALID_TOKEN


@pytest.mark.parametrize(
    "token",
    [
        jwt.encode(
            {
                "user_id": str(USER_ID),
                "role": "admin",
                "exp": datetime.now(timezone.utc) + timedelta(hours=1),
            },
            key="",
            algorithm="none",
        ),
        jwt.encode(
            {
                "user_id": str(USER_ID),
                "role": "admin",
                "exp": datetime.now(timezone.utc) + timedelta(hours=1),
            },
            key=TEST_JWT_SECRET,
            algorithm="HS384",
        ),
    ],
)
def test_decode_rejects_none_and_algorithm_downgrade(token):
    """校验拒绝 none 算法与算法降级攻击。"""
    with pytest.raises(BusinessError) as exc_info:
        decode_jwt_token(token)

    assert exc_info.value.code == ErrorCode.INVALID_TOKEN
