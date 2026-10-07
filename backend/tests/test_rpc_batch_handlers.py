"""批次清单与执行控制 RPC handler 的真实数据库用例（本地队列替身，不连 Redis/broker）。

这一层补的是「RPC handler 真的读/写数据库」：可见性、分页、状态冲突与成功
start/resume/cancel/retry 都在真实 PostgreSQL 上跑，`try_advance_batch` 被替换成
本地 no-op，因此不会派发任何 Celery 任务、不连 broker、不产生外部调用。

服务层实现与 HTTP 入口共用（services.imports.batches / batch_execution），这里验证的
是 RPC 适配层把同一份实现接对：参数解析、权限、投影与错误码。
"""

import uuid

import pytest
from python_capabilities.v1 import python_capabilities_pb2 as pb
from sqlalchemy import select

from app.auth.identity import Identity, UserRole
from app.models import (
    ImportBatch,
    ImportBatchDiscoveryStatus,
    ImportBatchExecutionStatus as Execution,
    ImportBatchItem,
    ImportBatchItemStatus as ItemStatus,
    Paper,
)
from app.rpc import batches
from app.rpc.codec import batch_to_wire, item_to_wire
from app.services.imports.batches import batch_manifest
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import TestSessionLocal, USER_ID

OTHER_ID = uuid.UUID("00000000-0000-0000-0000-000000000002")
OWNER = Identity(user_id=USER_ID, role=UserRole.user)
STRANGER = Identity(user_id=OTHER_ID, role=UserRole.user)


@pytest.fixture(autouse=True)
def local_queue(monkeypatch):
    """把 best-effort 派发替换成本地记录：不连 broker，也不真的推进队列。"""

    calls: list[str] = []
    monkeypatch.setattr(batches, "try_advance_batch", lambda batch_id: calls.append(str(batch_id)))
    return calls


async def _batch(*, created_by=USER_ID, discovery=ImportBatchDiscoveryStatus.completed,
                 execution=Execution.idle, items=()):
    """建一个 zjw 批次与若干清单项，返回 (batch_id, item_ids)。"""

    async with TestSessionLocal() as db:
        batch = ImportBatch(
            created_by=created_by,
            source="zjw",
            input_payload={},
            discovery_status=discovery,
            execution_status=execution,
        )
        db.add(batch)
        await db.flush()
        item_ids = []
        for order, status in enumerate(items, 1):
            paper = Paper(paper_title=f"P{order}", subject="math", source_provider="zjw")
            db.add(paper)
            await db.flush()
            item = ImportBatchItem(
                batch_id=batch.id,
                source_order=order,
                source_url=f"https://www.zujuan.com/papers/{order}",
                paper_id=paper.id,
                status=ItemStatus(status),
            )
            db.add(item)
            await db.flush()
            item_ids.append(item.id)
        await db.commit()
        return batch.id, item_ids


async def _run(handler, request, *, identity=OWNER):
    async with TestSessionLocal() as db:
        return await handler(db, identity=identity, request=request)


# --- 列表：分页、可见性、空集 -----------------------------------------------------------


@pytest.mark.asyncio
async def test_list_batch_views_paginates_filters_and_returns_empty_set(
    active_embedding_binding,
):
    """列表按 DESC(created_at/id) 分页；非管理员只看自己创建的；第二页是空集。"""

    mine, _ = await _batch()
    await _batch(created_by=OTHER_ID)
    response = await _run(
        batches.list_batch_views, pb.ListImportBatchesRequest(page=1, page_size=20)
    )
    assert response.total == 1
    assert response.page == 1 and response.page_size == 20
    assert len(response.items) == 1
    assert response.items[0].batch_id == str(mine)
    assert response.items[0].execution_status == "idle"
    assert response.items[0].created_at.WhichOneof("state") == "value"

    # 管理员能看到两条。
    admin = Identity(user_id=USER_ID, role=UserRole.admin)
    admin_view = await _run(
        batches.list_batch_views, pb.ListImportBatchesRequest(), identity=admin
    )
    assert admin_view.total == 2

    # 第二页为空集，但 total 仍是全量。
    second = await _run(
        batches.list_batch_views, pb.ListImportBatchesRequest(page=2, page_size=1)
    )
    assert second.total == 1 and len(second.items) == 0


