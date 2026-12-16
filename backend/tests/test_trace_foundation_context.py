"""Trace 基础设施正式验收：HTTP 边界、日志安全、Celery 透传与线程池上下文。

覆盖范围与既有业务用例互补，不依赖数据库、不连接真实 broker/Redis，也不触发
任何业务任务：

- HTTP 用 httpx ASGITransport 打真实 app，临时路由在用例结束后摘除；
- Celery 用独立内存 broker 应用 + 真实 TraceTask 类，走真实的全局信号、eager
  与 worker 循环（solo 池），不接触业务队列；
- 线程池用真实 ThreadPoolExecutor，用 Barrier/事件制造并发，不用固定 sleep。
"""

from __future__ import annotations

import asyncio
import logging
import re
import threading
import uuid
import weakref
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager

import pytest
from celery import signals
from celery.contrib.testing.worker import start_worker
from celery.result import AsyncResult
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.services.settings.purpose_controls import PurposeSelection
from app.services.settings.runtime_selection import RuntimeSelectionCache
from app.utils.errors import BusinessError, ErrorCode, error_response
from app.utils.tracing import get_trace_id, trace_context
from app.utils.tracing_logging import install_trace_logging

HEX32 = re.compile(r"[0-9a-f]{32}\Z")
TRACE_A = "a" * 32
TRACE_B = "b" * 32
TRACE_C = "c" * 32
TRACE_D = "d" * 32
SECRET = "sk-live-SECRET-4f7d"


class _CollectingHandler(logging.Handler):
    """收集经由 TraceFormatter 格式化后的日志文本。"""

    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


@pytest.fixture
def log_lines():
    """在 root / Uvicorn access / Celery 日志上收集带 trace 后缀的文本。

    同进程里跑数据库用例时，Alembic 的 ``fileConfig``（``disable_existing_loggers``
    默认 True）会把此刻已存在的 logger 置为 ``disabled=True``，本文件的应用 logger
    也在其中。这里恢复 enabled 状态，否则日志断言会因为「日志根本没发出」而空转，
    与产品行为无关。
    """
    handler = _CollectingHandler()
    targets = [
        logging.getLogger(),
        logging.getLogger("uvicorn.access"),
        logging.getLogger("celery.app.trace"),
        logging.getLogger("app.utils.tracing_middleware"),
        logging.getLogger("app.tasks.celery_app"),
    ]
    saved = [(logger, logger.level, logger.disabled) for logger in targets]
    for logger in targets:
        logger.disabled = False
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)
    # 生产入口在导入时已安装；这里再装一次，把新建的 handler 也包上 formatter。
    install_trace_logging()
    try:
        yield handler.lines
    finally:
        for logger, level, disabled in saved:
            logger.removeHandler(handler)
            logger.setLevel(level)
            logger.disabled = disabled


@pytest.fixture
async def raw_client():
    """不覆盖依赖的 ASGI 客户端；500 走真实错误响应而不是抛给测试。"""
    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://trace-test") as client:
        yield client


@pytest.fixture
def temp_routes():
    """注册一次性验收路由，用例结束后从 app 上摘除，避免污染其它测试。"""
    added = []

    def register(path: str, endpoint, methods: tuple[str, ...] = ("GET",)) -> str:
        app.add_api_route(path, endpoint, methods=list(methods))
        added.append(app.router.routes[-1])
        return path

    try:
        yield register
    finally:
        for route in added:
            app.router.routes.remove(route)


def _assert_trace_pair(response) -> str:
    """响应必须携带同值的 x-trace-id / x-request-id，且是合法 32hex。"""
    values = response.headers.get_list("x-trace-id")
    assert len(values) == 1, values
    trace_id = values[0]
    assert HEX32.fullmatch(trace_id), trace_id
    assert trace_id != "0" * 32
    assert response.headers.get_list("x-request-id") == [trace_id]
    return trace_id


def _register_failure_endpoints(register) -> None:
    async def boom():
        # 局部变量与异常原文都不得出现在日志里。
        sk_live_secret_local = SECRET
        raise RuntimeError(f"provider rejected credential {sk_live_secret_local}")

    async def business_error():
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")

    register("/__trace_foundation_boom", boom)
    register("/__trace_foundation_business", business_error)


