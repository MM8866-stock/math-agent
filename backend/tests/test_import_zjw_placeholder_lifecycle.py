"""模块职责：后端自动化测试（backend/tests/test_import_zjw_placeholder_lifecycle.py）。

组卷网「失效占位」修复的回归测试。只覆盖可观察契约，不锁死实现细节：

- 准入判定：已确认未执行的取消发现占位不再阻断同卷准入；其它有效占位、
  已开始/已暂停执行、带真实 job 的历史仍阻断。
- 取消终态路径：未领取 pending、paused 走接口直接终态并释放；已被 claim 的
  running 只置 cancel_requested 不夺权；worker 自身终态路径（_persist_page /
  _persist_detail_batch / _pause_restricted / _mark_terminal）与过期租约
  reconcile 释放。
- 幂等与版本：重复取消返回冲突且版本、状态不倒退；只释放本批次、不删 Paper、
  不取消 job、不改发现统计。
- 防护：未过期活跃租约不提前终结，旧 run_token 迟到提交无效；未请求取消的
  暂停不释放占位；GET 不隐式改记录。
"""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select

from app.api.dependencies import UserRole
from app.auth.identity import Identity
from app.models import (
    AuditEvent,
    ImportBatch,
    ImportBatchDiscoveryStatus,
    ImportBatchExecutionStatus,
    ImportBatchItem,
    ImportBatchItemStatus,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    Paper,
)
from app.services.imports.batches import request_discovery_cancel
from app.services.imports.submission import ZjwBatchPolicy, zjw_paper_blocks_admission
from app.services.imports.zjw_discovery import DiscoveredPaper
from app.tasks.discovery_tasks import (
    _mark_terminal,
    _pause_restricted,
    _persist_detail_batch,
    _persist_page,
    claim_discovery_batch,
    reconcile_discovery_batches,
)
from app.utils.security import create_jwt_token
from tests.conftest import TestSessionLocal


OWNER_ID = uuid.UUID("00000000-0000-0000-0000-000000000071")
DETAIL_URL = "https://zujuan.xkw.com/gzsx/shijuan/950071p1.html"
CANCEL_URL = "/api/v1/imports/batches/{batch_id}/cancel-discovery"


class RecordingDispatcher:
    """记录 reconcile 派发目标，避免真正入队。"""

    def __init__(self) -> None:
        self.calls: list[uuid.UUID] = []

    async def dispatch(self, batch_id: uuid.UUID) -> str:
        """记录批次 id 并返回固定任务名。"""
        self.calls.append(batch_id)
        return "fake-discovery-task"


def _paper(title: str = "组卷网试卷") -> Paper:
    suffix = uuid.uuid4().hex[:8]
    return Paper(
        id=uuid.uuid4(),
        paper_title=title,
        source_provider="zjw",
        subject="math",
        canonical_url=f"https://zujuan.xkw.com/gzsx/shijuan/{suffix}p1.html",
    )


def _batch(
    status: ImportBatchDiscoveryStatus,
    *,
    cancel_requested: bool = False,
    execution_status: ImportBatchExecutionStatus = ImportBatchExecutionStatus.idle,
    started_at: datetime | None = None,
    lease: datetime | None = None,
    run_token: uuid.UUID | None = None,
    discovered_count: int = 0,
) -> ImportBatch:
    return ImportBatch(
        id=uuid.uuid4(),
        created_by=OWNER_ID,
        source="zjw",
        input_payload={"urls": [DETAIL_URL], "subject": "math", "auto_paginate": True},
        discovery_status=status,
        execution_status=execution_status,
        cancel_requested=cancel_requested,
        started_at=started_at,
        discovery_lease_expires_at=lease,
        discovery_run_token=run_token,
        discovered_count=discovered_count,
    )


def _item(
    batch_id: uuid.UUID,
    paper_id: uuid.UUID,
    *,
    source_order: int = 1,
    status: ImportBatchItemStatus = ImportBatchItemStatus.discovered,
    job_id: uuid.UUID | None = None,
) -> ImportBatchItem:
    suffix = uuid.uuid4().hex[:8]
    return ImportBatchItem(
        id=uuid.uuid4(),
        batch_id=batch_id,
        paper_id=paper_id,
        source_order=source_order,
        source_url=f"https://zujuan.xkw.com/gzsx/shijuan/{suffix}p1.html",
        canonical_url=f"https://zujuan.xkw.com/gzsx/shijuan/{suffix}p1.html",
        status=status,
        job_id=job_id,
    )


