"""轻量 trace 上下文；不依赖数据库、业务模型或任务队列。"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_TRACE_ID = re.compile(r"[0-9a-fA-F]{32}\Z")
_trace_id: ContextVar[str | None] = ContextVar("trace_id", default=None)
_task_id: ContextVar[str | None] = ContextVar("trace_task_id", default=None)
_stage: ContextVar[str | None] = ContextVar("trace_stage", default=None)


def normalize_trace_id(value: object) -> str | None:
    """只接受非全零的 32 位十六进制值；非法值由入口决定何时重建。"""
    if not isinstance(value, str) or not _TRACE_ID.fullmatch(value):
        return None
    normalized = value.lower()
    return normalized if normalized != "0" * 32 else None


def new_trace_id() -> str:
    """为独立执行生成 UUID4 hex。"""
    return uuid.uuid4().hex


def get_trace_id() -> str | None:
    return _trace_id.get()


def get_task_id() -> str | None:
    return _task_id.get()


def get_stage() -> str | None:
    return _stage.get()


@contextmanager
def trace_context(
    trace_id: str | None = None,
    *,
    task_id: str | None = None,
    stage: str | None = None,
) -> Iterator[str]:
    """嵌套继承上下文，显式非法 trace 重建；任何退出路径都还原旧值。"""
    selected = (
        (get_trace_id() or new_trace_id())
        if trace_id is None
        else (normalize_trace_id(trace_id) or new_trace_id())
    )
    trace_token = _trace_id.set(selected)
    task_token = _task_id.set(task_id if task_id is not None else get_task_id())
    stage_token = _stage.set(stage if stage is not None else get_stage())
    try:
        yield selected
    finally:
        _stage.reset(stage_token)
        _task_id.reset(task_token)
        _trace_id.reset(trace_token)


def ensure_entity_trace(
    entity: object,
    *,
    inherited_trace_id: str | None = None,
    attribute: str = "trace_id",
) -> str:
    """已有值优先，其次显式继承、当前上下文、生成；不 flush/commit。"""
    selected = (
        normalize_trace_id(getattr(entity, attribute, None))
        or normalize_trace_id(inherited_trace_id)
        or get_trace_id()
        or new_trace_id()
    )
    setattr(entity, attribute, selected)
    return selected
