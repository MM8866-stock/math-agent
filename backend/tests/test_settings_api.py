"""全局设置 API 的真实 HTTP 集成测试。"""

import asyncio
import json
import uuid
from collections.abc import AsyncGenerator
from decimal import Decimal

import pytest
import pytest_asyncio
import httpx
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text

from app.config import settings
from app.database import get_async_session
from app.models.audit_event import AuditEvent
from app.models.model_binding import ModelBinding, ModelBindingStatus
from app.models.model_provider import ModelProvider
from app.models.model_provider_revision import ModelProviderRevision
from app.models.review_policy import ReviewPolicy
from app.services.secrets import decrypt_secret, encrypt_secret
from app.utils.errors import BusinessError
from app.utils.security import create_jwt_token
from tests.conftest import TestSessionLocal

ADMIN_ID = uuid.UUID("00000000-0000-0000-0000-000000000010")
USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000011")

DEFAULT_POLICY = {
    "auto_approve_enabled": True,
    "auto_approve_min_confidence": 0.95,
    "provisional_min_confidence": 0.8,
    "random_sample_rate": 0.1,
    "duplicate_detection_enabled": True,
    "similar_candidate_threshold": 0.92,
    "auto_duplicate_threshold": 0.98,
}
RATIO_FIELDS = (
    "auto_approve_min_confidence",
    "provisional_min_confidence",
    "random_sample_rate",
    "similar_candidate_threshold",
    "auto_duplicate_threshold",
)
FIVE_DECIMAL_VALUES = {
    "auto_approve_min_confidence": 0.95001,
    "provisional_min_confidence": 0.80001,
    "random_sample_rate": 0.10001,
    "similar_candidate_threshold": 0.92001,
    "auto_duplicate_threshold": 0.98001,
}


class FakeProviderResolver:
    """解析器替身：始终返回构造时给定的地址列表。"""
    def __init__(self, addresses: list[str]):
        self.addresses = addresses

    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        """返回构造时给定的地址列表。"""
        return tuple(self.addresses)


class SequencedProviderResolver:
    """按调用次序分批返回地址的解析器替身，用于模拟 DNS 结果变化。"""
    def __init__(self, address_batches: list[list[str]]):
        self.address_batches = address_batches
        self.calls = 0

    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        """返回下一批地址并累计调用次数。"""
        addresses = self.address_batches[self.calls]
        self.calls += 1
        return tuple(addresses)


class HangingProviderResolver:
    """永不返回的解析器替身，用于制造挂起并观测超时。"""
    def __init__(self):
        self.started = asyncio.Event()

    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        """标记已开始解析后永久等待，不返回结果。"""
        self.started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


def _authorization(user_id: uuid.UUID, role: str) -> dict[str, str]:
    token = create_jwt_token(str(user_id), role)
    return {"Authorization": f"Bearer {token}"}


def _policy_update(version: int, **overrides) -> dict:
    return {"version": version, **DEFAULT_POLICY, **overrides}


@pytest_asyncio.fixture(autouse=True)
async def clean_settings_tables(clean_business_tables):
    """TRUNCATE safely, then restore the control row seeded by migration 0025."""
    # The shared cleanup restores every purpose control, including metadata.
    # Do not duplicate or delete those migration-seeded rows here.
    pass


@pytest_asyncio.fixture
async def http_client(monkeypatch) -> AsyncGenerator[AsyncClient, None]:
    """提供关闭认证旁路并注入假网关的测试 HTTP 客户端，结束后清理依赖覆盖。"""
    from app.main import app
    from app.services.settings.model_providers import (
        ModelProviderHttpGateway,
        get_model_http_gateway,
    )

    # 仅删环境变量不够：settings 已在导入期从 backend/.env 读到 "1"，
    # 旁路仍会生效并把所有请求当成固定管理员，必须同时重置 settings 里的值。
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
        resolver=FakeProviderResolver(["93.184.216.34"]),
        transport=httpx.MockTransport(_reject_unexpected_model_request),
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_admin_first_get_persists_default_review_policy(http_client):
    """验证管理员首次读取会落库默认审核策略。"""
    response = await http_client.get(
        "/api/v1/settings/review-policy",
        headers=_authorization(ADMIN_ID, "admin"),
    )

    assert response.status_code == 200
    assert response.json() == {"version": 1, **DEFAULT_POLICY}
    async with TestSessionLocal() as session:
        policies = (await session.scalars(select(ReviewPolicy))).all()
    assert len(policies) == 1
    assert policies[0].version == 1
    assert policies[0].is_current is True
    assert policies[0].created_by == ADMIN_ID


@pytest.mark.asyncio
async def test_admin_put_creates_version_two_and_preserves_history(http_client):
    """验证管理员更新策略生成第二版并保留历史版本。"""
    headers = _authorization(ADMIN_ID, "admin")

    response = await http_client.put(
        "/api/v1/settings/review-policy",
        headers=headers,
        json=_policy_update(1, auto_approve_min_confidence=0.97),
    )

    assert response.status_code == 200
    assert response.json()["version"] == 2
    assert response.json()["auto_approve_min_confidence"] == 0.97
    async with TestSessionLocal() as session:
        policies = (
            await session.scalars(select(ReviewPolicy).order_by(ReviewPolicy.version))
        ).all()
    assert [policy.version for policy in policies] == [1, 2]
    assert [policy.is_current for policy in policies] == [False, True]
    assert policies[0].retired_at is not None


@pytest.mark.asyncio
async def test_put_with_stale_version_returns_409_without_sql_details(http_client):
    """验证版本过期时返回冲突，且响应不含 SQL 细节。"""
    headers = _authorization(ADMIN_ID, "admin")
    await http_client.get("/api/v1/settings/review-policy", headers=headers)
    await http_client.put(
        "/api/v1/settings/review-policy",
        headers=headers,
        json=_policy_update(1, auto_approve_min_confidence=0.97),
    )

    response = await http_client.put(
        "/api/v1/settings/review-policy",
        headers=headers,
        json=_policy_update(1, auto_approve_min_confidence=0.96),
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "VERSION_CONFLICT"
    assert "sql" not in response.text.lower()
    assert "review_policies" not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        _policy_update(1, random_sample_rate=1.01),
        _policy_update(1, auto_approve_min_confidence=0.8),
        _policy_update(1, auto_duplicate_threshold=0.92),
        {**_policy_update(1), "hard_gate_enabled": False},
        {**_policy_update(1), "answer_required": True},
    ],
)
async def test_review_policy_rejects_invalid_thresholds_and_extra_fields(
    http_client, payload
):
    """验证越界阈值与额外字段的请求被拒绝。"""
    response = await http_client.put(
        "/api/v1/settings/review-policy",
        headers=_authorization(ADMIN_ID, "admin"),
        json=payload,
    )

    assert response.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("field", RATIO_FIELDS)
async def test_review_policy_rejects_boolean_ratio_values(http_client, field):
    """验证比例字段不接受布尔值。"""
    response = await http_client.put(
        "/api/v1/settings/review-policy",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_policy_update(1, **{field: True}),
    )

    assert response.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("field", RATIO_FIELDS)
async def test_review_policy_rejects_more_than_four_decimal_places(
    http_client, field
):
    """验证比例字段不接受超过四位的小数。"""
    response = await http_client.put(
        "/api/v1/settings/review-policy",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_policy_update(1, **{field: FIVE_DECIMAL_VALUES[field]}),
    )

    assert response.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("field", RATIO_FIELDS)
@pytest.mark.parametrize("invalid_value", [-0.0001, 1.0001])
async def test_review_policy_rejects_out_of_range_ratio_values(
    http_client, field, invalid_value
):
    """验证比例字段超出 0 到 1 范围时被拒绝。"""
    response = await http_client.put(
        "/api/v1/settings/review-policy",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_policy_update(1, **{field: invalid_value}),
    )

    assert response.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("field", RATIO_FIELDS)
@pytest.mark.parametrize("invalid_number", ["NaN", "Infinity", "-Infinity"])
async def test_review_policy_rejects_non_finite_numbers(
    http_client, field, invalid_number
):
    """验证比例字段收到非有限数值时被拒绝。"""
    payload = _policy_update(1, **{field: invalid_number})
    raw_body = json.dumps(payload, separators=(",", ":")).replace(
        f'"{invalid_number}"', invalid_number
    )

    response = await http_client.put(
        "/api/v1/settings/review-policy",
        headers={
            **_authorization(ADMIN_ID, "admin"),
            "Content-Type": "application/json",
        },
        content=raw_body,
    )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_review_policy_keeps_response_audit_and_database_precision_aligned(
    http_client,
):
    """验证响应、审计事件与数据库中的比例精度保持一致。"""
    exact_values = {
        "auto_approve_min_confidence": 0.9754,
        "provisional_min_confidence": 0.8123,
        "random_sample_rate": 0.1234,
        "similar_candidate_threshold": 0.9234,
        "auto_duplicate_threshold": 0.9876,
    }

    response = await http_client.put(
        "/api/v1/settings/review-policy",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_policy_update(1, **exact_values),
    )

    assert response.status_code == 200
    async with TestSessionLocal() as session:
        policy = await session.scalar(
            select(ReviewPolicy).where(ReviewPolicy.is_current.is_(True))
        )
        event = await session.scalar(
            select(AuditEvent)
            .where(AuditEvent.action == "review_policy.updated")
            .order_by(AuditEvent.created_at.desc())
        )
    assert policy is not None
    assert event is not None
    for field, expected in exact_values.items():
        expected_decimal = Decimal(str(expected))
        assert Decimal(str(response.json()[field])) == expected_decimal
        assert getattr(policy, field) == expected_decimal
        assert Decimal(str(event.changes[field]["new"])) == expected_decimal


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["get", "put", "post"])
async def test_regular_user_cannot_access_review_policy(http_client, method):
    """验证普通用户访问审核策略接口一律被拒绝。"""
    headers = _authorization(USER_ID, "user")
    path = "/api/v1/settings/review-policy"
    kwargs = {}
    if method == "put":
        kwargs["json"] = _policy_update(1)
    elif method == "post":
        path += "/restore-defaults"
        kwargs["json"] = {"version": 1}

    response = await getattr(http_client, method)(path, headers=headers, **kwargs)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "PERMISSION_DENIED"


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["get", "put", "post"])
async def test_anonymous_cannot_access_review_policy(http_client, method):
    """验证匿名访问审核策略接口返回未认证。"""
    path = "/api/v1/settings/review-policy"
    kwargs = {}
    if method == "put":
        kwargs["json"] = _policy_update(1)
    elif method == "post":
        path += "/restore-defaults"
        kwargs["json"] = {"version": 1}

    response = await getattr(http_client, method)(path, **kwargs)

    assert response.status_code == 401
    assert response.json()["error"]["code"] == "INVALID_TOKEN"


