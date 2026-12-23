"""模块职责：后端自动化测试（backend/tests/test_discovery_tasks.py）。"""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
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

    ImportJobStatus,
    ImportJobType,
    Paper,
)
from app.models.model_purpose_control import ModelPurposeControl
from app.services.zjw import source_gate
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
async def _active_discovery_models(active_embedding_binding):
    # 切题模型可用性由 freeze_execution_config → _freeze_binding("question_split")
    # 在冻结执行配置时校验（见 e0ef9259），此处无需再打补丁。
    async with TestSessionLocal() as session:
        control = await session.get(ModelPurposeControl, "question_embedding")
        control.mode = "managed"
        control.active_binding_id = active_embedding_binding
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
    return f"<html><body><section class=\"exam-box\">{detail_link}{next_link}</section></body></html>"


class FakeFetcher:
    """按 URL 返回预置 HTML 或抛出预置异常的假抓取器。"""
    def __init__(self, pages):
        self.pages = pages
        self.calls: list[str] = []

    async def __call__(self, url: str) -> FetchedHtml:
        # 真实抓取器在发送 HTTP 时才申请名额，worker 只设置页面策略。
        async with source_gate.request_slot("page"):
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
        # 批次必须自带冻结向量配置：advance_batch 只读 input_payload，不再现算
        # （见 e0ef9259 对 app/services/imports/batch_execution.py:107-111 的改动）。
        from app.services.imports.embedding_snapshot import (
            freeze_embedding_binding_snapshot,
        )

        embedding_snapshot = await freeze_embedding_binding_snapshot(session)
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
                "embedding_binding_snapshot": embedding_snapshot,
                "source_request_policy": {"min_seconds": 10, "max_seconds": 20},
            },
            discovery_status=ImportBatchDiscoveryStatus.pending,
        )
        session.add(batch)
        await session.commit()
        return batch.id


@pytest.mark.asyncio
async def test_worker_persists_page_progress_then_observes_cancel_before_next_fetch(
    setup_database, monkeypatch,
):
    """校验 worker 逐页持久化进度，并在下次抓取前响应取消。"""
    batch_id = await _create_batch([LIST_1])
    fetcher = FakeFetcher(
        {LIST_1: _page(DETAIL_1, LIST_2), LIST_2: _page(DETAIL_2)}
    )
    sleeping = asyncio.Event()
    release = asyncio.Event()
    monkeypatch.setattr(source_gate, "monotonic", lambda: 1003 if release.is_set() else 1000)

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
async def test_shared_pause_requeues_next_list_page_without_losing_progress(setup_database):
    batch_id = await _create_batch([LIST_1])
    fetcher = FakeFetcher({LIST_1: _page(DETAIL_1, LIST_2), LIST_2: _page(DETAIL_2)})

    async def other_batch_restricted(_seconds):
        source_gate.pause()

    await run_zjw_discovery_worker(
        batch_id, fetch=fetcher, session_factory=TestSessionLocal,
        sleeper=other_batch_restricted, random_wait=lambda: 10,
    )
    async with TestSessionLocal() as session:
        batch = await session.get(ImportBatch, batch_id)
        assert batch.discovery_status == ImportBatchDiscoveryStatus.pending
        assert batch.discovery_run_token is None
        assert batch.error_summary["checkpoint"]["next_url"] == LIST_2
        assert batch.pages_scanned == 1 and batch.restricted_count == 0
    assert fetcher.calls == [LIST_1]
    assert source_gate.resume()
    await run_zjw_discovery_worker(
        batch_id, fetch=fetcher, session_factory=TestSessionLocal, random_wait=lambda: 0,
    )
    async with TestSessionLocal() as session:
        batch = await session.get(ImportBatch, batch_id)
        assert batch.discovery_status == ImportBatchDiscoveryStatus.completed
        assert batch.pages_scanned == batch.discovered_count == 2
    assert fetcher.calls == [LIST_1, LIST_2]


