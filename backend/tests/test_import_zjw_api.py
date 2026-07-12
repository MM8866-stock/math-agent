import asyncio
import uuid

import pytest
from sqlalchemy import func, select

from app.api.dependencies import UserRole
from app.models import (
    AuditEvent,
    ImportBatch,
    ImportBatchDiscoveryStatus,
    ImportJob,
    ImportJobStatus,
    Paper,
    ProcessingArtifact,
)
from app.services.zjw.collector import FetchedHtml, get_zjw_html_fetcher
from app.utils.security import create_jwt_token


USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000021")
OTHER_USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000022")
ADMIN_ID = uuid.UUID("00000000-0000-0000-0000-000000000023")
DETAIL_1 = "https://zujuan.xkw.com/gzsx/shijuan/910001p1.html"
DETAIL_2 = "https://zujuan.xkw.com/gzsx/shijuan/910002p1.html"
LIST_URL = "https://zujuan.xkw.com/gzsx/shijuan/?type=api-test"


def _headers(user_id: uuid.UUID, role: UserRole = UserRole.user) -> dict[str, str]:
    token = create_jwt_token(str(user_id), role.value)
    return {"Authorization": f"Bearer {token}"}


class FakeFetcher:
    def __init__(self, pages: dict[str, str] | None = None):
        self.pages = pages or {}

    async def __call__(self, url: str) -> FetchedHtml:
        return FetchedHtml(url=url, html=self.pages[url], status_code=200, headers={})


def _override_fetcher(fetcher: FakeFetcher) -> None:
    from app.main import app

    app.dependency_overrides[get_zjw_html_fetcher] = lambda: fetcher


@pytest.mark.asyncio
@pytest.mark.parametrize("role", [UserRole.user, UserRole.admin])
async def test_post_zjw_batch_accepts_users_preserves_raw_payload_and_returns_202(
    unauthenticated_client,
    db_session,
    role,
):
    suffix = "1" if role is UserRole.user else "3"
    detail_1 = f"https://zujuan.xkw.com/gzsx/shijuan/91{suffix}001p1.html"
    detail_2 = f"https://zujuan.xkw.com/gzsx/shijuan/91{suffix}002p1.html"
    list_url = f"{LIST_URL}-{role.value}"
    html = f"""
    <html><body>
      <a href="{detail_1}">API 第一套试卷</a>
      <a href="{detail_2}">API 第二套试卷</a>
    </body></html>
    """
    _override_fetcher(FakeFetcher({list_url: html}))
    actor = ADMIN_ID if role is UserRole.admin else USER_ID
    raw_urls = f"  {detail_1}#top  \n{list_url}\n{detail_1}"

    response = await unauthenticated_client.post(
        "/api/v1/imports/zjw-batches",
        headers=_headers(actor, role),
        json={"urls": raw_urls},
    )

    assert response.status_code == 202
    payload = response.json()
    assert payload["status"] == "completed"
    assert payload["scanned_pages"] == 1
    assert payload["discovered"] == 2
    assert payload["new"] == 2
    assert payload["skipped"] == 0
    assert payload["polling_url"] == f"/api/v1/imports/batches/{payload['batch_id']}"

    batch = await db_session.get(ImportBatch, payload["batch_id"])
    assert batch is not None
    assert batch.created_by == actor
    assert batch.input_payload == {
        "urls": raw_urls,
        "subject": "math",
        "auto_paginate": True,
    }
    papers = (
        await db_session.scalars(
            select(Paper).where(
                Paper.source_external_id.in_([f"91{suffix}001", f"91{suffix}002"])
            )
        )
    ).all()
    assert {paper.subject for paper in papers} == {"math"}
    assert {paper.source_provider for paper in papers} == {"zjw"}
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(ProcessingArtifact)
            .join(ImportJob, ImportJob.id == ProcessingArtifact.import_job_id)
            .where(ImportJob.batch_id == batch.id)
        )
        == 0
    )


@pytest.mark.asyncio
async def test_existing_external_or_canonical_paper_creates_skipped_job_without_mutation(
    unauthenticated_client,
    db_session,
):
    existing = Paper(
        paper_title="既有试卷标题",
        source_provider="zjw",
        source_external_id="920001",
        source_url="https://zujuan.xkw.com/gzsx/shijuan/920001p1.html",
        canonical_url="https://zujuan.xkw.com/gzsx/shijuan/920001p1.html",
        source_title="既有来源标题",
        subject="physics",
    )
    db_session.add(existing)
    await db_session.commit()

    response = await unauthenticated_client.post(
        "/api/v1/imports/zjw-batches",
        headers=_headers(USER_ID),
        json={
            "urls": [
                "https://zujuan.xkw.com/gzsx/shijuan/920001p9.html",
                "https://zujuan.xkw.com/gzsx/shijuan/920001p1.html?utm_source=again",
            ],
            "subject": "math",
            "auto_paginate": False,
        },
    )

    assert response.status_code == 202
    payload = response.json()
    assert payload["discovered"] == 2
    assert payload["new"] == 0
    assert payload["skipped"] == 2
    jobs = (
        await db_session.scalars(
            select(ImportJob).where(ImportJob.batch_id == uuid.UUID(payload["batch_id"]))
        )
    ).all()
    assert len(jobs) == 2
    assert {job.status for job in jobs} == {ImportJobStatus.skipped_duplicate}
    assert {job.paper_id for job in jobs} == {existing.id}
    await db_session.refresh(existing)
    assert existing.paper_title == "既有试卷标题"
    assert existing.subject == "physics"
    assert all(job.stage_outputs["duplicate_of_paper_id"] == str(existing.id) for job in jobs)


