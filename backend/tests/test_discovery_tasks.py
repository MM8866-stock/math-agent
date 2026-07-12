import asyncio
import uuid

import httpx
import pytest
from sqlalchemy import func, select

from app.models import (
    AuditEvent,
    ImportBatch,
    ImportBatchDiscoveryStatus,
    ImportJob,
    ImportJobStatus,
    Paper,
)
from app.services.zjw.collector import FetchedHtml
from app.tasks.discovery_tasks import run_zjw_discovery_worker
from app.tasks.celery_app import celery_app
from tests.conftest import TestSessionLocal


USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000031")
LIST_1 = "https://zujuan.xkw.com/gzsx/shijuan/?worker=1"
LIST_2 = "https://zujuan.xkw.com/gzsx/shijuan/?worker=2"
DETAIL_1 = "https://zujuan.xkw.com/gzsx/shijuan/960001p1.html"
DETAIL_2 = "https://zujuan.xkw.com/gzsx/shijuan/960002p1.html"


def test_celery_app_includes_discovery_task_module():
    assert "app.tasks.discovery_tasks" in celery_app.conf.include


def _page(detail: str | None = None, next_url: str | None = None) -> str:
    detail_link = f'<a href="{detail}">任务试卷</a>' if detail else ""
    next_link = f'<a rel="next" href="{next_url}">下一页</a>' if next_url else ""
    return f"<html><body>{detail_link}{next_link}</body></html>"


class FakeFetcher:
    def __init__(self, pages):
        self.pages = pages
        self.calls: list[str] = []

    async def __call__(self, url: str) -> FetchedHtml:
        self.calls.append(url)
        value = self.pages[url]
        if isinstance(value, Exception):
            raise value
        return FetchedHtml(url=url, html=value, status_code=200, headers={})


async def _create_batch(urls, *, subject=" math ") -> uuid.UUID:
    async with TestSessionLocal() as session:
        batch = ImportBatch(
            created_by=USER_ID,
            source="zjw",
            input_payload={
                "urls": urls,
                "subject": subject,
                "auto_paginate": True,
            },
            discovery_status=ImportBatchDiscoveryStatus.pending,
        )
        session.add(batch)
        await session.commit()
        return batch.id


@pytest.mark.asyncio
async def test_worker_persists_page_progress_then_observes_cancel_before_next_fetch(
    setup_database,
):
    batch_id = await _create_batch([LIST_1])
    fetcher = FakeFetcher(
        {LIST_1: _page(DETAIL_1, LIST_2), LIST_2: _page(DETAIL_2)}
    )
    sleeping = asyncio.Event()
    release = asyncio.Event()

    async def sleeper(_: float) -> None:
        sleeping.set()
        await release.wait()

    worker = asyncio.create_task(
        run_zjw_discovery_worker(
            batch_id,
            fetch=fetcher,
            session_factory=TestSessionLocal,
            sleeper=sleeper,
            random_wait=lambda: 5,
        )
    )
    await asyncio.wait_for(sleeping.wait(), timeout=2)

    async with TestSessionLocal() as session:
        progress = await session.get(ImportBatch, batch_id)
        assert progress is not None
        assert progress.discovery_status is ImportBatchDiscoveryStatus.running
        assert progress.pages_scanned == 1
        assert progress.discovered_count == 1
        progress.cancel_requested = True
        await session.commit()

    release.set()
    await worker

    async with TestSessionLocal() as session:
        final = await session.get(ImportBatch, batch_id)
        jobs = (
            await session.scalars(select(ImportJob).where(ImportJob.batch_id == batch_id))
        ).all()
    assert final is not None
    assert final.discovery_status is ImportBatchDiscoveryStatus.cancelled
    assert final.pages_scanned == 1
    assert fetcher.calls == [LIST_1]
    assert len(jobs) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("status_code", "reason"),
    [(401, "login_required"), (403, "access_restricted"), (429, "rate_limited")],
)
async def test_worker_maps_http_status_to_paused_restriction(
    setup_database,
    status_code,
    reason,
):
    batch_id = await _create_batch([LIST_1])
    request = httpx.Request("GET", LIST_1)
    response = httpx.Response(status_code, request=request)
    error = httpx.HTTPStatusError("blocked", request=request, response=response)

    await run_zjw_discovery_worker(
        batch_id,
        fetch=FakeFetcher({LIST_1: error}),
        session_factory=TestSessionLocal,
        sleeper=lambda _: None,
    )

    async with TestSessionLocal() as session:
        batch = await session.get(ImportBatch, batch_id)
    assert batch is not None
    assert batch.discovery_status is ImportBatchDiscoveryStatus.paused
    assert batch.restricted_count == 1
    assert batch.error_summary["reason"] == reason