# ---------------------------------------------------------------------------
# HTTP：header 解析、响应双头、错误体编号
# ---------------------------------------------------------------------------


async def test_success_response_issues_valid_pair_and_keeps_body(raw_client):
    """成功响应生成 32hex 非零编号，双头同值，业务 body 不变。"""
    response = await raw_client.get("/api/v1/health")
    assert response.status_code == 200
    trace_id = _assert_trace_pair(response)
    assert response.json() == {"status": "ok"}
    assert trace_id


async def test_valid_trace_header_wins_over_request_header(raw_client):
    """X-Trace-ID 与 X-Request-ID 同时出现时以 Trace 为准。"""
    response = await raw_client.get(
        "/api/v1/health",
        headers={"x-trace-id": TRACE_A, "x-request-id": TRACE_B},
    )
    assert _assert_trace_pair(response) == TRACE_A


async def test_request_header_is_compatible_fallback(raw_client):
    """缺少 Trace header 时兼容旧调用方的 Request header。"""
    response = await raw_client.get("/api/v1/health", headers={"x-request-id": TRACE_B})
    assert _assert_trace_pair(response) == TRACE_B


async def test_uppercase_trace_header_is_normalized_to_lowercase(raw_client):
    """合法大写值沿用但响应/上下文统一小写。"""
    response = await raw_client.get(
        "/api/v1/health", headers={"x-trace-id": "0123456789ABCDEF0123456789ABCDEF"}
    )
    assert _assert_trace_pair(response) == "0123456789abcdef0123456789abcdef"


@pytest.mark.parametrize(
    "bad_value",
    ["", "not-a-trace", "a" * 31, "a" * 33, "0" * 32, "z" * 32, "a" * 30 + "-a", "   "],
)
async def test_invalid_trace_header_is_regenerated(raw_client, bad_value):
    """非法值一律重生，不能写进响应头或延续到下一个请求。"""
    response = await raw_client.get("/api/v1/health", headers={"x-trace-id": bad_value})
    trace_id = _assert_trace_pair(response)
    assert trace_id != bad_value
    assert get_trace_id() is None


async def test_invalid_trace_header_does_not_fall_back_to_request_header(raw_client):
    """Trace header 存在但非法时重生，不能退而采用 Request header 的值。"""
    response = await raw_client.get(
        "/api/v1/health",
        headers={"x-trace-id": "bogus", "x-request-id": TRACE_B},
    )
    trace_id = _assert_trace_pair(response)
    assert trace_id not in {"bogus", TRACE_B}


async def test_business_error_puts_pair_inside_error_object(raw_client, temp_routes):
    """BusinessError 沿用 error 包裹，error.trace_id 与 error.request_id 同值。"""
    _register_failure_endpoints(temp_routes)
    response = await raw_client.get("/__trace_foundation_business")
    assert response.status_code == 404
    trace_id = _assert_trace_pair(response)
    error = response.json()["error"]
    assert error["code"] == ErrorCode.RESOURCE_NOT_FOUND.value
    assert error["message"] == "Import job not found"
    assert error["trace_id"] == trace_id
    assert error["request_id"] == trace_id


async def test_http_exception_keeps_detail_headers_and_adds_top_level_pair(raw_client):
    """Starlette HTTPException（405）保留 detail/Allow，顶层补双字段。"""
    response = await raw_client.post("/api/v1/health")
    assert response.status_code == 405
    trace_id = _assert_trace_pair(response)
    assert response.headers.get("allow") == "GET"
    body = response.json()
    assert body["detail"] == "Method Not Allowed"
    assert body["trace_id"] == trace_id
    assert body["request_id"] == trace_id


async def test_unknown_route_404_keeps_detail_and_top_level_pair(raw_client, log_lines):
    """未知路由 404 保留 FastAPI detail，顶层补编号，且 query 不落日志。"""
    response = await raw_client.get(f"/api/v1/does-not-exist?token={SECRET}")
    assert response.status_code == 404
    trace_id = _assert_trace_pair(response)
    body = response.json()
    assert body["detail"] == "Not Found"
    assert body["trace_id"] == trace_id
    assert body["request_id"] == trace_id
    joined = "\n".join(log_lines)
    assert SECRET not in joined
    assert "does-not-exist" not in joined
    assert "path=/<unmatched>" in joined