def _headers(user_id: uuid.UUID = OWNER_ID, role: UserRole = UserRole.user) -> dict[str, str]:
    return {"Authorization": f"Bearer {create_jwt_token(str(user_id), role.value)}"}


async def _cancel(batch_id: uuid.UUID, *, user_id: uuid.UUID = OWNER_ID):
    """用真实 JWT 走取消接口；身份不覆盖，避免把权限语义测丢。"""
    from app.main import app

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        return await client.post(CANCEL_URL.format(batch_id=batch_id), headers=_headers(user_id))


_PARENT_TYPES = (Paper, ImportBatch)


def _split(entities):
    parents = [entity for entity in entities if isinstance(entity, _PARENT_TYPES)]
    children = [entity for entity in entities if not isinstance(entity, _PARENT_TYPES)]
    return parents, children


def _seed(session_factory, *entities) -> None:
    """先落父行再落引用它的批次项/任务行；无 relationship 时 UOW 不保证顺序。"""
    parents, children = _split(entities)
    with session_factory() as db, db.begin():
        db.add_all(parents)
        db.flush()
        db.add_all(children)


async def _seed_async(*entities) -> None:
    """异步版 _seed：同样分两段 flush，避免批次项先于 Paper 插入。"""
    parents, children = _split(entities)
    async with TestSessionLocal() as session:
        session.add_all(parents)
        await session.flush()
        session.add_all(children)
        await session.commit()


# ---------------------------------------------------------------------------
# 准入规则：失效占位不再阻断，其它占位与真实执行仍阻断
# ---------------------------------------------------------------------------


def _blocks(session_factory, paper_id: uuid.UUID, *, exclude_item_id=None) -> bool:
    with session_factory() as db:
        return zjw_paper_blocks_admission(db, paper_id, exclude_item_id=exclude_item_id)


def test_unexecuted_cancelled_discovery_item_no_longer_blocks(
    sync_session_factory, clean_business_tables
):
    """取消发现且从未执行的 discovered 项不再是有效占位。"""
    paper = _paper()
    batch = _batch(ImportBatchDiscoveryStatus.cancelled)
    item = _item(batch.id, paper.id)
    _seed(sync_session_factory, paper, batch, item)

    assert _blocks(sync_session_factory, paper.id) is False
    assert _blocks(sync_session_factory, paper.id, exclude_item_id=item.id) is False


def test_other_active_placeholder_still_blocks_same_paper(
    sync_session_factory, clean_business_tables
):
    """同一卷上另一个有效批次仍占位时继续阻断。"""
    paper = _paper()
    stale_batch = _batch(ImportBatchDiscoveryStatus.cancelled)
    live_batch = _batch(ImportBatchDiscoveryStatus.pending)
    stale_item = _item(stale_batch.id, paper.id)
    live_item = _item(live_batch.id, paper.id)
    _seed(sync_session_factory, paper, stale_batch, live_batch, stale_item, live_item)

    assert _blocks(sync_session_factory, paper.id) is True
    assert _blocks(sync_session_factory, paper.id, exclude_item_id=live_item.id) is False
    assert _blocks(sync_session_factory, paper.id, exclude_item_id=stale_item.id) is True


@pytest.mark.parametrize(
    "overrides",
    [
        pytest.param({"started_at": datetime.now(timezone.utc)}, id="started"),
        pytest.param(
            {"execution_status": ImportBatchExecutionStatus.paused}, id="execution-paused"
        ),
        pytest.param(
            {"execution_status": ImportBatchExecutionStatus.running}, id="execution-running"
        ),
    ],
)
def test_cancelled_batch_with_execution_still_blocks(
    sync_session_factory, clean_business_tables, overrides
):
    """取消发现但执行已开始/暂停/运行的历史仍保留占位保护。"""
    paper = _paper()
    batch = _batch(ImportBatchDiscoveryStatus.cancelled, **overrides)
    item = _item(batch.id, paper.id)
    _seed(sync_session_factory, paper, batch, item)

    assert _blocks(sync_session_factory, paper.id) is True


