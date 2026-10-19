"""保留现有文本格式的 trace 日志适配与安全异常位置摘要。"""

from __future__ import annotations

import copy
import logging
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from types import TracebackType
from typing import Any

from app.utils.tracing import get_stage, get_task_id, get_trace_id

_request_scope: ContextVar[Mapping[str, Any] | None] = ContextVar(
    "trace_http_log_scope", default=None
)
_SAFE_LABEL = re.compile(r"[^A-Za-z0-9_.:/{}-]")


def _label(value: object) -> str:
    return _SAFE_LABEL.sub("_", str(value))[:160] if value else "-"


def safe_request_path(scope: Mapping[str, Any] | None) -> str:
    """只记录应用定义的路由模板，不记录查询串、路径参数或未知路径。"""
    route = scope.get("route") if scope is not None else None
    path = getattr(route, "path", None)
    return path if isinstance(path, str) else "/<unmatched>"


@contextmanager
def request_log_scope(scope: Mapping[str, Any]) -> Iterator[None]:
    token = _request_scope.set(scope)
    try:
        yield
    finally:
        _request_scope.reset(token)


def safe_exception_summary(
    exc_type: type[BaseException] | None,
    traceback: TracebackType | None,
) -> str:
    """不调用异常 str/repr，不读取源码或局部变量，也不展开异常因果消息。"""
    lines = ["Traceback locations (exception text omitted):"]
    while traceback is not None:
        code = traceback.tb_frame.f_code
        # code filename/function 是代码位置；不读取 frame locals 或源代码行。
        lines.append(f'  File "{code.co_filename}", line {traceback.tb_lineno}, in {code.co_name}')
        traceback = traceback.tb_next
    lines.append(_label(exc_type.__name__ if exc_type is not None else "Exception"))
    return "\n".join(lines)


def _safe_argument(value: Any) -> Any:
    if isinstance(value, BaseException):
        return f"<{type(value).__name__}: text omitted>"
    return value


class TraceFormatter(logging.Formatter):
    """包装 Uvicorn/Celery/已有 formatter，避免覆盖既有日志格式和级别。"""

    def __init__(self, original: logging.Formatter) -> None:
        super().__init__()
        self.original = original

    def format(self, record: logging.LogRecord) -> str:
        safe = copy.copy(record)
        trace_id, task_id, stage = getattr(
            record, "_dsh_trace_snapshot", (get_trace_id(), get_task_id(), get_stage())
        )
        # 给自定义 formatter 也提供字段；Celery TaskFormatter 可继续自行写 task_id。
        safe.trace_id = trace_id or "-"
        safe.task_id = task_id or "-"
        safe.stage = stage or "-"
        if isinstance(safe.args, tuple):
            safe.args = tuple(_safe_argument(item) for item in safe.args)
        elif isinstance(safe.args, Mapping):
            safe.args = {key: _safe_argument(value) for key, value in safe.args.items()}
        # Celery 自带失败/重试日志已将异常转为字符串，不能仅清理 exc_info。
        if record.name == "celery.app.trace" and isinstance(safe.args, Mapping):
            safe.args = dict(safe.args)
            for key in ("exc", "exception", "traceback", "args", "kwargs", "return_value"):
                if key in safe.args:
                    safe.args[key] = "<omitted>"
            if isinstance(getattr(safe, "data", None), Mapping):
                safe.data = {**safe.data, **safe.args}
        # Uvicorn 原生 access log 含 query 与任意路径；保留文本形状但换安全模板。
        if record.name == "uvicorn.access" and isinstance(safe.args, tuple) and len(safe.args) == 5:
            client, method, _, version, status = safe.args
            safe.args = (
                client, method, getattr(record, "_dsh_http_log_path", "/<unmatched>"), version, status
            )
        exception_text = None
        if safe.exc_info:
            exception_text = safe_exception_summary(safe.exc_info[0], safe.exc_info[2])
        # 忽略其他 formatter 缓存的原始异常文本，防止多 handler 泄漏。
        safe.exc_info = None
        safe.exc_text = None
        text = self.original.format(safe)
        text += f" [trace={_label(trace_id)} task={_label(task_id)} stage={_label(stage)}]"
        if exception_text is not None:
            text += "\n" + exception_text
        return text


def install_trace_logging() -> None:
    """幂等安装；worker 日志重配及 fork 后可再次调用，不打开出站 SDK INFO。"""
    current_factory = logging.getLogRecordFactory()
    if not getattr(current_factory, "_dsh_trace_factory", False):
        def record_factory(*args: Any, **kwargs: Any) -> logging.LogRecord:
            record = current_factory(*args, **kwargs)
            snapshot = (get_trace_id(), get_task_id(), get_stage())
            # ASGI server 在请求 finally 清理后记录同一异常时仍能关联 trace。
            if snapshot[0] is None and record.exc_info and record.exc_info[1] is not None:
                snapshot = getattr(record.exc_info[1], "_dsh_trace_snapshot", snapshot)
            record._dsh_trace_snapshot = snapshot
            record._dsh_http_log_path = safe_request_path(_request_scope.get())
            return record

        record_factory._dsh_trace_factory = True
        logging.setLogRecordFactory(record_factory)

    loggers = [logging.getLogger()]
    loggers.extend(
        value for value in logging.Logger.manager.loggerDict.copy().values()
        if isinstance(value, logging.Logger)
    )
    for logger in loggers:
        for handler in logger.handlers:
            if not isinstance(handler.formatter, TraceFormatter):
                handler.setFormatter(TraceFormatter(handler.formatter or logging.Formatter("%(message)s")))
    for name in ("httpx", "httpcore", "openai", "openai._base_client"):
        logging.getLogger(name).setLevel(logging.WARNING)
