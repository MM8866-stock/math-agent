"""组卷网批次只读 RPC 的适配层单测：无数据库、无 socket、无 grpc server。

只覆盖投影与参数；真实可见性、SQL 与身份由隔离容器里的 IT 验证。
"""

import asyncio
import enum
from uuid import UUID

import pytest
from python_capabilities.v1 import python_capabilities_pb2 as pb

from app.rpc import batches
from app.rpc.codec import batch_to_wire
from app.utils.errors import BusinessError, ErrorCode

BATCH = UUID("60000000-0000-0000-0000-000000000001")
IDENTITY = object()


class _Status(enum.Enum):
    """夹具状态枚举：只需要 `.value`，与 ORM 枚举同形。"""

    running = "running"


class _Batch:
    """批次行的最小替身；字段名与 ImportBatch 列一致。"""

    def __init__(self, **overrides):
        self.id = BATCH
        self.discovery_status = _Status.running
        self.pages_scanned = 12
        self.discovered_count = 7
        self.created_count = 5
        self.duplicate_skipped_count = 2
        self.restricted_count = 1
        self.error_summary = {"reason": "restricted_pages"}
        self.cancel_requested = False
        for name, value in overrides.items():
            setattr(self, name, value)


def test_get_batch_rejects_an_invalid_batch_id():
    """校验非法 batch_id 被拒绝为 VALIDATION_ERROR。"""
    with pytest.raises(BusinessError) as error:
        asyncio.run(batches.get_batch(None, identity=IDENTITY, request=pb.BatchKey(batch_id="nope")))
    assert error.value.code is ErrorCode.VALIDATION_ERROR
    assert error.value.message == "Invalid batch_id"


def test_get_batch_delegates_with_the_parsed_uuid_and_identity(monkeypatch):
    """校验 get_batch 用解析后的 UUID 与身份取可见批次。"""
    seen = {}

    async def fake(db, batch_id, *, identity):
        seen.update(db=db, batch_id=batch_id, identity=identity)
        return _Batch()

    monkeypatch.setattr(batches, "visible_batch", fake)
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