@pytest.mark.asyncio
async def test_worker_sleeps_before_second_independent_list_entry(setup_database, monkeypatch):
    """校验两次独立列表抓取之间按策略休眠。"""
    batch_id = await _create_batch([LIST_1, LIST_2])
    fetcher = FakeFetcher({LIST_1: _page(DETAIL_1), LIST_2: _page(DETAIL_2)})
    sleeps: list[float] = []
    monkeypatch.setattr(source_gate, "_POLL", 1)
    monkeypatch.setattr(source_gate, "_now", lambda: 1000 + sum(sleeps))

    await run_zjw_discovery_worker(
        batch_id,
        fetch=fetcher,
        session_factory=TestSessionLocal,
        sleeper=lambda seconds: sleeps.append(seconds),
        random_wait=lambda: 8,
    )

    assert fetcher.calls == [LIST_1, LIST_2]
    assert sum(sleeps) == 8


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
    monkeypatch.setattr(source_gate, "_POLL", 1)
    monkeypatch.setattr(source_gate, "_now", lambda: 1000 + sum(sleeps))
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

    assert bounds == [(10.0, 20.0), (10.0, 20.0)]
    assert sum(sleeps) == 13.0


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
    assert source_gate.paused()
    assert source_gate.resume()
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
        "<html><body><section class=\"exam-box\">"
        f'<a href="{detail_a}">甲</a>'
        f'<a href="{detail_b}">乙</a>'
        f'<a href="{detail_c}">丙</a>'
        f'<a rel="next" href="{LIST_2}">下一页</a>'
        "</section></body></html>"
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

async def _manifest_items(batch_id):
    async with TestSessionLocal() as db:
        return list(await db.scalars(
            select(ImportBatchItem).where(ImportBatchItem.batch_id == batch_id)
            .order_by(ImportBatchItem.source_order)
        ))


async def _start_recollected(batch_id, factory):
    # Discovery must never dispatch. Explicit start uses the current batch's
    # frozen recognition selection and the existing serialized executor.
    from app.api.dependencies import Identity, UserRole
    from app.services.imports.batch_execution import advance_batch, start_batch_execution
    async with TestSessionLocal() as db:
        await start_batch_execution(
            db, batch_id=batch_id, identity=Identity(user_id=USER_ID, role=UserRole.admin),
        )
    with factory() as db:
        job_id = advance_batch(db, batch_id)
        assert job_id is not None
        assert advance_batch(db, batch_id) is None
        return job_id


@pytest.mark.parametrize("subject", ["math", "english"])
def test_english_and_math_reject_missing_automatic_review_snapshot(subject):
    from app.services.imports.submission import build_zjw_stage_inputs
    from app.services.imports.zjw_discovery import DiscoveredPaper
    from app.utils.errors import BusinessError

    with pytest.raises(BusinessError):
        build_zjw_stage_inputs(
            {
                "subject": subject, "grade": "高二", "pipeline_version": "zjw-question-llm-v1",
                "recognition_mode": "vision_llm", "review_mode": "automatic",
                "source_edition": "student", "extract_binding": {"purpose": "question_extract_vision"},
            },
            paper=DiscoveredPaper(DETAIL_1, DETAIL_1, "1", "高二试卷", None),
            snapshot={}, source_request_policy=None,
        )