async def test_validation_error_422_keeps_detail_list_and_adds_top_level_pair(raw_client, temp_routes):
    """422 保留原始 detail 列表，同时顶层补双字段。"""

    async def validate(item_id: uuid.UUID, q: int):
        return {"item_id": str(item_id), "q": q}

    temp_routes("/__trace_foundation_validate/{item_id}", validate)
    response = await raw_client.get("/__trace_foundation_validate/not-a-uuid?q=1")
    assert response.status_code == 422
    trace_id = _assert_trace_pair(response)
    body = response.json()
    assert isinstance(body["detail"], list) and body["detail"]
    assert body["trace_id"] == trace_id
    assert body["request_id"] == trace_id


async def test_unhandled_exception_returns_500_with_pair_and_no_secret(raw_client, temp_routes, log_lines):
    """未处理异常：500 双号、通用文案、异常内容不进响应与日志。"""
    _register_failure_endpoints(temp_routes)
    response = await raw_client.get("/__trace_foundation_boom")
    assert response.status_code == 500
    trace_id = _assert_trace_pair(response)
    error = response.json()["error"]
    assert error["code"] == ErrorCode.INTERNAL_ERROR.value
    assert error["message"] == "Request could not be completed"
    assert error["trace_id"] == error["request_id"] == trace_id
    assert SECRET not in response.text
    assert get_trace_id() is None

    joined = "\n".join(log_lines)
    assert "HTTP request failed" in joined
    assert "Traceback locations (exception text omitted)" in joined
    assert "RuntimeError" in joined
    assert SECRET not in joined
    assert "sk_live_secret_local" not in joined  # 源码行/局部变量名都不出现
    assert "raise RuntimeError" not in joined
    assert f"[trace={trace_id}" in joined


async def test_concurrent_requests_keep_distinct_contexts(raw_client, temp_routes):
    """并发请求各自持有自己的编号，响应体与响应头一致。"""
    barrier = asyncio.Barrier(12)
    traces: list[str] = []

    async def echo():
        traces.append(get_trace_id())
        async with asyncio.timeout(5):
            await barrier.wait()
        return {"trace": get_trace_id()}

    temp_routes("/__trace_foundation_echo", echo)
    values = [f"{index:032x}" for index in range(1, 13)]
    async with asyncio.timeout(10):
        responses = await asyncio.gather(
            *(raw_client.get("/__trace_foundation_echo", headers={"x-trace-id": value}) for value in values)
        )
    assert [_assert_trace_pair(item) for item in responses] == values
    assert [item.json()["trace"] for item in responses] == values
    assert sorted(traces) == sorted(values)
    assert get_trace_id() is None


async def test_context_is_cleared_after_every_http_outcome(raw_client, temp_routes):
    """成功、业务错误、未知路由、500 之后都不能把 trace 留在当前上下文。"""
    _register_failure_endpoints(temp_routes)
    assert get_trace_id() is None
    for path, expected in (
        ("/api/v1/health", 200),
        ("/__trace_foundation_business", 404),
        ("/api/v1/unknown-path", 404),
        ("/__trace_foundation_boom", 500),
    ):
        response = await raw_client.get(path, headers={"x-trace-id": TRACE_C})
        assert response.status_code == expected
        assert _assert_trace_pair(response) == TRACE_C
        assert get_trace_id() is None


async def test_validation_error_keeps_detail_and_adds_trace(raw_client):
    """真实业务端点 422 保留 FastAPI detail 结构，同时在 body 顶层与响应头补编号。"""
    from app.api.dependencies import Identity, UserRole, get_current_identity

    previous = app.dependency_overrides.get(get_current_identity)
    app.dependency_overrides[get_current_identity] = lambda: Identity(
        user_id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
        role=UserRole.admin,
    )
    try:
        response = await raw_client.get("/api/v1/imports/not-a-uuid")
    finally:
        if previous is None:
            app.dependency_overrides.pop(get_current_identity, None)
        else:
            app.dependency_overrides[get_current_identity] = previous
    assert response.status_code == 422
    trace_id = _assert_trace_pair(response)
    body = response.json()
    assert body["trace_id"] == trace_id
    assert body["request_id"] == trace_id
    assert isinstance(body["detail"], list) and body["detail"]


