import asyncio
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.api.dependencies import UserRole
from app.database import get_async_session
from app.models import AuditEvent, ImportBatch, ImportBatchDiscoveryStatus, Paper
from app.tasks.discovery_tasks import get_zjw_discovery_dispatcher
from app.utils.security import create_jwt_token
from tests.conftest import TestSessionLocal


USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000021")
OTHER_USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000022")
ADMIN_ID = uuid.UUID("00000000-0000-0000-0000-000000000023")
DETAIL_URL = "https://zujuan.xkw.com/gzsx/shijuan/950001p1.html"


@pytest.fixture(autouse=True)
def frozen_selection(monkeypatch):
    # These endpoint tests isolate discovery from live model admission.
    # The current default is region-v1, not the historical legacy default.
    from app.services.imports import submission

    async def freeze(db, mode, *, version=None, review_mode="manual", source_edition=None):
        result = {"pipeline_version": "legacy_markdown"}
        if source_edition:
            result["source_edition"] = source_edition
        return result

    monkeypatch.setattr(submission, "freeze_region_selection", freeze)


def _headers(user_id: uuid.UUID, role: UserRole = UserRole.user) -> dict[str, str]:
    token = create_jwt_token(str(user_id), role.value)
    return {"Authorization": f"Bearer {token}"}


class CommitCheckingDispatcher:
    def __init__(self):
        self.calls: list[uuid.UUID] = []
        self.committed_before_dispatch = False

    async def dispatch(self, batch_id: uuid.UUID) -> str:
        async with TestSessionLocal() as session:
            self.committed_before_dispatch = await session.get(ImportBatch, batch_id) is not None
        self.calls.append(batch_id)
        return "fake-discovery-task"


class FailingDispatcher:
    async def dispatch(self, batch_id: uuid.UUID) -> str:
        raise RuntimeError("redis://user:secret@broker/internal")


def _override_dispatcher(dispatcher: CommitCheckingDispatcher) -> None:
    from app.main import app

    app.dependency_overrides[get_zjw_discovery_dispatcher] = lambda: dispatcher


@pytest.mark.asyncio
@pytest.mark.parametrize("role", [UserRole.user, UserRole.admin])
async def test_post_only_commits_pending_batch_then_dispatches_and_returns_202(
    unauthenticated_client,
    db_session,
    role,
):
    dispatcher = CommitCheckingDispatcher()
    _override_dispatcher(dispatcher)
    actor = ADMIN_ID if role is UserRole.admin else USER_ID
    raw_urls = f"  {DETAIL_URL}#top  \nhttps://zujuan.xkw.com/gzsx/shijuan/"
    raw_subject = "  math  "

    response = await unauthenticated_client.post(
        "/api/v1/imports/zjw-batches",
        headers=_headers(actor, role),
        json={"urls": raw_urls, "subject": raw_subject},
    )

    assert response.status_code == 202
    payload = response.json()
    assert payload["status"] == "pending"
    assert payload["scanned_pages"] == 0
    assert payload["discovered"] == 0
    assert payload["dispatch_pending"] is False
    assert payload["polling_url"] == f"/api/v1/imports/batches/{payload['batch_id']}"
    assert dispatcher.committed_before_dispatch is True
    assert dispatcher.calls == [uuid.UUID(payload["batch_id"])]

    batch = await db_session.get(ImportBatch, payload["batch_id"])
    assert batch is not None
    assert batch.input_payload == {
        "urls": raw_urls,
        "subject": raw_subject,
        "auto_paginate": True,
        "limits": {"max_pages": None, "max_new_papers": None},
        "source_request_policy": {"min_seconds": 10, "max_seconds": 20},
        "pipeline_version": "legacy_markdown",
    }
    assert (
        await db_session.scalar(
            select(Paper).where(Paper.source_external_id == "950001")
        )
        is None
    )


@pytest.mark.asyncio
async def test_source_edition_is_frozen_in_zjw_batch(unauthenticated_client, db_session):
    _override_dispatcher(CommitCheckingDispatcher())
    response = await unauthenticated_client.post(
        "/api/v1/imports/zjw-batches",
        headers=_headers(USER_ID),
        json={"urls": [DETAIL_URL], "source_edition": "student"},
    )
    assert response.status_code == 202
    batch = await db_session.get(ImportBatch, response.json()["batch_id"])
    assert batch.input_payload["source_edition"] == "student"