def test_cancelled_batch_with_real_job_still_blocks(sync_session_factory, clean_business_tables):
    """取消发现批次存在真实 batch job 时，其占位不当作空占位释放。"""
    paper = _paper()
    other_paper = _paper("另一份试卷")
    batch = _batch(ImportBatchDiscoveryStatus.cancelled)
    item = _item(batch.id, paper.id)
    job = ImportJob(
        batch_id=batch.id,
        paper_id=other_paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.succeeded,
    )
    _seed(sync_session_factory, paper, other_paper, batch, item, job)

    assert _blocks(sync_session_factory, paper.id) is True


def test_cancel_requested_running_batch_still_blocks(sync_session_factory, clean_business_tables):
    """只有 cancel_requested、尚未终态的批次不能提前释放清单。"""
    paper = _paper()
    batch = _batch(
        ImportBatchDiscoveryStatus.running,
        cancel_requested=True,
        lease=datetime.now(timezone.utc) + timedelta(seconds=120),
        run_token=uuid.uuid4(),
    )
    item = _item(batch.id, paper.id)
    _seed(sync_session_factory, paper, batch, item)

    assert _blocks(sync_session_factory, paper.id) is True


def test_queued_and_running_placeholders_still_block(sync_session_factory, clean_business_tables):
    """queued/running 项仍是有效占位，排除自己后按剩余项判定。"""
    paper = _paper()
    queued_batch = _batch(ImportBatchDiscoveryStatus.completed)
    running_batch = _batch(ImportBatchDiscoveryStatus.completed)
    queued = _item(queued_batch.id, paper.id, status=ImportBatchItemStatus.queued)
    running = _item(running_batch.id, paper.id, status=ImportBatchItemStatus.running)
    _seed(sync_session_factory, paper, queued_batch, running_batch, queued, running)

    assert _blocks(sync_session_factory, paper.id) is True
    assert _blocks(sync_session_factory, paper.id, exclude_item_id=queued.id) is True
    assert _blocks(sync_session_factory, paper.id, exclude_item_id=running.id) is True


def test_discovered_item_without_job_in_active_batch_blocks(
    sync_session_factory, clean_business_tables
):
    """回归基线：正常批次里的 discovered 项（无 job）依旧阻断准入。"""
    paper = _paper()
    batch = _batch(ImportBatchDiscoveryStatus.pending)
    item = _item(batch.id, paper.id)
    _seed(sync_session_factory, paper, batch, item)

    assert _blocks(sync_session_factory, paper.id) is True
    assert _blocks(sync_session_factory, paper.id, exclude_item_id=item.id) is False


# ---------------------------------------------------------------------------
# 取消接口：未领取 pending / paused 直接终态并释放
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_pending_cancel_becomes_terminal_and_releases_placeholder(
    clean_business_tables, unauthenticated_client
):
    """未 claim 的 pending 请求取消后直接 cancelled，并释放本批次的失效占位。"""
    paper = _paper()
    other_paper = _paper("另一份试卷")
    batch = _batch(ImportBatchDiscoveryStatus.pending, discovered_count=2)
    item = _item(batch.id, paper.id)
    other_item = _item(batch.id, other_paper.id, source_order=2)
    untouched_batch = _batch(ImportBatchDiscoveryStatus.cancelled)
    untouched_item = _item(untouched_batch.id, paper.id)
    await _seed_async(
        paper, other_paper, batch, untouched_batch, item, other_item, untouched_item
    )
    batch_id, item_ids = batch.id, (item.id, other_item.id)
    untouched_item_id = untouched_item.id
    seeded_version = 1

    response = await _cancel(batch_id)

    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"
    assert response.json()["cancel_requested"] is True
    async with TestSessionLocal() as session:
        stored = await session.get(ImportBatch, batch_id)
        released = [await session.get(ImportBatchItem, item_id) for item_id in item_ids]
        untouched = await session.get(ImportBatchItem, untouched_item_id)
        papers = list(await session.scalars(select(Paper.id)))
        jobs = list(await session.scalars(select(ImportJob.id)))
    assert stored is not None
    assert stored.discovery_status is ImportBatchDiscoveryStatus.cancelled
    assert stored.cancel_requested is True
    assert stored.discovery_run_token is None
    assert stored.discovery_lease_expires_at is None
    assert stored.version == seeded_version + 1
    # 统计是真实的发现结果，释放占位不得顺手改数。
    assert stored.discovered_count == 2
    assert all(
        row is not None and row.status is ImportBatchItemStatus.cancelled for row in released
    )
    assert all(row is not None and row.version == 2 for row in released)
    # 只释放本批次：其它历史残留留给它自己的路径，不在本次取消里被顺手清掉。
    assert untouched is not None and untouched.status is ImportBatchItemStatus.discovered
    assert len(papers) == 2
    assert jobs == []
    assert await claim_discovery_batch(batch_id, TestSessionLocal) is None