async def test_cors_exposes_trace_headers_for_browser_clients(raw_client):
    """浏览器跨域请求要能读到 trace 头，否则前端无法上报编号。"""
    response = await raw_client.get(
        "/api/v1/health",
        headers={"Origin": "http://localhost:3000"},
    )
    assert response.status_code == 200
    exposed = {
        item.strip().lower()
        for item in response.headers.get("access-control-expose-headers", "").split(",")
        if item.strip()
    }
    assert {"x-trace-id", "x-request-id"} <= exposed


async def test_error_response_falls_back_to_context_without_request():
    """脱离 HTTP 的调用（如任务内构造错误）用当前上下文编号，不返回空值。"""
    with trace_context(TRACE_A):
        response = error_response(None, ErrorCode.VALIDATION_ERROR, "bad input")
    body = response.body.decode()
    assert TRACE_A in body

    response = error_response(None, ErrorCode.VALIDATION_ERROR, "bad input")
    assert '"trace_id":null' in response.body.decode().replace(" ", "")


# ---------------------------------------------------------------------------
# 日志：trace/task/stage、Uvicorn access 路径、异常文本最小化
# ---------------------------------------------------------------------------


async def test_root_and_uvicorn_logs_carry_trace_and_hide_query(raw_client, temp_routes, log_lines):
    """root 与 Uvicorn access 日志带 trace/task/stage；access 只记路由模板。"""

    async def logged():
        logging.getLogger().info("root scope marker")
        logging.getLogger("uvicorn.access").info(
            '%s - "%s %s HTTP/%s" %d',
            "127.0.0.1",
            "GET",
            f"/__trace_foundation_log?token={SECRET}",
            "1.1",
            200,
        )
        return {"ok": True}

    temp_routes("/__trace_foundation_log", logged)
    response = await raw_client.get(f"/__trace_foundation_log?token={SECRET}", headers={"x-trace-id": TRACE_A})
    assert response.status_code == 200
    response_trace = _assert_trace_pair(response)
    joined = "\n".join(log_lines)
    root_line = next(line for line in log_lines if "root scope marker" in line)
    assert f"[trace={response_trace} task=- stage=-]" in root_line
    access_line = next(line for line in log_lines if "HTTP/1.1" in line)
    assert "/__trace_foundation_log" in access_line
    assert "token=" not in access_line
    assert SECRET not in access_line
    assert f"[trace={response_trace}" in access_line
    completed = next(line for line in log_lines if "HTTP request completed" in line)
    assert "path=/__trace_foundation_log" in completed
    assert SECRET not in joined


def test_celery_failure_record_omits_exception_payload(log_lines):
    """Celery 自带失败日志中的 exc/traceback 参数必须被替换为占位符。"""
    with trace_context(TRACE_D, task_id="task-42", stage="trace_foundation.fail"):
        logging.getLogger("celery.app.trace").error(
            "Task %(name)s[%(id)s] raised unexpected: %(exc)s",
            {
                "name": "trace_foundation.fail",
                "id": "task-42",
                "exc": f"RuntimeError('{SECRET}')",
                "traceback": f"Traceback ... {SECRET}",
                "args": (SECRET,),
                "kwargs": {"key": SECRET},
            },
        )
    line = next(item for item in log_lines if "raised unexpected" in item)
    assert "<omitted>" in line
    assert SECRET not in line
    assert f"[trace={TRACE_D} task=task-42 stage=trace_foundation.fail]" in line


def test_third_party_client_loggers_are_quieted():
    """出站 SDK 的 INFO 日志（可能含 URL/请求头）被压到 WARNING。"""
    for name in ("httpx", "httpcore", "openai", "openai._base_client"):
        assert logging.getLogger(name).getEffectiveLevel() >= logging.WARNING


# ---------------------------------------------------------------------------
# Celery：发布注入、eager、worker 循环、子任务、重试
# ---------------------------------------------------------------------------