@pytest.mark.asyncio
async def test_explicit_collection_policy_is_persisted_and_audited(
    unauthenticated_client,
    db_session,
):
    dispatcher = CommitCheckingDispatcher()
    _override_dispatcher(dispatcher)

    response = await unauthenticated_client.post(
        "/api/v1/imports/zjw-batches",
        headers=_headers(USER_ID),
        json={
            "urls": [DETAIL_URL],
            "max_pages": 5,
            "max_new_papers": 7,
            "request_interval_min_seconds": 12,
            "request_interval_max_seconds": 18,
        },
    )

    assert response.status_code == 202
    payload = response.json()
    batch = await db_session.get(ImportBatch, payload["batch_id"])
    assert batch.input_payload["limits"] == {"max_pages": 5, "max_new_papers": 7}
    assert batch.input_payload["source_request_policy"] == {
        "min_seconds": 12,
        "max_seconds": 18,
    }
    audit = await db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.entity_id == batch.id,
            AuditEvent.action == "import.zjw_batch_created",
        )
    )
    assert audit is not None
    assert audit.evidence["limits"] == {"max_pages": 5, "max_new_papers": 7}
    assert audit.evidence["source_request_policy"] == {
        "min_seconds": 12,
        "max_seconds": 18,
    }


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides",
    [
        {"request_interval_min_seconds": 9},
        {"request_interval_max_seconds": 21},
        {"request_interval_min_seconds": 18, "request_interval_max_seconds": 12},
        {"max_pages": 0},
        {"unknown_field": 1},
    ],
)
async def test_invalid_policy_rejected_without_creating_batch(
    unauthenticated_client,
    db_session,
    overrides,
):
    dispatcher = CommitCheckingDispatcher()
    _override_dispatcher(dispatcher)
    before = len((await db_session.scalars(select(ImportBatch))).all())

    response = await unauthenticated_client.post(
        "/api/v1/imports/zjw-batches",
        headers=_headers(USER_ID),
        json={"urls": [DETAIL_URL], **overrides},
    )
    await db_session.rollback()
    after = len((await db_session.scalars(select(ImportBatch))).all())

    assert response.status_code == 422
    assert after == before
    assert dispatcher.calls == []


@pytest.mark.asyncio
async def test_dispatch_failure_keeps_pending_outbox_and_returns_202_without_broker_leak(
    unauthenticated_client,
    db_session,
):
    from app.main import app

    app.dependency_overrides[get_zjw_discovery_dispatcher] = lambda: FailingDispatcher()
    response = await unauthenticated_client.post(
        "/api/v1/imports/zjw-batches",
        headers=_headers(USER_ID),
        json={"urls": [DETAIL_URL]},
    )

    assert response.status_code == 202
    payload = response.json()
    assert payload["status"] == "pending"
    assert payload["dispatch_pending"] is True
    assert "redis" not in response.text.lower()
    batch_id = uuid.UUID(payload["batch_id"])
    batch = await db_session.get(ImportBatch, batch_id)
    assert batch.discovery_status is ImportBatchDiscoveryStatus.pending
    audit = await db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.entity_id == batch_id,
            AuditEvent.action == "import.zjw_dispatch_failed",
        )
    )
    assert audit is not None
    assert "redis" not in str(audit.evidence).lower()


@pytest.mark.asyncio
async def test_sensitive_query_rejects_entire_request_without_persisting_raw_input(
    unauthenticated_client,
    db_session,
):
    before = len((await db_session.scalars(select(ImportBatch))).all())
    response = await unauthenticated_client.post(
        "/api/v1/imports/zjw-batches",
        headers=_headers(USER_ID),
        json={"urls": [f"{DETAIL_URL}?refresh_token=secret"]},
    )
    after = len((await db_session.scalars(select(ImportBatch))).all())
    assert response.status_code == 400
    assert after == before
    assert "secret" not in response.text