@pytest.mark.asyncio
async def test_restore_defaults_creates_new_version(http_client):
    """验证恢复默认会新建版本而不是覆盖当前版本。"""
    headers = _authorization(ADMIN_ID, "admin")
    await http_client.get("/api/v1/settings/review-policy", headers=headers)
    await http_client.put(
        "/api/v1/settings/review-policy",
        headers=headers,
        json=_policy_update(1, auto_approve_min_confidence=0.97),
    )

    response = await http_client.post(
        "/api/v1/settings/review-policy/restore-defaults",
        headers=headers,
        json={"version": 2},
    )

    assert response.status_code == 200
    assert response.json() == {"version": 3, **DEFAULT_POLICY}
    async with TestSessionLocal() as session:
        versions = (
            await session.scalars(
                select(ReviewPolicy.version).order_by(ReviewPolicy.version)
            )
        ).all()
    assert versions == [1, 2, 3]


@pytest.mark.asyncio
async def test_concurrent_updates_leave_at_most_one_current_policy(http_client):
    """验证并发更新最多只留下一个当前版本。"""
    headers = _authorization(ADMIN_ID, "admin")
    await http_client.get("/api/v1/settings/review-policy", headers=headers)

    responses = await asyncio.gather(
        http_client.put(
            "/api/v1/settings/review-policy",
            headers=headers,
            json=_policy_update(1, auto_approve_min_confidence=0.96),
        ),
        http_client.put(
            "/api/v1/settings/review-policy",
            headers=headers,
            json=_policy_update(1, auto_approve_min_confidence=0.97),
        ),
    )

    assert sorted(response.status_code for response in responses) == [200, 409]
    async with TestSessionLocal() as session:
        current_count = await session.scalar(
            select(func.count()).select_from(ReviewPolicy).where(ReviewPolicy.is_current)
        )
    assert current_count == 1


@pytest.mark.asyncio
async def test_review_policy_changes_append_audit_events_with_only_diffs(http_client):
    """验证策略变更按顺序追加审计事件，且只记录差异字段。"""
    headers = _authorization(ADMIN_ID, "admin")
    await http_client.get("/api/v1/settings/review-policy", headers=headers)
    await http_client.put(
        "/api/v1/settings/review-policy",
        headers=headers,
        json=_policy_update(1, auto_approve_min_confidence=0.97),
    )
    await http_client.post(
        "/api/v1/settings/review-policy/restore-defaults",
        headers=headers,
        json={"version": 2},
    )

    async with TestSessionLocal() as session:
        events = (
            await session.scalars(select(AuditEvent).order_by(AuditEvent.created_at))
        ).all()

    assert [event.action for event in events] == [
        "review_policy.created",
        "review_policy.updated",
        "review_policy.defaults_restored",
    ]
    assert all(event.actor_user_id == ADMIN_ID for event in events)
    assert [event.review_policy_version for event in events] == [1, 2, 3]
    assert set(events[1].changes) == {"auto_approve_min_confidence"}
    assert set(events[2].changes) == {"auto_approve_min_confidence"}


@pytest.mark.asyncio
async def test_duplicate_detection_toggle_preserves_thresholds_and_audits_diff(
    http_client,
):
    """验证关闭重复判定仅变更布尔开关，保留既有阈值并精确写入审计差异。"""
    headers = _authorization(ADMIN_ID, "admin")
    await http_client.get("/api/v1/settings/review-policy", headers=headers)

    updated = await http_client.put(
        "/api/v1/settings/review-policy",
        headers=headers,
        json=_policy_update(
            1,
            duplicate_detection_enabled=False,
            similar_candidate_threshold=0.97,
            auto_duplicate_threshold=0.98,
        ),
    )
    assert updated.status_code == 200
    body = updated.json()
    assert body["version"] == 2
    assert body["duplicate_detection_enabled"] is False
    assert body["similar_candidate_threshold"] == 0.97
    assert body["auto_duplicate_threshold"] == 0.98

    invalid = await http_client.put(
        "/api/v1/settings/review-policy",
        headers=headers,
        json=_policy_update(2, duplicate_detection_enabled="false"),
    )
    assert invalid.status_code == 422

    restored = await http_client.post(
        "/api/v1/settings/review-policy/restore-defaults",
        headers=headers,
        json={"version": 2},
    )
    assert restored.status_code == 200
    assert restored.json() == {"version": 3, **DEFAULT_POLICY}

    async with TestSessionLocal() as session:
        events = (
            await session.scalars(select(AuditEvent).order_by(AuditEvent.created_at))
        ).all()
    assert events[1].changes["duplicate_detection_enabled"] == {
        "old": True,
        "new": False,
    }


def _provider_create(**overrides) -> dict:
    payload = {
        "name": "硅基流动",
        "provider_type": "siliconflow",
        "api_url": "https://api.siliconflow.cn/v1",
        "api_key": "sk-provider-sensitive-1234",
        "enabled": True,
    }
    # Configured models are required, but must not implicitly create a binding.
    # Keep the legacy model_name-only convenience path available to its own test.
    if overrides.get("model_name") is None:
        payload["models"] = [
            {
                "id": "Qwen/Qwen3-Embedding-8B",
                "supports_chat": False,
                "supports_embeddings": True,
                "context_window": 8192,
            }
        ]
    return {**payload, **overrides}


@pytest.mark.asyncio
async def test_admin_creates_lists_and_edits_provider_without_secret_leak(http_client):
    """验证管理员可创建、列出与编辑供应商，响应始终不回传密钥明文。"""
    headers = _authorization(ADMIN_ID, "admin")

    created = await http_client.post(
        "/api/v1/settings/model-providers",
        headers=headers,
        json=_provider_create(),
    )

    assert created.status_code == 201
    provider = created.json()
    assert provider["name"] == "硅基流动"
    assert provider["api_url"] == "https://api.siliconflow.cn/v1"
    assert provider["enabled"] is True
    assert provider["has_api_key"] is True
    assert provider["key_mask"] == "****1234"
    assert "api_key" not in provider
    assert "encrypted_api_key" not in provider
    assert "sk-provider-sensitive-1234" not in created.text

    listed = await http_client.get(
        "/api/v1/settings/model-providers",
        headers=headers,
    )
    assert listed.status_code == 200
    assert listed.json() == [provider]
    assert "sk-provider-sensitive-1234" not in listed.text

    updated = await http_client.patch(
        f"/api/v1/settings/model-providers/{provider['id']}",
        headers=headers,
        json={
            "version": provider["version"],
            "name": "硅基流动主连接",
            "api_url": "https://api.siliconflow.cn/v1/",
        },
    )
    assert updated.status_code == 200
    assert updated.json()["name"] == "硅基流动主连接"
    assert updated.json()["api_url"] == "https://api.siliconflow.cn/v1"

    async with TestSessionLocal() as session:
        stored = await session.get(ModelProvider, uuid.UUID(provider["id"]))
    assert stored is not None
    assert stored.api_key_ciphertext != b"sk-provider-sensitive-1234"
    assert decrypt_secret(stored.api_key_ciphertext) == "sk-provider-sensitive-1234"


@pytest.mark.asyncio
async def test_provider_name_must_be_unique(http_client):
    """验证供应商名称重复时返回冲突，且不泄露密钥与 SQL 细节。"""
    headers = _authorization(ADMIN_ID, "admin")
    first = await http_client.post(
        "/api/v1/settings/model-providers",
        headers=headers,
        json=_provider_create(),
    )
    assert first.status_code == 201

    duplicate = await http_client.post(
        "/api/v1/settings/model-providers",
        headers=headers,
        json=_provider_create(api_key="sk-another-sensitive-5678"),
    )

    assert duplicate.status_code == 409
    assert "sk-another-sensitive-5678" not in duplicate.text
    assert "sql" not in duplicate.text.lower()


@pytest.mark.asyncio
@pytest.mark.parametrize("key_length", [1, 4, 7])
async def test_provider_create_rejects_api_keys_shorter_than_eight(
    http_client,
    key_length,
):
    """验证创建供应商时过短的 API 密钥被拒绝，且不出现在响应里。"""
    api_key = "k" * key_length

    response = await http_client.post(
        "/api/v1/settings/model-providers",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_provider_create(api_key=api_key),
    )

    assert response.status_code == 422
    assert f'"api_key":"{api_key}"' not in response.text


@pytest.mark.asyncio
async def test_provider_create_accepts_eight_character_api_key(http_client):
    """验证八位 API 密钥可创建供应商并返回末四位掩码。"""
    response = await http_client.post(
        "/api/v1/settings/model-providers",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_provider_create(api_key="abcd5678"),
    )

    assert response.status_code == 201
    assert response.json()["key_mask"] == "****5678"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {
            "replace_api_key": True,
            "confirm_replace_api_key": True,
            "api_key": "",
        },
        {
            "replace_api_key": True,
            "confirm_replace_api_key": False,
            "api_key": "sk-new-sensitive-5678",
        },
        {"api_key": "sk-new-sensitive-5678"},
    ],
)
async def test_provider_rejects_invalid_key_replacement_semantics(http_client, payload):
    """验证替换密钥缺少确认或空值等组合被拒绝。"""
    headers = _authorization(ADMIN_ID, "admin")
    created = await http_client.post(
        "/api/v1/settings/model-providers",
        headers=headers,
        json=_provider_create(),
    )

    response = await http_client.patch(
        f"/api/v1/settings/model-providers/{created.json()['id']}",
        headers=headers,
        json={"version": created.json()["version"], **payload},
    )

    assert response.status_code == 422
    assert "sk-new-sensitive-5678" not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("key_length", [1, 4, 7])