def _prune_stale_celery_trace_receivers() -> None:
    """清理其它用例 reload ``app.tasks.celery_app`` 遗留的重复信号接收器，并保持当前 trace 接收器唯一挂载。"""
    import app.tasks.celery_app as celery_module

    managed_signals = (
        signals.before_task_publish,
        signals.task_prerun,
        signals.task_postrun,
        signals.after_setup_logger,
        signals.after_setup_task_logger,
        signals.worker_init,
        signals.worker_process_init,
        signals.worker_process_shutdown,
    )
    for sig in managed_signals:
        stale = []
        for _key, ref in list(sig.receivers):
            target = ref() if isinstance(ref, weakref.ReferenceType) else ref
            if target is None:
                continue
            if getattr(target, "__module__", None) == celery_module.__name__:
                canonical = getattr(celery_module, getattr(target, "__name__", ""), None)
                if target is not canonical:
                    stale.append(target)
        for target in stale:
            sig.disconnect(target)

    signals.before_task_publish.connect(celery_module._inject_trace_header, weak=False)
    signals.task_prerun.connect(celery_module._enter_task_trace, weak=False)
    signals.task_postrun.connect(celery_module._exit_task_trace, weak=False)
    signals.after_setup_logger.connect(celery_module._setup_trace_logging, weak=False)
    signals.after_setup_task_logger.connect(celery_module._setup_trace_logging, weak=False)


@pytest.fixture(autouse=True)
def _reset_trace_and_celery_state():
    """在每个用例前后复位 trace ContextVar、重试记录及全局 Celery trace 信号，杜绝跨用例污染。"""
    import app.utils.tracing as tracing_module
    import app.utils.tracing_logging as tracing_logging_module

    def reset_context() -> None:
        tracing_module._trace_id.set(None)
        tracing_module._task_id.set(None)
        tracing_module._stage.set(None)
        tracing_logging_module._request_scope.set(None)
        _RETRY_ATTEMPTS.clear()

    _prune_stale_celery_trace_receivers()
    reset_context()
    try:
        yield
    finally:
        reset_context()
        _prune_stale_celery_trace_receivers()


def _make_app(name: str, *, queue: str | None = None):
    """内存 broker 的独立 Celery 应用；复用真实 TraceTask 与全局信号。"""
    from celery import Celery

    from app.tasks.celery_app import TraceTask

    fresh = Celery(
        name,
        broker="memory://",
        backend="cache+memory://",
        task_cls=TraceTask,
        set_as_current=False,
    )
    fresh.conf.update(
        task_always_eager=False,
        task_eager_propagates=True,
        task_default_queue=queue or name,
    )
    return fresh


_WORKER_APP = _make_app("trace-foundation-worker")
_RETRY_ATTEMPTS: list[str | None] = []


@_WORKER_APP.task(name="trace_foundation.worker_echo")
def worker_echo():
    return get_trace_id()


@_WORKER_APP.task(name="trace_foundation.worker_fail")
def worker_fail():
    raise RuntimeError(f"boom {SECRET}")


@_WORKER_APP.task(name="trace_foundation.worker_child")
def worker_child():
    return get_trace_id()


@_WORKER_APP.task(name="trace_foundation.worker_parent")
def worker_parent():
    # solo 池里不能阻塞等子任务结果（会自锁）；测试侧按 id 等。
    return worker_child.delay().id


@_WORKER_APP.task(bind=True, name="trace_foundation.worker_retry", max_retries=1)
def worker_retry(self):
    _RETRY_ATTEMPTS.append(get_trace_id())
    if self.request.retries == 0:
        raise self.retry(countdown=0)
    return get_trace_id()


@contextmanager
def _capture_publishes():
    """记录 Celery 真正写进消息 header 的 trace（after_task_publish 携带同一 dict）。"""
    captured: list[dict] = []

    def record(sender=None, headers=None, **_: object) -> None:
        captured.append({"name": sender, "trace_id": (headers or {}).get("trace_id")})

    signals.after_task_publish.connect(record, weak=False)
    try:
        yield captured
    finally:
        signals.after_task_publish.disconnect(record)


@contextmanager
def _without_publish_injection():
    """发出不带 trace header 的原始消息，用于验证 worker 侧的缺失/非法分支。"""
    import app.tasks.celery_app as celery_module

    signals.before_task_publish.disconnect(celery_module._inject_trace_header)
    try:
        yield
    finally:
        signals.before_task_publish.connect(celery_module._inject_trace_header, weak=False)


