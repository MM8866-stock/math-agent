"""组卷网批次只读 RPC 的适配层单测：无数据库、无 socket、无 grpc server。

只覆盖投影与参数；真实可见性、SQL 与身份由隔离容器里的 IT 验证。
"""

import asyncio
import enum
from datetime import datetime, timezone
from uuid import UUID

import pytest
from python_capabilities.v1 import python_capabilities_pb2 as pb

from app.auth.identity import Identity, UserRole
from app.rpc import batches, codec
from app.rpc.codec import batch_to_wire
from app.services.imports import batches as service
from app.services.imports.batches import request_discovery_cancel
from app.utils.errors import BusinessError, ErrorCode

BATCH = UUID("60000000-0000-0000-0000-000000000001")
IDENTITY = object()


class _Status(enum.Enum):
    """夹具状态枚举：只需要 `.value`，与 ORM 枚举同形。"""

    pending = "pending"
    running = "running"
    paused = "paused"
    completed = "completed"
    failed = "failed"
    cancelled = "cancelled"
    idle = "idle"
    # 批次项状态（与发现/执行状态同名但取值不同）。
    discovered = "discovered"
    awaiting_review = "awaiting_review"
    skipped = "skipped"


class _Batch:
    """批次行的最小替身；字段名与 ImportBatch 列一致。"""

    def __init__(self, **overrides):
        self.id = BATCH
        self.discovery_status = _Status.running
        # 两阶段串行导入的执行态字段：batch_view 与 batch_manifest 都要读到。
        self.execution_status = _Status.idle
        self.started_at = None
        self.paused_at = None
        self.completed_at = None
        self.execution_error = None
        self.pages_scanned = 12
        self.discovered_count = 7
        self.created_count = 5
        self.duplicate_skipped_count = 2
        self.restricted_count = 1
        self.error_summary = {"reason": "restricted_pages"}
        self.cancel_requested = False
        self.created_at = datetime(2026, 2, 1, tzinfo=timezone.utc)
        for name, value in overrides.items():
            setattr(self, name, value)


def test_get_batch_rejects_an_invalid_batch_id():
    """校验非法 batch_id 被拒绝为 VALIDATION_ERROR。"""
    with pytest.raises(BusinessError) as error:
        asyncio.run(batches.get_batch(None, identity=IDENTITY, request=pb.BatchKey(batch_id="nope")))
    assert error.value.code is ErrorCode.VALIDATION_ERROR
    assert error.value.message == "Invalid batch_id"


def test_get_batch_delegates_with_the_parsed_uuid_and_identity(monkeypatch):
    """校验 get_batch 用解析后的 UUID 与身份取可见批次，并投影完整清单。"""
    seen = {}

    async def fake(db, batch_id, *, identity):
        seen.update(db=db, batch_id=batch_id, identity=identity)
        return _Batch()

    async def fake_manifest(db, batch):
        return {
            **batches.batch_view(batch),
            "counts": {"running": 1},
            "items": [],
            "items_truncated": False,
            "current_item": None,
        }

    monkeypatch.setattr(batches, "visible_batch", fake)
    monkeypatch.setattr(batches, "batch_manifest", fake_manifest)
    view = asyncio.run(
        batches.get_batch(None, identity=IDENTITY, request=pb.BatchKey(batch_id=str(BATCH)))
    )
    assert seen == {"db": None, "batch_id": BATCH, "identity": IDENTITY}
    assert view.batch_id == str(BATCH)
    assert view.status == "running"
    assert view.scanned_pages == 12
    assert view.discovered == 7
    assert view.new == 5
    assert view.skipped == 2
    assert view.restricted == 1
    assert view.reason.value == "restricted_pages"
    assert view.cancel_requested is False
    assert view.dispatch_pending is False
    assert view.polling_url == f"/api/v1/imports/batches/{BATCH}"
    # 清单新字段必须在同一响应里：缺了前端轮询就少 items/counts。
    assert view.execution_status == "idle"
    assert len(view.items) == 0
    assert view.items_truncated is False
    assert view.HasField("counts")