@pytest.mark.asyncio
async def test_pending_cancel_retry_is_idempotent(clean_business_tables, unauthenticated_client):
    """重复取消返回冲突，批次与项版本、状态不倒退。"""
    paper = _paper()
    batch = _batch(ImportBatchDiscoveryStatus.pending)
    item = _item(batch.id, paper.id)
    await _seed_async(paper, batch, item)

    first = await _cancel(batch.id)
    second = await _cancel(batch.id)

    assert first.status_code == 200
    assert second.status_code == 409
    async with TestSessionLocal() as session:
        stored = await session.get(ImportBatch, batch.id)
        stored_item = await session.get(ImportBatchItem, item.id)
    assert stored is not None and stored.version == 2
    assert stored.discovery_status is ImportBatchDiscoveryStatus.cancelled
    assert stored_item is not None and stored_item.version == 2
    assert stored_item.status is ImportBatchItemStatus.cancelled


@pytest.mark.asyncio
async def test_paused_cancel_becomes_terminal_and_releases_placeholder(
    clean_business_tables, unauthenticated_client
):
    """暂停中的批次走接口取消：直接终态并释放失效占位。"""
    paper = _paper()
    batch = _batch(ImportBatchDiscoveryStatus.paused)
    item = _item(batch.id, paper.id)
    await _seed_async(paper, batch, item)

    response = await _cancel(batch.id)

    assert response.status_code == 200
    assert response.json()["status"] == "cancelled"
    async with TestSessionLocal() as session:
        stored = await session.get(ImportBatch, batch.id)
        stored_item = await session.get(ImportBatchItem, item.id)
    assert stored is not None
    assert stored.discovery_status is ImportBatchDiscoveryStatus.cancelled
    assert stored.cancel_requested is True
    assert stored.error_summary["reason"] == "cancel_requested"
    assert stored_item is not None and stored_item.status is ImportBatchItemStatus.cancelled


# ---------------------------------------------------------------------------
# 取消与 claim 的竞态：不误夺活跃 worker
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_claimed_running_batch_keeps_running_until_worker_finishes(
    clean_business_tables, unauthenticated_client
):
    """先被 claim 的批次取消只置请求标记，running 保持；worker 自己收尾时才释放。"""
    paper = _paper()
    batch = _batch(ImportBatchDiscoveryStatus.pending)
    item = _item(batch.id, paper.id)
    await _seed_async(paper, batch, item)

    claimed = await claim_discovery_batch(batch.id, TestSessionLocal)
    assert claimed is not None

    response = await _cancel(batch.id)

    assert response.status_code == 200
    assert response.json()["status"] == "running"
    async with TestSessionLocal() as session:
        stored = await session.get(ImportBatch, batch.id)
        stored_item = await session.get(ImportBatchItem, item.id)
    assert stored is not None
    assert stored.discovery_status is ImportBatchDiscoveryStatus.running
    assert stored.cancel_requested is True
    assert stored.discovery_run_token == claimed.run_token
    assert stored_item is not None and stored_item.status is ImportBatchItemStatus.discovered

    # worker 走到自身取消终态路径时才释放，且不重复 claim。
    outcome = await _persist_page(
        batch.id,
        current_url=DETAIL_URL,
        parsed=object(),
        list_urls=[DETAIL_URL],
        checkpoint={},
        normalized_subject="math",
        auto_paginate=False,
        session_factory=TestSessionLocal,
        run_token=claimed.run_token,
        policy=ZjwBatchPolicy(),
    )
    assert outcome[0] == "stop"
    async with TestSessionLocal() as session:
        stored = await session.get(ImportBatch, batch.id)
        stored_item = await session.get(ImportBatchItem, item.id)
    assert stored is not None
    assert stored.discovery_status is ImportBatchDiscoveryStatus.cancelled
    assert stored.cancel_requested is True
    assert stored_item is not None and stored_item.status is ImportBatchItemStatus.cancelled
    assert await claim_discovery_batch(batch.id, TestSessionLocal) is None