@pytest.mark.asyncio
async def test_batch_audits_creation_pause_and_duplicate_skip(
    unauthenticated_client,
    db_session,
):
    existing = Paper(
        paper_title="审计重复试卷",
        source_provider="zjw",
        source_external_id="930001",
        source_url="https://zujuan.xkw.com/gzsx/shijuan/930001p1.html",
        canonical_url="https://zujuan.xkw.com/gzsx/shijuan/930001p1.html",
        subject="math",
    )
    db_session.add(existing)
    await db_session.commit()
    restricted_list = "https://zujuan.xkw.com/gzsx/shijuan/?type=restricted-audit"
    _override_fetcher(
        FakeFetcher({restricted_list: "<html><body>请输入验证码后继续访问</body></html>"})
    )

    response = await unauthenticated_client.post(
        "/api/v1/imports/zjw-batches",
        headers=_headers(USER_ID),
        json={
            "urls": [
                "https://zujuan.xkw.com/gzsx/shijuan/930001p1.html",
                restricted_list,
            ]
        },
    )

    assert response.json()["status"] == "paused"
    batch_id = uuid.UUID(response.json()["batch_id"])
    actions = set(
        await db_session.scalars(
            select(AuditEvent.action).where(AuditEvent.entity_id == batch_id)
        )
    )
    assert {
        "import.zjw_batch_created",
        "import.zjw_discovery_paused",
        "import.duplicate_skipped",
    } <= actions


@pytest.mark.asyncio
async def test_get_batch_and_cancel_enforce_owner_or_admin(
    unauthenticated_client,
    db_session,
):
    batch = ImportBatch(
        created_by=USER_ID,
        source="zjw",
        input_payload={"urls": [DETAIL_1], "subject": "math", "auto_paginate": True},
        discovery_status=ImportBatchDiscoveryStatus.running,
    )
    db_session.add(batch)
    await db_session.commit()
    batch_id = batch.id

    owner_get = await unauthenticated_client.get(
        f"/api/v1/imports/batches/{batch_id}", headers=_headers(USER_ID)
    )
    other_get = await unauthenticated_client.get(
        f"/api/v1/imports/batches/{batch_id}", headers=_headers(OTHER_USER_ID)
    )
    other_cancel = await unauthenticated_client.post(
        f"/api/v1/imports/batches/{batch_id}/cancel-discovery",
        headers=_headers(OTHER_USER_ID),
    )
    admin_cancel = await unauthenticated_client.post(
        f"/api/v1/imports/batches/{batch_id}/cancel-discovery",
        headers=_headers(ADMIN_ID, UserRole.admin),
    )

    assert owner_get.status_code == 200
    assert other_get.status_code == 404
    assert other_cancel.status_code == 403
    assert admin_cancel.status_code == 200
    stored = await db_session.get(ImportBatch, batch_id)
    assert stored is not None
    assert stored.cancel_requested is True


@pytest.mark.asyncio
async def test_concurrent_same_url_submissions_create_one_paper_and_one_skip(
    setup_database,
):
    from httpx import ASGITransport, AsyncClient

    from app.database import get_async_session
    from app.main import app
    from tests.conftest import TestSessionLocal

    concurrent_url = "https://zujuan.xkw.com/gzsx/shijuan/940001p1.html"

    async def independent_session():
        async with TestSessionLocal() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    app.dependency_overrides[get_async_session] = independent_session
    app.dependency_overrides[get_zjw_html_fetcher] = lambda: FakeFetcher()
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            responses = await asyncio.gather(
                client.post(
                    "/api/v1/imports/zjw-batches",
                    headers=_headers(USER_ID),
                    json={"urls": [concurrent_url]},
                ),
                client.post(
                    "/api/v1/imports/zjw-batches",
                    headers=_headers(OTHER_USER_ID),
                    json={"urls": [concurrent_url]},
                ),
            )
    finally:
        app.dependency_overrides.clear()

    assert [response.status_code for response in responses] == [202, 202]
    assert sorted((response.json()["new"], response.json()["skipped"]) for response in responses) == [
        (0, 1),
        (1, 0),
    ]
    async with TestSessionLocal() as session:
        papers = (
            await session.scalars(
                select(Paper).where(Paper.source_external_id == "940001")
            )
        ).all()
        jobs = (
            await session.scalars(
                select(ImportJob).where(ImportJob.source_url == concurrent_url)
            )
        ).all()
    assert len(papers) == 1
    assert {job.status for job in jobs} == {
        ImportJobStatus.queued,
        ImportJobStatus.skipped_duplicate,
    }