@pytest.mark.asyncio
async def test_english_manifest_preserves_grade_for_detail_and_list(_capture_dispatch, sync_session_factory):
    """列表发现、直接提交与随后显式启动都应沿用批次的上海英语范围。"""
    from app.api.dependencies import Identity, UserRole
    from app.services.imports.batch_execution import advance_batch, start_batch_execution
    from app.services.imports.recognition import freeze_region_selection
    from tests.test_execution_config import seed_chat

    list_url = LIST_1.replace("gzsx", "gzyy")
    first = "https://zujuan.xkw.com/gzyy/shijuan/12p960021.html"
    second = "https://zujuan.xkw.com/gzyy/shijuan/12p960022.html"
    batch_id = await _create_batch([list_url, second], subject="english")
    async with TestSessionLocal() as session:
        await seed_chat(session)
        frozen = await freeze_region_selection(
            session, "vision_llm", version="zjw-question-llm-v1",
            source_edition="student", review_mode="automatic",
        )
        batch = await session.get(ImportBatch, batch_id)
        batch.input_payload = {
            **batch.input_payload, **frozen, "grade": "高二", "region": "上海", "stage": "high_school",
        }
        await session.commit()
    fetch = FakeFetcher({list_url: _page(first)})
    await run_zjw_discovery_worker(
        batch_id, fetch=fetch, session_factory=TestSessionLocal, sleeper=lambda _: None,
    )
    entries = await _manifest_items(batch_id)
    assert {item.source_url for item in entries} == {first, second}
    assert all(item.status == ImportBatchItemStatus.discovered for item in entries), [
        (item.status, item.error_code, item.error_detail) for item in entries
    ]
    assert fetch.calls == [list_url]
    assert _capture_dispatch == []
    async with TestSessionLocal() as session:
        for item in entries:
            paper = await session.get(Paper, item.paper_id)
            assert (paper.subject, paper.stage, paper.grade, paper.region) == (
                "english", "high_school", "高二", "上海",
            )
        await start_batch_execution(
            session, batch_id=batch_id, identity=Identity(user_id=USER_ID, role=UserRole.admin),
        )
    with sync_session_factory() as db:
        first_id = advance_batch(db, batch_id)
        assert first_id is not None
        job = db.get(ImportJob, first_id)
        assert job.stage_inputs["subject"] == "english"
        assert job.stage_inputs["grade"] == "高二"
        assert job.stage_inputs["review_mode"] == "automatic"
        assert job.stage_inputs["ai_review"] == frozen["ai_review"]


@pytest.mark.asyncio
async def test_english_manifest_keeps_valid_sibling_and_blocks_conflicting_rebuild():
    from app.api.dependencies import Identity, UserRole
    from app.models import ImportBatchExecutionStatus
    from app.services.imports.batch_execution import retry_batch_item
    from app.services.imports.submission import persist_zjw_discovered_papers
    from app.services.imports.zjw_discovery import DiscoveredPaper
    from app.utils.errors import BusinessError, ErrorCode

    urls = [f"https://zujuan.xkw.com/gzyy/shijuan/12p{number}.html" for number in range(960031, 960034)]
    batch_id = await _create_batch(urls, subject="english")
    identity = Identity(user_id=USER_ID, role=UserRole.admin)
    async with TestSessionLocal() as db:
        batch = await db.get(ImportBatch, batch_id)
        batch.input_payload = {**batch.input_payload, "grade": "高一", "region": "上海"}
        batch.discovery_status = ImportBatchDiscoveryStatus.completed
        batch.execution_status = ImportBatchExecutionStatus.completed
        summary = await persist_zjw_discovered_papers(
            db, batch_id=batch_id, normalized_subject="english", identity=identity, grade="高一",
            papers=[
                DiscoveredPaper(urls[0], urls[0], "960031", "高一英语", None, source_province="北京"),
                DiscoveredPaper(urls[1], urls[1], "960032", "上海高二英语", None),
                DiscoveredPaper(urls[2], urls[2], "960033", "上海高一英语", None),
            ],
        )
        assert (summary.created_count, summary.conflict_count) == (1, 2)
        await db.commit()
    outside, other_grade, valid = await _manifest_items(batch_id)
    assert outside.error_code == "ZJW_SOURCE_REGION_CONFLICT"
    assert other_grade.error_code == "ZJW_SOURCE_GRADE_CONFLICT"
    assert valid.status == ImportBatchItemStatus.discovered and valid.paper_id
    for row in (outside, other_grade):
        assert row.paper_id is None and row.job_id is None
        async with TestSessionLocal() as db:
            with pytest.raises(BusinessError) as error:
                await retry_batch_item(db, item_id=row.id, identity=identity, rebuild_missing=True)
            assert error.value.code == ErrorCode.TASK_NOT_RETRYABLE