@pytest.mark.asyncio
async def test_cancel_waits_for_claim_row_lock_and_keeps_running(
    clean_business_tables, unauthenticated_client
):
    """真实行锁交错：claim 先持锁时取消被挡住，提交后只置请求标记，不夺活跃 worker。"""
    paper = _paper()
    batch = _batch(ImportBatchDiscoveryStatus.pending)
    item = _item(batch.id, paper.id)
    await _seed_async(paper, batch, item)
    claimed_token = uuid.uuid4()

    async with TestSessionLocal() as claimer:
        async with claimer.begin():
            locked = await claimer.scalar(
                select(ImportBatch).where(ImportBatch.id == batch.id).with_for_update()
            )
            assert locked is not None
            assert locked.discovery_status is ImportBatchDiscoveryStatus.pending
            # 模拟 claim_discovery_batch 在锁内完成的状态推进，事务先不提交。
            locked.discovery_status = ImportBatchDiscoveryStatus.running
            locked.discovery_run_token = claimed_token
            locked.discovery_lease_expires_at = datetime.now(timezone.utc) + timedelta(seconds=120)
            locked.version = locked.version + 1
            await claimer.flush()

            cancel_task = asyncio.create_task(_cancel(batch.id))
            # 锁未释放前取消不应完成；shield 保证超时后请求继续等待而不是被取消。
            with pytest.raises(asyncio.TimeoutError):
                await asyncio.wait_for(asyncio.shield(cancel_task), timeout=1.0)
        # 事务提交即释放行锁，取消请求继续执行。

    response = await asyncio.wait_for(cancel_task, timeout=15)
    assert response.status_code == 200
    assert response.json()["status"] == "running"
    async with TestSessionLocal() as session:
        stored = await session.get(ImportBatch, batch.id)
        stored_item = await session.get(ImportBatchItem, item.id)
    assert stored is not None
    assert stored.discovery_status is ImportBatchDiscoveryStatus.running
    assert stored.cancel_requested is True
    assert stored.discovery_run_token == claimed_token
    assert stored_item is not None and stored_item.status is ImportBatchItemStatus.discovered


@pytest.mark.asyncio
async def test_claim_and_cancel_race_has_single_winner(clean_business_tables):
    """真实两 Session 争同一批次：claim 与取消同时起跑，结果只能落在两种合法态之一。"""
    paper = _paper()
    batch = _batch(ImportBatchDiscoveryStatus.pending)
    item = _item(batch.id, paper.id)
    await _seed_async(paper, batch, item)
    barrier = asyncio.Barrier(2)

    async def do_claim():
        await barrier.wait()
        return await claim_discovery_batch(batch.id, TestSessionLocal)

    async def do_cancel():
        await barrier.wait()
        async with TestSessionLocal() as session:
            return await request_discovery_cancel(
                session, batch.id, identity=Identity(user_id=OWNER_ID, role=UserRole.user)
            )

    claimed, cancelled = await asyncio.gather(do_claim(), do_cancel())

    async with TestSessionLocal() as session:
        stored = await session.get(ImportBatch, batch.id)
        stored_item = await session.get(ImportBatchItem, item.id)
    assert stored is not None
    assert cancelled is not None
    assert stored.cancel_requested is True
    if claimed is not None:
        # claim 先赢：取消只能置请求标记，worker 的租约与清单都不被夺走。
        assert stored.discovery_status is ImportBatchDiscoveryStatus.running
        assert stored.discovery_run_token == claimed.run_token
        assert stored_item is not None
        assert stored_item.status is ImportBatchItemStatus.discovered
    else:
        # 取消先赢：直接终态并释放，claim 拿不到租约。
        assert stored.discovery_status is ImportBatchDiscoveryStatus.cancelled
        assert stored.discovery_run_token is None
        assert stored.discovery_lease_expires_at is None
        assert stored_item is not None
        assert stored_item.status is ImportBatchItemStatus.cancelled
        assert await claim_discovery_batch(batch.id, TestSessionLocal) is None