def test_list_batch_views_rejects_bad_paging_and_projects_summaries(monkeypatch):
    """列表分页越界给校验错误；合法分页投影摘要与回显页码。"""

    async def fake_list(db, *, identity, page, page_size):
        return {
            "items": [
                {
                    "batch_id": BATCH,
                    "status": "completed",
                    "execution_status": "paused",
                    "created_at": None,
                    "discovered": 7,
                    "new": 5,
                    "skipped": 2,
                    "restricted": 1,
                    "counts": {"failed": 1},
                    "reason": "restricted_pages",
                }
            ],
            "total": 1,
            "page": page,
            "page_size": page_size,
        }

    monkeypatch.setattr(batches, "list_batches", fake_list)
    with pytest.raises(BusinessError) as error:
        asyncio.run(
            batches.list_batch_views(
                None, identity=IDENTITY, request=pb.ListImportBatchesRequest(page=1, page_size=101)
            )
        )
    assert error.value.code is ErrorCode.VALIDATION_ERROR

    response = asyncio.run(
        batches.list_batch_views(
            None, identity=IDENTITY, request=pb.ListImportBatchesRequest(page=2, page_size=20)
        )
    )
    assert response.total == 1
    assert response.page == 2
    assert response.page_size == 20
    item = response.items[0]
    assert item.batch_id == str(BATCH)
    assert item.execution_status == "paused"
    assert item.reason.value == "restricted_pages"
    assert item.created_at.WhichOneof("state") == "null_value"
    assert codec.json_from_wire(item.counts) == {"failed": 1}


def test_item_id_and_item_key_are_distinct_types():
    """ItemKey 与 BatchKey 是两种消息：项 id 不能借批次 id 混用。"""

    assert pb.ItemKey(item_id=str(BATCH)).item_id == str(BATCH)
    assert pb.BatchKey(batch_id=str(BATCH)).batch_id == str(BATCH)
    assert pb.ItemKey.DESCRIPTOR.full_name != pb.BatchKey.DESCRIPTOR.full_name
    with pytest.raises(BusinessError) as error:
        asyncio.run(
            batches.retry_item(
                None, identity=IDENTITY, request=pb.ItemKey(item_id="not-a-uuid")
            )
        )
    assert error.value.code is ErrorCode.VALIDATION_ERROR
    assert error.value.message == "Invalid item_id"


def test_batch_to_wire_marks_a_missing_reason_as_null():
    """校验没有 error_summary 时 reason 走 null_value，而不是留空串。"""
    view = batch_to_wire(batches.batch_view(_Batch(error_summary=None)))
    assert view.reason.WhichOneof("state") == "null_value"


def test_batch_to_wire_rejects_unknown_or_ill_typed_fields():
    """校验未知键与类型错误都 fail closed，不静默丢弃。"""
    projection = batches.batch_view(_Batch())
    with pytest.raises(ValueError):
        batch_to_wire({**projection, "unexpected": 1})
    with pytest.raises(ValueError):
        batch_to_wire({**projection, "status": 3})
    with pytest.raises(ValueError):
        batch_to_wire({**projection, "scanned_pages": -1})
    with pytest.raises(ValueError):
        batch_to_wire({**projection, "cancel_requested": "no"})


def test_batch_view_keeps_zero_counts_and_false_flags():
    """校验 0 与 False 原样保留：0 次发现与「未知」不是一回事。"""
    view = batch_to_wire(
        batches.batch_view(
            _Batch(discovered_count=0, restricted_count=0, cancel_requested=True)
        )
    )
    assert view.discovered == 0
    assert view.restricted == 0
    assert view.cancel_requested is True


# --- 提交：默认值与校验 ---------------------------------------------------------------


def _submit(**fields):
    """构造 SubmitZjwBatchRequest；只设置显式给出的字段，其余保持未设置。"""

    request = pb.SubmitZjwBatchRequest()
    for name, value in fields.items():
        if name == "urls":
            request.urls.extend(value)
        else:
            getattr(request, name).__class__  # 仅确认字段存在
            setattr(request, name, value)
    return request


def test_submit_parameters_apply_the_http_defaults():
    """只给 urls 时其余字段套 HTTP 的默认值，而不是 proto3 零值。"""
    parameters = batches._submit_parameters(_submit(urls=["https://www.zujuan.com/papers/1"]))
    assert parameters["raw_subject"] == "math"
    assert parameters["normalized_subject"] == "math"
    assert parameters["auto_paginate"] is True
    assert parameters["review_mode"] == "manual"
    assert parameters["recognition_mode"] is None
    assert parameters["pipeline_version"] is None
    assert parameters["source_edition"] is None
    policy = parameters["policy"]
    assert policy.request_interval_min_seconds == 10
    assert policy.request_interval_max_seconds == 20
    assert policy.max_pages is None and policy.max_new_papers is None