async def _seed_zjw_dedup_history(*statuses: ImportJobStatus):
    """准备同来源历史任务；不调用待测的重复判定代码。"""
    batch_id = await _create_batch([DETAIL_1])
    async with TestSessionLocal() as session:
        paper = Paper(
            paper_title="重复判定回归试卷",
            source_provider="zjw",
            source_external_id="960001",
            source_url=DETAIL_1,
            canonical_url=DETAIL_1,
            subject="math",
        )
        session.add(paper)
        await session.flush()
        job_ids = []
        for status in statuses:
            job = ImportJob(
                batch_id=batch_id,
                paper_id=paper.id,
                job_type=ImportJobType.initial_import,
                source_url=DETAIL_1,
                status=status,
                stage_inputs={"pipeline_version": "legacy_markdown"},
                error_code="QUESTION_EXTRACT_FAILED" if status is ImportJobStatus.failed else None,
            )
            session.add(job)
            await session.flush()
            job_ids.append(job.id)
            if status is ImportJobStatus.succeeded:
                paper.current_result_job_id = job.id
        paper.created_by_job_id = job_ids[0]
        await session.commit()
        return paper.id, job_ids


@pytest.mark.asyncio
@pytest.mark.parametrize("has_duplicate_history", [False, True], ids=["failed-only", "failed-and-skipped"])
async def test_worker_recollects_failed_paper_instead_of_skipping_duplicate(
    client, _capture_dispatch, has_duplicate_history, sync_session_factory,
):
    """失败和历史跳过记录不能阻止下一批次重新处理同一来源。"""
    statuses = [ImportJobStatus.failed]
    if has_duplicate_history:
        statuses.append(ImportJobStatus.skipped_duplicate)
    paper_id, history_ids = await _seed_zjw_dedup_history(*statuses)
    batch_id = await _create_batch([LIST_1])
    async with TestSessionLocal() as session:
        # 旧失败单须有实际清单引用，否则新单准入时会清理无引用的失败记录。
        previous = await session.get(ImportJob, history_ids[0])
        session.add(ImportBatchItem(
            batch_id=previous.batch_id, source_order=1, source_url=DETAIL_1, paper_id=paper_id,
            job_id=previous.id, status=ImportBatchItemStatus.failed, error_code=previous.error_code,
        ))
        batch = await session.get(ImportBatch, batch_id)
        batch.input_payload = {
            **batch.input_payload,
            "pipeline_version": "zjw-question-llm-v1",
            "recognition_mode": "vision_llm",
            "review_mode": "manual",
            "source_edition": "student",
            "extract_binding": {
                "id": "current-batch-vision-binding",
                "purpose": "question_extract_vision", "requested_purpose": "question_extract_vision",
                "request_parameters": {}, "provider_version": 1, "process_policy_version": 1,
            },
        }
        await session.commit()

    await run_zjw_discovery_worker(
        batch_id,
        fetch=FakeFetcher({LIST_1: _page(DETAIL_1)}),
        session_factory=TestSessionLocal,
        sleeper=lambda _: None,
        random_wait=lambda: 0,
    )

    response = await client.get(f"/api/v1/imports/batches/{batch_id}")
    assert response.status_code == 200
    progress = response.json()
    assert progress["status"] == "completed"
    assert progress["discovered"] == 1
    assert progress["new"] == 1, "失败历史应生成可开始的清单，而非判为重复"
    assert progress["skipped"] == 0
    assert _capture_dispatch == []
    entries = await _manifest_items(batch_id)
    assert len(entries) == 1 and entries[0].job_id is None
    assert entries[0].paper_id == paper_id
    assert entries[0].status is ImportBatchItemStatus.discovered
    job_id = await _start_recollected(batch_id, sync_session_factory)
    from app.tasks.parse_tasks import try_dispatch_import_job
    assert try_dispatch_import_job(job_id)
    assert len(_capture_dispatch) == 1
    assert _capture_dispatch[0] not in {str(job_id) for job_id in history_ids}

    response = await client.get(f"/api/v1/imports/{_capture_dispatch[0]}")
    assert response.status_code == 200
    new_job = response.json()
    assert new_job["paper_id"] == str(paper_id)
    assert new_job["batch_id"] == str(batch_id)
    assert new_job["status"] == "queued"
    assert new_job["stage"] == "extracting_questions"
    assert new_job["pipeline_version"] == "zjw-question-llm-v1"
    assert new_job["recognition_mode"] == "vision_llm"
    assert new_job["source_edition"] == "student"

    for job_id, status in zip(history_ids, statuses, strict=True):
        response = await client.get(f"/api/v1/imports/{job_id}")
        assert response.status_code == 200
        old_job = response.json()
        assert old_job["status"] == status.value
        assert old_job["paper_id"] == str(paper_id)
        if status is ImportJobStatus.failed:
            assert old_job["error_code"] == "QUESTION_EXTRACT_FAILED"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "blocking_status",
    [
        ImportJobStatus.succeeded,
        ImportJobStatus.queued,
        ImportJobStatus.running,
        ImportJobStatus.awaiting_region_review,
    ],
    ids=["succeeded", "queued", "running", "awaiting-review"],
)
async def test_worker_still_skips_paper_with_success_or_active_job(
    client, _capture_dispatch, blocking_status,
):
    """有失败历史也不能绕过成功结果或正在处理的任务。"""
    paper_id, history_ids = await _seed_zjw_dedup_history(
        blocking_status, ImportJobStatus.failed,
    )
    batch_id = await _create_batch([LIST_1])

    await run_zjw_discovery_worker(
        batch_id,
        fetch=FakeFetcher({LIST_1: _page(DETAIL_1)}),
        session_factory=TestSessionLocal,
        sleeper=lambda _: None,
        random_wait=lambda: 0,
    )

    response = await client.get(f"/api/v1/imports/batches/{batch_id}")
    assert response.status_code == 200
    progress = response.json()
    assert progress["status"] == "completed"
    assert progress["discovered"] == 1
    assert progress["new"] == 0
    assert progress["skipped"] == 1
    assert _capture_dispatch == []

    skipped = await _manifest_items(batch_id)
    assert len(skipped) == 1
    assert skipped[0].status is ImportBatchItemStatus.duplicate
    assert skipped[0].paper_id == paper_id
    assert skipped[0].job_id is None
    for job_id, status in zip(history_ids, [blocking_status, ImportJobStatus.failed], strict=True):
        response = await client.get(f"/api/v1/imports/{job_id}")
        assert response.status_code == 200
        assert response.json()["status"] == status.value