@pytest.mark.asyncio
async def test_worker_sleeps_before_second_independent_list_entry(setup_database):
    batch_id = await _create_batch([LIST_1, LIST_2])
    fetcher = FakeFetcher({LIST_1: _page(DETAIL_1), LIST_2: _page(DETAIL_2)})
    sleeps: list[float] = []

    await run_zjw_discovery_worker(
        batch_id,
        fetch=fetcher,
        session_factory=TestSessionLocal,
        sleeper=lambda seconds: sleeps.append(seconds),
        random_wait=lambda: 8,
    )

    assert fetcher.calls == [LIST_1, LIST_2]
    assert sleeps == [8]


@pytest.mark.asyncio
async def test_paused_worker_resume_is_idempotent_and_uses_normalized_subject(setup_database):
    detail_1 = "https://zujuan.xkw.com/gzsx/shijuan/970001p1.html"
    detail_2 = "https://zujuan.xkw.com/gzsx/shijuan/970002p1.html"
    batch_id = await _create_batch([LIST_1])
    request = httpx.Request("GET", LIST_2)
    blocked = httpx.HTTPStatusError(
        "limited",
        request=request,
        response=httpx.Response(429, request=request),
    )
    first_fetcher = FakeFetcher(
        {LIST_1: _page(detail_1, LIST_2), LIST_2: blocked}
    )
    await run_zjw_discovery_worker(
        batch_id,
        fetch=first_fetcher,
        session_factory=TestSessionLocal,
        sleeper=lambda _: None,
        random_wait=lambda: 0,
    )
    await run_zjw_discovery_worker(
        batch_id,
        fetch=FakeFetcher({LIST_2: _page(detail_2)}),
        session_factory=TestSessionLocal,
        sleeper=lambda _: None,
        random_wait=lambda: 0,
    )

    async with TestSessionLocal() as session:
        batch = await session.get(ImportBatch, batch_id)
        jobs = (
            await session.scalars(
                select(ImportJob).where(ImportJob.batch_id == batch_id).order_by(ImportJob.source_url)
            )
        ).all()
        papers = (
            await session.scalars(
                select(Paper).where(Paper.id.in_([job.paper_id for job in jobs]))
            )
        ).all()
    assert batch is not None
    assert batch.discovery_status is ImportBatchDiscoveryStatus.completed
    assert batch.discovered_count == 2
    assert len(jobs) == 2
    assert {job.status for job in jobs} == {ImportJobStatus.queued}
    assert {paper.subject for paper in papers} == {"math"}


@pytest.mark.asyncio
async def test_unexpected_worker_exception_marks_failed_and_audits(setup_database):
    batch_id = await _create_batch([LIST_1])

    await run_zjw_discovery_worker(
        batch_id,
        fetch=FakeFetcher({LIST_1: RuntimeError("boom")}),
        session_factory=TestSessionLocal,
        sleeper=lambda _: None,
    )

    async with TestSessionLocal() as session:
        batch = await session.get(ImportBatch, batch_id)
        audit_count = await session.scalar(
            select(func.count())
            .select_from(AuditEvent)
            .where(
                AuditEvent.entity_id == batch_id,
                AuditEvent.action == "import.zjw_discovery_failed",
            )
        )
    assert batch is not None
    assert batch.discovery_status is ImportBatchDiscoveryStatus.failed
    assert batch.error_summary["reason"] == "worker_exception"
    assert audit_count == 1