async def test_provider_replacement_rejects_api_keys_shorter_than_eight(
    http_client,
    key_length,
):
    """验证替换密钥过短时被拒绝，且不发出任何外部请求。"""
    outbound_requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal outbound_requests
        outbound_requests += 1
        return _embedding_response()

    _install_model_http_mock(handler)
    provider = await _create_provider(http_client)
    api_key = "r" * key_length

    response = await http_client.patch(
        f"/api/v1/settings/model-providers/{provider['id']}",
        headers=_authorization(ADMIN_ID, "admin"),
        json={
            "version": provider["version"],
            "replace_api_key": True,
            "confirm_replace_api_key": True,
            "api_key": api_key,
        },
    )

    assert response.status_code == 422
    assert outbound_requests == 0
    assert f'"api_key":"{api_key}"' not in response.text


@pytest.mark.asyncio
async def test_provider_replacement_accepts_eight_character_api_key(http_client):
    """验证八位新密钥可完成替换并刷新掩码。"""
    _install_model_http_mock(lambda request: _embedding_response())
    provider = await _create_embedding_provider(http_client)

    response = await http_client.patch(
        f"/api/v1/settings/model-providers/{provider['id']}",
        headers=_authorization(ADMIN_ID, "admin"),
        json={
            "version": provider["version"],
            "replace_api_key": True,
            "confirm_replace_api_key": True,
            "api_key": "abcd5678",
        },
    )

    assert response.status_code == 200
    assert response.json()["key_mask"] == "****5678"


@pytest.mark.asyncio
@pytest.mark.parametrize("role,expected_status", [(None, 401), ("user", 403)])
async def test_non_admin_cannot_access_model_provider_endpoints(
    http_client,
    role,
    expected_status,
):
    """验证匿名与普通用户访问供应商接口分别返回未认证与无权限。"""
    headers = {} if role is None else _authorization(USER_ID, role)

    response = await http_client.get(
        "/api/v1/settings/model-providers",
        headers=headers,
    )

    assert response.status_code == expected_status


def _reject_unexpected_model_request(request: httpx.Request) -> httpx.Response:
    pytest.fail(f"Unexpected model HTTP request: {request.method} {request.url}")


def _install_model_http_mock(handler) -> None:
    from app.main import app
    from app.services.settings.model_providers import (
        ModelProviderHttpGateway,
        get_model_http_gateway,
    )

    def override_model_http_gateway():
        return ModelProviderHttpGateway(
            resolver=FakeProviderResolver(["93.184.216.34"]),
            transport=httpx.MockTransport(handler),
        )

    app.dependency_overrides[get_model_http_gateway] = override_model_http_gateway


def _install_model_gateway(*, resolver, total_timeout: float) -> None:
    from app.main import app
    from app.services.settings.model_providers import (
        ModelProviderHttpGateway,
        get_model_http_gateway,
    )

    app.dependency_overrides[get_model_http_gateway] = lambda: ModelProviderHttpGateway(
        resolver=resolver,
        total_timeout=total_timeout,
        transport=httpx.MockTransport(_reject_unexpected_model_request),
    )


def _embedding_response(dimension: int = 1024) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "embedding-request-123",
            "model": "provider-response-model",
            "data": [{"embedding": [0.25] * dimension}],
        },
    )


def _embedding_response_with_vector(vector: list[float]) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "embedding-request-123",
            "model": "provider-response-model",
            "data": [{"embedding": vector}],
        },
    )


async def _create_provider(http_client, **overrides) -> dict:
    response = await http_client.post(
        "/api/v1/settings/model-providers",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_provider_create(**overrides),
    )
    assert response.status_code == 201, response.text
    return response.json()


def _binding_draft(provider_id: str, **overrides) -> dict:
    parameters = {
        "dimension": 1024,
        "encoding_format": "float",
        "batch_size": 16,
        "max_concurrency": 4,
        "timeout_seconds": 30,
        "max_attempts": 3,
        "max_input_tokens": 8192,
        "batch_token_budget": 16384,
        "vector_text_version": "question-v1",
        "api_path": "/embeddings",
    }
    parameters.update(overrides.pop("parameters", {}))
    return {
        "provider_id": provider_id,
        "model_name": "Qwen/Qwen3-Embedding-8B",
        "parameters": parameters,
        **overrides,
    }


async def _create_embedding_provider(http_client) -> dict:
    """Select embedding probing via a real draft, not the unbound /models fallback."""
    provider = await _create_provider(http_client)
    response = await http_client.post(
        "/api/v1/settings/model-bindings/question-embedding/drafts",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_binding_draft(provider["id"]),
    )
    assert response.status_code == 201, response.text
    return provider


@pytest.mark.asyncio
async def test_admin_lists_empty_model_binding_purposes(http_client):
    """验证管理员列出绑定用途时返回空状态骨架。"""
    response = await http_client.get(
        "/api/v1/settings/model-bindings",
        headers=_authorization(ADMIN_ID, "admin"),
    )

    assert response.status_code == 200
    assert response.json() == [
        {
            "purpose": purpose,
            "active": None,
            "ready": None,
            "draft": None,
            "versions": [],
            "latest_rebuild": None,
        }
        for purpose in (
            "question_embedding",
            "question_split",
            "question_layout",
            "question_extract_vision",
            "question_extract_text",
            "question_recognize_independent",
            "question_recognition_compare",
            "question_recognition_recheck",
            "metadata_analyze",
            "metadata_review",
        )
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("role,expected_status", [(None, 401), ("user", 403)])
async def test_non_admin_cannot_access_model_binding_endpoints(
    http_client,
    role,
    expected_status,
):
    """验证匿名与普通用户访问绑定接口分别返回未认证与无权限。"""
    headers = {} if role is None else _authorization(USER_ID, role)

    response = await http_client.get(
        "/api/v1/settings/model-bindings",
        headers=headers,
    )

    assert response.status_code == expected_status


@pytest.mark.asyncio
async def test_admin_creates_immutable_embedding_binding_versions(http_client):
    """验证每次创建的嵌入绑定都是独立不可变版本，并递增配置版本。"""
    provider = await _create_provider(http_client)
    headers = _authorization(ADMIN_ID, "admin")

    first = await http_client.post(
        "/api/v1/settings/model-bindings/question-embedding/drafts",
        headers=headers,
        json=_binding_draft(provider["id"]),
    )
    second = await http_client.post(
        "/api/v1/settings/model-bindings/question-embedding/drafts",
        headers=headers,
        json=_binding_draft(provider["id"]),
    )

    assert first.status_code == 201
    assert second.status_code == 201
    assert first.json()["purpose"] == "question_embedding"
    assert first.json()["config_version"] == 1
    assert first.json()["status"] == "draft"
    assert first.json()["parameters"] == _binding_draft(provider["id"])["parameters"]
    assert second.json()["config_version"] == 2
    assert second.json()["model_name"] == "Qwen/Qwen3-Embedding-8B"
    assert "api_key" not in first.text

    listed = await http_client.get(
        "/api/v1/settings/model-bindings",
        headers=headers,
    )
    assert listed.status_code == 200
    purpose = listed.json()[0]
    assert purpose["draft"]["config_version"] == 2
    assert [item["config_version"] for item in purpose["versions"]] == [2, 1]

    async with TestSessionLocal() as session:
        stored = (
            await session.scalars(
                select(ModelBinding).order_by(ModelBinding.config_version)
            )
        ).all()
    assert [binding.model_name for binding in stored] == [
        "Qwen/Qwen3-Embedding-8B",
        "Qwen/Qwen3-Embedding-8B",
    ]
    assert stored[0].parameters["vector_text_version"] == "question-v1"
    assert stored[1].parameters["vector_text_version"] == "question-v1"
    assert stored[0].embedding_version != stored[1].embedding_version
    assert stored[0].status == ModelBindingStatus.draft


@pytest.mark.asyncio
async def test_embedding_binding_uses_recommended_default_model(http_client):
    """验证未指定模型名时使用推荐的默认嵌入模型。"""
    provider = await _create_provider(http_client)
    payload = _binding_draft(provider["id"])
    payload.pop("model_name")

    response = await http_client.post(
        "/api/v1/settings/model-bindings/question-embedding/drafts",
        headers=_authorization(ADMIN_ID, "admin"),
        json=payload,
    )

    assert response.status_code == 201
    assert response.json()["model_name"] == "Qwen/Qwen3-Embedding-8B"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "parameters",
    [
        {"dimension": 768},
        {"dimension": True},
        {"dimension": "1024"},
        {"encoding_format": "base64"},
        {"batch_size": 0},
        {"batch_size": 65},
        {"batch_size": True},
        {"max_concurrency": 0},
        {"max_concurrency": 9},
        {"timeout_seconds": 0},
        {"timeout_seconds": 301},
        {"max_attempts": 0},
        {"max_attempts": 6},
        {"max_input_tokens": 255},
        {"max_input_tokens": 32769},
        {"batch_token_budget": 255},
        {"batch_token_budget": 131073},
        {"batch_token_budget": 4096},
        {"vector_text_version": "question-v2"},
        {"api_path": "https://attacker.example/embeddings"},
        {"unexpected": "field"},
    ],
)
async def test_embedding_binding_rejects_invalid_strict_parameters(
    http_client,
    parameters,
):
    """验证绑定参数中越界、类型错误或多余字段都被拒绝。"""
    provider = await _create_provider(http_client)

    response = await http_client.post(
        "/api/v1/settings/model-bindings/question-embedding/drafts",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_binding_draft(provider["id"], parameters=parameters),
    )

    assert response.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("model_name", ["", "   "])
async def test_embedding_binding_rejects_empty_model_name(http_client, model_name):
    """验证空白模型名被拒绝。"""
    provider = await _create_provider(http_client)

    response = await http_client.post(
        "/api/v1/settings/model-bindings/question-embedding/drafts",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_binding_draft(provider["id"], model_name=model_name),
    )

    assert response.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid_number", ["NaN", "Infinity", "-Infinity"])