@pytest.mark.asyncio
async def test_worker_does_not_recollect_same_source_twice_in_one_batch(
    client, _capture_dispatch,
):
    """重采集后同批次再遇到同一网址仍按已记录处理，不重复派发。"""
    paper_id, _ = await _seed_zjw_dedup_history(ImportJobStatus.failed)
    batch_id = await _create_batch([LIST_1], max_pages=2, max_new_papers=3)
    second_page = (
        "<html><body><section class=\"exam-box\">"
        f'<a href="{DETAIL_1}">重复</a>'
        f'<a href="{DETAIL_2}">新卷</a>'
        "</section></body></html>"
    )

    await run_zjw_discovery_worker(
        batch_id,
        fetch=FakeFetcher({LIST_1: _page(DETAIL_1, LIST_2), LIST_2: second_page}),
        session_factory=TestSessionLocal,
        sleeper=lambda _: None,
        random_wait=lambda: 0,
    )

    response = await client.get(f"/api/v1/imports/batches/{batch_id}")
    assert response.status_code == 200
    progress = response.json()
    assert progress["status"] == "completed"
    assert progress["discovered"] == 2
    assert progress["new"] == 2
    assert progress["skipped"] == 0
    assert _capture_dispatch == []
    items = await _manifest_items(batch_id)
    assert len(items) == 2 and all(item.job_id is None for item in items)
    recollected = [item for item in items if item.source_url == DETAIL_1]
    assert len(recollected) == 1
    assert recollected[0].paper_id == paper_id
    assert recollected[0].status is ImportBatchItemStatus.discovered