@pytest.fixture(scope="module")
def worker():
    """真实 worker 循环（solo 池）；模块级复用一次启停，并关掉与 trace 无关的租约/Redis 监听副作用。"""
    import app.tasks.celery_app as celery_module

    _prune_stale_celery_trace_receivers()
    worker_app = _WORKER_APP
    signals.worker_init.disconnect(celery_module.initialize_worker)
    signals.worker_process_init.disconnect(celery_module._start_runtime_selection_listener)
    signals.worker_process_shutdown.disconnect(celery_module._stop_runtime_selection_listener)
    try:
        with start_worker(worker_app, pool="solo", concurrency=1, loglevel="ERROR", perform_ping_check=False):
            yield worker_app
    finally:
        signals.worker_init.connect(celery_module.initialize_worker, weak=False)
        signals.worker_process_init.connect(celery_module._start_runtime_selection_listener)
        signals.worker_process_shutdown.connect(celery_module._stop_runtime_selection_listener)


def test_publish_injects_ambient_trace_and_respects_explicit_header():
    """before_task_publish 注入当前 trace；显式合法值优先，非法值重建不沿用。"""
    publish_app = _make_app("trace-foundation-publish")

    @publish_app.task(name="trace_foundation.publish_echo")
    def publish_echo():
        return get_trace_id()

    with _capture_publishes() as captured:
        with trace_context(TRACE_A):
            publish_echo.delay()
        publish_echo.apply_async(headers={"trace_id": TRACE_B.upper()})
        with trace_context(TRACE_A):
            publish_echo.apply_async(headers={"trace_id": "bogus"})
        publish_echo.apply_async()
        with trace_context(TRACE_C):
            publish_app.send_task("trace_foundation.publish_echo")
        publish_app.send_task("trace_foundation.publish_echo")
    traces = [item["trace_id"] for item in captured]
    assert len(traces) == 6
    assert traces[0] == TRACE_A  # .delay 继承调用方 trace
    assert traces[1] == TRACE_B  # 显式合法值优先并小写化
    regenerated, plain, ambient_send, plain_send = traces[2:]
    assert HEX32.fullmatch(regenerated) and regenerated not in {"bogus", TRACE_A}
    assert HEX32.fullmatch(plain) and plain != TRACE_A
    assert HEX32.fullmatch(plain_send) and plain_send != plain  # 不串用上一条消息
    assert ambient_send == TRACE_C  # send_task 也走签名，继承调用方
    assert get_trace_id() is None


def test_eager_respects_explicit_header_and_cleans_context(log_lines):
    """eager 走 TraceTask.apply：显式合法尊重、缺失继承、非法重建、异常清理。"""
    eager_app = _make_app("trace-foundation-eager")

    @eager_app.task(name="trace_foundation.eager_echo")
    def eager_echo():
        return get_trace_id()

    @eager_app.task(name="trace_foundation.eager_fail")
    def eager_fail():
        raise RuntimeError(f"boom {SECRET}")

    generated = eager_echo.apply().get()
    assert HEX32.fullmatch(generated)
    assert get_trace_id() is None

    with trace_context(TRACE_A):
        assert eager_echo.apply(headers={"trace_id": TRACE_B.upper()}).get() == TRACE_B
        assert get_trace_id() == TRACE_A  # 执行后恢复调用方上下文
        assert eager_echo.apply().get() == TRACE_A  # 未显式给编号时继承当前
        regenerated = eager_echo.apply(headers={"trace_id": "bogus"}).get()
        assert HEX32.fullmatch(regenerated) and regenerated not in {"bogus", TRACE_A}
        assert get_trace_id() == TRACE_A
    assert get_trace_id() is None

    with trace_context(TRACE_A):
        with pytest.raises(RuntimeError):
            eager_fail.apply(headers={"trace_id": TRACE_B}, task_id="eager-fail-1")
        assert get_trace_id() == TRACE_A
    assert get_trace_id() is None

    joined = "\n".join(log_lines)
    assert "Celery eager task raised" in joined
    assert SECRET not in joined
    failure_line = next(line for line in log_lines if "Celery eager task raised" in line)
    assert f"[trace={TRACE_B} task=eager-fail-1 stage=trace_foundation.eager_fail]" in failure_line


