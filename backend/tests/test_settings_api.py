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
from sqlalchemy import delete, func, select, text

from app.config import settings
from app.database import get_async_session
from app.models.audit_event import AuditEvent
from app.models.embedding_rebuild_job import EmbeddingRebuildJob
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
    def __init__(self, addresses: list[str]):
        self.addresses = addresses

    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        return tuple(self.addresses)


class SequencedProviderResolver:
    def __init__(self, address_batches: list[list[str]]):
        self.address_batches = address_batches
        self.calls = 0

    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        addresses = self.address_batches[self.calls]
        self.calls += 1
        return tuple(addresses)


class HangingProviderResolver:
    def __init__(self):
        self.started = asyncio.Event()

    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        self.started.set()
        await asyncio.Event().wait()
        raise AssertionError("unreachable")


def _authorization(user_id: uuid.UUID, role: str) -> dict[str, str]:
    token = create_jwt_token(str(user_id), role)
    return {"Authorization": f"Bearer {token}"}


def _policy_update(version: int, **overrides) -> dict:
    return {"version": version, **DEFAULT_POLICY, **overrides}


@pytest_asyncio.fixture(autouse=True)
async def clean_settings_tables(setup_database):
    async with TestSessionLocal() as session:
        await session.execute(delete(AuditEvent))
        await session.execute(delete(EmbeddingRebuildJob))
        await session.execute(delete(ModelBinding))
        await session.execute(delete(ModelProvider))
        await session.execute(delete(ReviewPolicy))
        await session.commit()
    yield
    async with TestSessionLocal() as session:
        await session.execute(delete(AuditEvent))
        await session.execute(delete(EmbeddingRebuildJob))
        await session.execute(delete(ModelBinding))
        await session.execute(delete(ModelProvider))
        await session.execute(delete(ReviewPolicy))
        await session.commit()


@pytest_asyncio.fixture
async def http_client(monkeypatch) -> AsyncGenerator[AsyncClient, None]:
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
        resolver=FakeProviderResolver(["93.184.216.34"])
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_admin_first_get_persists_default_review_policy(http_client):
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
    response = await http_client.put(
        "/api/v1/settings/review-policy",
        headers=_authorization(ADMIN_ID, "admin"),
        json=payload,
    )

    assert response.status_code == 422


@pytest.mark.asyncio
@pytest.mark.parametrize("field", RATIO_FIELDS)
async def test_review_policy_rejects_boolean_ratio_values(http_client, field):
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


def _provider_create(**overrides) -> dict:
    return {
        "name": "硅基流动",
        "provider_type": "siliconflow",
        "api_url": "https://api.siliconflow.cn/v1",
        "api_key": "sk-provider-sensitive-1234",
        "enabled": True,
        **overrides,
    }


@pytest.mark.asyncio
async def test_admin_creates_lists_and_edits_provider_without_secret_leak(http_client):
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
    _install_model_http_mock(lambda request: _embedding_response())
    provider = await _create_provider(http_client)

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
    headers = {} if role is None else _authorization(USER_ID, role)

    response = await http_client.get(
        "/api/v1/settings/model-providers",
        headers=headers,
    )

    assert response.status_code == expected_status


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
    assert response.status_code == 201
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


