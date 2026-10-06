"""组卷网批次只读 RPC 的适配层单测：无数据库、无 socket、无 grpc server。

只覆盖投影与参数；真实可见性、SQL 与身份由隔离容器里的 IT 验证。
"""

import asyncio
import enum
from uuid import UUID

import pytest
from python_capabilities.v1 import python_capabilities_pb2 as pb

from app.auth.identity import Identity, UserRole
from app.rpc import batches
from app.rpc.codec import batch_to_wire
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