async def test_embedding_binding_rejects_non_finite_parameter_numbers(
    http_client,
    invalid_number,
):
    """验证绑定参数中的非有限数值被拒绝。"""
    provider = await _create_provider(http_client)
    payload = _binding_draft(provider["id"])
    payload["parameters"]["timeout_seconds"] = invalid_number
    raw_body = json.dumps(payload, separators=(",", ":")).replace(
        f'"{invalid_number}"', invalid_number
    )

    response = await http_client.post(
        "/api/v1/settings/model-bindings/question-embedding/drafts",
        headers={
            **_authorization(ADMIN_ID, "admin"),
            "Content-Type": "application/json",
        },
        content=raw_body,
    )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_embedding_binding_requires_existing_enabled_provider(http_client):
    """验证绑定必须指向存在且已启用的供应商。"""
    headers = _authorization(ADMIN_ID, "admin")
    missing = await http_client.post(
        "/api/v1/settings/model-bindings/question-embedding/drafts",
        headers=headers,
        json=_binding_draft(str(uuid.uuid4())),
    )
    provider = await _create_provider(http_client, enabled=False, name="停用服务商")
    disabled = await http_client.post(
        "/api/v1/settings/model-bindings/question-embedding/drafts",
        headers=headers,
        json=_binding_draft(provider["id"]),
    )

    assert missing.status_code == 404
    assert disabled.status_code == 409


@pytest.mark.asyncio
async def test_concurrent_embedding_drafts_receive_monotonic_versions(http_client):
    """验证并发创建草稿时配置版本单调递增且互不冲突。"""
    provider = await _create_provider(http_client)
    headers = _authorization(ADMIN_ID, "admin")

    responses = await asyncio.gather(
        *[
            http_client.post(
                "/api/v1/settings/model-bindings/question-embedding/drafts",
                headers=headers,
                json=_binding_draft(provider["id"]),
            )
            for index in range(4)
        ]
    )

    assert [response.status_code for response in responses] == [201] * 4
    assert sorted(response.json()["config_version"] for response in responses) == [
        1,
        2,
        3,
        4,
    ]


@pytest.mark.asyncio
async def test_embedding_binding_test_uses_binding_request_shape(http_client):
    """验证绑定测试按绑定的模型、维度与编码格式发送请求，且审计证据不含密钥与向量。"""
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["authorization"] = request.headers.get("Authorization")
        captured["payload"] = json.loads(request.content)
        return _embedding_response()

    _install_model_http_mock(handler)
    provider = await _create_provider(http_client)
    draft = await http_client.post(
        "/api/v1/settings/model-bindings/question-embedding/drafts",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_binding_draft(provider["id"]),
    )

    response = await http_client.post(
        f"/api/v1/settings/model-bindings/{draft.json()['id']}/test",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": draft.json()["config_version"]},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "ready"
    assert response.json()["model_name"] == "Qwen/Qwen3-Embedding-8B"
    assert captured == {
        "url": "https://api.siliconflow.cn/v1/embeddings",
        "authorization": "Bearer sk-provider-sensitive-1234",
        "payload": {
            "model": "Qwen/Qwen3-Embedding-8B",
            "input": "求解方程：2x + 3 = 7。",
            "dimensions": 1024,
            "encoding_format": "float",
        },
    }
    async with TestSessionLocal() as session:
        events = (
            await session.scalars(
                select(AuditEvent).where(
                    AuditEvent.entity_id == uuid.UUID(draft.json()["id"])
                )
            )
        ).all()
    assert {event.action for event in events} == {
        "model_binding.draft_created",
        "model_binding.test_started",
        "model_binding.test_succeeded",
    }
    succeeded = next(
        event for event in events if event.action == "model_binding.test_succeeded"
    )
    assert succeeded.request_id is None
    assert "embedding-request-123" not in json.dumps(succeeded.evidence)
    assert succeeded.evidence is not None
    assert succeeded.evidence["model_name"] == "Qwen/Qwen3-Embedding-8B"
    assert "response_model" not in succeeded.evidence
    serialized = json.dumps(
        [{"changes": event.changes, "evidence": event.evidence} for event in events]
    )
    assert "sk-provider-sensitive-1234" not in serialized
    assert "[0.25" not in serialized


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "embedding",
    [
        [0.25] * 1023,
        [0.25] * 1023 + [True],
        [0.25] * 1023 + [float("nan")],
        [0.25] * 1023 + [float("inf")],
    ],
)
async def test_embedding_binding_test_rejects_invalid_vectors(
    http_client,
    embedding,
):
    """验证绑定测试遇到维度不符、布尔或非有限向量时判为失败。"""
    _install_model_http_mock(
        lambda request: httpx.Response(200, json={"data": [{"embedding": embedding}]})
    )
    provider = await _create_provider(http_client)
    draft = await http_client.post(
        "/api/v1/settings/model-bindings/question-embedding/drafts",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_binding_draft(provider["id"]),
    )

    response = await http_client.post(
        f"/api/v1/settings/model-bindings/{draft.json()['id']}/test",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": draft.json()["config_version"]},
    )

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "BINDING_FAILED"
    async with TestSessionLocal() as session:
        stored = await session.get(ModelBinding, uuid.UUID(draft.json()["id"]))
    assert stored is not None
    assert stored.status == ModelBindingStatus.failed


@pytest.mark.asyncio
async def test_embedding_binding_failure_is_sanitized_and_audited(http_client):
    """验证上游失败响应被脱敏，失败证据只保留允许的字段。"""
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            500,
            text="Authorization: Bearer sk-provider-sensitive-1234 vector=[0.1, 0.2]",
        )

    _install_model_http_mock(handler)
    provider = await _create_provider(http_client)
    draft = await http_client.post(
        "/api/v1/settings/model-bindings/question-embedding/drafts",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_binding_draft(provider["id"]),
    )

    response = await http_client.post(
        f"/api/v1/settings/model-bindings/{draft.json()['id']}/test",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": draft.json()["config_version"]},
    )

    assert response.status_code == 422
    assert "sk-provider-sensitive-1234" not in response.text
    assert "vector" not in response.text.lower()
    async with TestSessionLocal() as session:
        events = (
            await session.scalars(
                select(AuditEvent).where(
                    AuditEvent.entity_id == uuid.UUID(draft.json()["id"])
                )
            )
        ).all()
    serialized = json.dumps(
        [
            {
                "changes": event.changes,
                "summary": event.identity_summary,
                "evidence": event.evidence,
                "request_id": event.request_id,
            }
            for event in events
        ],
        ensure_ascii=False,
    )
    assert "sk-provider-sensitive-1234" not in serialized
    assert "Authorization" not in serialized
    assert "[0.1, 0.2]" not in serialized
    assert {event.action for event in events} == {
        "model_binding.draft_created",
        "model_binding.test_started",
        "model_binding.test_failed",
    }
    failed = next(event for event in events if event.action == "model_binding.test_failed")
    assert failed.evidence is not None
    assert failed.evidence["provider_id"] == provider["id"]
    assert failed.evidence["model_name"] == "Qwen/Qwen3-Embedding-8B"
    assert failed.evidence["dimension"] == 1024
    assert failed.evidence["vector_text_version"] == "question-v1"
    assert failed.evidence["status"] == "failed"
    assert failed.evidence["duration_ms"] >= 0


@pytest.mark.asyncio
async def test_embedding_binding_dns_timeout_marks_binding_failed(http_client):
    """验证 DNS 解析超时会把绑定标记为失败。"""
    provider = await _create_provider(http_client)
    draft = await http_client.post(
        "/api/v1/settings/model-bindings/question-embedding/drafts",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_binding_draft(provider["id"], parameters={"timeout_seconds": 1}),
    )
    resolver = HangingProviderResolver()
    _install_model_gateway(resolver=resolver, total_timeout=0.01)

    response = await http_client.post(
        f"/api/v1/settings/model-bindings/{draft.json()['id']}/test",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": draft.json()["config_version"]},
    )

    assert response.status_code == 422
    assert resolver.started.is_set()
    async with TestSessionLocal() as session:
        stored = await session.get(ModelBinding, uuid.UUID(draft.json()["id"]))
    assert stored is not None
    assert stored.status == ModelBindingStatus.failed


@pytest.mark.asyncio
async def test_embedding_retry_revalidates_dns_and_pins_each_attempt(monkeypatch):
    import httpcore

    from app.services.settings.model_providers import ModelProviderHttpGateway

    resolver = SequencedProviderResolver(
        [["93.184.216.34"], ["127.0.0.1"]]
    )
    tcp_targets: list[tuple[str, int]] = []

    class RecordingBackend(httpcore.AsyncMockBackend):
        async def connect_tcp(self, host, port, **kwargs):
            tcp_targets.append((host, port))
            return await super().connect_tcp(host, port, **kwargs)

    network = RecordingBackend([
        b"HTTP/1.1 503 Service Unavailable\r\nContent-Length: 0\r\n\r\n"
    ])
    # 保留真实固定地址传输层，仅用内存 TCP 连接阻止外网调用。
    monkeypatch.setattr("httpcore._backends.auto.AutoBackend", lambda: network)
    gateway = ModelProviderHttpGateway(resolver=resolver, total_timeout=1)

    result = await gateway.probe_embedding(
        api_url="https://api.example.com/v1",
        api_key="sk-provider-sensitive-1234",
        model="configured-model",
        input_text="1+1=?",
        dimensions=1024,
        encoding_format="float",
        max_attempts=2,
    )

    assert result.status == "failed"
    assert resolver.calls == 2
    assert result.failure_reason == "request_failed"
    assert tcp_targets == [("93.184.216.34", 443), ("127.0.0.1", 443)]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "malicious_id",
    [
        "Bearer sk-malicious-key",
        "x" * 129,
        "vector=[0.1,0.2]\nrequest-id",
    ],
)
async def test_embedding_binding_drops_malicious_response_evidence(
    http_client,
    malicious_id,
):
    """验证上游返回的恶意请求号与模型名不会写入审计证据。"""
    malicious_model = f"sk-model-secret {'m' * 129} vector=[0.3,0.4]"

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": malicious_id,
                "model": malicious_model,
                "data": [{"embedding": [0.25] * 1024}],
            },
        )

    _install_model_http_mock(handler)
    provider = await _create_provider(http_client)
    draft = await http_client.post(
        "/api/v1/settings/model-bindings/question-embedding/drafts",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_binding_draft(provider["id"]),
    )

    response = await http_client.post(
        f"/api/v1/settings/model-bindings/{draft.json()['id']}/test",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": draft.json()["config_version"]},
    )

    assert response.status_code == 200
    async with TestSessionLocal() as session:
        events = (
            await session.scalars(
                select(AuditEvent).where(
                    AuditEvent.entity_id == uuid.UUID(draft.json()["id"])
                )
            )
        ).all()
    serialized = json.dumps(
        [
            {"request_id": event.request_id, "evidence": event.evidence}
            for event in events
        ],
        ensure_ascii=False,
    )
    assert malicious_id not in serialized
    assert malicious_model not in serialized
    assert "sk-malicious-key" not in serialized
    assert "sk-model-secret" not in serialized
    succeeded = next(
        event for event in events if event.action == "model_binding.test_succeeded"
    )
    assert succeeded.request_id is None
    assert succeeded.evidence["model_name"] == "Qwen/Qwen3-Embedding-8B"


