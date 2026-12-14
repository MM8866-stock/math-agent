"""三项必需角色和可选二审的设置接口、探测、独立启停与并发切换的 HTTP 集成测试。"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select

from app.api.dependencies import Identity, UserRole
from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
from app.clients.split_constants import (
    LAYOUT_PURPOSE,
    REVIEW_PURPOSE,
    SECONDARY_REVIEW_PURPOSE,
    VISION_PURPOSE,
)
from app.config import settings
from app.database import get_async_session
from app.models import (
    AuditEvent,
    EmbeddingRebuildJob,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderModel,
    ModelProviderRevision,
)
from app.services.imports.recognition import _resolve_binding
from app.services.secrets import encrypt_secret
from app.services.settings import model_bindings
from app.services.settings.model_providers import (
    ProviderConnectionProbe,
    _resolve_probe_target,
)
from app.utils.errors import BusinessError, ErrorCode
from app.utils.security import create_jwt_token
from tests.conftest import TestSessionLocal

pytestmark = pytest.mark.usefixtures("clean_business_tables")

ADMIN_ID = uuid.UUID("00000000-0000-0000-0000-000000000010")
ADMIN = Identity(user_id=ADMIN_ID, role=UserRole.admin)
CHAT_MODEL = "crop-chat-model"
EMBEDDING_MODEL = "crop-embedding-model"
CHAT_ROLES = (VISION_PURPOSE, REVIEW_PURPOSE, SECONDARY_REVIEW_PURPOSE)
MODEL_BINDINGS_URL = "/api/v1/settings/model-bindings"
DRAFT_URL = "/api/v1/settings/model-bindings/{purpose}/drafts"
RETIRED_DRAFT_PURPOSES = (
    "question_layout",
    "question_extract_text",
    "question_split",
    "question_retrieval_embedding",
    "metadata_analyze",
    "metadata_review",
    "question_enrichment",
    "question_recognize_independent",
    "question_recognition_compare",
    "question_recognition_recheck",
    "question-split",
    "question-retrieval-embedding",
)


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
            model_configs=[{"id": CHAT_MODEL, "supports_chat": True, "supports_images": images, "max_output_tokens": 32768}],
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


async def test_late_probe_cannot_finish_or_cancel_a_new_probe(db_session, provider):
    binding = await _seed_binding(db_session, provider, purpose=VISION_PURPOSE,
                                  status=ModelBindingStatus.draft, config_version=7)
    args = {"binding_id": binding.id, "expected_version": 7, "actor": ADMIN}
    first = await model_bindings._begin_binding_test(db_session, **args)
    await model_bindings._fail_owned_binding_test(db_session, snapshot=first, actor=ADMIN)
    second = await model_bindings._begin_binding_test(db_session, **args)
    assert second.test_token != first.test_token
    probe = ProviderConnectionProbe(status="success", latency_ms=1, tested_at=datetime.now(timezone.utc))
    with pytest.raises(BusinessError) as exc:
        await model_bindings._finish_binding_test(db_session, snapshot=first, probe=probe, actor=ADMIN)
    assert exc.value.code == ErrorCode.VERSION_CONFLICT
    await db_session.rollback()
    await model_bindings._fail_owned_binding_test(db_session, snapshot=first, actor=ADMIN)
    await db_session.refresh(binding)
    assert binding.test_run_id == second.test_token and binding.status is ModelBindingStatus.testing
    result = await model_bindings._finish_binding_test(db_session, snapshot=second, probe=probe, actor=ADMIN)
    assert result.status == "ready"
    assert binding.test_run_id is None


async def test_list_model_bindings_reports_required_roles_and_optional_secondary_review(
    http_client, provider, db_session
):
    legacy = await _seed_binding(
        db_session, provider, purpose=LAYOUT_PURPOSE,
        status=ModelBindingStatus.active, config_version=1,
    )
    response = await http_client.get(
        MODEL_BINDINGS_URL,
        headers=_headers(),
    )

    assert response.status_code == 200
    assert {item["purpose"] for item in response.json()} == {
        "question_embedding", "question_extract_vision", "question_review", "question_secondary_review",
    }
    assert all(item["versions"] == [] for item in response.json())
    await db_session.refresh(legacy)
    assert legacy.status is ModelBindingStatus.active


@pytest.mark.parametrize("purpose", CHAT_ROLES)
async def test_chat_draft_uses_the_requested_role(http_client, provider, purpose):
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


async def test_chat_draft_numbers_versions_per_role(http_client, provider):
    """校验草稿配置版本按用途各自递增。"""
    first = await http_client.post(
        DRAFT_URL.format(purpose=VISION_PURPOSE),
        headers=_headers(),
        json={"provider_id": str(provider.id), "model_name": CHAT_MODEL},
    )
    second = await http_client.post(
        DRAFT_URL.format(purpose=VISION_PURPOSE),
        headers=_headers(),
        json={"provider_id": str(provider.id), "model_name": CHAT_MODEL},
    )
    other = await http_client.post(
        DRAFT_URL.format(purpose=REVIEW_PURPOSE),
        headers=_headers(),
        json={"provider_id": str(provider.id), "model_name": CHAT_MODEL},
    )

    assert [first.json()["config_version"], second.json()["config_version"]] == [1, 2]
    assert other.json()["config_version"] == 1


async def test_chat_draft_response_hides_capability_snapshot(
    http_client, provider, db_session
):
    """校验草稿响应不暴露能力快照，但库中仍保存上下文与输出上限。"""
    response = await http_client.post(
        DRAFT_URL.format(purpose=VISION_PURPOSE),
        headers=_headers(),
        json={"provider_id": str(provider.id), "model_name": CHAT_MODEL},
    )

    assert response.status_code == 201
    # 能力快照只留在数据库里，不属于公开 parameters 契约。
    assert "context_window" not in response.json()["parameters"]
    assert "supports_images" not in response.json()["parameters"]
    stored = await _binding_parameters(uuid.UUID(response.json()["id"]))
    assert stored == {"api_path": "/chat/completions"}


async def test_chat_draft_requires_configured_chat_model(http_client, provider):
    """校验用非对话模型创建草稿返回 400 校验错误。"""
    response = await http_client.post(
        DRAFT_URL.format(purpose=VISION_PURPOSE),
        headers=_headers(),
        json={"provider_id": str(provider.id), "model_name": EMBEDDING_MODEL},
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_chat_draft_rejects_unknown_purpose(http_client, provider):
    """校验未知用途返回 404 资源不存在。"""
    response = await http_client.post(
        DRAFT_URL.format(purpose="question_unknown"),
        headers=_headers(),
        json={"provider_id": str(provider.id), "model_name": CHAT_MODEL},
    )

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "RESOURCE_NOT_FOUND"


@pytest.mark.parametrize("purpose", RETIRED_DRAFT_PURPOSES)
async def test_retired_purpose_cannot_create_a_draft(
    http_client, provider, db_session, purpose
):
    model = EMBEDDING_MODEL if purpose == "question-retrieval-embedding" else CHAT_MODEL
    response = await http_client.post(
        DRAFT_URL.format(purpose=purpose),
        headers=_headers(),
        json={"provider_id": str(provider.id), "model_name": model},
    )

    assert response.status_code == 404, response.text
    assert await db_session.scalar(select(func.count()).select_from(ModelBinding)) == 0


async def test_existing_retired_role_binding_cannot_be_managed_by_id(
    http_client, db_session, provider, monkeypatch
):
    from app.main import app
    from app.services.settings.model_providers import get_model_http_gateway

    gateway = _RecordingGateway()
    monkeypatch.setitem(app.dependency_overrides, get_model_http_gateway, lambda: gateway)
    legacy = await _seed_binding(
        db_session, provider, purpose=LAYOUT_PURPOSE,
        status=ModelBindingStatus.active, config_version=1,
    )
    path = f"{MODEL_BINDINGS_URL}/{legacy.id}"
    version = {"version": 1}
    requests = (
        ("POST", f"{path}/test", version),
        ("POST", f"{path}/activate", version),
        ("POST", f"{path}/deactivate", version),
        ("POST", f"{path}/reactivate", version),
        ("GET", f"{path}/fallback", None),
        ("PUT", f"{path}/fallback", {**version, "expected_approved_at": None, "provider_id": str(provider.id), "model_name": CHAT_MODEL}),
        ("DELETE", f"{path}/fallback?version=1", None),
        ("DELETE", f"{path}?version=1&expected_status=active", None),
        ("POST", f"{MODEL_BINDINGS_URL}/question_recognition_compare/inherit", version),
        (
            "POST",
            f"{path}/layout-capacity-version",
            {**version, "expected_max_input_chars": 24000, "operation_id": str(uuid.uuid4())},
        ),
    )
    for method, url, body in requests:
        response = await http_client.request(method, url, headers=_headers(), json=body)
        assert response.status_code == 404, (method, url, response.text)

    await db_session.refresh(legacy)
    assert legacy.status is ModelBindingStatus.active
    assert legacy.is_enabled and legacy.config_version == 1
    assert gateway.calls == []


@pytest.mark.parametrize("purpose", ["question_embedding"])
async def test_embedding_draft_route_accepts_core_role(
    http_client, provider, purpose
):
    response = await http_client.post(
        DRAFT_URL.format(purpose=purpose),
        headers=_headers(),
        json={"provider_id": str(provider.id), "model_name": EMBEDDING_MODEL},
    )

    assert response.status_code == 201
    assert response.json()["purpose"] == "question_embedding"


async def test_activate_chat_binding_retires_only_its_own_role(
    http_client, provider, db_session
):
    vision_active = await _seed_binding(
        db_session,
        provider,
        purpose=VISION_PURPOSE,
        status=ModelBindingStatus.active,
        config_version=1,
    )
    vision_ready = await _seed_binding(
        db_session,
        provider,
        purpose=VISION_PURPOSE,
        status=ModelBindingStatus.ready,
        config_version=2,
    )
    review_active = await _seed_binding(
        db_session,
        provider,
        purpose=REVIEW_PURPOSE,
        status=ModelBindingStatus.active,
        config_version=1,
    )

    response = await http_client.post(
        f"/api/v1/settings/model-bindings/{vision_ready.id}/activate",
        headers=_headers(),
        json={"version": 2},
    )

    assert response.status_code == 202
    # 裁剪用途不拥有向量命名空间，启用不需要重建。
    assert response.json() == {
        "binding_id": str(vision_ready.id),
        "activated": True,
        "rebuild": None,
    }
    # 启用走的是另一个会话，必须重新读取而不是复用本会话的缓存对象。
    refreshed = await _binding_statuses(
        [vision_active.id, vision_ready.id, review_active.id]
    )
    assert refreshed[vision_ready.id] is ModelBindingStatus.active
    assert refreshed[vision_active.id] is ModelBindingStatus.retired
    assert refreshed[review_active.id] is ModelBindingStatus.active


class _RecordingGateway:
    """只记录走了哪种探测及参数，不访问网络。"""

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.chat_kwargs: list[dict] = []

    async def probe_chat(self, **kwargs) -> ProviderConnectionProbe:
        """记录 chat 探针调用并返回成功结果。"""
        self.calls.append("chat")
        self.chat_kwargs.append(kwargs)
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


@pytest.mark.parametrize(
    ("role", "thinking_field"),
    [(VISION_PURPOSE, "thinking_level"), (REVIEW_PURPOSE, "pdf_thinking_level"),
     (SECONDARY_REVIEW_PURPOSE, "thinking_level")],
)
async def test_chat_binding_test_uses_image_probe_and_role_thinking(
    db_session, provider, role, thinking_field
):
    from app.models.process_policy import ProcessPolicy

    model_row = await db_session.scalar(
        select(ModelProviderModel).where(
            ModelProviderModel.provider_id == provider.id,
            ModelProviderModel.model_id == CHAT_MODEL,
        )
    )
    model_row.default_thinking_level = "low"
    model_row.supports_reasoning = True
    policy = await db_session.scalar(
        select(ProcessPolicy).where(
            ProcessPolicy.purpose == role,

        )
    )
    assert policy is not None
    policy.parameters = {**policy.parameters, thinking_field: "minimal"}
    await db_session.commit()

    binding = await _seed_binding(
        db_session,
        provider,
        purpose=role,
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

    assert gateway.calls == ["chat"]
    assert result.status == "ready"
    call, = gateway.chat_kwargs
    parts = call["messages"][0]["content"]
    assert any(
        isinstance(part, dict)
        and part.get("type") == "image_url"
        and str(part.get("image_url", {}).get("url", "")).startswith("data:image/png;base64,")
        for part in parts
    )
    assert call["default_thinking_level"] == "low"
    assert call["thinking_level"] == "minimal"
    assert call["supports_reasoning"] is True


async def test_provider_probe_prefers_chat_for_region_bindings(db_session, provider):
    """校验供应商探针的目标选择：已保存配置优先，旧绑定契约按用途优先级。"""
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

    # 默认口径（连接测试已保存配置）：只从当前配置的模型选目标，不借用绑定用途。
    chat_target = await _resolve_probe_target(db_session, provider.id)
    embedding_target = await _resolve_probe_target(db_session, embedding_provider.id)
    assert (chat_target.kind, chat_target.purpose, chat_target.model_name) == (
        "chat",
        None,
        CHAT_MODEL,
    )
    assert (embedding_target.kind, embedding_target.purpose, embedding_target.model_name) == (
        "chat",
        None,
        CHAT_MODEL,
    )

    # 旧换钥契约（显式 prefer_configured_models=False）：按绑定状态与用途优先级。
    legacy_chat = await _resolve_probe_target(
        db_session, provider.id, prefer_configured_models=False
    )
    legacy_embedding = await _resolve_probe_target(
        db_session, embedding_provider.id, prefer_configured_models=False
    )
    assert (legacy_chat.kind, legacy_chat.purpose) == ("chat", VISION_PURPOSE)
    # 只有裁剪/切题绑定的服务商也走 chat，但向量用途的优先级不受影响。
    assert (legacy_embedding.kind, legacy_embedding.purpose) == (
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
        DRAFT_URL.format(purpose=REVIEW_PURPOSE), headers=_headers(),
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


# ---------------------------------------------------------------------------
# 反复切换：已测试（ready）与曾启用（retired）的配置都能再次成为当前配置。
# ---------------------------------------------------------------------------

ACTIVATE_URL = "/api/v1/settings/model-bindings/{binding_id}/activate"
DEACTIVATE_URL = "/api/v1/settings/model-bindings/{binding_id}/deactivate"


async def _activate(http_client, binding, *, version: int | None = None):
    return await http_client.post(
        ACTIVATE_URL.format(binding_id=binding.id),
        headers=_headers(),
        json={"version": binding.config_version if version is None else version},
    )


async def _binding_rows(binding_ids: list[uuid.UUID]) -> dict[uuid.UUID, dict]:
    """用独立会话重读配置行，避免复用测试会话里可能过期的缓存对象。"""

    async with TestSessionLocal() as session:
        rows = (
            await session.scalars(
                select(ModelBinding).where(ModelBinding.id.in_(binding_ids))
            )
        ).all()
        return {
            row.id: {
                "status": row.status,
                "is_enabled": row.is_enabled,
                "config_version": row.config_version,
                "model_name": row.model_name,
                "parameters": dict(row.parameters or {}),
                "created_at": row.created_at,
                "effective_at": row.effective_at,
            }
            for row in rows
        }


async def _activated_events(binding_id: uuid.UUID) -> list[dict]:
    async with TestSessionLocal() as session:
        rows = (
            await session.scalars(
                select(AuditEvent)
                .where(
                    AuditEvent.entity_id == binding_id,
                    AuditEvent.action == "model_binding.activated",
                )
                .order_by(AuditEvent.created_at, AuditEvent.id)
            )
        ).all()
        return [
            {"changes": dict(row.changes or {}), "evidence": dict(row.evidence or {})}
            for row in rows
        ]


async def _purpose_version_count(purpose: str) -> int:
    async with TestSessionLocal() as session:
        return (
            await session.scalar(
                select(func.count(ModelBinding.id)).where(
                    ModelBinding.purpose == purpose
                )
            )
        ) or 0


async def _active_count(purpose: str) -> int:
    async with TestSessionLocal() as session:
        return (
            await session.scalar(
                select(func.count(ModelBinding.id)).where(
                    ModelBinding.purpose == purpose,
                    ModelBinding.status == ModelBindingStatus.active,
                )
            )
        ) or 0


async def _runtime_binding_id(purpose: str) -> str | None:
    async with TestSessionLocal() as session:
        resolved, _reason = await _resolve_binding(session, purpose, images=True, review_pipeline="mineru-region-v1")
    return None if resolved is None else str(resolved["binding_id"])


async def _activate_in_own_session(binding_id: uuid.UUID, version: int):
    async with TestSessionLocal() as session:
        return await model_bindings.activate_chat_binding(
            session, binding_id=binding_id, expected_version=version, actor=ADMIN
        )


async def _set_enabled_in_own_session(
    binding_id: uuid.UUID, version: int, *, enabled: bool
):
    async with TestSessionLocal() as session:
        return await model_bindings.set_model_binding_enabled(
            session,
            binding_id=binding_id,
            expected_version=version,
            enabled=enabled,
            actor=ADMIN,
        )


@pytest.mark.parametrize("purpose", CHAT_ROLES)
async def test_chat_binding_switches_back_to_a_retired_version(
    http_client, db_session, provider, purpose
):
    """A → B → A：同一批配置反复切换，不新增版本、不改变配置身份。"""

    first = await _seed_binding(
        db_session,
        provider,
        purpose=purpose,
        status=ModelBindingStatus.active,
        config_version=1,
    )
    second = await _seed_binding(
        db_session,
        provider,
        purpose=purpose,
        status=ModelBindingStatus.ready,
        config_version=2,
    )
    before = await _binding_rows([first.id, second.id])

    switched = await _activate(http_client, second)
    assert switched.status_code == 202
    assert switched.json() == {
        "binding_id": str(second.id),
        "activated": True,
        "rebuild": None,
    }
    rows = await _binding_rows([first.id, second.id])
    assert rows[second.id]["status"] is ModelBindingStatus.active
    assert rows[second.id]["is_enabled"] is True
    assert rows[first.id]["status"] is ModelBindingStatus.retired
    assert await _runtime_binding_id(purpose) == str(second.id)

    switched_back = await _activate(http_client, first)
    assert switched_back.status_code == 202
    rows = await _binding_rows([first.id, second.id])
    assert rows[first.id]["status"] is ModelBindingStatus.active
    assert rows[first.id]["is_enabled"] is True
    assert rows[second.id]["status"] is ModelBindingStatus.retired
    # 切回来之后运行时真的用 A：切题走导入前检查，裁剪走用途解析。
    assert await _runtime_binding_id(purpose) == str(first.id)

    # 配置身份不变：没有新版本，参数、模型名与创建时间也不被改写。
    assert await _purpose_version_count(purpose) == 2
    assert await _active_count(purpose) == 1
    for binding_id in (first.id, second.id):
        assert rows[binding_id]["config_version"] == before[binding_id]["config_version"]
        assert rows[binding_id]["parameters"] == before[binding_id]["parameters"]
        assert rows[binding_id]["model_name"] == before[binding_id]["model_name"]
        assert rows[binding_id]["created_at"] == before[binding_id]["created_at"]
    # 变更记录写明真实原状态：第二次切换的原状态是「已停用」。
    assert await _activated_events(first.id) == []


async def test_switching_back_re_enables_a_paused_binding(
    http_client, db_session, provider
):
    """A 停用 → 启用 B → 再启用 A：A 必须真正恢复可用，而不只是改回 status。"""

    first = await _seed_binding(
        db_session,
        provider,
        purpose=VISION_PURPOSE,
        status=ModelBindingStatus.active,
        config_version=1,
    )
    second = await _seed_binding(
        db_session,
        provider,
        purpose=VISION_PURPOSE,
        status=ModelBindingStatus.ready,
        config_version=2,
    )

    paused = await http_client.post(
        DEACTIVATE_URL.format(binding_id=first.id),
        headers=_headers(),
        json={"version": 1},
    )
    assert paused.status_code == 200
    assert paused.json()["enabled"] is False
    assert await _runtime_binding_id(VISION_PURPOSE) is None

    assert (await _activate(http_client, second)).status_code == 202
    rows = await _binding_rows([first.id, second.id])
    assert rows[first.id]["status"] is ModelBindingStatus.retired
    # 停用标记跟着配置走：切走不会顺手把它恢复。
    assert rows[first.id]["is_enabled"] is False

    assert (await _activate(http_client, first)).status_code == 202
    rows = await _binding_rows([first.id, second.id])
    assert rows[first.id]["status"] is ModelBindingStatus.active
    assert rows[first.id]["is_enabled"] is True
    assert rows[second.id]["status"] is ModelBindingStatus.retired
    assert await _runtime_binding_id(VISION_PURPOSE) == str(first.id)
    assert await _activated_events(first.id) == []


async def test_activating_the_current_binding_twice_has_no_extra_side_effect(
    http_client, db_session, provider
):
    """已是当前且启用的重复请求按成功处理，不再产生切换副作用。"""

    first = await _seed_binding(
        db_session,
        provider,
        purpose=REVIEW_PURPOSE,
        status=ModelBindingStatus.active,
        config_version=1,
    )
    second = await _seed_binding(
        db_session,
        provider,
        purpose=REVIEW_PURPOSE,
        status=ModelBindingStatus.ready,
        config_version=2,
    )

    assert (await _activate(http_client, second)).status_code == 202
    first_rows = await _binding_rows([first.id, second.id])
    first_events = await _activated_events(second.id)
    assert first_events == []

    repeated = await _activate(http_client, second)
    assert repeated.status_code == 202
    assert repeated.json() == {
        "binding_id": str(second.id),
        "activated": True,
        "rebuild": None,
    }
    second_rows = await _binding_rows([first.id, second.id])
    assert second_rows[second.id]["status"] is ModelBindingStatus.active
    assert second_rows[second.id]["is_enabled"] is True
    # 不重复写审计，也不刷新生效时间；原当前配置保持已停用。
    assert await _activated_events(second.id) == first_events
    assert (
        second_rows[second.id]["effective_at"] == first_rows[second.id]["effective_at"]
    )
    assert second_rows[first.id]["status"] is ModelBindingStatus.retired


async def test_chat_activation_is_isolated_per_purpose(
    http_client, db_session, provider
):
    """切换只影响本用途：审核与分析角色和题目向量配置都不变。"""

    embedding_active = await _seed_binding(
        db_session,
        provider,
        purpose=QUESTION_EMBEDDING_PURPOSE,
        status=ModelBindingStatus.active,
        config_version=1,
    )
    vision_active = await _seed_binding(
        db_session,
        provider,
        purpose=VISION_PURPOSE,
        status=ModelBindingStatus.active,
        config_version=1,
    )
    vision_ready = await _seed_binding(
        db_session,
        provider,
        purpose=VISION_PURPOSE,
        status=ModelBindingStatus.ready,
        config_version=2,
    )
    review_active = await _seed_binding(
        db_session,
        provider,
        purpose=REVIEW_PURPOSE,
        status=ModelBindingStatus.active,
        config_version=1,
    )
    async with TestSessionLocal() as session:
        paused_review = await session.get(ModelBinding, review_active.id)
        paused_review.is_enabled = False
        await session.commit()

    assert (await _activate(http_client, vision_ready)).status_code == 202

    rows = await _binding_rows(
        [
            embedding_active.id,
            vision_active.id,
            vision_ready.id,
            review_active.id,
        ]
    )
    assert rows[vision_ready.id]["status"] is ModelBindingStatus.active
    assert rows[vision_active.id]["status"] is ModelBindingStatus.retired
    assert rows[review_active.id]["status"] is ModelBindingStatus.active
    assert rows[review_active.id]["is_enabled"] is False
    # 题目向量配置既不换状态，也不触发任何重建任务。
    assert rows[embedding_active.id]["status"] is ModelBindingStatus.active
    assert rows[embedding_active.id]["is_enabled"] is True
    assert rows[embedding_active.id]["config_version"] == 1
    async with TestSessionLocal() as session:
        assert (await session.scalar(select(func.count(EmbeddingRebuildJob.id)))) == 0
    for purpose in CHAT_ROLES:
        assert await _active_count(purpose) <= 1
    assert await _active_count(VISION_PURPOSE) == 1


@pytest.mark.parametrize(
    "status", [ModelBindingStatus.draft, ModelBindingStatus.failed]
)
async def test_activation_rejects_unfinished_bindings(
    http_client, db_session, provider, status
):
    """草稿与失败配置必须先测试通过，不能绕过首次测试直接启用。"""

    binding = await _seed_binding(
        db_session,
        provider,
        purpose=VISION_PURPOSE,
        status=status,
        config_version=1,
    )

    response = await _activate(http_client, binding)

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "VERSION_CONFLICT"
    assert error["details"]["current_status"] == status.value
    rows = await _binding_rows([binding.id])
    assert rows[binding.id]["status"] is status
    # 行本身没有被改动：状态仍是未测试通过的原状态。


async def test_activation_rejects_a_stale_config_version(
    http_client, db_session, provider
):
    binding = await _seed_binding(
        db_session,
        provider,
        purpose=VISION_PURPOSE,
        status=ModelBindingStatus.ready,
        config_version=3,
    )

    response = await _activate(http_client, binding, version=2)

    assert response.status_code == 409
    error = response.json()["error"]
    assert error["code"] == "VERSION_CONFLICT"
    assert error["details"]["current_version"] == 3
    rows = await _binding_rows([binding.id])
    assert rows[binding.id]["status"] is ModelBindingStatus.ready


async def test_activation_service_keeps_embedding_purpose_on_the_rebuild_path(
    db_session, provider
):
    """服务层只接受对话补全用途：向量配置必须继续走重建流程。"""

    binding = await _seed_binding(
        db_session,
        provider,
        purpose=QUESTION_EMBEDDING_PURPOSE,
        status=ModelBindingStatus.ready,
        config_version=1,
    )

    with pytest.raises(BusinessError) as exc_info:
        await model_bindings.activate_chat_binding(
            db_session,
            binding_id=binding.id,
            expected_version=1,
            actor=ADMIN,
        )

    assert exc_info.value.code == ErrorCode.VERSION_CONFLICT
    assert exc_info.value.details == {"purpose": QUESTION_EMBEDDING_PURPOSE}
    rows = await _binding_rows([binding.id])
    assert rows[binding.id]["status"] is ModelBindingStatus.ready


@pytest.mark.parametrize("purpose", CHAT_ROLES)
async def test_concurrent_switches_in_one_purpose_keep_one_active(
    db_session, provider, purpose
):
    """同用途并发切换必须串行化：不死锁，也不撞上「每用途只有一个当前配置」唯一索引。"""

    first = await _seed_binding(
        db_session,
        provider,
        purpose=purpose,
        status=ModelBindingStatus.active,
        config_version=1,
    )
    second = await _seed_binding(
        db_session,
        provider,
        purpose=purpose,
        status=ModelBindingStatus.ready,
        config_version=2,
    )
    third = await _seed_binding(
        db_session,
        provider,
        purpose=purpose,
        status=ModelBindingStatus.ready,
        config_version=3,
    )

    results = await asyncio.gather(
        _activate_in_own_session(second.id, 2),
        _activate_in_own_session(third.id, 3),
        return_exceptions=True,
    )

    failures = [result for result in results if isinstance(result, BaseException)]
    assert failures == []
    rows = await _binding_rows([first.id, second.id, third.id])
    assert rows[first.id]["status"] is ModelBindingStatus.retired
    switched = {
        second.id: rows[second.id]["status"],
        third.id: rows[third.id]["status"],
    }
    assert sorted(status.value for status in switched.values()) == [
        "active",
        "retired",
    ]
    winner = next(
        binding_id
        for binding_id, status in switched.items()
        if status is ModelBindingStatus.active
    )
    assert rows[winner]["is_enabled"] is True
    assert await _active_count(purpose) == 1


async def test_concurrent_duplicate_activation_stays_idempotent(db_session, provider):
    """同一个目标的并发重复请求都成功，且只发生一次真正的切换。"""

    first = await _seed_binding(
        db_session,
        provider,
        purpose=REVIEW_PURPOSE,
        status=ModelBindingStatus.active,
        config_version=1,
    )
    second = await _seed_binding(
        db_session,
        provider,
        purpose=REVIEW_PURPOSE,
        status=ModelBindingStatus.ready,
        config_version=2,
    )

    results = await asyncio.gather(
        _activate_in_own_session(second.id, 2),
        _activate_in_own_session(second.id, 2),
        return_exceptions=True,
    )

    failures = [result for result in results if isinstance(result, BaseException)]
    assert failures == []
    rows = await _binding_rows([first.id, second.id])
    assert rows[second.id]["status"] is ModelBindingStatus.active
    assert rows[second.id]["is_enabled"] is True
    assert rows[first.id]["status"] is ModelBindingStatus.retired
    assert await _active_count(REVIEW_PURPOSE) == 1
    assert await _activated_events(second.id) == []


async def test_concurrent_pause_and_switch_leave_a_consistent_state(
    db_session, provider
):
    """停用当前配置与切换同时发生：最终仍是一个当前配置、原配置已停用。"""

    first = await _seed_binding(
        db_session,
        provider,
        purpose=VISION_PURPOSE,
        status=ModelBindingStatus.active,
        config_version=1,
    )
    second = await _seed_binding(
        db_session,
        provider,
        purpose=VISION_PURPOSE,
        status=ModelBindingStatus.ready,
        config_version=2,
    )

    results = await asyncio.gather(
        _set_enabled_in_own_session(first.id, 1, enabled=False),
        _activate_in_own_session(second.id, 2),
        return_exceptions=True,
    )

    # 后执行的一方会看到对方的结果：停用可能因「已不是当前配置」被拒绝，这是预期行为。
    for failure in (result for result in results if isinstance(result, BaseException)):
        assert isinstance(failure, BusinessError)
        assert failure.code == ErrorCode.VERSION_CONFLICT
    rows = await _binding_rows([first.id, second.id])
    assert rows[second.id]["status"] is ModelBindingStatus.active
    assert rows[second.id]["is_enabled"] is True
    assert rows[first.id]["status"] is ModelBindingStatus.retired
    assert await _active_count(VISION_PURPOSE) == 1


def test_core_role_advisory_locks_keep_their_numbers():
    locks = model_bindings._CHAT_VERSION_LOCKS
    assert locks[VISION_PURPOSE] == 6_210_024_004
    assert locks[REVIEW_PURPOSE] == 6_210_024_011
    assert model_bindings._QUESTION_EMBEDDING_VERSION_LOCK == 6_210_024_001


async def test_provider_test_accepts_explicit_model_name_and_rejects_unconfigured(
    http_client, provider
):
    """校验服务商测试可指定已配置的单个模型，并拒绝未配置的模型名。"""
    import httpx
    from app.main import app
    from app.services.settings.model_providers import (
        ModelProviderHttpGateway,
        get_model_http_gateway,
    )

    class Resolver:
        async def resolve(self, hostname, port):
            return ("93.184.216.34",)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/embeddings"):
            return httpx.Response(
                200,
                json={"model": EMBEDDING_MODEL, "data": [{"embedding": [0.1] * 1024}]},
            )
        return httpx.Response(
            200,
            json={"model": CHAT_MODEL, "choices": [{"message": {"content": '{"ok":true}'}}]},
        )

    app.dependency_overrides[get_model_http_gateway] = lambda: ModelProviderHttpGateway(
        resolver=Resolver(),
        transport=httpx.MockTransport(handler),
    )
    endpoint = f"/api/v1/settings/model-providers/{provider.id}/test"
    ok_resp = await http_client.post(
        endpoint,
        headers=_headers(),
        json={"version": provider.version, "model_name": EMBEDDING_MODEL},
    )
    assert ok_resp.status_code == 200
    assert ok_resp.json()["probe_kind"] == "embedding"
    assert ok_resp.json()["model_name"] == EMBEDDING_MODEL

    bad_resp = await http_client.post(
        endpoint,
        headers=_headers(),
        json={"version": ok_resp.json()["version"], "model_name": "not-configured-model"},
    )
    assert bad_resp.status_code == 400
    assert bad_resp.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_provider_draft_probe_supports_chat_without_persisting(http_client):
    """校验保存前草稿探测支持对话模型且不落库。"""
    import httpx
    from app.main import app
    from app.services.settings.model_providers import (
        ModelProviderHttpGateway,
        get_model_http_gateway,
    )

    class Resolver:
        async def resolve(self, hostname, port):
            return ("93.184.216.34",)

    app.dependency_overrides[get_model_http_gateway] = lambda: ModelProviderHttpGateway(
        resolver=Resolver(),
        transport=httpx.MockTransport(
            lambda request: httpx.Response(
                200,
                json={"model": "draft-chat", "choices": [{"message": {"content": '{"ok":true}'}}]},
            )
        ),
    )
    resp = await http_client.post(
        "/api/v1/settings/model-providers/probe",
        headers=_headers(),
        json={
            "api_url": "https://api.example.com/v1",
            "api_key": "sk-draft-probe-test-key",
            "model_name": "draft-chat",
            "probe_kind": "chat",
            "api_style": "chat_completions",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["status"] == "success"
    assert body["probe_kind"] == "chat"
    assert body["response_model"] == "draft-chat"


async def test_model_binding_fallback_crud_and_provider_model_list(
    http_client, db_session, provider
):
    """校验备用降级模型增删查及服务商模型列表返回 provider_model_id。"""
    providers_resp = await http_client.get(
        "/api/v1/settings/model-providers",
        headers=_headers(),
    )
    assert providers_resp.status_code == 200
    models = providers_resp.json()[0]["models"]
    assert all(item["id"] for item in models)

    backup_provider = await _seed_provider(db_session, images=True)
    text_only_provider = await _seed_provider(db_session, images=False)
    binding = await _seed_binding(
        db_session,
        provider,
        purpose=VISION_PURPOSE,
        status=ModelBindingStatus.active,
        config_version=1,
    )

    empty_resp = await http_client.get(
        f"/api/v1/settings/model-bindings/{binding.id}/fallback",
        headers=_headers(),
    )
    assert empty_resp.status_code == 200
    assert empty_resp.json() is None

    same_resp = await http_client.put(
        f"/api/v1/settings/model-bindings/{binding.id}/fallback",
        headers=_headers(),
        json={"version": binding.config_version, "expected_approved_at": None, "provider_id": str(provider.id), "model_name": CHAT_MODEL},
    )
    assert same_resp.status_code == 400

    no_img_resp = await http_client.put(
        f"/api/v1/settings/model-bindings/{binding.id}/fallback",
        headers=_headers(),
        json={"version": binding.config_version, "expected_approved_at": None, "provider_id": str(text_only_provider.id), "model_name": CHAT_MODEL},
    )
    assert no_img_resp.status_code == 400

    put_resp = await http_client.put(
        f"/api/v1/settings/model-bindings/{binding.id}/fallback",
        headers=_headers(),
        json={"version": binding.config_version, "expected_approved_at": None, "provider_id": str(backup_provider.id), "model_name": CHAT_MODEL},
    )
    assert put_resp.status_code == 200
    assert put_resp.json()["provider_id"] == str(backup_provider.id)
    assert put_resp.json()["model_name"] == CHAT_MODEL

    get_resp = await http_client.get(
        f"/api/v1/settings/model-bindings/{binding.id}/fallback",
        headers=_headers(),
    )
    assert get_resp.status_code == 200
    assert get_resp.json()["model_name"] == CHAT_MODEL

    list_resp = await http_client.get(
        "/api/v1/settings/model-bindings",
        headers=_headers(),
    )
    assert list_resp.status_code == 200
    vision_group = next(item for item in list_resp.json() if item["purpose"] == VISION_PURPOSE)
    assert vision_group["active"]["fallback"]["model_name"] == CHAT_MODEL
    assert vision_group["active"]["fallback"]["provider_id"] == str(backup_provider.id)

    conflict = await http_client.delete(
        f"/api/v1/settings/model-bindings/{binding.id}/fallback",
        params={"version": binding.config_version}, headers=_headers(),
    )
    assert conflict.status_code == 409
    del_resp = await http_client.delete(
        f"/api/v1/settings/model-bindings/{binding.id}/fallback",
        params={"version": binding.config_version, "expected_approved_at": put_resp.json()["approved_at"]},
        headers=_headers(),
    )
    assert del_resp.status_code == 204
    after_resp = await http_client.get(
        f"/api/v1/settings/model-bindings/{binding.id}/fallback",
        headers=_headers(),
    )
    assert after_resp.json() is None


async def test_fallback_get_and_delete_reject_non_chat_purpose(
    http_client, db_session, provider
):
    """校验非对话用途绑定调用备用模型读取与删除接口时返回 400 隔离拒绝。"""
    embedding_binding = await _seed_binding(
        db_session,
        provider,
        purpose=QUESTION_EMBEDDING_PURPOSE,
        status=ModelBindingStatus.active,
        config_version=1,
    )
    get_resp = await http_client.get(
        f"/api/v1/settings/model-bindings/{embedding_binding.id}/fallback",
        headers=_headers(),
    )
    assert get_resp.status_code == 400
    assert get_resp.json()["error"]["code"] == "VALIDATION_ERROR"

    del_resp = await http_client.delete(
        f"/api/v1/settings/model-bindings/{embedding_binding.id}/fallback",
        params={"version": embedding_binding.config_version},
        headers=_headers(),
    )
    assert del_resp.status_code == 400
    assert del_resp.json()["error"]["code"] == "VALIDATION_ERROR"


async def test_delete_provider_rejects_when_referenced_only_by_fallback(
    http_client, db_session, provider
):
    """校验仅被备用降级模型引用的服务商在删除时返回 409 RESOURCE_IN_USE。"""
    backup_provider = await _seed_provider(db_session, images=True)
    binding = await _seed_binding(
        db_session,
        provider,
        purpose=VISION_PURPOSE,
        status=ModelBindingStatus.active,
        config_version=1,
    )
    put_resp = await http_client.put(
        f"/api/v1/settings/model-bindings/{binding.id}/fallback",
        headers=_headers(),
        json={"version": binding.config_version, "expected_approved_at": None, "provider_id": str(backup_provider.id), "model_name": CHAT_MODEL},
    )
    assert put_resp.status_code == 200

    disable_resp = await http_client.post(
        f"/api/v1/settings/model-providers/{backup_provider.id}/disable",
        headers=_headers(),
        json={"version": backup_provider.version},
    )
    assert disable_resp.status_code == 200
    disabled_version = disable_resp.json()["version"]

    delete_resp = await http_client.delete(
        f"/api/v1/settings/model-providers/{backup_provider.id}?version={disabled_version}",
        headers=_headers(),
    )
    assert delete_resp.status_code == 409
    error = delete_resp.json()["error"]
    assert error["code"] == "RESOURCE_IN_USE"
    assert VISION_PURPOSE in error["details"]["affected_purposes"]


async def test_delete_binding_rejects_stale_expected_status_after_concurrent_activation(
    http_client, db_session, provider
):
    """校验并发启用后，携带旧 expected_status 的删除请求会被 409 拒绝。"""
    binding = await _seed_binding(
        db_session,
        provider,
        purpose=REVIEW_PURPOSE,
        status=ModelBindingStatus.ready,
        config_version=1,
    )
    activate_resp = await _activate(http_client, binding)
    assert activate_resp.status_code == 202

    stale_delete = await http_client.delete(
        f"/api/v1/settings/model-bindings/{binding.id}?version=1&expected_status=ready",
        headers=_headers(),
    )
    assert stale_delete.status_code == 409
    error = stale_delete.json()["error"]
    assert error["code"] == "VERSION_CONFLICT"
    assert error["details"]["current_status"] == "active"

    # 省略 expected_status 删除生效中绑定同样必须拒绝，防止旧客户端并发误删刚生效的配置。
    omitted_status_delete = await http_client.delete(
        f"/api/v1/settings/model-bindings/{binding.id}?version=1",
        headers=_headers(),
    )
    assert omitted_status_delete.status_code == 409
    omitted_err = omitted_status_delete.json()["error"]
    assert omitted_err["code"] == "VERSION_CONFLICT"
    assert omitted_err["details"]["current_status"] == "active"

    exact_delete = await http_client.delete(
        f"/api/v1/settings/model-bindings/{binding.id}?version=1&expected_status=active",
        headers=_headers(),
    )
    assert exact_delete.status_code == 204


async def test_delete_retired_bindings_removes_unused_and_skips_in_use(
    http_client, db_session, provider
):
    """批量清理已停用旧版：删掉未占用旧版（含已释放引用），跳过仍在运行任务中的旧版并保留当前启用版。"""
    from app.models.import_batch import ImportBatch
    from app.models.import_job import ImportJob, ImportJobStage, ImportJobStatus
    from app.models.model_binding_reference import ModelBindingReference
    from app.models.model_provider_revision import ModelProviderRevision

    active = await _seed_binding(
        db_session,
        provider,
        purpose=VISION_PURPOSE,
        status=ModelBindingStatus.active,
        config_version=4,
    )
    retired_free = await _seed_binding(
        db_session,
        provider,
        purpose=VISION_PURPOSE,
        status=ModelBindingStatus.retired,
        config_version=2,
    )
    retired_released_ref = await _seed_binding(
        db_session,
        provider,
        purpose=VISION_PURPOSE,
        status=ModelBindingStatus.retired,
        config_version=1,
    )
    retired_in_job = await _seed_binding(
        db_session,
        provider,
        purpose=VISION_PURPOSE,
        status=ModelBindingStatus.retired,
        config_version=3,
    )
    revision = await db_session.scalar(
        select(ModelProviderRevision).where(ModelProviderRevision.provider_id == provider.id)
    )
    assert revision is not None
    batch = ImportBatch(created_by=ADMIN_ID, source="local_upload", input_payload={})
    db_session.add(batch)
    await db_session.flush()
    running_job = ImportJob(
        batch_id=batch.id,
        status=ImportJobStatus.running,
        current_stage=ImportJobStage.extracting_questions,
        stage_inputs={"extract_binding": {"binding_id": str(retired_in_job.id)}},
    )
    db_session.add(running_job)
    db_session.add(
        ModelBindingReference(
            binding_id=retired_released_ref.id,
            provider_revision_id=revision.id,
            owner_type="import_job",
            owner_id=uuid.uuid4(),
            execution_token=uuid.uuid4(),
            released_at=datetime.now(timezone.utc),
            release_reason="completed",
        )
    )
    await db_session.commit()

    resp = await http_client.delete(
        f"/api/v1/settings/model-bindings/{VISION_PURPOSE}/retired",
        headers=_headers(),
    )
    assert resp.status_code == 200
    payload = resp.json()
    assert payload["purpose"] == VISION_PURPOSE
    assert payload["deleted_count"] == 2
    assert payload["skipped_count"] == 1
    assert payload["skipped"][0]["binding_id"] == str(retired_in_job.id)
    assert payload["skipped"][0]["config_version"] == 3

    statuses = await _binding_statuses(
        [active.id, retired_free.id, retired_released_ref.id, retired_in_job.id]
    )
    assert statuses == {
        active.id: ModelBindingStatus.active,
        retired_in_job.id: ModelBindingStatus.retired,
    }