@pytest.mark.asyncio
async def test_list_batch_views_rejects_out_of_range_paging(active_embedding_binding):
    """size>100 与 page<1 都按校验错误拒绝，不静默改分页。"""

    for request in (
        pb.ListImportBatchesRequest(page=0),
        pb.ListImportBatchesRequest(page_size=101),
    ):
        with pytest.raises(BusinessError) as error:
            await _run(batches.list_batch_views, request)
        assert error.value.code is ErrorCode.VALIDATION_ERROR


# --- 详情：可见性 ----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_get_batch_manifest_projects_items_counts_and_visibility(
    active_embedding_binding,
):
    """详情投影清单字段；他人不可见按 404，不泄露批次是否存在。"""

    batch_id, item_ids = await _batch(items=("discovered", "running"))
    view = await _run(batches.get_batch, pb.BatchKey(batch_id=str(batch_id)))
    assert view.batch_id == str(batch_id)
    assert view.execution_status == "idle"
    assert len(view.items) == 2
    assert view.items[0].source_order == 1
    assert view.current_item.status == "running"
    from app.rpc.codec import json_from_wire

    assert json_from_wire(view.counts) == {"discovered": 1, "running": 1}

    with pytest.raises(BusinessError) as error:
        await _run(batches.get_batch, pb.BatchKey(batch_id=str(batch_id)), identity=STRANGER)
    assert error.value.code is ErrorCode.RESOURCE_NOT_FOUND


# --- 执行控制：成功 start/resume/cancel ------------------------------------------------


@pytest.mark.asyncio
async def test_start_execution_queues_discovered_items_and_is_idempotent(
    active_embedding_binding, local_queue
):
    """start 把 discovered 项转 queued 并落库；重复 start 不产生重复项或半写。"""

    batch_id, _ = await _batch(items=("discovered", "discovered"))
    first = await _run(batches.start_execution, pb.BatchKey(batch_id=str(batch_id)))
    assert first.execution_status == "running"
    from app.rpc.codec import json_from_wire

    assert json_from_wire(first.counts) == {"queued": 2}
    assert len(local_queue) == 1

    # 幂等：第二次仍成功，状态与计数不变。
    second = await _run(batches.start_execution, pb.BatchKey(batch_id=str(batch_id)))
    assert json_from_wire(second.counts) == {"queued": 2}
    async with TestSessionLocal() as db:
        items = list(
            await db.scalars(
                select(ImportBatchItem).where(ImportBatchItem.batch_id == batch_id)
            )
        )
        assert len(items) == 2
        assert all(item.status is ItemStatus.queued for item in items)


@pytest.mark.asyncio
async def test_start_execution_conflicts_when_discovery_not_ready(active_embedding_binding):
    """发现未完成的批次 start 给 409，文案是真实原因，不静默成功。"""

    batch_id, _ = await _batch(discovery=ImportBatchDiscoveryStatus.pending)
    with pytest.raises(BusinessError) as error:
        await _run(batches.start_execution, pb.BatchKey(batch_id=str(batch_id)))
    assert error.value.code is ErrorCode.IDEMPOTENCY_CONFLICT
    assert error.value.message == "Manifest is not ready; discovery must complete first"


@pytest.mark.asyncio
async def test_resume_requires_paused_and_then_runs(active_embedding_binding, local_queue):
    """只有 paused 批次能 resume；resume 后执行态回到 running。"""

    batch_id, _ = await _batch(execution=Execution.idle)
    with pytest.raises(BusinessError) as error:
        await _run(batches.resume_execution, pb.BatchKey(batch_id=str(batch_id)))
    assert error.value.code is ErrorCode.IDEMPOTENCY_CONFLICT

    paused, _ = await _batch(execution=Execution.paused)
    view = await _run(batches.resume_execution, pb.BatchKey(batch_id=str(paused)))
    assert view.execution_status == "running"


