"""组卷网批次状态的 RPC 投影；可见性唯一事实源仍是 services.imports.batches。"""

from uuid import UUID

from python_capabilities.v1 import python_capabilities_pb2 as pb

from app.rpc.codec import batch_to_wire
from app.services.audit import append_audit_event
from app.services.imports.batches import (
    batch_view,
    request_discovery_cancel,
    visible_batch,
)
from app.services.imports.submission import ZjwBatchPolicy, create_zjw_batch
from app.services.zjw.url_rules import contains_sensitive_query
from app.tasks.discovery_tasks import get_zjw_discovery_dispatcher
from app.utils.errors import BusinessError, ErrorCode

# 与 HTTP 的 ZjwBatchRequest 同默认值；proto 侧用 optional 表达「未设置」。
SUBJECT_DEFAULT = "math"
REVIEW_MODE_DEFAULT = "manual"
REVIEW_MODES = ("manual", "automatic")
SOURCE_EDITIONS = ("student", "annotated")
MAX_SUBJECT_CHARS = 64
MAX_PIPELINE_VERSION_CHARS = 64
INTERVAL_MIN_SECONDS = 10
INTERVAL_MAX_SECONDS = 20


def _batch_id(request):
    """解析 batch_id；不是合法 UUID 时按校验错误拒绝，与 GetImportJob 同口径。"""

    try:
        return UUID(request.batch_id)
    except ValueError as exc:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid batch_id") from exc


async def get_batch(db, *, identity, request):
    """按 batch_id 取单个组卷网批次；不可见与不存在同样按 404。"""

    batch = await visible_batch(db, _batch_id(request), identity=identity)
    return batch_to_wire(batch_view(batch))


def _optional(request, name, default):
    """取可选字段：未设置时用 HTTP 的默认值，而不是 proto3 的零值。"""

    return getattr(request, name) if request.HasField(name) else default


def _submit_parameters(request):
    """把 RPC 请求解析成 `create_zjw_batch` 的参数，并套用与 HTTP 相同的校验。

    校验失败一律 `VALIDATION_ERROR`（映射 422）。HTTP 原生的 FastAPI 明细形状由 Java 入口负责，
    RPC 不伪造原生错误体 —— 与 `list_parameters` 同口径。
    """

    lines = "\n".join(request.urls).splitlines()
    if not lines:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid zjw batch request")
    subject = _optional(request, "subject", SUBJECT_DEFAULT)
    if not subject.strip() or len(subject) > MAX_SUBJECT_CHARS:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid zjw batch request")
    review_mode = _optional(request, "review_mode", REVIEW_MODE_DEFAULT)
    if review_mode not in REVIEW_MODES:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid zjw batch request")
    source_edition = _optional(request, "source_edition", None)
    if source_edition is not None and source_edition not in SOURCE_EDITIONS:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid zjw batch request")
    pipeline_version = _optional(request, "pipeline_version", None)
    if pipeline_version is not None and len(pipeline_version) > MAX_PIPELINE_VERSION_CHARS:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid zjw batch request")
    minimum = _optional(request, "request_interval_min_seconds", INTERVAL_MIN_SECONDS)
    maximum = _optional(request, "request_interval_max_seconds", INTERVAL_MAX_SECONDS)
    if not INTERVAL_MIN_SECONDS <= minimum <= maximum <= INTERVAL_MAX_SECONDS:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid zjw batch request")
    max_pages = _optional(request, "max_pages", None)
    max_new_papers = _optional(request, "max_new_papers", None)
    if max_pages is not None and max_pages < 1:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid zjw batch request")
    if max_new_papers is not None and max_new_papers < 1:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid zjw batch request")
    if any(contains_sensitive_query(line) for line in lines):
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR, "URL query contains forbidden credential fields"
        )
    return {
        "urls": lines,
        "raw_subject": subject,
        "normalized_subject": subject.strip(),
        "auto_paginate": _optional(request, "auto_paginate", True),
        "policy": ZjwBatchPolicy(
            max_pages=max_pages,
            max_new_papers=max_new_papers,
            request_interval_min_seconds=minimum,
            request_interval_max_seconds=maximum,
        ),
        "recognition_mode": _optional(request, "recognition_mode", None),
        "pipeline_version": pipeline_version,
        "review_mode": review_mode,
        "source_edition": source_edition,
    }


async def submit_batch(db, *, identity, request):
    """提交组卷网发现批次并派发后台发现；**非幂等**，重放会创建第二个批次。

    派发失败不回滚批次：批次已经落库，审计记一条 `import.zjw_dispatch_failed`，
    响应里 `dispatch_pending=true`，由对账任务重新派发 —— 与 HTTP 入口同一处理。
    """

    parameters = _submit_parameters(request)
    batch = await create_zjw_batch(db, identity=identity, **parameters)
    dispatch_pending = False
    try:
        await get_zjw_discovery_dispatcher().dispatch(batch.id)
    except Exception:
        dispatch_pending = True
        await append_audit_event(
            db,
            entity_type="import_batch",
            entity_id=batch.id,
            action="import.zjw_dispatch_failed",
            actor=identity,
            evidence={"retryable": True},
        )
        await db.commit()
    return batch_to_wire(batch_view(batch, dispatch_pending=dispatch_pending))


async def cancel_discovery(db, *, identity, request):
    """请求取消批次发现；可见性与终态判定与 HTTP 入口共用同一实现。"""

    batch = await request_discovery_cancel(db, _batch_id(request), identity=identity)
    return batch_to_wire(batch_view(batch))
