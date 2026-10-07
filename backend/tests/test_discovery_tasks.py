"""模块职责：后端自动化测试（backend/tests/test_discovery_tasks.py）。"""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import httpx
import pytest
import pytest_asyncio
from sqlalchemy import func, select

from app.models import (
    AuditEvent,
    ImportBatch,
    ImportBatchDiscoveryStatus,
    ImportJob,
    ImportBatchItem,
    ImportBatchItemStatus,
    Paper,
)
from app.models.model_purpose_control import ModelPurposeControl
from app.services.imports import submission
from app.services.zjw.collector import FetchedHtml
from app.tasks.discovery_tasks import (
    claim_discovery_batch,
    reconcile_discovery_batches,
    run_zjw_discovery_worker,
)
from app.tasks.celery_app import celery_app
from tests.conftest import TestSessionLocal


USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000031")
LIST_1 = "https://zujuan.xkw.com/gzsx/shijuan/?worker=1"
LIST_2 = "https://zujuan.xkw.com/gzsx/shijuan/?worker=2"
DETAIL_1 = "https://zujuan.xkw.com/gzsx/shijuan/960001p1.html"
DETAIL_2 = "https://zujuan.xkw.com/gzsx/shijuan/960002p1.html"


@pytest.fixture(autouse=True)
def _capture_dispatch(monkeypatch):
    """Intercept the recognition task and prove discovery never dispatches it."""

    dispatched: list[str] = []
    from app.tasks import parse_tasks as task_module

    monkeypatch.setattr(
        task_module.dispatch_import_job,
        "delay",
        lambda job_id: dispatched.append(job_id),
    )
    return dispatched

@pytest_asyncio.fixture(autouse=True)
async def _active_discovery_models(active_embedding_binding, monkeypatch):
    monkeypatch.setattr(submission, "require_active_split_model", AsyncMock())
    async with TestSessionLocal() as session:
        session.add(ModelPurposeControl(
            purpose="question_embedding", mode="managed",
            active_binding_id=active_embedding_binding,
        ))
        await session.commit()


def test_celery_app_includes_discovery_task_module():
    """校验 Celery 配置注册了发现任务模块、重投策略与两个定时任务。"""
    assert "app.tasks.discovery_tasks" in celery_app.conf.include
    assert celery_app.conf.task_reject_on_worker_lost is True
    assert celery_app.conf.task_acks_on_failure_or_timeout is False
    assert "reconcile-zjw-discovery-batches" in celery_app.conf.beat_schedule
    assert "reconcile-import-jobs" in celery_app.conf.beat_schedule


class RecordingDispatcher:
    """记录被派发的批次 ID 并固定返回 recovered 的假派发器。"""
    def __init__(self):
        self.calls = []

    async def dispatch(self, batch_id):
        """记录批次 ID 并返回 recovered，模拟派发成功。"""
        self.calls.append(batch_id)
        return "recovered"


@pytest.mark.asyncio
async def test_only_one_duplicate_worker_claims_pending_batch(setup_database):
    """校验并发认领同一批次时只有一个 worker 成功。"""
    batch_id = await _create_batch([LIST_1])
    first, second = await asyncio.gather(
        claim_discovery_batch(batch_id, TestSessionLocal),
        claim_discovery_batch(batch_id, TestSessionLocal),
    )
    assert sorted(value is not None for value in (first, second)) == [False, True]


@pytest.mark.asyncio
async def test_reconciler_recovers_expired_running_and_stale_token_cannot_finish(setup_database):
    """校验对账器恢复超时的 running 批次，且过期令牌无法结束批次。"""
    batch_id = await _create_batch([LIST_1])
    first = await claim_discovery_batch(batch_id, TestSessionLocal)
    assert first is not None
    async with TestSessionLocal() as session:
        batch = await session.get(ImportBatch, batch_id)
        batch.discovery_lease_expires_at = datetime.now(timezone.utc) - timedelta(seconds=1)
        await session.commit()
    dispatcher = RecordingDispatcher()
    await reconcile_discovery_batches(session_factory=TestSessionLocal, dispatcher=dispatcher)
    assert batch_id in dispatcher.calls
    second = await claim_discovery_batch(batch_id, TestSessionLocal)
    assert second is not None
    assert second.run_token != first.run_token
    from app.tasks import discovery_tasks as task_module

    updated = await task_module._mark_terminal(
        batch_id,
        ImportBatchDiscoveryStatus.completed,
        None,
        TestSessionLocal,
        run_token=first.run_token,
        checkpoint=None,
    )
    assert updated is False
    async with TestSessionLocal() as session:
        batch = await session.get(ImportBatch, batch_id)
        audit = await session.scalar(
            select(AuditEvent).where(
                AuditEvent.entity_id == batch_id,
                AuditEvent.action == "import.zjw_dispatch_recovered",
            )
        )
    assert batch.discovery_run_token == second.run_token
    assert batch.discovery_status is ImportBatchDiscoveryStatus.running
    assert audit is not None


