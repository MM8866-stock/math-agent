"""全局设置 API 的真实 HTTP 集成测试。"""

import asyncio
import uuid
from collections.abc import AsyncGenerator

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import delete, func, select

from app.config import settings
from app.database import get_async_session
from app.models.audit_event import AuditEvent
from app.models.review_policy import ReviewPolicy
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


def _authorization(user_id: uuid.UUID, role: str) -> dict[str, str]:
    token = create_jwt_token(str(user_id), role)
    return {"Authorization": f"Bearer {token}"}


def _policy_update(version: int, **overrides) -> dict:
    return {"version": version, **DEFAULT_POLICY, **overrides}


@pytest_asyncio.fixture(autouse=True)
async def clean_settings_tables(setup_database):
    async with TestSessionLocal() as session:
        await session.execute(delete(AuditEvent))
        await session.execute(delete(ReviewPolicy))
        await session.commit()
    yield
    async with TestSessionLocal() as session:
        await session.execute(delete(AuditEvent))
        await session.execute(delete(ReviewPolicy))
        await session.commit()


@pytest_asyncio.fixture
async def http_client(monkeypatch) -> AsyncGenerator[AsyncClient, None]:
    from app.main import app

    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)
    monkeypatch.setattr(
        settings,
        "JWT_SECRET",
        "test-jwt-secret-at-least-64-bytes-long-for-all-hmac-algorithms-1234",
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
@pytest.mark.parametrize("invalid_number", ["NaN", "Infinity", "-Infinity"])
async def test_review_policy_rejects_non_finite_numbers(http_client, invalid_number):
    raw_body = (
        '{"version":1,"auto_approve_enabled":true,'
        f'"auto_approve_min_confidence":{invalid_number},'
        '"provisional_min_confidence":0.8,"random_sample_rate":0.1,'
        '"similar_candidate_threshold":0.92,"auto_duplicate_threshold":0.98}'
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