@pytest.mark.asyncio
async def test_embedding_binding_testing_state_rejects_concurrent_test(http_client):
    """验证绑定处于测试中时并发测试请求返回版本冲突。"""
    provider = await _create_provider(http_client)
    binding_id = await _insert_binding(
        uuid.UUID(provider["id"]),
        status=ModelBindingStatus.testing,
    )

    response = await http_client.post(
        f"/api/v1/settings/model-bindings/{binding_id}/test",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": 1},
    )

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "VERSION_CONFLICT"


@pytest.mark.asyncio
async def test_embedding_binding_test_rejects_stale_version(http_client):
    """验证测试请求版本过期时返回冲突并给出当前版本。"""
    provider = await _create_provider(http_client)
    draft = await http_client.post(
        "/api/v1/settings/model-bindings/question-embedding/drafts",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_binding_draft(provider["id"]),
    )

    response = await http_client.post(
        f"/api/v1/settings/model-bindings/{draft.json()['id']}/test",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": draft.json()["config_version"] + 1},
    )

    assert response.status_code == 409
    assert response.json()["error"]["details"]["current_version"] == 1


@pytest.mark.asyncio
async def test_embedding_binding_http_runs_without_open_database_transaction(
    db_session,
    monkeypatch,
):
    """验证绑定测试的外部请求在无数据库事务的状态下执行。"""
    from app.api.dependencies import Identity, UserRole
    from app.services.settings.model_bindings import test_model_binding
    from app.services.settings.model_providers import ModelProviderHttpGateway

    encryption_key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", encryption_key)
    provider = ModelProvider(
        display_name="绑定无锁测试",
        provider_type="siliconflow",
        api_base_url="https://api.example.com/v1",
        api_key_ciphertext=encrypt_secret(
            "sk-provider-sensitive-1234",
            encryption_key=encryption_key,
        ),
        api_key_mask="****1234",
        created_by=ADMIN_ID,
        updated_by=ADMIN_ID,
    )
    db_session.add(provider)
    await db_session.flush()
    revision = await _seed_provider_revision(db_session, provider)
    binding = ModelBinding(
        purpose="question_embedding",
        provider_id=provider.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        provider_revision_id=revision.id,
        parameters=_binding_draft(str(provider.id))["parameters"],
        config_version=1,
        status=ModelBindingStatus.draft,
        created_by=ADMIN_ID,
        updated_by=ADMIN_ID,
    )
    db_session.add(binding)
    await db_session.commit()
    transaction_states: list[bool] = []

    def handler(request: httpx.Request) -> httpx.Response:
        transaction_states.append(db_session.in_transaction())
        return _embedding_response()

    gateway = ModelProviderHttpGateway(
        resolver=FakeProviderResolver(["93.184.216.34"]),
        transport=httpx.MockTransport(handler),
    )

    result = await test_model_binding(
        db_session,
        binding_id=binding.id,
        expected_version=1,
        actor=Identity(user_id=ADMIN_ID, role=UserRole.admin),
        gateway=gateway,
    )

    assert result.status == "ready"
    assert transaction_states == [False]


@pytest.mark.asyncio
async def test_binding_test_locks_binding_before_provider(db_session, monkeypatch):
    """验证绑定测试先锁绑定再锁供应商，避免锁顺序颠倒。"""
    from app.api.dependencies import Identity, UserRole
    from app.services.settings.model_bindings import _begin_binding_test

    encryption_key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", encryption_key)
    binding = await _seed_direct_binding(
        db_session,
        ciphertext=encrypt_secret(
            "sk-provider-sensitive-1234",
            encryption_key=encryption_key,
        ),
    )
    binding_id = binding.id
    provider_id = binding.provider_id
    actor = Identity(user_id=ADMIN_ID, role=UserRole.admin)

    async with TestSessionLocal() as blocker, TestSessionLocal() as test_session:
        await blocker.execute(
            select(ModelBinding)
            .where(ModelBinding.id == binding_id)
            .with_for_update()
        )
        test_task = asyncio.create_task(
            _begin_binding_test(
                test_session,
                binding_id=binding_id,
                expected_version=1,
                actor=actor,
            )
        )
        try:
            await asyncio.sleep(0.05)
            assert not test_task.done()
            await blocker.execute(text("SET LOCAL lock_timeout = '1s'"))
            provider = await blocker.scalar(
                select(ModelProvider)
                .where(ModelProvider.id == provider_id)
                .with_for_update()
            )
            assert provider is not None
            await blocker.rollback()
            snapshot = await asyncio.wait_for(test_task, timeout=5)
            assert snapshot.binding_id == binding_id
        finally:
            if blocker.in_transaction():
                await blocker.rollback()
            if test_session.in_transaction():
                await test_session.rollback()
            if not test_task.done():
                test_task.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await test_task


async def _seed_provider_revision(
    db_session, provider: ModelProvider
) -> ModelProviderRevision:
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_style=provider.api_style,
        headers_ciphertext=provider.headers_ciphertext,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        created_by=ADMIN_ID,
    )
    db_session.add(revision)
    await db_session.flush()
    return revision


async def _seed_direct_binding(db_session, *, ciphertext: bytes):
    provider = ModelProvider(
        display_name=f"异常清理-{uuid.uuid4()}",
        provider_type="siliconflow",
        api_base_url="https://api.example.com/v1",
        api_key_ciphertext=ciphertext,
        api_key_mask="****1234",
        created_by=ADMIN_ID,
        updated_by=ADMIN_ID,
    )
    db_session.add(provider)
    await db_session.flush()
    revision = await _seed_provider_revision(db_session, provider)
    binding = ModelBinding(
        purpose="question_embedding",
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters=_binding_draft(str(provider.id))["parameters"],
        config_version=1,
        status=ModelBindingStatus.draft,
        created_by=ADMIN_ID,
        updated_by=ADMIN_ID,
    )
    db_session.add(binding)
    await db_session.commit()
    return binding


@pytest.mark.asyncio
async def test_binding_decryption_failure_never_enters_testing(db_session, monkeypatch):
    """验证密钥解密失败时绑定不会进入测试中状态。"""
    from app.api.dependencies import Identity, UserRole
    from app.services.secrets import ModelSecretDecryptionError
    from app.services.settings.model_bindings import test_model_binding

    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    binding = await _seed_direct_binding(db_session, ciphertext=b"invalid-ciphertext")

    with pytest.raises(ModelSecretDecryptionError):
        await test_model_binding(
            db_session,
            binding_id=binding.id,
            expected_version=1,
            actor=Identity(user_id=ADMIN_ID, role=UserRole.admin),
            gateway=object(),
        )

    await db_session.refresh(binding)
    assert binding.status == ModelBindingStatus.draft


@pytest.mark.asyncio
@pytest.mark.parametrize("raised", [RuntimeError("boom"), asyncio.CancelledError()])
async def test_binding_unexpected_or_cancelled_test_marks_failed(
    db_session,
    monkeypatch,
    raised,
):
    """验证测试过程抛出意外异常或被取消时绑定被标记为失败并留下审计。"""
    from app.api.dependencies import Identity, UserRole
    from app.services.settings.model_bindings import test_model_binding

    encryption_key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", encryption_key)
    binding = await _seed_direct_binding(
        db_session,
        ciphertext=encrypt_secret("sk-provider-sensitive-1234", encryption_key=encryption_key),
    )

    class RaisingGateway:
        async def probe_embedding(self, **kwargs):
            raise raised

    with pytest.raises(type(raised)):
        await test_model_binding(
            db_session,
            binding_id=binding.id,
            expected_version=1,
            actor=Identity(user_id=ADMIN_ID, role=UserRole.admin),
            gateway=RaisingGateway(),
        )

    await db_session.refresh(binding)
    assert binding.status == ModelBindingStatus.failed
    event = await db_session.scalar(
        select(AuditEvent)
        .where(
            AuditEvent.entity_id == binding.id,
            AuditEvent.action == "model_binding.test_failed",
        )
        .order_by(AuditEvent.created_at.desc())
    )
    assert event is not None


@pytest.mark.asyncio
async def test_embedding_binding_test_leaves_active_binding_unchanged(http_client):
    """验证草稿绑定测试失败不会改变已激活绑定的状态。"""
    _install_model_http_mock(lambda request: _embedding_response(1023))
    provider = await _create_provider(http_client)
    active_id = await _insert_binding(
        uuid.UUID(provider["id"]),
        status=ModelBindingStatus.active,
    )
    draft = await http_client.post(
        "/api/v1/settings/model-bindings/question-embedding/drafts",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_binding_draft(provider["id"]),
    )

    await http_client.post(
        f"/api/v1/settings/model-bindings/{draft.json()['id']}/test",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": draft.json()["config_version"]},
    )

    async with TestSessionLocal() as session:
        active = await session.get(ModelBinding, active_id)
    assert active is not None
    assert active.status == ModelBindingStatus.active
    assert active.model_name == "Qwen/Qwen3-Embedding-8B"


