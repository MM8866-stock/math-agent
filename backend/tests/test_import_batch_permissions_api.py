"""API permission and compatibility checks for the ZJW batch manifest endpoints."""

import contextlib
import uuid

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.api.dependencies import Identity, UserRole, get_current_identity
from app.database import get_async_session
from app.models import (
    ImportBatch,
    ImportBatchDiscoveryStatus,
    ImportBatchItem,
    ImportBatchItemStatus,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    Paper,
)
from tests.conftest import TestSessionLocal, USER_ID, _make_session_override

OTHER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000aa")
owner = Identity(user_id=USER_ID, role=UserRole.user)
administrator = Identity(user_id=USER_ID, role=UserRole.admin)
stranger = Identity(user_id=OTHER_ID, role=UserRole.user)


@contextlib.asynccontextmanager
async def client_as(db_session, identity):
    from app.main import app

    app.dependency_overrides[get_async_session] = _make_session_override(db_session)
    app.dependency_overrides[get_current_identity] = lambda: identity
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client
    app.dependency_overrides.clear()


async def seed_two_batches():
    async with TestSessionLocal() as db:
        batch_ids = {}
        for label, created_by, item_status in (
            ("mine", USER_ID, ImportBatchItemStatus.failed),
            ("theirs", OTHER_ID, ImportBatchItemStatus.failed),
        ):
            batch = ImportBatch(
                created_by=created_by,
                source="zjw",
                input_payload={},
                discovery_status=ImportBatchDiscoveryStatus.completed,
            )
            db.add(batch)
            await db.flush()
            for order in range(1, 3):
                paper = Paper(
                    paper_title=f"{label}-{order}",
                    subject="math",
                    source_provider="zjw",
                )
                db.add(paper)
                await db.flush()
                db.add(
                    ImportBatchItem(
                        batch_id=batch.id,
                        source_order=order,
                        source_url=f"https://zujuan.xkw.com/gzsx/shijuan/{order}p1.html",
                        paper_id=paper.id,
                        status=item_status,
                    )
                )
            batch_ids[label] = batch.id
        await db.commit()
        return batch_ids


@pytest.mark.asyncio
async def test_read_scope_for_owner_admin_and_stranger(
    db_session, clean_business_tables
):
    batch_ids = await seed_two_batches()
    async with TestSessionLocal() as db:
        item_id = await db.scalar(
            select(ImportBatchItem.id).where(
                ImportBatchItem.batch_id == batch_ids["theirs"]
            )
        )

    async with client_as(db_session, owner) as client:
        listed = await client.get("/api/v1/imports/batches")
        assert listed.status_code == 200
        assert {row["batch_id"] for row in listed.json()["items"]} == {
            str(batch_ids["mine"])
        }
        assert (
            await client.get(f"/api/v1/imports/batches/{batch_ids['mine']}")
        ).status_code == 200
        # A foreign batch is reported as missing rather than leaking its existence.
        assert (
            await client.get(f"/api/v1/imports/batches/{batch_ids['theirs']}")
        ).status_code == 404
        assert (
            await client.post(f"/api/v1/imports/batches/{batch_ids['theirs']}/start")
        ).status_code == 403
        assert (
            await client.post(f"/api/v1/imports/batches/{batch_ids['theirs']}/resume")
        ).status_code == 403
        assert (
            await client.post(
                f"/api/v1/imports/batches/{batch_ids['theirs']}/cancel-execution"
            )
        ).status_code == 403
        assert (
            await client.post(f"/api/v1/imports/batch-items/{item_id}/retry")
        ).status_code == 403

    async with client_as(db_session, administrator) as client:
        listed = await client.get("/api/v1/imports/batches")
        assert {row["batch_id"] for row in listed.json()["items"]} == {
            str(batch_ids["mine"]),
            str(batch_ids["theirs"]),
        }
        assert (
            await client.get(f"/api/v1/imports/batches/{batch_ids['theirs']}")
        ).status_code == 200
        started = await client.post(
            f"/api/v1/imports/batches/{batch_ids['theirs']}/start"
        )
        assert started.status_code == 202, started.text
        assert started.json()["execution_status"] == "running"
        resumed = await client.post(
            f"/api/v1/imports/batches/{batch_ids['theirs']}/resume"
        )
        assert resumed.status_code == 202
        retried = await client.post(f"/api/v1/imports/batch-items/{item_id}/retry")
        assert retried.status_code == 202, retried.text
        cancelled = await client.post(
            f"/api/v1/imports/batches/{batch_ids['theirs']}/cancel-execution"
        )
        assert cancelled.status_code == 200
        assert cancelled.json()["execution_status"] == "cancelled"

    async with client_as(db_session, stranger) as client:
        assert (
            await client.get(f"/api/v1/imports/batches/{batch_ids['mine']}")
        ).status_code == 404


@pytest.mark.asyncio
async def test_legacy_batch_without_manifest_still_reads_and_controls(
    db_session, clean_business_tables
):
    """F: batches created before the manifest migration stay readable and usable."""
    async with TestSessionLocal() as db:
        batch = ImportBatch(
            created_by=USER_ID,
            source="zjw",
            input_payload={},
            discovery_status=ImportBatchDiscoveryStatus.completed,
        )
        paper = Paper(paper_title="legacy", subject="math", source_provider="zjw")
        db.add_all([batch, paper])
        await db.flush()
        db.add(
            ImportJob(
                batch_id=batch.id,
                paper_id=paper.id,
                job_type=ImportJobType.initial_import,
                status=ImportJobStatus.succeeded,
            )
        )
        await db.commit()
        batch_id = batch.id

    async with client_as(db_session, owner) as client:
        response = await client.get(f"/api/v1/imports/batches/{batch_id}")
        assert response.status_code == 200
        body = response.json()
        assert body["items"] == []
        assert body["counts"] == {"awaiting_review": 1}
        assert body["execution_status"] == "idle"
        listed = await client.get("/api/v1/imports/batches")
        assert listed.status_code == 200
        assert str(batch_id) in {row["batch_id"] for row in listed.json()["items"]}