@pytest.mark.asyncio
async def test_reconcile_leaves_running_batch_without_lease_alone(clean_business_tables):
    """租约字段为 NULL 的 running 批次没有可判定的过期证据，reconcile 不得终结它。"""
    paper = _paper()
    batch = _batch(
        ImportBatchDiscoveryStatus.running,
        cancel_requested=True,
        lease=None,
        run_token=uuid.uuid4(),
    )
    item = _item(batch.id, paper.id)
    await _seed_async(paper, batch, item)
    token = batch.discovery_run_token

    dispatcher = RecordingDispatcher()
    await reconcile_discovery_batches(session_factory=TestSessionLocal, dispatcher=dispatcher)

    async with TestSessionLocal() as session:
        stored = await session.get(ImportBatch, batch.id)
        stored_item = await session.get(ImportBatchItem, item.id)
    assert stored is not None
    assert stored.discovery_status is ImportBatchDiscoveryStatus.running
    assert stored.cancel_requested is True
    assert stored.discovery_run_token == token
    assert stored_item is not None and stored_item.status is ImportBatchItemStatus.discovered
    assert dispatcher.calls == []


# ---------------------------------------------------------------------------
# 过期租约 reconcile 收尾 vs 活跃租约与旧令牌
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_reconcile_finishes_cancel_requested_batch_with_expired_lease(
    clean_business_tables,
):
    """请求取消且租约真正过期的 running 由 reconcile 原子转终态并释放。"""
    paper = _paper()
    batch = _batch(
        ImportBatchDiscoveryStatus.running,
        cancel_requested=True,
        lease=datetime.now(timezone.utc) - timedelta(seconds=30),
        run_token=uuid.uuid4(),
    )
    item = _item(batch.id, paper.id)
    await _seed_async(paper, batch, item)

    dispatcher = RecordingDispatcher()
    await reconcile_discovery_batches(session_factory=TestSessionLocal, dispatcher=dispatcher)

    assert dispatcher.calls == []
    async with TestSessionLocal() as session:
        stored = await session.get(ImportBatch, batch.id)
        stored_item = await session.get(ImportBatchItem, item.id)
        audit = await session.scalar(
            select(AuditEvent).where(
                AuditEvent.entity_id == batch.id,
                AuditEvent.action == "import.zjw_discovery_cancelled",
            )
        )
    assert stored is not None
    assert stored.discovery_status is ImportBatchDiscoveryStatus.cancelled
    assert stored.cancel_requested is True
    assert stored.discovery_run_token is None
    assert stored.discovery_lease_expires_at is None
    assert stored_item is not None and stored_item.status is ImportBatchItemStatus.cancelled
    assert audit is not None and audit.reason == "cancel_requested"
    assert await claim_discovery_batch(batch.id, TestSessionLocal) is None


@pytest.mark.asyncio
async def test_reconcile_leaves_live_lease_alone_then_worker_finishes(clean_business_tables):
    """未过期的活跃租约不提前终结；随后 worker 的取消终态路径才释放。"""
    paper = _paper()
    batch = _batch(
        ImportBatchDiscoveryStatus.running,
        cancel_requested=True,
        lease=datetime.now(timezone.utc) + timedelta(seconds=60),
        run_token=uuid.uuid4(),
    )
    item = _item(batch.id, paper.id)
    await _seed_async(paper, batch, item)
    token = batch.discovery_run_token

    dispatcher = RecordingDispatcher()
    await reconcile_discovery_batches(session_factory=TestSessionLocal, dispatcher=dispatcher)

    async with TestSessionLocal() as session:
        stored = await session.get(ImportBatch, batch.id)
        stored_item = await session.get(ImportBatchItem, item.id)
    assert stored is not None
    assert stored.discovery_status is ImportBatchDiscoveryStatus.running
    assert stored.discovery_run_token == token
    assert stored_item is not None and stored_item.status is ImportBatchItemStatus.discovered
    assert dispatcher.calls == []
    assert await claim_discovery_batch(batch.id, TestSessionLocal) is None

    assert (
        await _mark_terminal(
            batch.id,
            ImportBatchDiscoveryStatus.cancelled,
            "cancel_requested",
            TestSessionLocal,
            run_token=token,
            checkpoint=None,
        )
        is True
    )
    async with TestSessionLocal() as session:
        stored = await session.get(ImportBatch, batch.id)
        stored_item = await session.get(ImportBatchItem, item.id)
    assert stored is not None
    assert stored.discovery_status is ImportBatchDiscoveryStatus.cancelled
    assert stored_item is not None and stored_item.status is ImportBatchItemStatus.cancelled