def _page(detail: str | None = None, next_url: str | None = None) -> str:
    detail_link = f'<a href="{detail}">任务试卷</a>' if detail else ""
    next_link = f'<a rel="next" href="{next_url}">下一页</a>' if next_url else ""
    return f"<html><body>{detail_link}{next_link}</body></html>"


class FakeFetcher:
    """按 URL 返回预置 HTML 或抛出预置异常的假抓取器。"""
    def __init__(self, pages):
        self.pages = pages
        self.calls: list[str] = []

    async def __call__(self, url: str) -> FetchedHtml:
        self.calls.append(url)
        value = self.pages[url]
        if isinstance(value, Exception):
            raise value
        return FetchedHtml(url=url, html=value, status_code=200, headers={})


async def _create_batch(
    urls,
    *,
    subject=" math ",
    max_pages: int | None = 2,
    max_new_papers: int | None = 3,
) -> uuid.UUID:
    async with TestSessionLocal() as session:
        batch = ImportBatch(
            created_by=USER_ID,
            source="zjw",
            input_payload={
                "urls": urls,
                "subject": subject,
                "auto_paginate": True,
                "limits": {
                    "max_pages": max_pages,
                    "max_new_papers": max_new_papers,
                },
                "source_request_policy": {"min_seconds": 10, "max_seconds": 20},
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
    """校验 worker 逐页持久化进度，并在下次抓取前响应取消。"""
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
    assert jobs == []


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
    """校验 HTTP 状态码被映射为批次暂停与限流原因。"""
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
    """校验两次独立列表抓取之间按策略休眠。"""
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
async def test_worker_default_wait_uses_frozen_batch_policy(
    setup_database,
    monkeypatch,
):
    """校验默认等待时长取自批次上冻结的策略区间。"""
    from app.tasks import discovery_tasks as task_module

    batch_id = await _create_batch([LIST_1, LIST_2])
    fetcher = FakeFetcher({LIST_1: _page(DETAIL_1), LIST_2: _page(DETAIL_2)})
    sleeps: list[float] = []
    bounds: list[tuple[float, float]] = []

    def frozen_uniform(lower: float, upper: float) -> float:
        bounds.append((lower, upper))
        return 13.0

    monkeypatch.setattr(task_module.random, "uniform", frozen_uniform)
    await run_zjw_discovery_worker(
        batch_id,
        fetch=fetcher,
        session_factory=TestSessionLocal,
        sleeper=lambda seconds: sleeps.append(seconds),
    )

    assert bounds == [(10.0, 20.0)]
    assert sleeps == [13.0]


@pytest.mark.asyncio
async def test_paused_worker_resume_is_idempotent_and_uses_normalized_subject(setup_database):
    """校验暂停后恢复可重复执行，并按归一化学科创建任务。"""
    detail_1 = "https://zujuan.xkw.com/gzsx/shijuan/97000p1.html"
    detail_2 = "https://zujuan.xkw.com/gzsx/shijuan/97000p2.html"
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
    async with TestSessionLocal() as session:
        batch = await session.get(ImportBatch, batch_id)
        batch.discovery_status = ImportBatchDiscoveryStatus.pending
        await session.commit()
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
                select(ImportBatchItem).where(ImportBatchItem.batch_id == batch_id).order_by(ImportBatchItem.source_order)
            )
        ).all()
        papers = (
            await session.scalars(
                select(Paper).where(Paper.id.in_([job.paper_id for job in jobs]))
            )
        ).all()
        assert await session.scalar(select(func.count(ImportJob.id))) == 0
    assert batch is not None
    assert batch.discovery_status is ImportBatchDiscoveryStatus.completed
    assert batch.discovered_count == 2
    assert len(jobs) == 2
    assert {job.status for job in jobs} == {ImportBatchItemStatus.discovered}
    assert {paper.subject for paper in papers} == {"math"}


@pytest.mark.asyncio
async def test_unlimited_batch_follows_third_page_and_creates_fourth_paper(
    setup_database, _capture_dispatch,
):
    """校验不限页数时跟随第三页并创建第四个论文任务。"""
    urls = [f"https://zujuan.xkw.com/gzsx/shijuan/?worker={index}" for index in range(1, 5)]
    details = [f"https://zujuan.xkw.com/gzsx/shijuan/99000p{index}.html" for index in range(1, 5)]
    batch_id = await _create_batch([urls[0]], max_pages=None, max_new_papers=None)
    fetcher = FakeFetcher({
        url: _page(details[index], urls[index + 1] if index + 1 < len(urls) else None)
        for index, url in enumerate(urls)
    })

    await run_zjw_discovery_worker(
        batch_id, fetch=fetcher, session_factory=TestSessionLocal,
        sleeper=lambda _: None, random_wait=lambda: 0,
    )

    async with TestSessionLocal() as session:
        batch = await session.get(ImportBatch, batch_id)
        jobs = (await session.scalars(select(ImportBatchItem).where(ImportBatchItem.batch_id == batch_id))).all()
        assert await session.scalar(select(func.count(ImportJob.id))) == 0
    assert batch.discovery_status is ImportBatchDiscoveryStatus.completed
    assert batch.pages_scanned == 4
    assert batch.created_count == 4
    assert fetcher.calls == urls
    assert len(jobs) == 4
    assert _capture_dispatch == []