@pytest.mark.asyncio
async def test_worker_counts_recollected_paper_against_new_paper_budget(
    client, _capture_dispatch,
):
    """重采集按新建任务计入新试卷预算，预算用尽后不再创建下一张。"""
    paper_id, _ = await _seed_zjw_dedup_history(ImportJobStatus.failed)
    batch_id = await _create_batch([LIST_1], max_new_papers=1)
    page_html = (
        "<html><body><section class=\"exam-box\">"
        f'<a href="{DETAIL_1}">失败重采集</a>'
        f'<a href="{DETAIL_2}">新试卷</a>'
        "</section></body></html>"
    )

    await run_zjw_discovery_worker(
        batch_id,
        fetch=FakeFetcher({LIST_1: page_html}),
        session_factory=TestSessionLocal,
        sleeper=lambda _: None,
        random_wait=lambda: 0,
    )

    response = await client.get(f"/api/v1/imports/batches/{batch_id}")
    assert response.status_code == 200
    progress = response.json()
    assert progress["status"] == "paused"
    assert progress["discovered"] == 1
    assert progress["new"] == 1
    assert _capture_dispatch == []

    async with TestSessionLocal() as session:
        batch = await session.get(ImportBatch, batch_id)
        jobs = (
            await session.scalars(select(ImportJob).where(ImportJob.batch_id == batch_id))
        ).all()
        zjw_papers = (
            await session.scalars(select(Paper).where(Paper.source_provider == "zjw"))
        ).all()
    assert batch.error_summary["reason"] == "new_paper_limit_reached"
    assert jobs == []
    items = await _manifest_items(batch_id)
    assert [item.paper_id for item in items] == [paper_id]
    assert items[0].status is ImportBatchItemStatus.discovered
    assert len(zjw_papers) == 1


@pytest.mark.asyncio
async def test_concurrent_workers_recollect_failed_paper_only_once(client, _capture_dispatch, sync_session_factory):
    """两个采集批次竞争同一失败试卷时仅创建一个有效任务。"""
    paper_id, _ = await _seed_zjw_dedup_history(ImportJobStatus.failed)
    batch_ids = [await _create_batch([LIST_1]), await _create_batch([LIST_1])]

    await asyncio.wait_for(
        asyncio.gather(*(
            run_zjw_discovery_worker(
                batch_id,
                fetch=FakeFetcher({LIST_1: _page(DETAIL_1)}),
                session_factory=TestSessionLocal,
                sleeper=lambda _: None,
                random_wait=lambda: 0,
            )
            for batch_id in batch_ids
        )),
        timeout=10,
    )

    counts = []
    for batch_id in batch_ids:
        response = await client.get(f"/api/v1/imports/batches/{batch_id}")
        assert response.status_code == 200
        progress = response.json()
        assert progress["status"] == "completed"
        assert progress["discovered"] == 1
        counts.append((progress["new"], progress["skipped"]))
    assert sorted(counts) == [(0, 1), (1, 0)]
    assert _capture_dispatch == []
    admitted = batch_ids[counts.index((1, 0))]
    job_id = await _start_recollected(admitted, sync_session_factory)
    from app.tasks.parse_tasks import try_dispatch_import_job
    assert try_dispatch_import_job(job_id)
    assert len(_capture_dispatch) == 1

    response = await client.get(f"/api/v1/imports/{_capture_dispatch[0]}")
    assert response.status_code == 200
    assert response.json()["status"] == "queued"
    assert response.json()["paper_id"] == str(paper_id)
