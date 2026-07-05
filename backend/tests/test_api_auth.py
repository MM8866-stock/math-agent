"""文件写接口鉴权测试：匿名拒绝、合法令牌通过和鉴权旁路。"""

import uuid
from datetime import datetime, timedelta, timezone

import jwt
import pytest
from httpx import AsyncClient

from app.api.dependencies import get_current_identity
from app.config import settings
from app.utils.security import create_jwt_token
from tests.conftest import TENANT_ID, USER_ID


def _encode_claims(claims: dict) -> str:
    """用项目签名配置直接签发一个自定义 claim 的令牌。

    参数:
        claims: 写入令牌载荷的字段。

    返回:
        已签名的令牌字符串。
    """

    # 复用生产同一把密钥和算法，保证签名合法、只在 claim 内容上做文章。
    return jwt.encode(claims, settings.JWT_SECRET, algorithm=settings.JWT_ALGORITHM)


@pytest.mark.asyncio
class TestFileUploadAuth:
    async def test_upload_without_token_returns_401(
        self, unauthenticated_client: AsyncClient
    ):
        """缺少令牌的匿名上传必须被拒绝。"""
        resp = await unauthenticated_client.post(
            "/api/v1/files/upload",
            files={"file": ("anon.pdf", b"%PDF-1.4\n", "application/pdf")},
        )

        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "INVALID_TOKEN"

    async def test_upload_with_malformed_header_returns_401(
        self, unauthenticated_client: AsyncClient
    ):
        """Authorization 头格式错误同样按无效令牌处理。"""
        resp = await unauthenticated_client.post(
            "/api/v1/files/upload",
            files={"file": ("anon.pdf", b"%PDF-1.4\n", "application/pdf")},
            headers={"Authorization": "Token abc"},
        )

        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "INVALID_TOKEN"

    async def test_upload_with_invalid_token_returns_401(
        self, unauthenticated_client: AsyncClient
    ):
        """签名非法的令牌必须被拒绝。"""
        resp = await unauthenticated_client.post(
            "/api/v1/files/upload",
            files={"file": ("anon.pdf", b"%PDF-1.4\n", "application/pdf")},
            headers={"Authorization": "Bearer not-a-real-jwt"},
        )

        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "INVALID_TOKEN"

    async def test_upload_with_missing_claim_returns_401(
        self, unauthenticated_client: AsyncClient
    ):
        """签名合法但缺少 tenant_id claim 的令牌必须被拒绝。"""
        token = _encode_claims({"user_id": str(USER_ID)})
        resp = await unauthenticated_client.post(
            "/api/v1/files/upload",
            files={"file": ("anon.pdf", b"%PDF-1.4\n", "application/pdf")},
            headers={"Authorization": f"Bearer {token}"},
        )

        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "INVALID_TOKEN"

    async def test_upload_with_non_uuid_claim_returns_401(
        self, unauthenticated_client: AsyncClient
    ):
        """签名合法但 claim 不是合法 UUID 的令牌必须被拒绝。"""
        token = _encode_claims({"tenant_id": "not-a-uuid", "user_id": str(USER_ID)})
        resp = await unauthenticated_client.post(
            "/api/v1/files/upload",
            files={"file": ("anon.pdf", b"%PDF-1.4\n", "application/pdf")},
            headers={"Authorization": f"Bearer {token}"},
        )

        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "INVALID_TOKEN"

    async def test_upload_with_expired_token_returns_401(
        self, unauthenticated_client: AsyncClient
    ):
        """已过期的令牌必须被拒绝。"""
        expired = {
            "tenant_id": str(TENANT_ID),
            "user_id": str(USER_ID),
            "exp": datetime.now(timezone.utc) - timedelta(hours=1),
        }
        token = _encode_claims(expired)
        resp = await unauthenticated_client.post(
            "/api/v1/files/upload",
            files={"file": ("anon.pdf", b"%PDF-1.4\n", "application/pdf")},
            headers={"Authorization": f"Bearer {token}"},
        )

        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "INVALID_TOKEN"

    async def test_upload_with_valid_token_dispatches_with_identity(
        self, unauthenticated_client: AsyncClient, db_session, monkeypatch
    ):
        """合法令牌通过鉴权，且解析出的租户/用户写入文件记录。"""
        from app.models.file import File
        from app.tasks.parse_tasks import dispatch_import_pipeline

        class DummyResult:
            id = "auth-upload-celery"

        monkeypatch.setattr(
            dispatch_import_pipeline,
            "delay",
            lambda *args, **kwargs: DummyResult(),
        )

        token = create_jwt_token(str(TENANT_ID), str(USER_ID))
        filename = f"auth_ok_{uuid.uuid4()}.pdf"
        resp = await unauthenticated_client.post(
            "/api/v1/files/upload",
            files={"file": (filename, b"%PDF-1.4\n", "application/pdf")},
            headers={"Authorization": f"Bearer {token}"},
        )

        assert resp.status_code == 202

        from sqlalchemy import select

        file_rec = (
            await db_session.execute(select(File).where(File.filename == filename))
        ).scalar_one()
        assert file_rec.tenant_id == TENANT_ID
        assert file_rec.user_id == USER_ID


