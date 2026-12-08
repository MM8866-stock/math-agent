"""服务商连接重配置：探测、保存与历史保留契约（真实 HTTP + 假上游）。

覆盖用户编辑 AI 服务时同一次提交新端点、新密钥、新协议与新模型列表的场景：
- 探测只使用本次提交的新配置，不把历史业务绑定的模型、路径拼到新连接上；
- 已保存配置的连接测试只验证当前配置的模型；
- 请求头的清除 / ``****`` 保留 / 覆盖在探测与保存两处一致；
- 上游失败不落库草稿端点、密钥与模型，且不泄露密钥；
- 移除仍被 active 或历史绑定引用的模型不阻断保存，历史行、历史修订与单价保留。
"""

from __future__ import annotations

import json
import uuid
from collections.abc import AsyncGenerator

import httpx
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.config import settings
from app.database import get_async_session
from app.models import (
    AuditEvent,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderModel,
    ModelProviderRevision,
)
from app.services.secrets import decrypt_secret
from app.utils.security import create_jwt_token
from tests.conftest import TestSessionLocal

pytestmark = pytest.mark.usefixtures("clean_business_tables")

ADMIN_ID = uuid.UUID("00000000-0000-0000-0000-000000000010")
OLD_URL = "https://old-gateway.example/v1"
NEW_URL = "https://new-gateway.example/v1"
OLD_KEY = "sk-old-gateway-1234"
NEW_KEY = "sk-new-gateway-5678"
OLD_MODEL = "cline-pass/deepseek-v4.1-flash"
NEW_MODEL = "deepseek-v4.1-flash"
LEGACY_MODEL = "legacy-retired-model"
PROVIDERS_URL = "/api/v1/settings/model-providers"


class FixedResolver:
    """把域名固定解析到公网地址，测试不依赖真实 DNS。"""

    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        """返回固定公网地址。"""

        return ("93.184.216.34",)


def _authorization() -> dict[str, str]:
    return {"Authorization": f"Bearer {create_jwt_token(str(ADMIN_ID), 'admin')}"}


def _reject_unexpected_request(request: httpx.Request) -> httpx.Response:
    pytest.fail(f"Unexpected upstream request: {request.method} {request.url}")


def _install_model_http_mock(handler) -> None:
    from app.main import app
    from app.services.settings.model_providers import (
        ModelProviderHttpGateway,
        get_model_http_gateway,
    )

    app.dependency_overrides[get_model_http_gateway] = lambda: ModelProviderHttpGateway(
        resolver=FixedResolver(),
        transport=httpx.MockTransport(handler),
    )