@pytest.mark.asyncio
async def test_model_binding_activate_missing_binding_returns_not_found(http_client):
    """验证激活不存在的绑定时返回未找到。"""
    response = await http_client.post(
        f"/api/v1/settings/model-bindings/{uuid.uuid4()}/activate",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": 1},
    )

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_provider_connection_test_uses_backend_key_and_validates_1024_vector(
    http_client,
):
    """验证供应商连通性测试用后端保存的密钥发出请求，并校验 1024 维向量。"""
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["authorization"] = request.headers.get("Authorization")
        captured["payload"] = json.loads(request.content)
        return _embedding_response()

    _install_model_http_mock(handler)
    provider = await _create_embedding_provider(http_client)

    response = await http_client.post(
        f"/api/v1/settings/model-providers/{provider['id']}/test",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": provider["version"]},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "success"
    assert response.json()["probe_kind"] == "embedding"
    # 已保存配置的测试以当前配置的模型为准，不再借用业务绑定的用途；
    # 探测方式、模型与请求体仍必须与保存的配置一致。
    assert response.json()["purpose"] is None
    assert response.json()["model_name"] == "Qwen/Qwen3-Embedding-8B"
    assert captured == {
        "url": "https://api.siliconflow.cn/v1/embeddings",
        "authorization": "Bearer sk-provider-sensitive-1234",
        "payload": {
            "model": "Qwen/Qwen3-Embedding-8B",
            "input": "1 + 1 = ?",
            "dimensions": 1024,
            "encoding_format": "float",
        },
    }
    assert "sk-provider-sensitive-1234" not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "handler",
    [
        lambda request: _embedding_response(3),
        lambda request: _embedding_response_with_vector([0.0] * 1024),
        lambda request: _embedding_response_with_vector([1e-15] * 1024),
        lambda request: httpx.Response(
            401,
            json={"error": "rejected sk-provider-sensitive-1234"},
        ),
    ],
)
async def test_provider_connection_failure_is_sanitized_and_persisted(
    http_client,
    handler,
):
    requests: list[httpx.Request] = []

    def capture(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return handler(request)

    _install_model_http_mock(capture)
    provider = await _create_embedding_provider(http_client)

    response = await http_client.post(
        f"/api/v1/settings/model-providers/{provider['id']}/test",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": provider["version"]},
    )

    assert response.status_code == 422
    assert [(request.method, str(request.url)) for request in requests] == [
        ("POST", "https://api.siliconflow.cn/v1/embeddings")
    ]
    assert "sk-provider-sensitive-1234" not in response.text
    assert "Authorization" not in response.text
    async with TestSessionLocal() as session:
        stored = await session.get(ModelProvider, uuid.UUID(provider["id"]))
    assert stored is not None
    assert stored.connection_status == "failed"
    assert stored.last_connection_tested_at is not None


@pytest.mark.asyncio
async def test_failed_key_replacement_keeps_old_key_and_url(http_client):
    """验证替换密钥时探测失败则保留原密钥与地址，并留下历史修订。"""
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["authorization"] = request.headers.get("Authorization")
        return httpx.Response(503, json={"error": "temporary failure"})

    _install_model_http_mock(handler)
    provider = await _create_embedding_provider(http_client)

    response = await http_client.patch(
        f"/api/v1/settings/model-providers/{provider['id']}",
        headers=_authorization(ADMIN_ID, "admin"),
        json={
            "version": provider["version"],
            "api_url": "https://replacement.example/v1",
            "replace_api_key": True,
            "confirm_replace_api_key": True,
            "api_key": "sk-replacement-sensitive-5678",
        },
    )

    assert response.status_code == 422
    assert captured == {
        "url": "https://replacement.example/v1/embeddings",
        "authorization": "Bearer sk-replacement-sensitive-5678",
    }
    assert "sk-replacement-sensitive-5678" not in response.text
    assert "sk-provider-sensitive-1234" not in response.text
    async with TestSessionLocal() as session:
        stored = await session.get(ModelProvider, uuid.UUID(provider["id"]))
        revisions = (
            await session.scalars(
                select(ModelProviderRevision)
                .where(ModelProviderRevision.provider_id == stored.id)
                .order_by(ModelProviderRevision.provider_version)
            )
        ).all()
    assert stored is not None
    assert stored.version == 2
    assert stored.api_base_url == "https://api.siliconflow.cn/v1"
    assert decrypt_secret(stored.api_key_ciphertext) == "sk-provider-sensitive-1234"
    assert stored.api_key_mask == "****1234"
    assert [revision.provider_version for revision in revisions] == [1, 2]
    assert all(
        revision.api_base_url == "https://api.siliconflow.cn/v1"
        and decrypt_secret(revision.api_key_ciphertext) == "sk-provider-sensitive-1234"
        for revision in revisions
    )


async def _insert_binding(
    provider_id: uuid.UUID,
    *,
    status: ModelBindingStatus,
    purpose: str = "question_embedding",
) -> uuid.UUID:
    binding = ModelBinding(
        purpose=purpose,
        provider_id=provider_id,
        model_name="Qwen/Qwen3-Embedding-8B",
        parameters={
            "dimension": 1024,
            "encoding_format": "float",
            "batch_size": 16,
            "max_concurrency": 4,
            "timeout_seconds": 30,
            "max_attempts": 3,
            "vector_text_version": "question-v1",
            "api_path": "/embeddings",
        },
        config_version=1,
        status=status,
        created_by=ADMIN_ID,
        updated_by=ADMIN_ID,
    )
    async with TestSessionLocal() as session:
        binding.provider_revision_id = await session.scalar(
            select(ModelProviderRevision.id)
            .join(ModelProvider, ModelProviderRevision.provider_id == ModelProvider.id)
            .where(
                ModelProvider.id == provider_id,
                ModelProviderRevision.provider_version == ModelProvider.version,
            )
        )
        assert binding.provider_revision_id is not None
        session.add(binding)
        await session.commit()
    return binding.id


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "binding_status",
    [
        ModelBindingStatus.active,
        ModelBindingStatus.ready,
        ModelBindingStatus.testing,
        ModelBindingStatus.rebuilding,
        ModelBindingStatus.switching,
    ],
)
async def test_provider_disable_reports_protected_binding_purposes(
    http_client,
    binding_status,
):
    """验证停用供应商时报出受保护的绑定用途。"""
    provider = await _create_provider(http_client)
    await _insert_binding(uuid.UUID(provider["id"]), status=binding_status)

    response = await http_client.post(
        f"/api/v1/settings/model-providers/{provider['id']}/disable",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": provider["version"]},
    )

    assert response.status_code == 409
    assert response.json()["error"]["details"]["affected_purposes"] == [
        "question_embedding"
    ]


@pytest.mark.asyncio
async def test_provider_delete_requires_disabled_and_unbound(http_client):
    """验证删除供应商要求先停用且无绑定，成功后留下审计。"""
    provider = await _create_provider(http_client)
    headers = _authorization(ADMIN_ID, "admin")

    enabled_delete = await http_client.delete(
        f"/api/v1/settings/model-providers/{provider['id']}",
        headers=headers,
        params={"version": provider["version"]},
    )
    assert enabled_delete.status_code == 409

    disabled = await http_client.post(
        f"/api/v1/settings/model-providers/{provider['id']}/disable",
        headers=headers,
        json={"version": provider["version"]},
    )
    assert disabled.status_code == 200
    assert disabled.json()["enabled"] is False

    binding_id = await _insert_binding(
        uuid.UUID(provider["id"]),
        status=ModelBindingStatus.failed,
    )
    bound_delete = await http_client.delete(
        f"/api/v1/settings/model-providers/{provider['id']}",
        headers=headers,
        params={"version": disabled.json()["version"]},
    )
    assert bound_delete.status_code == 409

    async with TestSessionLocal() as session:
        binding = await session.get(ModelBinding, binding_id)
        await session.delete(binding)
        await session.commit()
    deleted = await http_client.delete(
        f"/api/v1/settings/model-providers/{provider['id']}",
        headers=headers,
        params={"version": disabled.json()["version"]},
    )
    assert deleted.status_code == 204

    async with TestSessionLocal() as session:
        stored = await session.get(ModelProvider, uuid.UUID(provider["id"]))
        audit_count = await session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(AuditEvent.entity_id == uuid.UUID(provider["id"]))
        )
    assert stored is None
    assert audit_count >= 3


@pytest.mark.asyncio
async def test_provider_audit_events_never_store_plaintext_keys(http_client):
    """验证供应商审计事件只存掩码，不出现任何密钥明文。"""
    _install_model_http_mock(lambda request: _embedding_response())
    provider = await _create_embedding_provider(http_client)
    replacement = await http_client.patch(
        f"/api/v1/settings/model-providers/{provider['id']}",
        headers=_authorization(ADMIN_ID, "admin"),
        json={
            "version": provider["version"],
            "replace_api_key": True,
            "confirm_replace_api_key": True,
            "api_key": "sk-audit-sensitive-9876",
        },
    )
    assert replacement.status_code == 200

    async with TestSessionLocal() as session:
        events = (
            await session.scalars(
                select(AuditEvent).where(
                    AuditEvent.entity_id == uuid.UUID(provider["id"])
                )
            )
        ).all()
    serialized = json.dumps(
        [
            {
                "changes": event.changes,
                "summary": event.identity_summary,
                "evidence": event.evidence,
            }
            for event in events
        ],
        ensure_ascii=False,
    )
    assert "sk-provider-sensitive-1234" not in serialized
    assert "sk-audit-sensitive-9876" not in serialized
    assert "****9876" in serialized