@pytest.mark.parametrize(
    "fields",
    [
        {"urls": []},
        {"urls": ["https://a.test/1"], "subject": "   "},
        {"urls": ["https://a.test/1"], "subject": "x" * 65},
        {"urls": ["https://a.test/1"], "review_mode": "auto"},
        {"urls": ["https://a.test/1"], "source_edition": "teacher"},
        {"urls": ["https://a.test/1"], "pipeline_version": "x" * 65},
        {"urls": ["https://a.test/1"], "request_interval_min_seconds": 9},
        {"urls": ["https://a.test/1"], "request_interval_max_seconds": 21},
        {"urls": ["https://a.test/1"], "request_interval_min_seconds": 20,
         "request_interval_max_seconds": 10},
        {"urls": ["https://a.test/1"], "max_pages": 0},
        {"urls": ["https://a.test/1"], "max_new_papers": 0},
        {"urls": ["https://a.test/1?token=abc"]},
    ],
)
def test_submit_parameters_reject_ill_formed_input(fields):
    """每条约束都单独有反例：越界、枚举外、空白学科与带凭据的 URL。"""
    with pytest.raises(BusinessError) as error:
        batches._submit_parameters(_submit(**fields))
    assert error.value.code is ErrorCode.VALIDATION_ERROR


def test_submit_parameters_accept_the_boundaries():
    """边界值必须通过：间隔正好 10/20，max_pages 正好 1。"""
    parameters = batches._submit_parameters(
        _submit(
            urls=["https://a.test/1"],
            request_interval_min_seconds=10,
            request_interval_max_seconds=20,
            max_pages=1,
            max_new_papers=1,
            source_edition="annotated",
            review_mode="manual",
        )
    )
    assert parameters["source_edition"] == "annotated"
    assert parameters["policy"].max_pages == 1


# --- 取消发现：终态分支 ---------------------------------------------------------------


class _Row:
    """`db.execute(...).one_or_none()` 的最小替身。

    服务按列名取值（`row.created_by`），因此替身也要有同名属性，而不是元组下标。
    """

    def __init__(self, created_by, status):
        self.created_by = created_by
        self.discovery_status = status

    def one_or_none(self):
        return self

    def __iter__(self):  # pragma: no cover - 服务不做解包
        raise AssertionError("row must be accessed by column name")


class _Session:
    """只回答一次 `execute` 的假会话；终态/无权分支不应再发起任何写。"""

    def __init__(self, created_by, status):
        self._row = _Row(created_by, status)
        self.writes = 0

    async def execute(self, statement):
        return self._row

    async def scalar(self, statement):  # pragma: no cover - 终态分支不应走到
        self.writes += 1
        return None

    async def commit(self):  # pragma: no cover - 终态分支不应提交
        self.writes += 1


def test_cancel_discovery_reports_the_terminal_status():
    """已终态的批次给幂等冲突，文案带当前状态，且不发起任何写。"""
    owner = UUID("00000000-0000-0000-0000-000000000002")
    session = _Session(owner, _Status("completed"))
    with pytest.raises(BusinessError) as error:
        asyncio.run(
            request_discovery_cancel(
                session,
                BATCH,
                identity=Identity(user_id=owner, role=UserRole.user),
            )
        )
    assert error.value.code is ErrorCode.IDEMPOTENCY_CONFLICT
    assert error.value.message == "Discovery is already terminal: completed"
    assert session.writes == 0


def test_cancel_discovery_denies_other_users_before_reading_the_row():
    """他人取消给 403，且不读整行、不写库。"""
    session = _Session(UUID("00000000-0000-0000-0000-000000000003"), _Status("pending"))
    with pytest.raises(BusinessError) as error:
        asyncio.run(
            request_discovery_cancel(
                session,
                BATCH,
                identity=Identity(
                    user_id=UUID("00000000-0000-0000-0000-000000000002"), role=UserRole.user
                ),
            )
        )
    assert error.value.code is ErrorCode.PERMISSION_DENIED
    assert session.writes == 0


# --- 共享清单/列表服务（HTTP 与 RPC 唯一实现） -------------------------------------------


class _Item:
    """批次项替身：字段名与 ImportBatchItem 列一致，status 用带 .value 的枚举。"""

    def __init__(self, order, status, **overrides):
        self.id = UUID(f"61000000-0000-0000-0000-{order:012d}")
        self.source_order = order
        self.source_url = f"https://www.zujuan.com/papers/{order}"
        self.paper_title = None
        self.paper_id = None
        self.job_id = None
        self.status = _Status(status)
        self.error_code = None
        self.error_detail = None
        self.updated_at = None
        for name, value in overrides.items():
            setattr(self, name, value)