@pytest.mark.asyncio
async def test_stale_run_token_late_commit_is_rejected(clean_business_tables):
    """reconcile 已终结并清掉 token 后，旧 token 的迟到写入无效。"""
    paper = _paper()
    batch = _batch(
        ImportBatchDiscoveryStatus.running,
        cancel_requested=True,
        lease=datetime.now(timezone.utc) - timedelta(seconds=5),
        run_token=uuid.uuid4(),
    )
    item = _item(batch.id, paper.id)
    await _seed_async(paper, batch, item)
    old_token = batch.discovery_run_token

    await reconcile_discovery_batches(
        session_factory=TestSessionLocal, dispatcher=RecordingDispatcher()
    )
    async with TestSessionLocal() as session:
        after_reconcile = await session.get(ImportBatch, batch.id)
        assert after_reconcile is not None
        reconciled_version = after_reconcile.version
        reconciled_item_version = (await session.get(ImportBatchItem, item.id)).version

    late_mark = await _mark_terminal(
        batch.id,
        ImportBatchDiscoveryStatus.cancelled,
        "cancel_requested",
        TestSessionLocal,
        run_token=old_token,
        checkpoint=None,
    )
    late_page = await _persist_page(
        batch.id,
        current_url=DETAIL_URL,
        parsed=object(),
        list_urls=[DETAIL_URL],
        checkpoint={},
        normalized_subject="math",
        auto_paginate=False,
        session_factory=TestSessionLocal,
        run_token=old_token,
        policy=ZjwBatchPolicy(),
    )

    assert late_mark is False
    assert late_page[0] == "stop"
    async with TestSessionLocal() as session:
        stored = await session.get(ImportBatch, batch.id)
        stored_item = await session.get(ImportBatchItem, item.id)
    assert stored is not None
    assert stored.discovery_status is ImportBatchDiscoveryStatus.cancelled
    assert stored.version == reconciled_version
    assert stored_item is not None
    assert stored_item.status is ImportBatchItemStatus.cancelled
    assert stored_item.version == reconciled_item_version


# ---------------------------------------------------------------------------
# 其余 worker 取消终态路径：_persist_detail_batch / _pause_restricted
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_worker_detail_batch_cancel_releases_placeholder(clean_business_tables):
    """worker 明细落库路径遇取消：终态 cancelled 并释放，不继续写清单。"""
    paper = _paper()
    batch = _batch(
        ImportBatchDiscoveryStatus.running,
        cancel_requested=True,
        lease=datetime.now(timezone.utc) + timedelta(seconds=60),
        run_token=uuid.uuid4(),
    )
    item = _item(batch.id, paper.id)
    await _seed_async(paper, batch, item)
    token = batch.discovery_run_token

    outcome = await _persist_detail_batch(
        batch.id, (), "math", {}, TestSessionLocal, token, ZjwBatchPolicy()
    )

    assert outcome == (False, ())
    async with TestSessionLocal() as session:
        stored = await session.get(ImportBatch, batch.id)
        stored_item = await session.get(ImportBatchItem, item.id)
    assert stored is not None
    assert stored.discovery_status is ImportBatchDiscoveryStatus.cancelled
    assert stored.cancel_requested is True
    assert stored.discovery_run_token is None
    assert stored_item is not None and stored_item.status is ImportBatchItemStatus.cancelled


@pytest.mark.asyncio
async def test_worker_pause_restricted_cancel_releases_placeholder(clean_business_tables):
    """worker 受限暂停路径遇取消：终态 cancelled 并释放。"""
    paper = _paper()
    batch = _batch(
        ImportBatchDiscoveryStatus.running,
        cancel_requested=True,
        lease=datetime.now(timezone.utc) + timedelta(seconds=60),
        run_token=uuid.uuid4(),
    )
    item = _item(batch.id, paper.id)
    await _seed_async(paper, batch, item)
    token = batch.discovery_run_token

    await _pause_restricted(batch.id, "restricted", {}, TestSessionLocal, token)

    async with TestSessionLocal() as session:
        stored = await session.get(ImportBatch, batch.id)
        stored_item = await session.get(ImportBatchItem, item.id)
    assert stored is not None
    assert stored.discovery_status is ImportBatchDiscoveryStatus.cancelled
    assert stored.cancel_requested is True
    assert stored.discovery_run_token is None
    assert stored_item is not None and stored_item.status is ImportBatchItemStatus.cancelled