@pytest.mark.asyncio
async def test_provider_key_replacement_creates_immutable_runtime_revision(http_client):
    """验证替换密钥生成不可变的历史修订，旧修订保持原值。"""
    _install_model_http_mock(lambda request: _embedding_response())
    provider = await _create_embedding_provider(http_client)

    updated = await http_client.patch(
        f"/api/v1/settings/model-providers/{provider['id']}",
        headers=_authorization(ADMIN_ID, "admin"),
        json={
            "version": provider["version"],
            "api_url": "https://replacement.example/v1",
            "replace_api_key": True,
            "confirm_replace_api_key": True,
            "api_key": "sk-replacement-sensitive-5678",
        },
    )

    assert updated.status_code == 200
    assert "api_key_ciphertext" not in updated.text
    async with TestSessionLocal() as session:
        revisions = (
            await session.scalars(
                select(ModelProviderRevision)
                .where(ModelProviderRevision.provider_id == uuid.UUID(provider["id"]))
                .order_by(ModelProviderRevision.provider_version)
            )
        ).all()

    assert [revision.provider_version for revision in revisions] == [1, 2]
    assert revisions[0].api_base_url == "https://api.siliconflow.cn/v1"
    assert decrypt_secret(revisions[0].api_key_ciphertext) == "sk-provider-sensitive-1234"
    assert revisions[1].api_base_url == "https://replacement.example/v1"
    assert decrypt_secret(revisions[1].api_key_ciphertext) == "sk-replacement-sensitive-5678"


@pytest.mark.asyncio
async def test_provider_patch_requires_version(http_client):
    """验证修改供应商必须携带版本号。"""
    provider = await _create_provider(http_client)

    response = await http_client.patch(
        f"/api/v1/settings/model-providers/{provider['id']}",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"name": "缺少版本"},
    )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_provider_patch_rejects_stale_version(http_client):
    """验证版本过期的供应商修改返回冲突并给出当前版本。"""
    provider = await _create_provider(http_client)

    response = await http_client.patch(
        f"/api/v1/settings/model-providers/{provider['id']}",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": provider["version"] + 1, "name": "陈旧修改"},
    )

    assert response.status_code == 409
    assert response.json()["error"]["details"]["current_version"] == provider["version"]


@pytest.mark.asyncio
async def test_provider_test_disable_and_delete_reject_stale_versions(http_client):
    """验证测试、停用与删除在版本过期时都返回冲突。"""
    _install_model_http_mock(lambda request: _embedding_response())
    provider = await _create_provider(http_client)
    headers = _authorization(ADMIN_ID, "admin")
    stale_version = provider["version"] + 1

    tested = await http_client.post(
        f"/api/v1/settings/model-providers/{provider['id']}/test",
        headers=headers,
        json={"version": stale_version},
    )
    disabled = await http_client.post(
        f"/api/v1/settings/model-providers/{provider['id']}/disable",
        headers=headers,
        json={"version": stale_version},
    )
    deleted = await http_client.delete(
        f"/api/v1/settings/model-providers/{provider['id']}",
        headers=headers,
        params={"version": stale_version},
    )

    assert tested.status_code == 409
    assert disabled.status_code == 409
    assert deleted.status_code == 409


@pytest.mark.asyncio
async def test_provider_http_probe_runs_without_open_database_transaction(
    db_session,
    monkeypatch,
):
    """验证供应商探测的外部请求在无数据库事务的状态下执行。"""
    from app.api.dependencies import Identity, UserRole
    from app.services.settings.model_providers import (
        ModelProviderHttpGateway,
        test_model_provider,
    )

    encryption_key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", encryption_key)
    provider = ModelProvider(
        display_name="无锁探测",
        provider_type="siliconflow",
        api_base_url="https://api.example.com/v1",
        api_key_ciphertext=encrypt_secret(
            "sk-provider-sensitive-1234",
            encryption_key=encryption_key,
        ),
        api_key_mask="****1234",
        created_by=ADMIN_ID,
        updated_by=ADMIN_ID,
    )
    db_session.add(provider)
    await db_session.commit()
    transaction_states: list[bool] = []

    def handler(request: httpx.Request) -> httpx.Response:
        transaction_states.append(db_session.in_transaction())
        assert request.method == "GET"
        assert str(request.url) == "https://api.example.com/v1/models"
        return httpx.Response(200, json={"data": [{"id": "configured-model"}]})

    gateway = ModelProviderHttpGateway(
        resolver=FakeProviderResolver(["93.184.216.34"]),
        transport=httpx.MockTransport(handler),
    )

    result = await test_model_provider(
        db_session,
        provider_id=provider.id,
        expected_version=provider.version,
        actor=Identity(user_id=ADMIN_ID, role=UserRole.admin),
        gateway=gateway,
    )

    assert result.status == "success"
    assert transaction_states == [False]
    assert result.probe_kind == "models"


@pytest.mark.asyncio
async def test_provider_key_replacement_detects_version_change_during_http(http_client):
    provider = await _create_embedding_provider(http_client)

    async def handler(request: httpx.Request) -> httpx.Response:
        async with TestSessionLocal() as session:
            concurrent = await session.get(ModelProvider, uuid.UUID(provider["id"]))
            concurrent.display_name = "并发修改"
            concurrent.updated_by = USER_ID
            await session.commit()
        return _embedding_response()

    _install_model_http_mock(handler)

    response = await http_client.patch(
        f"/api/v1/settings/model-providers/{provider['id']}",
        headers=_authorization(ADMIN_ID, "admin"),
        json={
            "version": provider["version"],
            "replace_api_key": True,
            "confirm_replace_api_key": True,
            "api_key": "sk-replacement-sensitive-5678",
        },
    )

    assert response.status_code == 409
    async with TestSessionLocal() as session:
        stored = await session.get(ModelProvider, uuid.UUID(provider["id"]))
    assert stored.display_name == "并发修改"
    assert decrypt_secret(stored.api_key_ciphertext) == "sk-provider-sensitive-1234"


@pytest.mark.asyncio
async def test_provider_write_rotates_ciphertext_decrypted_by_previous_key(
    http_client,
    monkeypatch,
):
    """验证供应商写入会用当前密钥重新加密历史密文。"""
    current_key = Fernet.generate_key().decode()
    previous_key = settings.MODEL_SECRET_ENCRYPTION_KEY
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", current_key)
    monkeypatch.setattr(
        settings,
        "MODEL_SECRET_PREVIOUS_ENCRYPTION_KEYS",
        [previous_key],
    )
    provider = ModelProvider(
        display_name="待轮换服务商",
        provider_type="siliconflow",
        api_base_url="https://api.example.com/v1",
        api_key_ciphertext=encrypt_secret(
            "sk-provider-sensitive-1234",
            encryption_key=previous_key,
        ),
        api_key_mask="****1234",
        created_by=ADMIN_ID,
        updated_by=ADMIN_ID,
    )
    async with TestSessionLocal() as session:
        session.add(provider)
        await session.commit()

    response = await http_client.patch(
        f"/api/v1/settings/model-providers/{provider.id}",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": provider.version, "name": "已轮换服务商"},
    )

    assert response.status_code == 200
    async with TestSessionLocal() as session:
        stored = await session.get(ModelProvider, provider.id)
    assert decrypt_secret(
        stored.api_key_ciphertext,
        encryption_key=current_key,
    ) == "sk-provider-sensitive-1234"
    with pytest.raises(Exception):
        decrypt_secret(
            stored.api_key_ciphertext,
            encryption_key=previous_key,
        )


@pytest.mark.asyncio
async def test_provider_create_dns_timeout_returns_without_database_write(http_client):
    """验证创建供应商时 DNS 超时直接返回错误，不写入任何记录。"""
    resolver = HangingProviderResolver()
    _install_model_gateway(resolver=resolver, total_timeout=0.01)

    response = await asyncio.wait_for(
        http_client.post(
            "/api/v1/settings/model-providers",
            headers=_authorization(ADMIN_ID, "admin"),
            json=_provider_create(
                name="DNS 超时服务商",
                api_url="https://dns-timeout.example/v1",
            ),
        ),
        timeout=0.2,
    )

    assert response.status_code == 400
    async with TestSessionLocal() as session:
        provider_count = await session.scalar(
            select(func.count()).select_from(ModelProvider)
        )
    assert provider_count == 0


@pytest.mark.asyncio
async def test_provider_test_dns_timeout_has_no_write_or_database_transaction(
    db_session,
    monkeypatch,
):
    """验证探测 DNS 超时无写入、无事务，且不改变供应商状态。"""
    from app.api.dependencies import Identity, UserRole
    from app.services.settings.model_providers import (
        ModelProviderHttpGateway,
        test_model_provider,
    )

    # Provider probes own their budget; the gateway fallback is not used here.
    monkeypatch.setattr(
        "app.services.settings.model_providers._PROVIDER_PROBE_TIMEOUT_SECONDS", 0.01
    )
    encryption_key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", encryption_key)
    provider = ModelProvider(
        display_name="DNS 超时探测",
        provider_type="siliconflow",
        api_base_url="https://dns-timeout.example/v1",
        api_key_ciphertext=encrypt_secret(
            "sk-provider-sensitive-1234",
            encryption_key=encryption_key,
        ),
        api_key_mask="****1234",
        created_by=ADMIN_ID,
        updated_by=ADMIN_ID,
    )
    db_session.add(provider)
    await db_session.commit()
    transaction_states: list[bool] = []
    class TransactionAwareResolver(HangingProviderResolver):
        async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
            transaction_states.append(db_session.in_transaction())
            return await super().resolve(hostname, port)

    gateway = ModelProviderHttpGateway(
        resolver=TransactionAwareResolver(),
        total_timeout=0.01,
        transport=httpx.MockTransport(_reject_unexpected_model_request),
    )

    with pytest.raises(BusinessError):
        await asyncio.wait_for(
            test_model_provider(
                db_session,
                provider_id=provider.id,
                expected_version=provider.version,
                actor=Identity(user_id=ADMIN_ID, role=UserRole.admin),
                gateway=gateway,
            ),
            timeout=0.2,
        )

    await db_session.refresh(provider)
    assert transaction_states == [False]
    assert provider.version == 1
    assert provider.connection_status is None
    assert provider.last_connection_tested_at is None
    audit_count = await db_session.scalar(
        select(func.count())
        .select_from(AuditEvent)
        .where(AuditEvent.entity_id == provider.id)
    )
    assert audit_count == 0