@pytest.mark.asyncio
class TestFileWriteEndpointsAuth:
    async def test_clear_all_without_token_returns_401(
        self, unauthenticated_client: AsyncClient
    ):
        """clear-all 属破坏性写操作，匿名调用必须被拒绝。"""
        resp = await unauthenticated_client.post("/api/v1/files/clear-all")

        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "INVALID_TOKEN"

    async def test_delete_file_without_token_returns_401(
        self, unauthenticated_client: AsyncClient
    ):
        """删除文件属破坏性写操作，匿名调用必须被拒绝。"""
        resp = await unauthenticated_client.delete(f"/api/v1/files/{uuid.uuid4()}")

        assert resp.status_code == 401
        assert resp.json()["error"]["code"] == "INVALID_TOKEN"


class _DummyRequest:
    """最小请求替身，鉴权旁路分支不会访问其属性。"""

    headers: dict[str, str] = {}


@pytest.mark.asyncio
class TestAuthBypass:
    async def test_bypass_flag_bypasses_auth(self, monkeypatch):
        """设置 AUTH_BYPASS_FOR_TEST=1 时鉴权旁路，直接返回固定租户/用户。"""
        monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "1")

        # 旁路分支在读取 Authorization 头前就返回，dummy 请求足够验证。
        identity = await get_current_identity(_DummyRequest())

        assert identity.tenant_id == TENANT_ID
        assert identity.user_id == USER_ID

    async def test_bypass_flag_falsy_value_does_not_bypass(self, monkeypatch):
        """AUTH_BYPASS_FOR_TEST=0 属假值，不得触发旁路而放行匿名请求。"""
        monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "0")

        from app.utils.errors import BusinessError

        # "0" 不是严格的 "1"，必须继续走鉴权并因缺令牌被拒。
        with pytest.raises(BusinessError):
            await get_current_identity(_DummyRequest())


def test_weak_jwt_secret_rejected_in_production(monkeypatch):
    """显式 ENV=production 时拒绝弱默认 JWT 密钥。"""
    from app.config import Settings, WEAK_JWT_SECRET

    with pytest.raises(ValueError) as exc_info:
        Settings(ENV="production", JWT_SECRET=WEAK_JWT_SECRET)

    assert "JWT_SECRET" in str(exc_info.value)


def test_weak_jwt_secret_allowed_in_development(monkeypatch):
    """默认 development 环境保留弱默认密钥，便于本地和 CI 直接跑通。"""
    from app.config import Settings, WEAK_JWT_SECRET

    settings_dev = Settings(ENV="development", JWT_SECRET=WEAK_JWT_SECRET)
    assert settings_dev.JWT_SECRET == WEAK_JWT_SECRET


def test_strong_jwt_secret_allowed_in_production(monkeypatch):
    """生产环境设置强密钥后可正常启动。"""
    from app.config import Settings

    settings_prod = Settings(ENV="production", JWT_SECRET="a-strong-production-secret")
    assert settings_prod.JWT_SECRET == "a-strong-production-secret"