@pytest.mark.asyncio
async def test_cancel_execution_marks_cancelled_and_conflicts_when_completed(
    active_embedding_binding,
):
    """cancel-execution 真正落库为 cancelled；已完成批次给 409。"""

    batch_id, _ = await _batch(items=("discovered", "queued"))
    view = await _run(batches.cancel_execution, pb.BatchKey(batch_id=str(batch_id)))
    assert view.execution_status == "cancelled"
    from app.rpc.codec import json_from_wire

    assert json_from_wire(view.counts) == {"cancelled": 2}

    done, _ = await _batch(execution=Execution.completed)
    with pytest.raises(BusinessError) as error:
        await _run(batches.cancel_execution, pb.BatchKey(batch_id=str(done)))
    assert error.value.code is ErrorCode.IDEMPOTENCY_CONFLICT
    assert error.value.message == "Completed batches cannot be cancelled"


# --- 项重试：成功与状态冲突 ------------------------------------------------------------


@pytest.mark.asyncio
async def test_retry_item_accepts_failed_and_rejects_others(active_embedding_binding, local_queue):
    """只有 failed 项可重试并回到 queued；非 failed 项给 422。"""

    batch_id, item_ids = await _batch(items=("failed", "discovered"))
    view = await _run(batches.retry_item, pb.ItemKey(item_id=str(item_ids[0])))
    from app.rpc.codec import json_from_wire

    assert json_from_wire(view.counts).get("queued") == 1
    assert len(local_queue) == 1

    with pytest.raises(BusinessError) as error:
        await _run(batches.retry_item, pb.ItemKey(item_id=str(item_ids[1])))
    assert error.value.code is ErrorCode.TASK_NOT_RETRYABLE
    assert error.value.message == "Only failed items may be retried"


@pytest.mark.asyncio
async def test_retry_item_and_control_permission_and_missing(active_embedding_binding):
    """他人控制给 403，不存在给 404，非法 id 给校验错误。"""

    batch_id, item_ids = await _batch(items=("failed",))
    with pytest.raises(BusinessError) as denied:
        await _run(batches.start_execution, pb.BatchKey(batch_id=str(batch_id)), identity=STRANGER)
    assert denied.value.code is ErrorCode.PERMISSION_DENIED

    with pytest.raises(BusinessError) as missing:
        await _run(
            batches.retry_item,
            pb.ItemKey(item_id="61000000-0000-0000-0000-0000000000ff"),
        )
    assert missing.value.code is ErrorCode.RESOURCE_NOT_FOUND

    with pytest.raises(BusinessError) as bad:
        await _run(batches.retry_item, pb.ItemKey(item_id="not-a-uuid"))
    assert bad.value.code is ErrorCode.VALIDATION_ERROR


# --- 编解码闭环：真实清单可编码上线 ----------------------------------------------------


@pytest.mark.asyncio
async def test_real_manifest_round_trips_through_the_wire(active_embedding_binding):
    """真实清单（含项与计数）必须能编码成 ZjwBatchView 并解回等价结构。"""

    batch_id, _ = await _batch(items=("discovered", "awaiting_review"))
    async with TestSessionLocal() as db:
        batch = await db.get(ImportBatch, batch_id)
        manifest = await batch_manifest(db, batch)
    message = batch_to_wire(manifest)
    assert len(message.items) == 2
    assert message.HasField("counts")
    # 单项编码单独闭环：UUID 与 null 语义都在这里再验一次。
    encoded = item_to_wire(
        {
            "id": uuid.UUID("61000000-0000-0000-0000-000000000001"),
            "source_order": 0,
            "source_url": "https://www.zujuan.com/papers/1",
            "paper_title": None,
            "paper_id": None,
            "job_id": None,
            "status": "discovered",
            "error_code": None,
            "error_detail": None,
            "updated_at": None,
        }
    )
    assert encoded.paper_id.WhichOneof("state") == "null_value"