@pytest.mark.asyncio
async def test_provider_url_only_patch_dns_timeout_keeps_provider_unchanged(http_client):
    """验证仅改地址时 DNS 超时不会改动供应商。"""
    provider = await _create_provider(http_client)
    resolver = HangingProviderResolver()
    _install_model_gateway(resolver=resolver, total_timeout=0.01)

    response = await asyncio.wait_for(
        http_client.patch(
            f"/api/v1/settings/model-providers/{provider['id']}",
            headers=_authorization(ADMIN_ID, "admin"),
            json={
                "version": provider["version"],
                "api_url": "https://dns-timeout.example/v1",
            },
        ),
        timeout=0.2,
    )

    assert response.status_code == 400
    async with TestSessionLocal() as session:
        stored = await session.get(ModelProvider, uuid.UUID(provider["id"]))
    assert stored.version == provider["version"]
    assert stored.api_base_url == provider["api_url"]


@pytest.mark.asyncio
async def test_embedding_draft_accepts_custom_model_name(http_client):
    provider = await _create_provider(
        http_client,
        models=[
            {"id": "BAAI/bge-m3", "supports_chat": False, "supports_embeddings": True}
        ],
    )

    response = await http_client.post(
        "/api/v1/settings/model-bindings/question-embedding/drafts",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_binding_draft(provider["id"], model_name="BAAI/bge-m3"),
    )

    assert response.status_code == 201
    assert response.json()["model_name"] == "BAAI/bge-m3"


@pytest.mark.asyncio
async def test_embedding_draft_rejects_blank_model_name(http_client):
    """验证嵌入草稿拒绝空白模型名。"""
    provider = await _create_provider(http_client)

    response = await http_client.post(
        "/api/v1/settings/model-bindings/question-embedding/drafts",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_binding_draft(provider["id"], model_name="   "),
    )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_provider_probe_reports_success_without_persisting(http_client):
    """验证供应商探测返回维度与耗时等信息，但不落库任何供应商。"""
    _install_model_http_mock(lambda request: _embedding_response(1024))

    response = await http_client.post(
        "/api/v1/settings/model-providers/probe",
        headers=_authorization(ADMIN_ID, "admin"),
        json={
            "api_url": "https://api.siliconflow.cn/v1",
            "api_key": "sk-probe-sensitive-1234",
            "model_name": "BAAI/bge-m3",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "success"
    assert body["response_dimension"] == 1024
    assert body["expected_dimension"] == 1024
    assert body["response_model"] == "provider-response-model"
    assert body["latency_ms"] >= 0
    assert "api_key" not in response.text

    async with TestSessionLocal() as session:
        stored = (await session.scalars(select(ModelProvider))).all()
    assert stored == []


@pytest.mark.asyncio
async def test_provider_probe_reports_dimension_mismatch(http_client):
    """验证探测维度与预期不符时状态为失败，并给出两侧维度。"""
    _install_model_http_mock(lambda request: _embedding_response(768))

    response = await http_client.post(
        "/api/v1/settings/model-providers/probe",
        headers=_authorization(ADMIN_ID, "admin"),
        json={
            "api_url": "https://api.siliconflow.cn/v1",
            "api_key": "sk-probe-sensitive-1234",
            "model_name": "some/768-dim-model",
        },
    )

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "failed"
    assert body["response_dimension"] == 768
    assert body["expected_dimension"] == 1024


@pytest.mark.asyncio
async def test_provider_creation_with_model_name_creates_draft_binding(http_client):
    """验证创建供应商时带模型名会同时生成草稿绑定。"""
    response = await http_client.post(
        "/api/v1/settings/model-providers",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_provider_create(model_name="BAAI/bge-m3"),
    )

    assert response.status_code == 201
    provider = response.json()

    async with TestSessionLocal() as session:
        bindings = (await session.scalars(select(ModelBinding))).all()

    assert [binding.model_name for binding in bindings] == ["BAAI/bge-m3"]
    assert bindings[0].provider_id == uuid.UUID(provider["id"])
    assert bindings[0].status == ModelBindingStatus.draft


@pytest.mark.asyncio
async def test_provider_creation_without_model_name_creates_no_binding(http_client):
    """验证创建供应商不带模型名时不生成绑定。"""
    response = await http_client.post(
        "/api/v1/settings/model-providers",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_provider_create(),
    )

    assert response.status_code == 201

    async with TestSessionLocal() as session:
        bindings = (await session.scalars(select(ModelBinding))).all()

    assert bindings == []


@pytest.mark.asyncio
async def test_provider_creation_defaults_provider_type_to_custom(http_client):
    """验证创建供应商未指定类型时默认为自定义类型。"""
    payload = _provider_create()
    payload.pop("provider_type")

    response = await http_client.post(
        "/api/v1/settings/model-providers",
        headers=_authorization(ADMIN_ID, "admin"),
        json=payload,
    )

    assert response.status_code == 201
    assert response.json()["provider_type"] == "custom"


@pytest.mark.asyncio
async def test_provider_enable_restores_disabled_provider_without_mutating_bindings(
    http_client,
):
    """验证停用后的服务商可按版本重新启用，且不会自动启用历史绑定。"""
    headers = _authorization(ADMIN_ID, "admin")
    provider = await _create_provider(http_client)
    retired_id = await _insert_binding(
        uuid.UUID(provider["id"]),
        status=ModelBindingStatus.retired,
    )

    disabled = await http_client.post(
        f"/api/v1/settings/model-providers/{provider['id']}/disable",
        headers=headers,
        json={"version": provider["version"]},
    )
    assert disabled.status_code == 200
    assert disabled.json()["enabled"] is False

    stale = await http_client.post(
        f"/api/v1/settings/model-providers/{provider['id']}/enable",
        headers=headers,
        json={"version": provider["version"]},
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["code"] == "VERSION_CONFLICT"

    enabled = await http_client.post(
        f"/api/v1/settings/model-providers/{provider['id']}/enable",
        headers=headers,
        json={"version": disabled.json()["version"]},
    )
    assert enabled.status_code == 200
    assert enabled.json()["enabled"] is True
    assert enabled.json()["version"] > disabled.json()["version"]

    async with TestSessionLocal() as session:
        binding = await session.get(ModelBinding, retired_id)
        actions = (
            await session.scalars(
                select(AuditEvent.action)
                .where(AuditEvent.entity_id == uuid.UUID(provider["id"]))
                .order_by(AuditEvent.created_at.asc(), AuditEvent.id.asc())
            )
        ).all()

    assert binding is not None
    assert binding.status == ModelBindingStatus.retired
    assert "model_provider.enabled" in actions


@pytest.mark.asyncio
async def test_provider_conflict_error_codes_distinguish_duplicate_and_in_use(
    http_client,
):
    """验证名称重复与绑定占用返回语义化错误码，不再混用 VERSION_CONFLICT。"""
    headers = _authorization(ADMIN_ID, "admin")
    first = await _create_provider(http_client, name="唯一名称")
    duplicate = await http_client.post(
        "/api/v1/settings/model-providers",
        headers=headers,
        json=_provider_create(name="唯一名称", api_key="sk-dup-key-12345678"),
    )
    assert duplicate.status_code == 409
    assert duplicate.json()["error"]["code"] == "RESOURCE_ALREADY_EXISTS"

    enabled_delete = await http_client.delete(
        f"/api/v1/settings/model-providers/{first['id']}",
        headers=headers,
        params={"version": first["version"]},
    )
    assert enabled_delete.status_code == 409
    assert enabled_delete.json()["error"]["code"] == "RESOURCE_IN_USE"
    assert enabled_delete.json()["error"]["details"] == {
        "reason": "provider_must_be_disabled"
    }

    binding_id = await _insert_binding(
        uuid.UUID(first["id"]),
        status=ModelBindingStatus.active,
    )
    blocked_disable = await http_client.post(
        f"/api/v1/settings/model-providers/{first['id']}/disable",
        headers=headers,
        json={"version": first["version"]},
    )
    assert blocked_disable.status_code == 409
    assert blocked_disable.json()["error"]["code"] == "RESOURCE_IN_USE"
    assert blocked_disable.json()["error"]["details"] == {
        "reason": "provider_protected_bindings",
        "affected_purposes": ["question_embedding"],
    }

    async with TestSessionLocal() as session:
        binding = await session.get(ModelBinding, binding_id)
        binding.status = ModelBindingStatus.retired
        await session.commit()

    disabled = await http_client.post(
        f"/api/v1/settings/model-providers/{first['id']}/disable",
        headers=headers,
        json={"version": first["version"]},
    )
    assert disabled.status_code == 200
    bound_delete = await http_client.delete(
        f"/api/v1/settings/model-providers/{first['id']}",
        headers=headers,
        params={"version": disabled.json()["version"]},
    )
    assert bound_delete.status_code == 409
    assert bound_delete.json()["error"]["code"] == "RESOURCE_IN_USE"
    assert bound_delete.json()["error"]["details"] == {
        "reason": "provider_has_bindings",
        "affected_purposes": ["question_embedding"],
    }


@pytest.mark.asyncio
async def test_model_audit_events_endpoint_returns_chronological_sanitized_history(
    http_client,
):
    """验证模型设置审计记录接口仅管理员可访问、按时间倒序且不泄露密钥。"""
    forbidden = await http_client.get(
        "/api/v1/settings/model-audit-events",
        headers=_authorization(uuid.uuid4(), "user"),
    )
    assert forbidden.status_code == 403

    headers = _authorization(ADMIN_ID, "admin")
    provider = await _create_provider(http_client, name="审计测试服务商")
    disabled = await http_client.post(
        f"/api/v1/settings/model-providers/{provider['id']}/disable",
        headers=headers,
        json={"version": provider["version"]},
    )
    assert disabled.status_code == 200
    enabled = await http_client.post(
        f"/api/v1/settings/model-providers/{provider['id']}/enable",
        headers=headers,
        json={"version": disabled.json()["version"]},
    )
    assert enabled.status_code == 200

    response = await http_client.get(
        "/api/v1/settings/model-audit-events?limit=20",
        headers=headers,
    )
    assert response.status_code == 200
    items = response.json()
    actions = [item["action"] for item in items if item["entity_id"] == provider["id"]]
    assert actions[:3] == [
        "model_provider.enabled",
        "model_provider.disabled",
        "model_provider.created",
    ]
    assert items[0]["entity_label"] == "审计测试服务商"
    assert "sk-provider-sensitive-1234" not in response.text