@pytest.mark.asyncio
async def test_paused_cancel_immediately_sets_terminal_state_timestamp_and_audit(
    unauthenticated_client,
    db_session,
):
    batch = ImportBatch(
        created_by=USER_ID,
        source="zjw",
        input_payload={
            "urls": [DETAIL_URL],
            "subject": "math",
            "auto_paginate": True,
        },
        discovery_status=ImportBatchDiscoveryStatus.paused,
    )
    db_session.add(batch)
    await db_session.commit()
    batch_id = batch.id
    original_updated_at = batch.updated_at

    owner = await unauthenticated_client.post(
        f"/api/v1/imports/batches/{batch_id}/cancel-discovery",
        headers=_headers(USER_ID),
    )
    repeated = await unauthenticated_client.post(
        f"/api/v1/imports/batches/{batch_id}/cancel-discovery",
        headers=_headers(ADMIN_ID, UserRole.admin),
    )
    assert owner.status_code == 200
    assert owner.json()["status"] == "cancelled"
    assert owner.json()["cancel_requested"] is True
    assert repeated.status_code == 409

    visible = await unauthenticated_client.get(
        f"/api/v1/imports/batches/{batch_id}",
        headers=_headers(USER_ID),
    )
    assert visible.status_code == 200
    assert visible.json()["status"] == "cancelled"

    stored = await db_session.get(ImportBatch, batch_id)
    assert stored is not None
    assert stored.discovery_status is ImportBatchDiscoveryStatus.cancelled
    assert stored.discovery_run_token is None
    assert stored.discovery_lease_expires_at is None
    assert stored.cancel_requested is True
    assert stored.updated_at >= original_updated_at
    assert stored.error_summary["reason"] == "cancel_requested"
    audit = await db_session.scalar(
        select(AuditEvent).where(
            AuditEvent.entity_id == batch_id,
            AuditEvent.action == "import.zjw_discovery_cancelled",
        )
    )
    assert audit is not None
    assert audit.actor_user_id == USER_ID
    assert audit.reason == "cancel_requested"


@pytest.mark.asyncio
async def test_other_user_cannot_read_or_cancel_batch(
    unauthenticated_client,
    db_session,
):
    batch = ImportBatch(
        created_by=USER_ID,
        source="zjw",
        input_payload={
            "urls": [DETAIL_URL],
            "subject": "math",
            "auto_paginate": True,
        },
        discovery_status=ImportBatchDiscoveryStatus.running,
    )
    db_session.add(batch)
    await db_session.commit()
    batch_id = batch.id

    hidden = await unauthenticated_client.get(
        f"/api/v1/imports/batches/{batch_id}", headers=_headers(OTHER_USER_ID)
    )
    denied = await unauthenticated_client.post(
        f"/api/v1/imports/batches/{batch_id}/cancel-discovery",
        headers=_headers(OTHER_USER_ID),
    )

    assert hidden.status_code == 404
    assert denied.status_code == 403


@pytest.mark.asyncio
async def test_concurrent_cancel_requests_are_idempotent_for_running_batch(setup_database):
    from app.main import app

    async with TestSessionLocal() as session:
        batch = ImportBatch(
            created_by=USER_ID,
            source="zjw",
            input_payload={
                "urls": [DETAIL_URL],
                "subject": "math",
                "auto_paginate": True,
            },
            discovery_status=ImportBatchDiscoveryStatus.running,
        )
        session.add(batch)
        await session.commit()
        batch_id = batch.id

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
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            responses = await asyncio.gather(
                client.post(
                    f"/api/v1/imports/batches/{batch_id}/cancel-discovery",
                    headers=_headers(USER_ID),
                ),
                client.post(
                    f"/api/v1/imports/batches/{batch_id}/cancel-discovery",
                    headers=_headers(USER_ID),
                ),
            )
    finally:
        app.dependency_overrides.clear()

    assert [response.status_code for response in responses] == [200, 200]
    async with TestSessionLocal() as session:
        stored = await session.get(ImportBatch, batch_id)
    assert stored is not None
    assert stored.cancel_requested is True
    assert stored.discovery_status is ImportBatchDiscoveryStatus.running