def test_worker_honors_message_trace_and_never_inherits_residue(worker, log_lines):
    """worker：合法 header 恢复、缺失/非法重建且不继承进程残留，异常后清理。"""
    assert worker_echo.apply_async(headers={"trace_id": "9" * 32}, task_id="worker-task-1").get(
        timeout=15, interval=0.02
    ) == "9" * 32
    assert get_trace_id() is None

    with _without_publish_injection():
        with trace_context(TRACE_C):
            headerless = worker.send_task("trace_foundation.worker_echo", task_id="worker-task-2").get(
                timeout=15, interval=0.02
            )
            assert get_trace_id() == TRACE_C
        assert get_trace_id() is None
        headerless_again = worker.send_task(
            "trace_foundation.worker_echo", task_id="worker-task-3"
        ).get(timeout=15, interval=0.02)
        invalid = worker.send_task(
            "trace_foundation.worker_echo", headers={"trace_id": "bogus"}, task_id="worker-task-4"
        ).get(timeout=15, interval=0.02)
    assert HEX32.fullmatch(headerless) and headerless != TRACE_C
    assert HEX32.fullmatch(headerless_again) and headerless_again != headerless
    assert HEX32.fullmatch(invalid) and invalid != "bogus"

    failed = worker_fail.apply_async(headers={"trace_id": "e" * 32}, task_id="worker-task-5")
    assert isinstance(failed.get(timeout=15, interval=0.02, propagate=False), RuntimeError)
    assert failed.state == "FAILURE"
    assert get_trace_id() is None

    joined = "\n".join(log_lines)
    assert "raised unexpected: <omitted>" in joined
    assert SECRET not in joined
    failure_line = next(line for line in log_lines if "raised unexpected" in line)
    assert f"[trace={'e' * 32} task=worker-task-5 stage=trace_foundation.worker_fail]" in failure_line
    assert f"[trace={'9' * 32} task=worker-task-1 stage=trace_foundation.worker_echo]" in joined


def test_worker_child_task_inherits_parent_trace(worker):
    """子任务通过 before_task_publish 继承父任务的 trace。"""
    with _capture_publishes() as captured:
        child_id = worker_parent.apply_async(headers={"trace_id": TRACE_A}, task_id="worker-parent-1").get(
            timeout=15, interval=0.02
        )
        child_trace = AsyncResult(child_id, app=worker).get(timeout=15, interval=0.02)
    assert child_trace == TRACE_A
    published = {item["name"]: item["trace_id"] for item in captured}
    assert published == {
        "trace_foundation.worker_parent": TRACE_A,
        "trace_foundation.worker_child": TRACE_A,
    }
    assert get_trace_id() is None


def test_worker_retry_keeps_same_trace(worker):
    """重试的再次执行沿用同一条 trace，并在结束后清理上下文。"""
    _RETRY_ATTEMPTS.clear()
    result = worker_retry.apply_async(headers={"trace_id": TRACE_D}, task_id="worker-retry-1").get(
        timeout=15, interval=0.02
    )
    assert result == TRACE_D
    assert _RETRY_ATTEMPTS == [TRACE_D, TRACE_D]
    assert get_trace_id() is None


# ---------------------------------------------------------------------------
# 显式线程池：每个 submit 独立复制上下文
# ---------------------------------------------------------------------------


def test_runtime_selection_loader_sees_caller_trace_per_submit():
    """RuntimeSelectionCache 每次 submit 复制当时的上下文，加载器看到调用方 trace。"""
    observed: dict[str, str | None] = {}

    def loader(purpose: str) -> PurposeSelection:
        observed[purpose] = get_trace_id()
        return PurposeSelection(
            purpose=purpose,
            mode="fixed",
            generation=1,
            binding_id=None,
            provider_revision_id=None,
        )

    executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="trace-test")
    cache = RuntimeSelectionCache(loader=loader, executor=executor, ttl_seconds=2.0)

    def worker() -> None:
        with trace_context(TRACE_A):
            cache.get_cached_selection("trace-purpose-a")
            assert get_trace_id() == TRACE_A
        with trace_context(TRACE_B):
            cache.get_cached_selection("trace-purpose-b")
            assert get_trace_id() == TRACE_B
        assert get_trace_id() is None

    thread = threading.Thread(target=worker, name="trace-caller")
    try:
        thread.start()
        thread.join(timeout=10)
        assert not thread.is_alive()
    finally:
        executor.shutdown(wait=True)
    assert observed == {"trace-purpose-a": TRACE_A, "trace-purpose-b": TRACE_B}
    assert get_trace_id() is None