@pytest_asyncio.fixture
async def http_client(monkeypatch) -> AsyncGenerator[AsyncClient, None]:
    """关闭鉴权旁路、注入假上游的测试客户端，结束后清理依赖覆盖。"""

    from app.main import app
    from app.services.settings.model_providers import (
        ModelProviderHttpGateway,
        get_model_http_gateway,
    )

    monkeypatch.setitem(settings.__dict__, "AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)
    monkeypatch.setattr(
        settings,
        "JWT_SECRET",
        "test-jwt-secret-at-least-64-bytes-long-for-all-hmac-algorithms-1234",
    )
    monkeypatch.setattr(
        settings,
        "MODEL_SECRET_ENCRYPTION_KEY",
        Fernet.generate_key().decode(),
    )

    async def independent_session():
        async with TestSessionLocal() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_async_session] = independent_session
    app.dependency_overrides[get_model_http_gateway] = lambda: ModelProviderHttpGateway(
        resolver=FixedResolver(),
        transport=httpx.MockTransport(_reject_unexpected_request),
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    app.dependency_overrides.clear()


def _chat_response() -> httpx.Response:
    return httpx.Response(200, json={"choices": [{"message": {"content": '{"ok":true}'}}]})


def _responses_response() -> httpx.Response:
    """responses 协议的对话补全探测响应。"""

    return httpx.Response(
        200,
        json={
            "status": "completed",
            "output": [
                {"type": "message", "content": [{"type": "output_text", "text": "{}"}]}
            ],
        },
    )


def _chat_model(model_id: str) -> dict:
    return {"id": model_id, "supports_chat": True}


async def _create_provider(http_client, **overrides) -> dict:
    payload = {
        "name": f"重配置-{uuid.uuid4().hex[:8]}",
        "provider_type": "custom",
        "api_url": OLD_URL,
        "api_key": OLD_KEY,
        "enabled": True,
        "models": [_chat_model(OLD_MODEL)],
        **overrides,
    }
    response = await http_client.post(
        PROVIDERS_URL, headers=_authorization(), json=payload
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _seed_binding(
    provider_id: uuid.UUID,
    *,
    model_name: str,
    purpose: str = "question_split",
    status: ModelBindingStatus = ModelBindingStatus.active,
) -> uuid.UUID:
    """写入一条引用指定模型的绑定，返回绑定 id。"""

    async with TestSessionLocal() as session:
        provider = await session.get(ModelProvider, provider_id)
        revision_id = await session.scalar(
            select(ModelProviderRevision.id).where(
                ModelProviderRevision.provider_id == provider_id,
                ModelProviderRevision.provider_version == provider.version,
            )
        )
        binding = ModelBinding(
            purpose=purpose,
            provider_id=provider_id,
            provider_revision_id=revision_id,
            model_name=model_name,
            parameters={"api_path": "/chat/completions", "timeout_seconds": 30},
            config_version=1,
            status=status,
            is_enabled=True,
            created_by=ADMIN_ID,
            updated_by=ADMIN_ID,
        )
        session.add(binding)
        await session.commit()
        return binding.id


async def _model_snapshot(provider_id: uuid.UUID) -> dict[str, dict]:
    async with TestSessionLocal() as session:
        rows = (
            await session.scalars(
                select(ModelProviderModel).where(
                    ModelProviderModel.provider_id == provider_id
                )
            )
        ).all()
        return {
            row.model_id: {
                "id": row.id,
                "is_configured": row.is_configured,
                "input_price": row.input_price_per_mtok_micros,
                "output_price": row.output_price_per_mtok_micros,
            }
            for row in rows
        }


async def _revision_snapshot(provider_id: uuid.UUID) -> list[dict]:
    async with TestSessionLocal() as session:
        revisions = (
            await session.scalars(
                select(ModelProviderRevision)
                .where(ModelProviderRevision.provider_id == provider_id)
                .order_by(ModelProviderRevision.provider_version)
            )
        ).all()
        return [
            {
                "id": revision.id,
                "version": revision.provider_version,
                "api_url": revision.api_base_url,
                "api_style": revision.api_style,
                "api_key": decrypt_secret(revision.api_key_ciphertext),
                "model_ids": sorted(item["id"] for item in revision.model_configs or []),
            }
            for revision in revisions
        ]


async def _provider_row(provider_id: uuid.UUID) -> dict:
    async with TestSessionLocal() as session:
        provider = await session.get(ModelProvider, provider_id)
        return {
            "api_url": provider.api_base_url,
            "api_style": provider.api_style,
            "api_key": decrypt_secret(provider.api_key_ciphertext),
            "key_mask": provider.api_key_mask,
            "version": provider.version,
            "connection_status": provider.connection_status,
            "display_name": provider.display_name,
        }


async def _binding_row(binding_id: uuid.UUID) -> dict:
    async with TestSessionLocal() as session:
        binding = await session.get(ModelBinding, binding_id)
        return {
            "model_name": binding.model_name,
            "status": binding.status,
            "provider_revision_id": binding.provider_revision_id,
        }


async def _audit_events(provider_id: uuid.UUID, action: str) -> list[dict]:
    async with TestSessionLocal() as session:
        events = (
            await session.scalars(
                select(AuditEvent)
                .where(
                    AuditEvent.entity_id == provider_id,
                    AuditEvent.action == action,
                )
                .order_by(AuditEvent.created_at, AuditEvent.id)
            )
        ).all()
        return [
            {"changes": event.changes, "evidence": event.evidence} for event in events
        ]


def _requested_model(request: httpx.Request) -> str:
    return json.loads(request.content)["model"]


@pytest.mark.asyncio
async def test_new_endpoint_key_and_models_probe_only_the_new_configuration(http_client):
    """新端点/新密钥/新模型同批提交时，只向新端点发新模型与新密钥。"""

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _chat_response()

    _install_model_http_mock(handler)
    provider = await _create_provider(http_client)
    provider_id = uuid.UUID(provider["id"])
    await _seed_binding(provider_id, model_name=OLD_MODEL)

    updated = await http_client.patch(
        f"{PROVIDERS_URL}/{provider['id']}",
        headers=_authorization(),
        json={
            "version": provider["version"],
            "api_url": NEW_URL,
            "api_style": "chat_completions",
            "replace_api_key": True,
            "confirm_replace_api_key": True,
            "api_key": NEW_KEY,
            "models": [_chat_model(NEW_MODEL)],
        },
    )

    assert updated.status_code == 200, updated.text
    # 只发出一次探测，目标是新端点 + 新模型，凭据是新密钥。
    assert [(request.method, str(request.url)) for request in requests] == [
        ("POST", f"{NEW_URL}/chat/completions")
    ]
    assert requests[0].headers["Authorization"] == f"Bearer {NEW_KEY}"
    assert _requested_model(requests[0]) == NEW_MODEL
    assert OLD_URL not in " ".join(str(request.url) for request in requests)

    body = updated.json()
    assert body["api_url"] == NEW_URL
    assert body["key_mask"] == "****5678"
    assert body["connection_status"] == "success"
    assert [model["id"] for model in body["models"]] == [NEW_MODEL]
    assert OLD_KEY not in updated.text and NEW_KEY not in updated.text

    stored = await _provider_row(provider_id)
    assert stored["api_url"] == NEW_URL
    assert stored["api_key"] == NEW_KEY
    revisions = await _revision_snapshot(provider_id)
    # 乐观锁版本可能因一次请求内的多次写入跳号（基线既有行为），这里只要求严格递增。
    assert [revision["version"] for revision in revisions] == sorted(
        revision["version"] for revision in revisions
    )
    assert revisions[0]["version"] == 1
    assert [revision["api_url"] for revision in revisions] == [OLD_URL, NEW_URL]
    assert [revision["api_key"] for revision in revisions] == [OLD_KEY, NEW_KEY]
    # 历史修订保留旧模型，新修订只记录本次提交的模型。
    assert revisions[0]["model_ids"] == [OLD_MODEL]
    assert revisions[-1]["model_ids"] == [NEW_MODEL]
    assert revisions[-1]["version"] == stored["version"]

    tested = await _audit_events(provider_id, "model_provider.connection_tested")
    assert tested[-1]["evidence"]["model_name"] == NEW_MODEL
    assert tested[-1]["evidence"]["api_url"] == NEW_URL
    assert tested[-1]["evidence"]["probe_kind"] == "chat"
    assert tested[-1]["evidence"]["key_mask"] == "****5678"
    assert NEW_KEY not in json.dumps(tested, ensure_ascii=False)

    updated_events = await _audit_events(provider_id, "model_provider.updated")
    # 审计只记录生效字段的变化，不复制整份模型清单。
    assert updated_events[-1]["changes"]["api_url"] == {"old": OLD_URL, "new": NEW_URL}
    assert "models" not in updated_events[-1]["changes"]


@pytest.mark.asyncio
async def test_api_style_switch_probes_new_path_and_persists_style_consistently(
    http_client,
):
    """chat_completions → responses 切换：探测走新协议路径，保存的 style 与之一致。"""

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _responses_response()

    _install_model_http_mock(handler)
    provider = await _create_provider(http_client)
    provider_id = uuid.UUID(provider["id"])
    await _seed_binding(provider_id, model_name=OLD_MODEL)

    updated = await http_client.patch(
        f"{PROVIDERS_URL}/{provider['id']}",
        headers=_authorization(),
        json={
            "version": provider["version"],
            "api_url": NEW_URL,
            "api_style": "responses",
            "replace_api_key": True,
            "confirm_replace_api_key": True,
            "api_key": NEW_KEY,
            "models": [_chat_model(NEW_MODEL)],
        },
    )

    assert updated.status_code == 200, updated.text
    # 真实请求路径必须按新协议走 /responses，而不是 chat_completions 的 /chat/completions。
    assert [(request.method, str(request.url)) for request in requests] == [
        ("POST", f"{NEW_URL}/responses")
    ]
    assert requests[0].headers["Authorization"] == f"Bearer {NEW_KEY}"
    assert _requested_model(requests[0]) == NEW_MODEL
    payload = json.loads(requests[0].content)
    assert payload["model"] == NEW_MODEL
    assert "max_output_tokens" in payload

    body = updated.json()
    assert body["api_style"] == "responses"
    assert body["api_url"] == NEW_URL
    assert [model["id"] for model in body["models"]] == [NEW_MODEL]

    # 保存结果与探测口径一致：provider 行、新修订与审计证据都是 responses + 新目标。
    stored = await _provider_row(provider_id)
    assert (stored["api_style"], stored["api_url"], stored["api_key"]) == (
        "responses",
        NEW_URL,
        NEW_KEY,
    )
    revisions = await _revision_snapshot(provider_id)
    assert [revision["api_style"] for revision in revisions] == [
        "chat_completions",
        "responses",
    ]
    assert revisions[-1]["model_ids"] == [NEW_MODEL]
    assert revisions[-1]["version"] == stored["version"]

    tested = await _audit_events(provider_id, "model_provider.connection_tested")
    assert tested[-1]["evidence"]["api_style"] == "responses"
    assert tested[-1]["evidence"]["api_url"] == NEW_URL
    assert tested[-1]["evidence"]["model_name"] == NEW_MODEL

    # 保存后测试已保存配置仍走新协议。
    requests.clear()
    tested_again = await http_client.post(
        f"{PROVIDERS_URL}/{provider['id']}/test",
        headers=_authorization(),
        json={"version": updated.json()["version"]},
    )
    assert tested_again.status_code == 200, tested_again.text
    assert str(requests[0].url) == f"{NEW_URL}/responses"


@pytest.mark.asyncio
async def test_saved_configuration_test_uses_current_model_not_old_binding(http_client):
    """保存后测试已保存配置时，只验证当前配置的模型，不回退到旧绑定模型。"""

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _chat_response()

    _install_model_http_mock(handler)
    provider = await _create_provider(http_client)
    provider_id = uuid.UUID(provider["id"])
    await _seed_binding(provider_id, model_name=OLD_MODEL)

    updated = await http_client.patch(
        f"{PROVIDERS_URL}/{provider['id']}",
        headers=_authorization(),
        json={
            "version": provider["version"],
            "api_url": NEW_URL,
            "replace_api_key": True,
            "confirm_replace_api_key": True,
            "api_key": NEW_KEY,
            "models": [_chat_model(NEW_MODEL)],
        },
    )
    assert updated.status_code == 200, updated.text
    requests.clear()

    tested = await http_client.post(
        f"{PROVIDERS_URL}/{provider['id']}/test",
        headers=_authorization(),
        json={"version": updated.json()["version"]},
    )

    assert tested.status_code == 200, tested.text
    body = tested.json()
    assert (body["probe_kind"], body["model_name"]) == ("chat", NEW_MODEL)
    # 配置驱动的探测没有业务用途，不得把旧绑定的用途或模型算到新连接上。
    assert body["purpose"] is None
    assert [(request.method, str(request.url)) for request in requests] == [
        ("POST", f"{NEW_URL}/chat/completions")
    ]
    assert _requested_model(requests[0]) == NEW_MODEL
    assert OLD_MODEL not in requests[0].content.decode()


@pytest.mark.asyncio
async def test_submitted_model_list_is_saved_whole_and_probed_deterministically(
    http_client,
):
    """提交多项模型时全部落库，探测目标确定且一定取自提交集合。"""

    probed: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        probed.append(_requested_model(request))
        return _chat_response()

    _install_model_http_mock(handler)
    submitted = [_chat_model("zeta-chat-model"), _chat_model("alpha-chat-model")]
    submitted_ids = {model["id"] for model in submitted}
    saved: list[set[str]] = []
    for _ in range(2):
        provider = await _create_provider(http_client, name=f"多项-{uuid.uuid4().hex[:8]}")
        updated = await http_client.patch(
            f"{PROVIDERS_URL}/{provider['id']}",
            headers=_authorization(),
            json={
                "version": provider["version"],
                "api_url": NEW_URL,
                "replace_api_key": True,
                "confirm_replace_api_key": True,
                "api_key": NEW_KEY,
                "models": submitted,
            },
        )
        assert updated.status_code == 200, updated.text
        saved.append({model["id"] for model in updated.json()["models"]})

    assert all(models == submitted_ids for models in saved)
    assert probed[0] in submitted_ids and probed[1] in submitted_ids
    # 同一份提交两次得到同一个探测目标，不随请求次序漂移。
    assert probed[0] == probed[1]


@pytest.mark.asyncio
async def test_omitted_models_keeps_binding_probe_contract_for_key_replacement(
    http_client,
):
    """省略 models 的换钥仍按原绑定契约探测，且不改动已保存模型清单。"""

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _chat_response()

    _install_model_http_mock(handler)
    provider = await _create_provider(http_client)
    provider_id = uuid.UUID(provider["id"])
    await _seed_binding(provider_id, model_name=OLD_MODEL)

    updated = await http_client.patch(
        f"{PROVIDERS_URL}/{provider['id']}",
        headers=_authorization(),
        json={
            "version": provider["version"],
            "replace_api_key": True,
            "confirm_replace_api_key": True,
            "api_key": NEW_KEY,
        },
    )

    assert updated.status_code == 200, updated.text
    assert [(request.method, str(request.url)) for request in requests] == [
        ("POST", f"{OLD_URL}/chat/completions")
    ]
    assert _requested_model(requests[0]) == OLD_MODEL
    assert [model["id"] for model in updated.json()["models"]] == [OLD_MODEL]
    stored = await _provider_row(provider_id)
    assert stored["api_url"] == OLD_URL and stored["api_key"] == NEW_KEY


@pytest.mark.asyncio
async def test_empty_model_list_is_rejected_before_any_probe_or_write(http_client):
    """空模型列表按请求契约拒绝，不发起探测也不写入。"""

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _chat_response()

    _install_model_http_mock(handler)
    provider = await _create_provider(http_client)
    provider_id = uuid.UUID(provider["id"])

    response = await http_client.patch(
        f"{PROVIDERS_URL}/{provider['id']}",
        headers=_authorization(),
        json={"version": provider["version"], "models": []},
    )

    assert response.status_code == 422
    assert requests == []
    stored = await _provider_row(provider_id)
    assert stored["version"] == provider["version"]
    assert set(await _model_snapshot(provider_id)) == {OLD_MODEL}


@pytest.mark.asyncio
async def test_header_mask_and_override_apply_to_probe_and_saved_configuration(
    http_client,
):
    """``****`` 保留已保存值、新值覆盖，探测与保存使用同一份请求头。"""

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _chat_response()

    _install_model_http_mock(handler)
    provider = await _create_provider(
        http_client, headers={"X-Keep": "keep-value", "X-Drop": "drop-value"}
    )
    # 不提交 models 的换钥走绑定探测契约，这里用绑定把探测固定到 chat。
    await _seed_binding(uuid.UUID(provider["id"]), model_name=OLD_MODEL)

    updated = await http_client.patch(
        f"{PROVIDERS_URL}/{provider['id']}",
        headers=_authorization(),
        json={
            "version": provider["version"],
            "replace_api_key": True,
            "confirm_replace_api_key": True,
            "api_key": NEW_KEY,
            "headers": {"X-Keep": "****", "X-New": "new-value"},
        },
    )

    assert updated.status_code == 200, updated.text
    sent = requests[0].headers
    assert sent["X-Keep"] == "keep-value"
    assert sent["X-New"] == "new-value"
    assert "X-Drop" not in sent
    assert updated.json()["header_names"] == ["X-Keep", "X-New"]
    assert updated.json()["header_masks"] == {"X-Keep": "****", "X-New": "****"}

    requests.clear()
    tested = await http_client.post(
        f"{PROVIDERS_URL}/{provider['id']}/test",
        headers=_authorization(),
        json={"version": updated.json()["version"]},
    )
    assert tested.status_code == 200, tested.text
    assert requests[0].headers["X-Keep"] == "keep-value"
    assert requests[0].headers["X-New"] == "new-value"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "clearing",
    [{"clear_headers": True}, {"headers": {}}],
    ids=["clear_headers", "empty_headers"],
)
async def test_clearing_headers_removes_saved_headers_from_probe_and_configuration(
    http_client,
    clearing,
):
    """clear_headers 与空 headers 都清空已保存请求头，探测与保存结果一致。"""

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _chat_response()

    _install_model_http_mock(handler)
    provider = await _create_provider(
        http_client, headers={"X-Keep": "keep-value"}
    )
    # 同前：不提交 models 时由绑定决定探测方式，避免退到 /models 通用发现。
    await _seed_binding(uuid.UUID(provider["id"]), model_name=OLD_MODEL)

    updated = await http_client.patch(
        f"{PROVIDERS_URL}/{provider['id']}",
        headers=_authorization(),
        json={
            "version": provider["version"],
            "replace_api_key": True,
            "confirm_replace_api_key": True,
            "api_key": NEW_KEY,
            **clearing,
        },
    )

    assert updated.status_code == 200, updated.text
    assert "X-Keep" not in requests[0].headers
    assert updated.json()["header_names"] == []
    assert updated.json()["header_masks"] == {}

    # 保存后测试已保存配置同样不带已清除的请求头。
    requests.clear()
    tested = await http_client.post(
        f"{PROVIDERS_URL}/{provider['id']}/test",
        headers=_authorization(),
        json={"version": updated.json()["version"]},
    )
    assert tested.status_code == 200, tested.text
    assert "X-Keep" not in requests[0].headers


@pytest.mark.asyncio
async def test_masked_header_without_saved_value_is_rejected_before_any_probe(
    http_client,
):
    """``****`` 没有对应的已保存值时拒绝请求，不把掩码当凭据发往上游。"""

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _chat_response()

    _install_model_http_mock(handler)
    provider = await _create_provider(http_client, headers={"X-Keep": "keep-value"})

    response = await http_client.patch(
        f"{PROVIDERS_URL}/{provider['id']}",
        headers=_authorization(),
        json={"version": provider["version"], "headers": {"X-Missing": "****"}},
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"
    assert requests == []
    listing = await http_client.get(PROVIDERS_URL, headers=_authorization())
    stored = next(
        item for item in listing.json() if item["id"] == provider["id"]
    )
    assert stored["header_names"] == ["X-Keep"]


@pytest.mark.asyncio
async def test_failed_probe_keeps_endpoint_key_and_models_and_hides_key(http_client):
    """上游失败时不落库新端点、新密钥与新模型，响应不泄露密钥。"""

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(503, json={"error": f"rejected {NEW_KEY}"})

    _install_model_http_mock(handler)
    provider = await _create_provider(http_client)
    provider_id = uuid.UUID(provider["id"])
    binding_id = await _seed_binding(provider_id, model_name=OLD_MODEL)

    response = await http_client.patch(
        f"{PROVIDERS_URL}/{provider['id']}",
        headers=_authorization(),
        json={
            "version": provider["version"],
            "api_url": NEW_URL,
            "replace_api_key": True,
            "confirm_replace_api_key": True,
            "api_key": NEW_KEY,
            "models": [_chat_model(NEW_MODEL)],
        },
    )

    assert response.status_code == 422
    details = response.json()["error"]["details"]
    # 失败详情回报的是本次实际验证的新目标，便于解释「探测失败」。
    assert (details["probe_kind"], details["model_name"]) == ("chat", NEW_MODEL)
    assert OLD_KEY not in response.text and NEW_KEY not in response.text
    assert [(request.method, str(request.url)) for request in requests] == [
        ("POST", f"{NEW_URL}/chat/completions")
    ]
    assert requests[0].headers["Authorization"] == f"Bearer {NEW_KEY}"

    stored = await _provider_row(provider_id)
    assert stored["api_url"] == OLD_URL
    assert stored["api_key"] == OLD_KEY
    assert stored["key_mask"] == "****1234"
    models = await _model_snapshot(provider_id)
    assert set(models) == {OLD_MODEL}
    assert models[OLD_MODEL]["is_configured"] is True
    binding = await _binding_row(binding_id)
    assert binding["model_name"] == OLD_MODEL
    revisions = await _revision_snapshot(provider_id)
    assert all(revision["api_url"] == OLD_URL for revision in revisions)
    assert all(revision["api_key"] == OLD_KEY for revision in revisions)
    assert all(revision["model_ids"] == [OLD_MODEL] for revision in revisions)

    tested = await _audit_events(provider_id, "model_provider.connection_tested")
    assert tested[-1]["evidence"]["api_url"] == NEW_URL
    assert tested[-1]["evidence"]["model_name"] == NEW_MODEL
    assert NEW_KEY not in json.dumps(tested, ensure_ascii=False)


@pytest.mark.asyncio
async def test_concurrent_version_change_during_probe_does_not_persist_new_configuration(
    http_client,
):
    """探测期间配置被他人改动时返回冲突，不覆盖新端点、新密钥与新模型。"""

    provider = await _create_provider(http_client)
    provider_id = uuid.UUID(provider["id"])

    async def handler(request: httpx.Request) -> httpx.Response:
        async with TestSessionLocal() as session:
            concurrent = await session.get(ModelProvider, provider_id)
            concurrent.display_name = "并发改名"
            await session.commit()
        return _chat_response()

    _install_model_http_mock(handler)

    response = await http_client.patch(
        f"{PROVIDERS_URL}/{provider['id']}",
        headers=_authorization(),
        json={
            "version": provider["version"],
            "api_url": NEW_URL,
            "replace_api_key": True,
            "confirm_replace_api_key": True,
            "api_key": NEW_KEY,
            "models": [_chat_model(NEW_MODEL)],
        },
    )

    assert response.status_code == 409
    stored = await _provider_row(provider_id)
    assert stored["display_name"] == "并发改名"
    assert stored["api_url"] == OLD_URL
    assert stored["api_key"] == OLD_KEY
    models = await _model_snapshot(provider_id)
    assert set(models) == {OLD_MODEL}
    assert models[OLD_MODEL]["is_configured"] is True


@pytest.mark.asyncio
async def test_removing_referenced_models_keeps_history_bindings_and_prices(http_client):
    """移除被 active 与历史绑定引用的模型不阻断保存，历史行与引用保持不变。"""

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _chat_response()

    _install_model_http_mock(handler)
    provider = await _create_provider(
        http_client,
        models=[_chat_model(OLD_MODEL), _chat_model(LEGACY_MODEL), _chat_model(NEW_MODEL)],
    )
    provider_id = uuid.UUID(provider["id"])
    active_binding = await _seed_binding(provider_id, model_name=OLD_MODEL)
    retired_binding = await _seed_binding(
        provider_id,
        model_name=LEGACY_MODEL,
        purpose="question_extract_text",
        status=ModelBindingStatus.retired,
    )
    before = await _model_snapshot(provider_id)
    priced = await http_client.put(
        f"/api/v1/settings/model-prices/{before[OLD_MODEL]['id']}",
        headers=_authorization(),
        json={"input_price": "1", "output_price": "4"},
    )
    assert priced.status_code == 200, priced.text
    revisions_before = await _revision_snapshot(provider_id)

    updated = await http_client.patch(
        f"{PROVIDERS_URL}/{provider['id']}",
        headers=_authorization(),
        json={"version": provider["version"], "models": [_chat_model(NEW_MODEL)]},
    )

    assert updated.status_code == 200, updated.text
    assert [model["id"] for model in updated.json()["models"]] == [NEW_MODEL]

    models = await _model_snapshot(provider_id)
    assert set(models) == {OLD_MODEL, LEGACY_MODEL, NEW_MODEL}
    assert models[OLD_MODEL]["is_configured"] is False
    assert models[LEGACY_MODEL]["is_configured"] is False
    assert models[NEW_MODEL]["is_configured"] is True
    # 移除只改可用性：历史行与单价保留，供历史修订与已冻结任务读取。
    assert models[OLD_MODEL]["id"] == before[OLD_MODEL]["id"]
    assert models[OLD_MODEL]["input_price"] == 1_000_000
    assert models[OLD_MODEL]["output_price"] == 4_000_000
    assert models[LEGACY_MODEL]["id"] == before[LEGACY_MODEL]["id"]

    assert (await _binding_row(active_binding))["model_name"] == OLD_MODEL
    assert (await _binding_row(active_binding))["status"] is ModelBindingStatus.active
    assert (await _binding_row(retired_binding))["model_name"] == LEGACY_MODEL
    revisions = await _revision_snapshot(provider_id)
    assert revisions[0] == revisions_before[0]
    assert revisions[1]["model_ids"] == [NEW_MODEL]


@pytest.mark.asyncio
async def test_readding_removed_model_reuses_row_and_price(http_client):
    """重新加入同一模型 id 复用原行，单价不丢失。"""

    _install_model_http_mock(lambda request: _chat_response())
    provider = await _create_provider(
        http_client, models=[_chat_model(OLD_MODEL), _chat_model(NEW_MODEL)]
    )
    provider_id = uuid.UUID(provider["id"])
    before = await _model_snapshot(provider_id)
    priced = await http_client.put(
        f"/api/v1/settings/model-prices/{before[OLD_MODEL]['id']}",
        headers=_authorization(),
        json={"input_price": "2", "output_price": "8"},
    )
    assert priced.status_code == 200, priced.text

    removed = await http_client.patch(
        f"{PROVIDERS_URL}/{provider['id']}",
        headers=_authorization(),
        json={"version": provider["version"], "models": [_chat_model(NEW_MODEL)]},
    )
    assert removed.status_code == 200, removed.text

    readded = await http_client.patch(
        f"{PROVIDERS_URL}/{provider['id']}",
        headers=_authorization(),
        json={
            "version": removed.json()["version"],
            "models": [_chat_model(NEW_MODEL), _chat_model(OLD_MODEL)],
        },
    )

    assert readded.status_code == 200, readded.text
    assert {model["id"] for model in readded.json()["models"]} == {NEW_MODEL, OLD_MODEL}
    models = await _model_snapshot(provider_id)
    assert models[OLD_MODEL]["id"] == before[OLD_MODEL]["id"]
    assert models[OLD_MODEL]["is_configured"] is True
    assert models[OLD_MODEL]["input_price"] == 2_000_000
    assert models[OLD_MODEL]["output_price"] == 8_000_000


@pytest.mark.asyncio
async def test_case_changed_model_id_keeps_old_row_as_history_without_price(http_client):
    """仅大小写变化的模型 id 视为另一条模型：旧行留作历史，不继承单价。"""

    _install_model_http_mock(lambda request: _chat_response())
    provider = await _create_provider(
        http_client, models=[_chat_model("Model-A")]
    )
    provider_id = uuid.UUID(provider["id"])
    before = await _model_snapshot(provider_id)
    priced = await http_client.put(
        f"/api/v1/settings/model-prices/{before['Model-A']['id']}",
        headers=_authorization(),
        json={"input_price": "3", "output_price": "6"},
    )
    assert priced.status_code == 200, priced.text

    updated = await http_client.patch(
        f"{PROVIDERS_URL}/{provider['id']}",
        headers=_authorization(),
        json={"version": provider["version"], "models": [_chat_model("model-a")]},
    )

    assert updated.status_code == 200, updated.text
    assert [model["id"] for model in updated.json()["models"]] == ["model-a"]
    models = await _model_snapshot(provider_id)
    assert set(models) == {"Model-A", "model-a"}
    assert models["Model-A"]["is_configured"] is False
    assert models["Model-A"]["input_price"] == 3_000_000
    assert models["model-a"]["is_configured"] is True
    assert models["model-a"]["id"] != models["Model-A"]["id"]
    assert models["model-a"]["input_price"] is None
    assert models["model-a"]["output_price"] is None


@pytest.mark.asyncio
async def test_removed_model_cannot_be_selected_by_a_new_binding(http_client):
    """已移除的模型不能作为新绑定的模型选择。"""

    _install_model_http_mock(lambda request: _chat_response())
    provider = await _create_provider(
        http_client, models=[_chat_model(OLD_MODEL), _chat_model(NEW_MODEL)]
    )

    removed = await http_client.patch(
        f"{PROVIDERS_URL}/{provider['id']}",
        headers=_authorization(),
        json={"version": provider["version"], "models": [_chat_model(NEW_MODEL)]},
    )
    assert removed.status_code == 200, removed.text

    response = await http_client.post(
        "/api/v1/settings/model-bindings/question-split/drafts",
        headers=_authorization(),
        json={"provider_id": provider["id"], "model_name": OLD_MODEL},
    )

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "VALIDATION_ERROR"

    allowed = await http_client.post(
        "/api/v1/settings/model-bindings/question-split/drafts",
        headers=_authorization(),
        json={"provider_id": provider["id"], "model_name": NEW_MODEL},
    )
    assert allowed.status_code == 201, allowed.text
    assert allowed.json()["model_name"] == NEW_MODEL


@pytest.mark.asyncio
async def test_changed_endpoint_rejects_reusing_saved_api_key_or_masked_headers(http_client):
    """换地址时，草稿探测、模型发现与 PATCH 保存均禁止复用旧 API Key 或旧请求头掩码。"""

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _chat_response()

    _install_model_http_mock(handler)
    provider = await _create_provider(
        http_client, headers={"X-Tenant-Secret": "old-secret-header"}
    )

    probe_resp = await http_client.post(
        f"{PROVIDERS_URL}/probe",
        headers=_authorization(),
        json={
            "provider_id": provider["id"],
            "api_url": NEW_URL,
            "api_key": NEW_KEY,
            "model_name": NEW_MODEL,
            "probe_kind": "chat",
            "api_style": "chat_completions",
            "headers": {"X-Tenant-Secret": "****"},
        },
    )
    assert probe_resp.status_code == 200
    assert probe_resp.json()["status"] == "failed"
    assert probe_resp.json()["failure_reason"] == "headers_required_for_changed_endpoint"

    discover_resp = await http_client.post(
        f"{PROVIDERS_URL}/discover-models",
        headers=_authorization(),
        json={
            "provider_id": provider["id"],
            "api_url": NEW_URL,
            "api_key": NEW_KEY,
            "api_style": "chat_completions",
            "headers": {"X-Tenant-Secret": "****"},
        },
    )
    assert discover_resp.status_code == 200
    assert discover_resp.json()["status"] == "failed"
    assert discover_resp.json()["failure_reason"] == "headers_required_for_changed_endpoint"

    patch_no_key = await http_client.patch(
        f"{PROVIDERS_URL}/{provider['id']}",
        headers=_authorization(),
        json={"version": provider["version"], "api_url": NEW_URL},
    )
    assert patch_no_key.status_code == 400
    assert patch_no_key.json()["error"]["details"]["reason"] == "api_key_required_for_changed_endpoint"

    patch_masked_headers = await http_client.patch(
        f"{PROVIDERS_URL}/{provider['id']}",
        headers=_authorization(),
        json={
            "version": provider["version"],
            "api_url": NEW_URL,
            "replace_api_key": True,
            "confirm_replace_api_key": True,
            "api_key": NEW_KEY,
            "headers": {"X-Tenant-Secret": "****"},
        },
    )
    assert patch_masked_headers.status_code == 400
    assert patch_masked_headers.json()["error"]["details"]["reason"] == "headers_required_for_changed_endpoint"

    patch_implicit_headers = await http_client.patch(
        f"{PROVIDERS_URL}/{provider['id']}",
        headers=_authorization(),
        json={
            "version": provider["version"],
            "api_url": NEW_URL,
            "replace_api_key": True,
            "confirm_replace_api_key": True,
            "api_key": NEW_KEY,
        },
    )
    assert patch_implicit_headers.status_code == 400
    assert patch_implicit_headers.json()["error"]["details"]["reason"] == "headers_required_for_changed_endpoint"

    # 上述全部拒绝均不得发出任何出站请求。
    assert requests == []


@pytest.mark.asyncio
async def test_changed_endpoint_rejects_unreadable_old_headers_and_overwrites_ciphertext(
    http_client,
):
    """旧请求头密文暂时无法解密时，换址若省略 headers 必须拒绝；显式清除后新地址与新修订均不保留旧密文。"""

    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return _chat_response()

    _install_model_http_mock(handler)
    provider = await _create_provider(http_client)
    provider_id = uuid.UUID(provider["id"])

    # 模拟历史请求头密文因密钥轮换暂不可解密，而 API Key 仍可读。
    other_key = Fernet.generate_key()
    unreadable_ciphertext = Fernet(other_key).encrypt(b'{"X-Legacy-Secret":"leaked"}')
    async with TestSessionLocal() as session:
        stored = await session.get(ModelProvider, provider_id)
        stored.headers_ciphertext = unreadable_ciphertext
        await session.commit()
        current_version = stored.version

    # 省略 headers 换址：必须被拒绝，不得放行探测或保留旧密文。
    omitted_resp = await http_client.patch(
        f"{PROVIDERS_URL}/{provider['id']}",
        headers=_authorization(),
        json={
            "version": current_version,
            "api_url": NEW_URL,
            "replace_api_key": True,
            "confirm_replace_api_key": True,
            "api_key": NEW_KEY,
        },
    )
    assert omitted_resp.status_code == 400
    assert omitted_resp.json()["error"]["details"]["reason"] == "headers_required_for_changed_endpoint"
    assert requests == []

    # 显式清除请求头换址：探测成功并在同事务覆写密文，新地址与新修订均不再继承旧密文。
    cleared_resp = await http_client.patch(
        f"{PROVIDERS_URL}/{provider['id']}",
        headers=_authorization(),
        json={
            "version": current_version,
            "api_url": NEW_URL,
            "replace_api_key": True,
            "confirm_replace_api_key": True,
            "api_key": NEW_KEY,
            "clear_headers": True,
            "models": [_chat_model(NEW_MODEL)],
        },
    )
    assert cleared_resp.status_code == 200, cleared_resp.text
    assert len(requests) == 1
    assert "X-Legacy-Secret" not in requests[0].headers

    async with TestSessionLocal() as session:
        updated_provider = await session.get(ModelProvider, provider_id)
        latest_revision = await session.scalar(
            select(ModelProviderRevision)
            .where(ModelProviderRevision.provider_id == provider_id)
            .order_by(ModelProviderRevision.provider_version.desc())
            .limit(1)
        )
    assert updated_provider.headers_ciphertext != unreadable_ciphertext
    assert decrypt_secret(updated_provider.headers_ciphertext) == "{}"
    assert latest_revision is not None
    assert latest_revision.headers_ciphertext != unreadable_ciphertext
    assert decrypt_secret(latest_revision.headers_ciphertext) == "{}"