@pytest.mark.asyncio
async def test_worker_pause_restricted_without_cancel_keeps_placeholder(clean_business_tables):
    """未请求取消的受限暂停不是终态，清单占位必须保留，不能借暂停顺手释放。"""
    paper = _paper()
    batch = _batch(
        ImportBatchDiscoveryStatus.running,
        lease=datetime.now(timezone.utc) + timedelta(seconds=60),
        run_token=uuid.uuid4(),
    )
    item = _item(batch.id, paper.id)
    await _seed_async(paper, batch, item)
    token = batch.discovery_run_token

    await _pause_restricted(batch.id, "restricted", {}, TestSessionLocal, token)

    async with TestSessionLocal() as session:
        stored = await session.get(ImportBatch, batch.id)
        stored_item = await session.get(ImportBatchItem, item.id)
    assert stored is not None
    assert stored.discovery_status is ImportBatchDiscoveryStatus.paused
    assert stored.cancel_requested is False
    assert stored_item is not None and stored_item.status is ImportBatchItemStatus.discovered


# ---------------------------------------------------------------------------
# GET 不隐式改业务记录
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_manifest_does_not_release_placeholder(
    clean_business_tables, unauthenticated_client
):
    """只读接口不改写失效占位；释放只发生在明确的取消/收尾路径。"""
    paper = _paper()
    batch = _batch(ImportBatchDiscoveryStatus.cancelled)
    item = _item(batch.id, paper.id)
    await _seed_async(paper, batch, item)

    response = await unauthenticated_client.get(
        f"/api/v1/imports/batches/{batch.id}", headers=_headers()
    )

    assert response.status_code == 200
    async with TestSessionLocal() as session:
        stored_item = await session.get(ImportBatchItem, item.id)
    assert stored_item is not None
    assert stored_item.status is ImportBatchItemStatus.discovered


# ---------------------------------------------------------------------------
# 并发发现同一旧卷：只允许一个有效占位
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_two_concurrent_discovery_sessions_keep_single_valid_placeholder(
    clean_business_tables,
):
    """两批次真实并发发现同一旧卷：一个登记 discovered，另一个登记 duplicate，Paper 不新增。"""
    canonical = "https://zujuan.xkw.com/gzsx/shijuan/950071p1.html"
    paper = Paper(
        id=uuid.uuid4(),
        paper_title="已存在的旧卷",
        source_provider="zjw",
        subject="math",
        source_external_id="zjw-950071",
        source_url=canonical,
        canonical_url=canonical,
    )
    first = _batch(
        ImportBatchDiscoveryStatus.running,
        lease=datetime.now(timezone.utc) + timedelta(seconds=120),
        run_token=uuid.uuid4(),
    )
    second = _batch(
        ImportBatchDiscoveryStatus.running,
        lease=datetime.now(timezone.utc) + timedelta(seconds=120),
        run_token=uuid.uuid4(),
    )
    await _seed_async(paper, first, second)
    discovered = DiscoveredPaper(
        source_url=canonical,
        canonical_url=canonical,
        source_external_id="zjw-950071",
        source_title="已存在的旧卷",
        discovered_from_url="https://zujuan.xkw.com/gzsx/shijuan/",
    )
    barrier = asyncio.Barrier(2)

    async def persist(batch: ImportBatch):
        await barrier.wait()
        return await _persist_detail_batch(
            batch.id, (discovered,), "math", {}, TestSessionLocal,
            batch.discovery_run_token, ZjwBatchPolicy(),
        )

    outcomes = await asyncio.gather(persist(first), persist(second))

    assert all(outcome[0] is True for outcome in outcomes)
    async with TestSessionLocal() as session:
        items = list(await session.scalars(select(ImportBatchItem)))
        papers = list(await session.scalars(select(Paper.id)))
    statuses = sorted(item.status.value for item in items)
    assert statuses == ["discovered", "duplicate"]
    # 旧卷被精确复用，不因并发发现重复建档。
    assert len(papers) == 1
    assert all(item.paper_id == paper.id for item in items)
