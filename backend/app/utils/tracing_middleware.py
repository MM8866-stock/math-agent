"""请求级 trace：放在 ServerErrorMiddleware 之外，覆盖外层 500 响应。"""

from __future__ import annotations

import logging
import time

from starlette.requests import Request
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.utils.errors import ErrorCode, error_response
from app.utils.tracing import (
    get_stage,
    get_task_id,
    new_trace_id,
    normalize_trace_id,
    trace_context,
)
from app.utils.tracing_logging import (
    install_trace_logging,
    request_log_scope,
    safe_request_path,
)

logger = logging.getLogger(__name__)


class TraceMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        install_trace_logging()
        headers = {key.lower(): value for key, value in scope.get("headers", ())}
        raw = headers.get(b"x-trace-id", headers.get(b"x-request-id", b""))
        trace_id = normalize_trace_id(raw.decode("latin-1")) or new_trace_id()
        state = scope.setdefault("state", {})
        state["trace_id"] = state["request_id"] = trace_id
        started = time.monotonic()
        status = 500
        response_started = False

        async def traced_send(message: Message) -> None:
            nonlocal response_started, status
            if message["type"] == "http.response.start":
                status = message["status"]
                response_headers = [
                    (key, value) for key, value in message.get("headers", ())
                    if key.lower() not in (b"x-trace-id", b"x-request-id")
                ]
                if scope.get("path", "").startswith("/api/v1/"):
                    cache_values = [value for key, value in response_headers
                                    if key.lower() == b"cache-control"]
                    if b"no-store" not in b", ".join(cache_values).lower():
                        response_headers = [(key, value) for key, value in response_headers
                                            if key.lower() != b"cache-control"]
                        response_headers.append((b"cache-control", b"no-store"))
                    if not any(key.lower() == b"pragma" for key, _ in response_headers):
                        response_headers.append((b"pragma", b"no-cache"))
                response_headers.extend([
                    (b"x-trace-id", trace_id.encode("ascii")),
                    (b"x-request-id", trace_id.encode("ascii")),
                ])
                message = {**message, "headers": response_headers}
                response_started = True
            await send(message)

        with trace_context(trace_id), request_log_scope(scope):
            try:
                await self.app(scope, receive, traced_send)
            except Exception as exc:
                # 仅附加安全上下文；Uvicorn 在本上下文退出后仍可关联同一次异常。
                exc._dsh_trace_snapshot = (trace_id, get_task_id(), get_stage())
                logger.exception("HTTP request failed")
                if not response_started:
                    response = error_response(
                        Request(scope), ErrorCode.INTERNAL_ERROR, "Request could not be completed"
                    )
                    await response(scope, receive, traced_send)
                # 保留 ASGI 断流/错误传播语义，不吞后台任务或已开始流式响应的异常。
                raise
            finally:
                logger.info(
                    "HTTP request completed method=%s path=%s status=%s duration_ms=%.2f",
                    scope.get("method", "-"), safe_request_path(scope), status,
                    (time.monotonic() - started) * 1000,
                )