class _Result:
    """`db.execute(...)` 的最小替身：只按行迭代 (status, count)。"""

    def __init__(self, rows):
        self._rows = rows

    def __iter__(self):
        return iter(self._rows)


class _ManifestSession:
    """只回答清单投影需要的三类查询：计数、项、当前项。

    `execute` 按调用顺序消费 `execute_rows`：batch_counts 先查批次项，
    项为空时才回退查任务状态，因此这里必须能区分两次调用。
    """

    def __init__(self, *, execute_rows=(), items=(), current=None, scalars_rows=(), scalar_value=None, scalar_rows=()):
        self._execute_rows = list(execute_rows)
        self._items = list(items)
        self._current = current
        self._scalars_rows = list(scalars_rows)
        self._scalar_value = scalar_value
        self._scalar_rows = list(scalar_rows)

    async def execute(self, statement):
        rows = self._execute_rows.pop(0) if self._execute_rows else []
        return _Result(rows)

    async def scalars(self, statement):
        return list(self._scalars_rows if self._scalars_rows else self._items)

    async def scalar(self, statement):
        if self._scalar_rows:
            return self._scalar_rows.pop(0)
        return self._current if self._current is not None else self._scalar_value


def test_batch_counts_fall_back_to_job_statuses_when_no_items():
    """没有批次项时用任务状态回退计数，键与项状态同名。"""

    class _JobStatus(enum.Enum):
        succeeded = "succeeded"
        skipped_duplicate = "skipped_duplicate"
        awaiting_region_review = "awaiting_region_review"
        failed = "failed"

    session = _ManifestSession(
        execute_rows=[[], [(_JobStatus.succeeded, 2), (_JobStatus.failed, 1)]]
    )
    counts = asyncio.run(service.batch_counts(session, _Batch()))
    assert counts == {"awaiting_review": 2, "failed": 1}


def test_batch_counts_uses_item_statuses_without_fallback():
    """有批次项时直接用项状态计数，不再叠加任务状态。"""

    session = _ManifestSession(execute_rows=[[(_Status.discovered, 3)]])
    counts = asyncio.run(service.batch_counts(session, _Batch()))
    assert counts == {"discovered": 3}


def test_batch_manifest_truncates_at_the_limit_and_exposes_current_item():
    """清单只投影前 200 项、置 items_truncated，并给出当前处理项。"""

    items = [_Item(order, "discovered") for order in range(201)]
    current = _Item(5, "running")
    session = _ManifestSession(
        execute_rows=[[(_Status.discovered, 201)]], items=items, current=current
    )
    manifest = asyncio.run(service.batch_manifest(session, _Batch()))
    assert len(manifest["items"]) == 200
    assert manifest["items_truncated"] is True
    assert manifest["counts"] == {"discovered": 201}
    assert manifest["current_item"]["id"] == current.id
    assert manifest["current_item"]["status"] == "running"


def test_batch_manifest_falls_back_to_failed_current_item():
    """没有 running 项时，用 execution_error.item_id 找回失败项作为 current_item。"""

    failed = _Item(2, "failed", error_code="ZJW_PARSE_FAILED")
    session = _ManifestSession(
        execute_rows=[[(_Status.failed, 1)]],
        items=[failed],
        scalar_rows=[None, failed],
    )
    batch = _Batch(execution_error={"item_id": str(failed.id)})
    manifest = asyncio.run(service.batch_manifest(session, batch))
    assert manifest["current_item"]["id"] == failed.id
    assert manifest["current_item"]["error_code"] == "ZJW_PARSE_FAILED"


def test_list_batches_projects_summaries_with_counts():
    """列表投影带 counts 与 created_at，页/总数由入参回显。"""

    batch = _Batch()
    session = _ManifestSession(
        execute_rows=[[(_Status.discovered, 3)]], scalars_rows=[batch], scalar_value=1
    )
    result = asyncio.run(
        service.list_batches(session, identity=Identity(user_id=UUID(int=9), role=UserRole.user))
    )
    assert result["total"] == 1
    assert result["page"] == 1 and result["page_size"] == 20
    assert result["items"][0]["counts"] == {"discovered": 3}
    assert result["items"][0]["execution_status"] == "idle"
    assert result["items"][0]["reason"] == "restricted_pages"
