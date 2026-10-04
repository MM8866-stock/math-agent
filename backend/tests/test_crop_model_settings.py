"""裁剪模型（题目定位 / 视觉识别 / 逐题文本识别）设置接口的集成测试。

三个裁剪用途与切题模型同为对话补全用途：共用同一套参数契约与启用路径，只是
各自独立编号、独立启停。这里覆盖列表、建草稿、探测方式与启用隔离。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.api.dependencies import Identity, UserRole
from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
from app.clients.split_constants import (
    LAYOUT_PURPOSE,
    QUESTION_SPLIT_PURPOSE,
    TEXT_PURPOSE,
    VISION_PURPOSE,
)
from app.config import settings
from app.database import get_async_session
from app.models import (
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderModel,
    ModelProviderRevision,
)
from app.services.secrets import encrypt_secret
from app.services.settings import model_bindings
from app.services.settings.model_providers import (
    ProviderConnectionProbe,
    _resolve_probe_target,
)
from app.utils.security import create_jwt_token
from tests.conftest import TestSessionLocal

pytestmark = pytest.mark.usefixtures("clean_business_tables")

ADMIN_ID = uuid.UUID("00000000-0000-0000-0000-000000000010")
ADMIN = Identity(user_id=ADMIN_ID, role=UserRole.admin)
CHAT_MODEL = "crop-chat-model"
EMBEDDING_MODEL = "crop-embedding-model"
DRAFT_URL = "/api/v1/settings/model-bindings/{purpose}/drafts"


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {create_jwt_token(str(ADMIN_ID), 'admin')}"}


@pytest_asyncio.fixture
async def http_client(monkeypatch):
    """构造走真实 JWT 鉴权的异步 HTTP 客户端（显式关闭鉴权旁路）。"""
    from app.main import app

    # 鉴权旁路会绕过角色判定，测试必须显式关掉它再走真实 JWT。
    monkeypatch.setitem(settings.__dict__, "AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)
    monkeypatch.setattr(
        settings,
        "JWT_SECRET",
        "test-jwt-secret-at-least-64-bytes-long-for-all-hmac-algorithms-1234",
    )
    # 不覆盖加密密钥：测试要用同一个密钥加密并解出服务商凭据。
    async def independent_session():
        async with TestSessionLocal() as session:
            yield session
            await session.commit()

    app.dependency_overrides[get_async_session] = independent_session
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    app.dependency_overrides.clear()


async def _seed_provider(session, *, images: bool | None = True) -> ModelProvider:
    """一个同时配置了对话模型与向量模型的服务商。"""

    provider = ModelProvider(
        display_name=f"裁剪模型测试-{uuid.uuid4().hex[:8]}",
        provider_type="siliconflow",
        api_base_url="https://api.siliconflow.cn/v1",
        api_key_ciphertext=encrypt_secret("sk-crop-model-test-key"),
        api_key_mask="****test",
        is_enabled=True,
        version=1,
        created_by=ADMIN_ID,
        updated_by=ADMIN_ID,
    )
    session.add(provider)
    await session.flush()
    session.add(
        ModelProviderRevision(
            provider_id=provider.id,
            provider_version=provider.version,
            provider_type=provider.provider_type,
            api_base_url=provider.api_base_url,
            api_key_ciphertext=provider.api_key_ciphertext,
            api_key_mask=provider.api_key_mask,
            model_configs=[],
            created_by=ADMIN_ID,
        )
    )
    session.add_all(
        [
            ModelProviderModel(
                provider_id=provider.id,
                model_id=CHAT_MODEL,
                display_name="裁剪对话模型",
                supports_chat=True,
                supports_images=images,
                is_configured=True,
            ),
            ModelProviderModel(
                provider_id=provider.id,
                model_id=EMBEDDING_MODEL,
                display_name="向量模型",
                supports_chat=False,
                supports_embeddings=True,
                is_configured=True,
            ),
        ]
    )
    await session.commit()
    return provider


async def _binding_parameters(binding_id: uuid.UUID) -> dict:
    async with TestSessionLocal() as session:
        binding = await session.scalar(
            select(ModelBinding).where(ModelBinding.id == binding_id)
        )
        return dict(binding.parameters)


async def _binding_statuses(
    binding_ids: list[uuid.UUID],
) -> dict[uuid.UUID, ModelBindingStatus]:
    async with TestSessionLocal() as session:
        return {
            binding.id: binding.status
            for binding in (
                await session.scalars(
                    select(ModelBinding).where(ModelBinding.id.in_(binding_ids))
                )
            ).all()
        }


async def _seed_binding(
    session,
    provider: ModelProvider,
    *,
    purpose: str,
    status: ModelBindingStatus,
    config_version: int,
) -> ModelBinding:
    binding = ModelBinding(
        purpose=purpose,
        provider_id=provider.id,
        provider_revision_id=(
            await session.scalar(
                select(ModelProviderRevision.id).where(
                    ModelProviderRevision.provider_id == provider.id,
                    ModelProviderRevision.provider_version == provider.version,
                )
            )
        ),
        model_name=CHAT_MODEL,
        parameters={"timeout_seconds": 30, "response_format": "json_object"},
        config_version=config_version,
        status=status,
        created_by=ADMIN_ID,
        updated_by=ADMIN_ID,
    )
    session.add(binding)
    await session.commit()
    return binding


@pytest_asyncio.fixture
async def provider(db_session) -> ModelProvider:
    """在库中写入一个测试用模型供应商并返回。"""
    return await _seed_provider(db_session)


async def test_list_model_bindings_reports_region_purposes(http_client):
    """校验绑定列表按顺序返回裁剪相关用途且初始无版本。"""
    response = await http_client.get(
        "/api/v1/settings/model-bindings",
        headers=_headers(),
    )

    assert response.status_code == 200
    assert [item["purpose"] for item in response.json()] == [
        "question_embedding",
        QUESTION_SPLIT_PURPOSE,
        LAYOUT_PURPOSE,
        VISION_PURPOSE,
        TEXT_PURPOSE,
    ]
    assert all(item["versions"] == [] for item in response.json())


@pytest.mark.parametrize("purpose", [LAYOUT_PURPOSE, VISION_PURPOSE, TEXT_PURPOSE])
async def test_region_draft_uses_the_crop_purpose(http_client, provider, purpose):
    """校验按裁剪用途创建草稿会返回默认配置版本与模型名。"""
    response = await http_client.post(
        DRAFT_URL.format(purpose=purpose),
        headers=_headers(),
        json={"provider_id": str(provider.id), "model_name": CHAT_MODEL},
    )

    assert response.status_code == 201
    body = response.json()
    assert body["purpose"] == purpose
    assert body["status"] == "draft"
    assert body["config_version"] == 1
    assert body["model_name"] == CHAT_MODEL


async def test_region_draft_numbers_versions_per_purpose(http_client, provider):
    """校验草稿配置版本按用途各自递增。"""
    first = await http_client.post(
        DRAFT_URL.format(purpose=LAYOUT_PURPOSE),
        headers=_headers(),
        json={"provider_id": str(provider.id), "model_name": CHAT_MODEL},
    )
    second = await http_client.post(
        DRAFT_URL.format(purpose=LAYOUT_PURPOSE),
        headers=_headers(),
        json={"provider_id": str(provider.id), "model_name": CHAT_MODEL},
    )
    other = await http_client.post(
        DRAFT_URL.format(purpose=VISION_PURPOSE),
        headers=_headers(),
        json={"provider_id": str(provider.id), "model_name": CHAT_MODEL},
    )

    assert [first.json()["config_version"], second.json()["config_version"]] == [1, 2]
    # 版本号按用途独立递增，视觉识别不该接着定位继续编号。
    assert other.json()["config_version"] == 1


async def test_region_draft_response_hides_capability_snapshot(
    http_client, provider, db_session
):
    """校验草稿响应不暴露能力快照，但库中仍保存上下文与输出上限。"""
    response = await http_client.post(
        DRAFT_URL.format(purpose=LAYOUT_PURPOSE),
        headers=_headers(),
        json={"provider_id": str(provider.id), "model_name": CHAT_MODEL},
    )

    assert response.status_code == 201
    # 能力快照只留在数据库里，不属于公开 parameters 契约。
    assert "context_window" not in response.json()["parameters"]
    assert "supports_images" not in response.json()["parameters"]
    stored = await _binding_parameters(uuid.UUID(response.json()["id"]))
    assert stored["context_window"] == 8192
    assert stored["max_output_tokens"] == 4096


async def test_region_draft_requires_configured_chat_model(http_client, provider):
    """校验用非对话模型创建草稿返回 400 校验错误。"""
    response = await http_client.post(
        DRAFT_URL.format(purpose=LAYOUT_PURPOSE),
        headers=_headers(),
        json={"provider_id": str(provider.id), "model_name": EMBEDDING_MODEL},
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_region_draft_rejects_unknown_purpose(http_client, provider):
    """校验未知用途返回 404 资源不存在。"""
    response = await http_client.post(
        DRAFT_URL.format(purpose="question_unknown"),
        headers=_headers(),
        json={"provider_id": str(provider.id), "model_name": CHAT_MODEL},
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "RESOURCE_NOT_FOUND"


async def test_embedding_draft_route_still_wins_for_embedding_purpose(
    http_client, provider
):
    """区域草稿路由不能抢走题目向量的既有路径。"""

    response = await http_client.post(
        DRAFT_URL.format(purpose="question-embedding"),
        headers=_headers(),
        json={"provider_id": str(provider.id), "model_name": EMBEDDING_MODEL},
    )

    assert response.status_code == 201
    assert response.json()["purpose"] == "question_embedding"


async def test_activate_region_binding_retires_only_its_own_purpose(
    http_client, provider, db_session
):
    """校验启用裁剪绑定只退役同用途的旧绑定，不影响其他用途。"""
    layout_active = await _seed_binding(
        db_session,
        provider,
        purpose=LAYOUT_PURPOSE,
        status=ModelBindingStatus.active,
        config_version=1,
    )
    layout_ready = await _seed_binding(
        db_session,
        provider,
        purpose=LAYOUT_PURPOSE,
        status=ModelBindingStatus.ready,
        config_version=2,
    )
    text_active = await _seed_binding(
        db_session,
        provider,
        purpose=TEXT_PURPOSE,
        status=ModelBindingStatus.active,
        config_version=1,
    )

    response = await http_client.post(
        f"/api/v1/settings/model-bindings/{layout_ready.id}/activate",
        headers=_headers(),
        json={"version": 2},
    )

    assert response.status_code == 202
    # 裁剪用途不拥有向量命名空间，启用不需要重建。
    assert response.json() == {
        "binding_id": str(layout_ready.id),
        "activated": True,
        "rebuild": None,
    }
    # 启用走的是另一个会话，必须重新读取而不是复用本会话的缓存对象。
    refreshed = await _binding_statuses(
        [layout_active.id, layout_ready.id, text_active.id]
    )
    assert refreshed[layout_ready.id] is ModelBindingStatus.active
    assert refreshed[layout_active.id] is ModelBindingStatus.retired
    assert refreshed[text_active.id] is ModelBindingStatus.active


class _RecordingGateway:
    """只记录走了哪种探测，不访问网络。"""

    def __init__(self) -> None:
        self.calls: list[str] = []

    async def probe_chat(self, **kwargs) -> ProviderConnectionProbe:
        """记录 chat 探针调用并返回成功结果。"""
        self.calls.append("chat")
        return ProviderConnectionProbe(
            status="success",
            latency_ms=12,
            tested_at=datetime.now(timezone.utc),
        )

    async def probe_embedding(self, **kwargs) -> ProviderConnectionProbe:
        """记录 embedding 探针调用并返回成功结果。"""
        self.calls.append("embedding")
        return ProviderConnectionProbe(
            status="success",
            latency_ms=12,
            tested_at=datetime.now(timezone.utc),
        )


async def test_region_binding_test_uses_chat_probe(db_session, provider):
    """校验裁剪绑定的连通性测试走 chat 探针。"""
    binding = await _seed_binding(
        db_session,
        provider,
        purpose=LAYOUT_PURPOSE,
        status=ModelBindingStatus.draft,
        config_version=1,
    )
    gateway = _RecordingGateway()

    result = await model_bindings.test_model_binding(
        db_session,
        binding_id=binding.id,
        expected_version=1,
        actor=ADMIN,
        gateway=gateway,
    )

    # 定位与识别的探测口径必须和切题一致：走对话补全结构化输出。
    assert gateway.calls == ["chat"]
    assert result.status == "ready"


async def test_provider_probe_prefers_chat_for_region_bindings(db_session, provider):
    """校验供应商探针在裁剪绑定下优先选择 chat 目标。"""
    await _seed_binding(
        db_session,
        provider,
        purpose=VISION_PURPOSE,
        status=ModelBindingStatus.active,
        config_version=1,
    )
    embedding_provider = await _seed_provider(db_session)
    await _seed_binding(
        db_session,
        embedding_provider,
        purpose=QUESTION_EMBEDDING_PURPOSE,
        status=ModelBindingStatus.active,
        config_version=1,
    )

    chat_target = await _resolve_probe_target(db_session, provider.id)
    embedding_target = await _resolve_probe_target(db_session, embedding_provider.id)

    assert (chat_target.kind, chat_target.purpose) == ("chat", VISION_PURPOSE)
    # 只有裁剪/切题绑定的服务商也走 chat，但向量用途的优先级不受影响。
    assert (embedding_target.kind, embedding_target.purpose) == (
        "embedding",
        QUESTION_EMBEDDING_PURPOSE,
    )


async def test_chat_binding_failure_returns_safe_reason(http_client, provider):
    """校验 chat 绑定失败返回安全原因且不回显上游响应体。"""
    import httpx
    from app.main import app
    from app.services.settings.model_providers import ModelProviderHttpGateway, get_model_http_gateway

    class Resolver:
        async def resolve(self, hostname, port):
            return ("93.184.216.34",)

    app.dependency_overrides[get_model_http_gateway] = lambda: ModelProviderHttpGateway(
        resolver=Resolver(),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(404, json={"error": "sk-private-upstream-body"})
        ),
    )
    draft = await http_client.post(
        DRAFT_URL.format(purpose="question-split"), headers=_headers(),
        json={"provider_id": str(provider.id), "model_name": CHAT_MODEL},
    )
    assert draft.status_code == 201
    binding = draft.json()
    response = await http_client.post(
        f"/api/v1/settings/model-bindings/{binding['id']}/test", headers=_headers(),
        json={"version": binding["config_version"]},
    )
    assert response.status_code == 422
    assert response.json()["error"]["details"] == {
        "status": "failed", "config_version": binding["config_version"],
        "failure_reason": "http_404",
    }
    assert "sk-private-upstream-body" not in response.text
    assert (await _binding_statuses([uuid.UUID(binding["id"])]))[uuid.UUID(binding["id"])] is ModelBindingStatus.failed


def _install_unavailable_provider_gateway():
    import httpx
    from app.main import app
    from app.services.settings.model_providers import ModelProviderHttpGateway, get_model_http_gateway

    class Resolver:
        async def resolve(self, hostname, port):
            return ("93.184.216.34",)

    app.dependency_overrides[get_model_http_gateway] = lambda: ModelProviderHttpGateway(
        resolver=Resolver(), transport=httpx.MockTransport(lambda request: httpx.Response(503))
    )


async def test_failed_provider_test_returns_version_for_retry_and_save(http_client, provider):
    """校验供应商测试失败后仍返回可重试保存的版本号。"""
    _install_unavailable_provider_gateway()
    endpoint = f"/api/v1/settings/model-providers/{provider.id}"
    response = await http_client.post(
        f"{endpoint}/test", headers=_headers(), json={"version": provider.version},
    )
    assert response.status_code == 422
    details = response.json()["error"]["details"]
    assert details["version"] == provider.version + 1
    assert details["tested_at"]
    repeated = await http_client.post(
        f"{endpoint}/test", headers=_headers(), json={"version": details["version"]},
    )
    assert repeated.status_code == 422  # 原连接问题，不是自身操作引起的 409。
    version = repeated.json()["error"]["details"]["version"]
    saved = await http_client.patch(
        endpoint, headers=_headers(), json={"version": version, "name": "失败后仍可编辑"},
    )
    assert saved.status_code == 200
    stale = await http_client.patch(
        endpoint, headers=_headers(), json={"version": version, "name": "不能覆盖后续修改"},
    )
    assert stale.status_code == 409


async def test_failed_key_replacement_returns_persisted_version(http_client, provider):
    """校验换 Key 失败后返回已持久化的新版本且不泄露密钥。"""
    _install_unavailable_provider_gateway()
    response = await http_client.patch(
        f"/api/v1/settings/model-providers/{provider.id}", headers=_headers(),
        json={"version": provider.version, "replace_api_key": True,
              "confirm_replace_api_key": True, "api_key": "sk-new-secret-123"},
    )
    assert response.status_code == 422
    async with TestSessionLocal() as session:
        stored = await session.get(ModelProvider, provider.id)
    assert response.json()["error"]["details"]["version"] == stored.version
    assert stored.version > provider.version
    assert "sk-new-secret-123" not in response.text