@pytest.mark.asyncio
async def test_admin_lists_empty_model_binding_purposes(http_client):
    response = await http_client.get(
        "/api/v1/settings/model-bindings",
        headers=_authorization(ADMIN_ID, "admin"),
    )

    assert response.status_code == 200
    assert response.json() == [
        {
            "purpose": "question_embedding",
            "active": None,
            "ready": None,
            "draft": None,
            "versions": [],
            "latest_rebuild": None,
        }
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("role,expected_status", [(None, 401), ("user", 403)])
async def test_non_admin_cannot_access_model_binding_endpoints(
    http_client,
    role,
    expected_status,
):
    headers = {} if role is None else _authorization(USER_ID, role)

    response = await http_client.get(
        "/api/v1/settings/model-bindings",
        headers=headers,
    )

    assert response.status_code == expected_status


@pytest.mark.asyncio
async def test_admin_creates_immutable_embedding_binding_versions(http_client):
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
    provider = await _create_provider(http_client)
    draft = await http_client.post(
        "/api/v1/settings/model-bindings/question-embedding/drafts",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_binding_draft(provider["id"]),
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
async def test_embedding_retry_revalidates_dns_and_blocks_rebinding(http_client):
    from app.services.settings.model_providers import ModelProviderHttpGateway

    resolver = SequencedProviderResolver(
        [["93.184.216.34"], ["127.0.0.1"]]
    )
    request_count = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal request_count
        request_count += 1
        return httpx.Response(503, json={"error": "retry"})

    gateway = ModelProviderHttpGateway(
        resolver=resolver,
        transport=httpx.MockTransport(handler),
        total_timeout=1,
    )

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
    assert request_count == 1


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
    binding = ModelBinding(
        purpose="question_embedding",
        provider_id=provider.id,
        model_name="Qwen/Qwen3-Embedding-8B",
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
    binding = ModelBinding(
        purpose="question_embedding",
        provider_id=provider.id,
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
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["authorization"] = request.headers.get("Authorization")
        captured["payload"] = json.loads(request.content)
        return _embedding_response()

    _install_model_http_mock(handler)
    provider = await _create_provider(http_client)

    response = await http_client.post(
        f"/api/v1/settings/model-providers/{provider['id']}/test",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": provider["version"]},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "success"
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
    _install_model_http_mock(handler)
    provider = await _create_provider(http_client)

    response = await http_client.post(
        f"/api/v1/settings/model-providers/{provider['id']}/test",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": provider["version"]},
    )

    assert response.status_code == 422
    assert "sk-provider-sensitive-1234" not in response.text
    assert "Authorization" not in response.text
    async with TestSessionLocal() as session:
        stored = await session.get(ModelProvider, uuid.UUID(provider["id"]))
    assert stored is not None
    assert stored.connection_status == "failed"
    assert stored.last_connection_tested_at is not None


@pytest.mark.asyncio
async def test_failed_key_replacement_keeps_old_key_and_url(http_client):
    captured: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["authorization"] = request.headers.get("Authorization")
        return httpx.Response(503, json={"error": "temporary failure"})

    _install_model_http_mock(handler)
    provider = await _create_provider(http_client)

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
    model_name: str = "Qwen/Qwen3-Embedding-8B",
    config_version: int = 1,
    parameters: dict | None = None,
) -> uuid.UUID:
    binding = ModelBinding(
        purpose=purpose,
        provider_id=provider_id,
        model_name=model_name,
        parameters={
            "dimension": 1024,
            "encoding_format": "float",
            "batch_size": 16,
            "max_concurrency": 4,
            "timeout_seconds": 30,
            "max_attempts": 3,
            "vector_text_version": "question-v1",
            "api_path": "/embeddings",
            **(parameters or {}),
        },
        config_version=config_version,
        status=status,
        created_by=ADMIN_ID,
        updated_by=ADMIN_ID,
    )
    async with TestSessionLocal() as session:
        session.add(binding)
        await session.commit()
    return binding.id


def _custom_model_handler(supported_model: str, captured: list[dict]):
    """只认识 supported_model 的上游：其它模型名一律拒绝。

    复现只支持自定义模型的服务商——硬编码 Qwen 探测会被判 400。
    """

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        captured.append(
            {
                "url": str(request.url),
                "model": payload["model"],
                "dimensions": payload["dimensions"],
                "encoding_format": payload["encoding_format"],
            }
        )
        if payload["model"] != supported_model:
            return httpx.Response(
                400,
                json={"error": f"model {payload['model']} is not available"},
            )
        return _embedding_response(payload["dimensions"])

    return handler


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "binding_status",
    [ModelBindingStatus.draft, ModelBindingStatus.active],
)
async def test_provider_test_uses_configured_custom_model(
    http_client,
    binding_status,
):
    """保存后的连接测试必须用 provider 关联的模型，而不是硬编码常量。"""

    captured: list[dict] = []
    _install_model_http_mock(_custom_model_handler("BAAI/bge-m3", captured))
    provider = await _create_provider(http_client)
    await _insert_binding(
        uuid.UUID(provider["id"]),
        status=binding_status,
        model_name="BAAI/bge-m3",
    )

    response = await http_client.post(
        f"/api/v1/settings/model-providers/{provider['id']}/test",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": provider["version"]},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "success"
    assert [entry["model"] for entry in captured] == ["BAAI/bge-m3"]
    assert captured[0]["url"] == "https://api.siliconflow.cn/v1/embeddings"
    async with TestSessionLocal() as session:
        stored = await session.get(ModelProvider, uuid.UUID(provider["id"]))
    assert stored.connection_status == "success"


@pytest.mark.asyncio
async def test_provider_test_uses_binding_api_path_and_dimension(http_client):
    """api_path 等必要参数也来自绑定，不能回落到默认 /embeddings。"""

    captured: list[dict] = []
    _install_model_http_mock(_custom_model_handler("BAAI/bge-m3", captured))
    provider = await _create_provider(http_client)
    await _insert_binding(
        uuid.UUID(provider["id"]),
        status=ModelBindingStatus.active,
        model_name="BAAI/bge-m3",
        parameters={"api_path": "/v2/embed", "timeout_seconds": 12},
    )

    response = await http_client.post(
        f"/api/v1/settings/model-providers/{provider['id']}/test",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": provider["version"]},
    )

    assert response.status_code == 200
    assert captured[0]["url"] == "https://api.siliconflow.cn/v1/v2/embed"
    assert captured[0]["dimensions"] == 1024
    assert captured[0]["encoding_format"] == "float"


@pytest.mark.asyncio
async def test_provider_test_prefers_active_binding_over_newer_draft(http_client):
    """有 active 时不能被后来的草稿改写测试口径。"""

    captured: list[dict] = []
    _install_model_http_mock(_custom_model_handler("BAAI/bge-m3", captured))
    provider = await _create_provider(http_client)
    await _insert_binding(
        uuid.UUID(provider["id"]),
        status=ModelBindingStatus.active,
        model_name="BAAI/bge-m3",
        config_version=1,
    )
    await _insert_binding(
        uuid.UUID(provider["id"]),
        status=ModelBindingStatus.draft,
        model_name="some/unsupported-draft-model",
        config_version=2,
    )

    response = await http_client.post(
        f"/api/v1/settings/model-providers/{provider['id']}/test",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": provider["version"]},
    )

    assert response.status_code == 200
    assert [entry["model"] for entry in captured] == ["BAAI/bge-m3"]


@pytest.mark.asyncio
async def test_provider_test_uses_latest_draft_when_no_active_binding(http_client):
    """新建服务商只有草稿时取 config_version 最大的那条。"""

    captured: list[dict] = []
    _install_model_http_mock(_custom_model_handler("BAAI/bge-m3", captured))
    provider = await _create_provider(http_client)
    await _insert_binding(
        uuid.UUID(provider["id"]),
        status=ModelBindingStatus.draft,
        model_name="some/older-draft-model",
        config_version=1,
    )
    await _insert_binding(
        uuid.UUID(provider["id"]),
        status=ModelBindingStatus.draft,
        model_name="BAAI/bge-m3",
        config_version=2,
    )

    response = await http_client.post(
        f"/api/v1/settings/model-providers/{provider['id']}/test",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": provider["version"]},
    )

    assert response.status_code == 200
    assert [entry["model"] for entry in captured] == ["BAAI/bge-m3"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "binding_status",
    [ModelBindingStatus.failed, ModelBindingStatus.retired],
)
async def test_provider_test_uses_only_failed_or_retired_binding_model(
    http_client,
    binding_status,
):
    """只剩 failed/retired 绑定时仍按实际模型探测，而不是退回常量模型。

    真实路径：草稿测试因旧密钥失效变成 failed，此时忽略该绑定会让只支持
    自定义模型的服务商永远测不通，管理员也就无法靠换钥恢复。
    """

    captured: list[dict] = []
    _install_model_http_mock(_custom_model_handler("BAAI/bge-m3", captured))
    provider = await _create_provider(http_client)
    await _insert_binding(
        uuid.UUID(provider["id"]),
        status=binding_status,
        model_name="BAAI/bge-m3",
    )

    response = await http_client.post(
        f"/api/v1/settings/model-providers/{provider['id']}/test",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": provider["version"]},
    )

    assert response.status_code == 200
    assert response.json()["status"] == "success"
    assert [entry["model"] for entry in captured] == ["BAAI/bge-m3"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "binding_status",
    [ModelBindingStatus.failed, ModelBindingStatus.retired],
)
async def test_key_replacement_recovers_from_failed_binding_model(
    http_client,
    binding_status,
):
    """failed/retired 绑定下换钥也用实际模型，新密钥能真正落库。"""

    captured: list[dict] = []
    _install_model_http_mock(_custom_model_handler("BAAI/bge-m3", captured))
    provider = await _create_provider(http_client)
    await _insert_binding(
        uuid.UUID(provider["id"]),
        status=binding_status,
        model_name="BAAI/bge-m3",
    )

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

    assert response.status_code == 200
    assert [entry["model"] for entry in captured] == ["BAAI/bge-m3"]
    assert "sk-replacement-sensitive-5678" not in response.text
    async with TestSessionLocal() as session:
        stored = await session.get(ModelProvider, uuid.UUID(provider["id"]))
    assert decrypt_secret(stored.api_key_ciphertext) == "sk-replacement-sensitive-5678"
    assert stored.api_key_mask == "****5678"
    assert stored.connection_status == "success"


@pytest.mark.asyncio
async def test_provider_test_prefers_usable_binding_over_failed(http_client):
    """failed 只是兜底恢复来源：存在可用绑定时不能被 failed 抢走口径。"""

    captured: list[dict] = []
    _install_model_http_mock(_custom_model_handler("BAAI/bge-m3", captured))
    provider = await _create_provider(http_client)
    await _insert_binding(
        uuid.UUID(provider["id"]),
        status=ModelBindingStatus.failed,
        model_name="some/failed-model",
        config_version=2,
    )
    await _insert_binding(
        uuid.UUID(provider["id"]),
        status=ModelBindingStatus.draft,
        model_name="BAAI/bge-m3",
        config_version=1,
    )

    response = await http_client.post(
        f"/api/v1/settings/model-providers/{provider['id']}/test",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": provider["version"]},
    )

    assert response.status_code == 200
    assert [entry["model"] for entry in captured] == ["BAAI/bge-m3"]


@pytest.mark.asyncio
async def test_provider_test_uses_latest_failed_binding_model(http_client):
    """多条 failed 时取 config_version 最大的那条。"""

    captured: list[dict] = []
    _install_model_http_mock(_custom_model_handler("BAAI/bge-m3", captured))
    provider = await _create_provider(http_client)
    await _insert_binding(
        uuid.UUID(provider["id"]),
        status=ModelBindingStatus.failed,
        model_name="some/older-failed-model",
        config_version=1,
    )
    await _insert_binding(
        uuid.UUID(provider["id"]),
        status=ModelBindingStatus.failed,
        model_name="BAAI/bge-m3",
        config_version=2,
    )

    response = await http_client.post(
        f"/api/v1/settings/model-providers/{provider['id']}/test",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": provider["version"]},
    )

    assert response.status_code == 200
    assert [entry["model"] for entry in captured] == ["BAAI/bge-m3"]


@pytest.mark.asyncio
async def test_provider_without_binding_keeps_constant_test_model(http_client):
    """无绑定服务商保持原有兼容行为：仍用常量模型。"""

    captured: list[dict] = []
    _install_model_http_mock(_custom_model_handler("Qwen/Qwen3-Embedding-8B", captured))
    provider = await _create_provider(http_client)

    response = await http_client.post(
        f"/api/v1/settings/model-providers/{provider['id']}/test",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": provider["version"]},
    )

    assert response.status_code == 200
    assert [entry["model"] for entry in captured] == ["Qwen/Qwen3-Embedding-8B"]


@pytest.mark.asyncio
async def test_key_replacement_uses_configured_custom_model_and_persists_key(
    http_client,
):
    """换钥探测用配置模型；成功后新密钥真正落库且 revision 正确。"""

    captured: list[dict] = []
    _install_model_http_mock(_custom_model_handler("BAAI/bge-m3", captured))
    provider = await _create_provider(http_client)
    await _insert_binding(
        uuid.UUID(provider["id"]),
        status=ModelBindingStatus.active,
        model_name="BAAI/bge-m3",
    )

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

    assert response.status_code == 200
    assert response.json()["key_mask"] == "****5678"
    assert [entry["model"] for entry in captured] == ["BAAI/bge-m3"]
    assert "sk-replacement-sensitive-5678" not in response.text
    async with TestSessionLocal() as session:
        stored = await session.get(ModelProvider, uuid.UUID(provider["id"]))
        revisions = (
            await session.scalars(
                select(ModelProviderRevision)
                .where(ModelProviderRevision.provider_id == stored.id)
                .order_by(ModelProviderRevision.provider_version)
            )
        ).all()
    assert decrypt_secret(stored.api_key_ciphertext) == "sk-replacement-sensitive-5678"
    assert stored.api_key_mask == "****5678"
    assert stored.version == 2
    assert [revision.provider_version for revision in revisions] == [1, 2]
    assert decrypt_secret(revisions[0].api_key_ciphertext) == "sk-provider-sensitive-1234"
    assert decrypt_secret(revisions[-1].api_key_ciphertext) == "sk-replacement-sensitive-5678"


@pytest.mark.asyncio
async def test_key_replacement_probe_failure_still_keeps_old_key(http_client):
    """探测失败仍保留旧凭据：换钥失败契约不因模型选择而改变。"""

    captured: list[dict] = []
    _install_model_http_mock(_custom_model_handler("BAAI/bge-m3", captured))
    provider = await _create_provider(http_client)
    await _insert_binding(
        uuid.UUID(provider["id"]),
        status=ModelBindingStatus.active,
        model_name="some/unavailable-model",
    )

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

    assert response.status_code == 422
    assert [entry["model"] for entry in captured] == ["some/unavailable-model"]
    assert "sk-replacement-sensitive-5678" not in response.text
    async with TestSessionLocal() as session:
        stored = await session.get(ModelProvider, uuid.UUID(provider["id"]))
    assert decrypt_secret(stored.api_key_ciphertext) == "sk-provider-sensitive-1234"
    assert stored.api_key_mask == "****1234"
    assert stored.connection_status == "failed"


@pytest.mark.asyncio
async def test_provider_test_ignores_other_providers_bindings(http_client):
    """不同 provider 的绑定互不干扰，密钥不会发往无关 provider 的配置。"""

    captured: list[dict] = []
    _install_model_http_mock(_custom_model_handler("Qwen/Qwen3-Embedding-8B", captured))
    other = await _create_provider(http_client, name="其他服务商")
    await _insert_binding(
        uuid.UUID(other["id"]),
        status=ModelBindingStatus.active,
        model_name="BAAI/bge-m3",
    )
    provider = await _create_provider(
        http_client,
        name="待测服务商",
        api_url="https://second.example/v1",
    )

    response = await http_client.post(
        f"/api/v1/settings/model-providers/{provider['id']}/test",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"version": provider["version"]},
    )

    assert response.status_code == 200
    assert [entry["model"] for entry in captured] == ["Qwen/Qwen3-Embedding-8B"]
    assert captured[0]["url"] == "https://second.example/v1/embeddings"


@pytest.mark.asyncio
async def test_custom_model_provider_test_holds_no_database_transaction(
    db_session,
    monkeypatch,
):
    """按绑定选模型后，外部 HTTP 期间仍然不持有数据库事务。"""

    from app.api.dependencies import Identity, UserRole
    from app.services.settings.model_providers import (
        ModelProviderHttpGateway,
        test_model_provider,
    )

    encryption_key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", encryption_key)
    provider = ModelProvider(
        display_name="自定义模型无锁探测",
        provider_type="custom",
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
    db_session.add(
        ModelBinding(
            purpose="question_embedding",
            provider_id=provider.id,
            model_name="BAAI/bge-m3",
            parameters={
                "dimension": 1024,
                "encoding_format": "float",
                "vector_text_version": "question-v1",
                "api_path": "/embeddings",
            },
            config_version=1,
            status=ModelBindingStatus.active,
            created_by=ADMIN_ID,
            updated_by=ADMIN_ID,
        )
    )
    await db_session.commit()
    observed: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        payload = json.loads(request.content)
        observed.append(
            {
                "in_transaction": db_session.in_transaction(),
                "model": payload["model"],
            }
        )
        return _embedding_response()

    result = await test_model_provider(
        db_session,
        provider_id=provider.id,
        expected_version=provider.version,
        actor=Identity(user_id=ADMIN_ID, role=UserRole.admin),
        gateway=ModelProviderHttpGateway(
            resolver=FakeProviderResolver(["93.184.216.34"]),
            transport=httpx.MockTransport(handler),
        ),
    )

    assert result.status == "success"
    assert observed == [{"in_transaction": False, "model": "BAAI/bge-m3"}]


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
    _install_model_http_mock(lambda request: _embedding_response())
    provider = await _create_provider(http_client)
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
    _install_model_http_mock(lambda request: _embedding_response())
    provider = await _create_provider(http_client)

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
    provider = await _create_provider(http_client)

    response = await http_client.patch(
        f"/api/v1/settings/model-providers/{provider['id']}",
        headers=_authorization(ADMIN_ID, "admin"),
        json={"name": "缺少版本"},
    )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_provider_patch_rejects_stale_version(http_client):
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
        return _embedding_response()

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


@pytest.mark.asyncio
async def test_provider_key_replacement_detects_version_change_during_http(http_client):
    provider = await _create_provider(http_client)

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
    from app.api.dependencies import Identity, UserRole
    from app.services.settings.model_providers import (
        ModelProviderHttpGateway,
        test_model_provider,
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


@pytest.mark.asyncio
async def test_provider_url_only_patch_dns_timeout_keeps_provider_unchanged(http_client):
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
    provider = await _create_provider(http_client)

    response = await http_client.post(
        "/api/v1/settings/model-bindings/question-embedding/drafts",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_binding_draft(provider["id"], model_name="BAAI/bge-m3"),
    )

    assert response.status_code == 201
    assert response.json()["model_name"] == "BAAI/bge-m3"


@pytest.mark.asyncio
async def test_embedding_draft_rejects_blank_model_name(http_client):
    provider = await _create_provider(http_client)

    response = await http_client.post(
        "/api/v1/settings/model-bindings/question-embedding/drafts",
        headers=_authorization(ADMIN_ID, "admin"),
        json=_binding_draft(provider["id"], model_name="   "),
    )

    assert response.status_code == 422


@pytest.mark.asyncio
async def test_provider_probe_reports_success_without_persisting(http_client):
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
async def test_provider_probe_validation_failure_never_echoes_api_key(http_client):
    response = await http_client.post(
        "/api/v1/settings/model-providers/probe",
        headers=_authorization(ADMIN_ID, "admin"),
        json={
            "api_url": "https://api.siliconflow.cn/v1",
            "api_key": "sk-probe-sensitive-1234",
        },
    )

    assert response.status_code == 422
    assert "sk-probe-sensitive-1234" not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload,missing_field",
    [
        ({"api_key": "sk-probe-sensitive-1234", "model_name": "BAAI/bge-m3"}, "api_url"),
        (
            {
                "api_url": "https://api.siliconflow.cn/v1",
                "model_name": "BAAI/bge-m3",
            },
            "api_key",
        ),
        (
            {
                "api_url": "https://api.siliconflow.cn/v1",
                "api_key": "sk-probe-sensitive-1234",
            },
            "model_name",
        ),
    ],
)
async def test_provider_probe_missing_field_reports_loc_without_input(
    http_client,
    payload,
    missing_field,
):
    outbound_requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal outbound_requests
        outbound_requests += 1
        return _embedding_response()

    _install_model_http_mock(handler)

    response = await http_client.post(
        "/api/v1/settings/model-providers/probe",
        headers=_authorization(ADMIN_ID, "admin"),
        json=payload,
    )

    assert response.status_code == 422
    assert outbound_requests == 0
    detail = response.json()["detail"]
    assert [error["loc"] for error in detail] == [["body", missing_field]]
    assert all("input" not in error and "ctx" not in error for error in detail)
    assert "sk-probe-sensitive-1234" not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "api_key,api_url",
    [
        ("shortk", "https://api.siliconflow.cn/v1"),
        ("   sk-padded-1234   ", "http://api.siliconflow.cn/v1"),
        ("sk-probe-sensitive-1234", "http://api.siliconflow.cn/v1"),
        ("sk-probe-sensitive-1234", "https://user:pass@api.siliconflow.cn/v1"),
    ],
)
async def test_provider_probe_invalid_values_never_echo_api_key(
    http_client,
    api_key,
    api_url,
):
    outbound_requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal outbound_requests
        outbound_requests += 1
        return _embedding_response()

    _install_model_http_mock(handler)

    response = await http_client.post(
        "/api/v1/settings/model-providers/probe",
        headers=_authorization(ADMIN_ID, "admin"),
        json={
            "api_url": api_url,
            "api_key": api_key,
            "model_name": "BAAI/bge-m3",
        },
    )

    assert response.status_code == 422
    assert outbound_requests == 0
    detail = response.json()["detail"]
    assert all("input" not in error and "ctx" not in error for error in detail)
    assert api_key not in response.text
    assert api_key.strip() not in response.text
    assert "pass" not in response.text


@pytest.mark.asyncio
async def test_provider_probe_rejects_unknown_fields_without_echoing_key(http_client):
    response = await http_client.post(
        "/api/v1/settings/model-providers/probe",
        headers=_authorization(ADMIN_ID, "admin"),
        json={
            "api_url": "https://api.siliconflow.cn/v1",
            "api_key": "sk-probe-sensitive-1234",
            "model_name": "BAAI/bge-m3",
            "secret_note": "sk-probe-sensitive-1234",
        },
    )

    assert response.status_code == 422
    assert "sk-probe-sensitive-1234" not in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize("role,expected_status", [(None, 401), ("user", 403)])
async def test_provider_probe_requires_admin_without_echoing_key(
    http_client,
    role,
    expected_status,
):
    outbound_requests = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal outbound_requests
        outbound_requests += 1
        return _embedding_response()

    _install_model_http_mock(handler)
    headers = {} if role is None else _authorization(USER_ID, role)

    response = await http_client.post(
        "/api/v1/settings/model-providers/probe",
        headers=headers,
        json={
            "api_url": "https://api.siliconflow.cn/v1",
            "api_key": "sk-probe-sensitive-1234",
            "model_name": "BAAI/bge-m3",
        },
    )

    assert response.status_code == expected_status
    assert outbound_requests == 0
    assert "sk-probe-sensitive-1234" not in response.text


@pytest.mark.asyncio
async def test_provider_creation_with_model_name_creates_draft_binding(http_client):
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
    payload = _provider_create()
    payload.pop("provider_type")

    response = await http_client.post(
        "/api/v1/settings/model-providers",
        headers=_authorization(ADMIN_ID, "admin"),
        json=payload,
    )

    assert response.status_code == 201
    assert response.json()["provider_type"] == "custom"