@pytest.mark.asyncio
async def test_historical_page_budget_stops_before_third_list_page(setup_database):
    """校验历史页数预算耗尽时在第三页前暂停。"""
    urls = [f"https://zujuan.xkw.com/gzsx/shijuan/?page={index}" for index in range(1, 4)]
    batch_id = await _create_batch([urls[0]], max_pages=2, max_new_papers=3)
    fetcher = FakeFetcher({
        urls[0]: _page("https://zujuan.xkw.com/gzsx/shijuan/91000p1.html", urls[1]),
        urls[1]: _page("https://zujuan.xkw.com/gzsx/shijuan/91000p2.html", urls[2]),
        urls[2]: _page(),
    })

    await run_zjw_discovery_worker(
        batch_id, fetch=fetcher, session_factory=TestSessionLocal,
        sleeper=lambda _: None, random_wait=lambda: 0,
    )

    async with TestSessionLocal() as session:
        batch = await session.get(ImportBatch, batch_id)
    assert batch.discovery_status is ImportBatchDiscoveryStatus.paused
    assert batch.error_summary["reason"] == "page_limit_reached"
    assert batch.pages_scanned == 2
    assert fetcher.calls == urls[:2]


@pytest.mark.asyncio
async def test_worker_caps_new_papers_without_creating_or_dispatching_jobs(
    setup_database,
    _capture_dispatch,
):
    # Historical budget still limits papers, but never starts recognition.
    detail_a = "https://zujuan.xkw.com/gzsx/shijuan/98000p1.html"
    detail_b = "https://zujuan.xkw.com/gzsx/shijuan/98000p2.html"
    detail_c = "https://zujuan.xkw.com/gzsx/shijuan/98000p3.html"
    batch_id = await _create_batch([LIST_1], max_new_papers=2)
    page_html = (
        "<html><body>"
        f'<a href="{detail_a}">甲</a>'
        f'<a href="{detail_b}">乙</a>'
        f'<a href="{detail_c}">丙</a>'
        f'<a rel="next" href="{LIST_2}">下一页</a>'
        "</body></html>"
    )
    fetcher = FakeFetcher({LIST_1: page_html, LIST_2: _page(DETAIL_2)})

    await run_zjw_discovery_worker(
        batch_id,
        fetch=fetcher,
        session_factory=TestSessionLocal,
        sleeper=lambda _: None,
        random_wait=lambda: 0,
    )

    async with TestSessionLocal() as session:
        batch = await session.get(ImportBatch, batch_id)
        created_jobs = (
            await session.scalars(
                select(ImportBatchItem).where(
                    ImportBatchItem.batch_id == batch_id,
                    ImportBatchItem.status == ImportBatchItemStatus.discovered,
                )
            )
        ).all()
        assert await session.scalar(select(func.count(ImportJob.id))) == 0
    assert batch is not None
    assert batch.discovery_status is ImportBatchDiscoveryStatus.paused
    assert batch.error_summary["reason"] == "new_paper_limit_reached"
    assert batch.created_count == 2
    # 达到上限即停止，不抓取第二页。
    assert fetcher.calls == [LIST_1]
    assert len(created_jobs) == 2
    assert _capture_dispatch == []


@pytest.mark.asyncio
async def test_worker_does_not_dispatch_when_batch_fails(
    setup_database,
    _capture_dispatch,
):
    """校验批次失败时不派发任何任务。"""
    batch_id = await _create_batch([LIST_1])

    await run_zjw_discovery_worker(
        batch_id,
        fetch=FakeFetcher({LIST_1: RuntimeError("boom")}),
        session_factory=TestSessionLocal,
        sleeper=lambda _: None,
    )

    assert _capture_dispatch == []


@pytest.mark.asyncio
async def test_unexpected_worker_exception_marks_failed_and_audits(setup_database):
    """校验 worker 抛异常时把批次标记失败并写一条审计。"""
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


@pytest.mark.asyncio
async def test_completed_manifest_waits_for_start_or_finishes_if_all_duplicates(_capture_dispatch):
    from app.models import ImportBatchExecutionStatus
    first = await _create_batch([DETAIL_1])
    second = await _create_batch([DETAIL_1])
    for batch_id in (first, second):
        await run_zjw_discovery_worker(batch_id, fetch=FakeFetcher({}), session_factory=TestSessionLocal)
    async with TestSessionLocal() as db:
        first_batch = await db.get(ImportBatch, first)
        second_batch = await db.get(ImportBatch, second)
        assert first_batch.discovery_status == ImportBatchDiscoveryStatus.completed
        assert first_batch.execution_status == ImportBatchExecutionStatus.idle
        assert second_batch.execution_status == ImportBatchExecutionStatus.completed
        assert second_batch.completed_at is not None
        assert await db.scalar(select(func.count(ImportJob.id))) == 0
    assert _capture_dispatch == []
