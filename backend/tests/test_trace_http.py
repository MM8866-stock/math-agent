"""HTTP 边界 trace：响应头、错误体编号、非法 header 与并发隔离。

用 httpx ASGITransport 直接打真实 app，只替换 DB 会话与身份（与既有 API 用例一致）。
"""

import asyncio
import re

import pytest
from httpx import ASGITransport, AsyncClient

from app.main import app
from app.utils.errors import ErrorCode, error_response
from app.utils.tracing import get_trace_id, trace_context

HEX32 = re.compile(r"[0-9a-f]{32}\Z")
TRACE_A = "a" * 32
TRACE_B = "b" * 32


@pytest.fixture
async def raw_client():
    """不覆盖任何依赖，用于打 health 与校验错误端点。

    `raise_app_exceptions=False` 让 500 走真实 ASGI 错误响应路径，而不是把异常抛给测试。
    """

    transport = ASGITransport(app=app, raise_app_exceptions=False)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


def _assert_trace_pair(response):
    """响应头 x-trace-id / x-request-id 必须同值且是合法 trace。"""
    trace_id = response.headers.get("x-trace-id")
    assert trace_id is not None
    assert HEX32.match(trace_id), trace_id
    assert response.headers.get("x-request-id") == trace_id
    return trace_id


async def test_success_response_issues_trace_and_echoes_valid_header(raw_client):
    """成功响应自带新 trace；调用方给了合法值就沿用它。"""
    generated = _assert_trace_pair(await raw_client.get("/api/v1/health"))
    assert generated != "0" * 32

    echoed = await raw_client.get(
        "/api/v1/health", headers={"x-trace-id": "0123456789ABCDEF0123456789ABCDEF"}
    )
    assert _assert_trace_pair(echoed) == "0123456789abcdef0123456789abcdef"


async def test_x_request_id_alias_is_accepted_when_trace_missing(raw_client):
    """兼容旧调用方的 x-request-id 头。"""
    response = await raw_client.get("/api/v1/health", headers={"x-request-id": TRACE_A})
    assert _assert_trace_pair(response) == TRACE_A


@pytest.mark.parametrize(
    "bad_value",
    ["", "not-a-trace", "a" * 31, "a" * 33, "0" * 32, "z" * 32, "a" * 30 + "-a"],
)
async def test_invalid_trace_header_is_replaced_not_propagated(raw_client, bad_value):
    """非法 header 必须被替换成新 trace，不能写进响应头或上下文。"""
    response = await raw_client.get("/api/v1/health", headers={"x-trace-id": bad_value})
    trace_id = _assert_trace_pair(response)
    assert trace_id != bad_value
    assert trace_id != "0" * 32


async def test_validation_error_keeps_detail_and_adds_trace(raw_client):
    """422 保留 FastAPI detail 结构，同时在 body 顶层与响应头补编号。"""
    import uuid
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


async def test_business_error_carries_trace_inside_error_object(client, db_session):
    """业务错误（404）把编号放在 error 对象里，与响应头一致。"""
    import uuid

    response = await client.get(f"/api/v1/imports/{uuid.uuid4()}")
    assert response.status_code == 404
    trace_id = _assert_trace_pair(response)
    body = response.json()
    assert body["error"]["trace_id"] == trace_id
    assert body["error"]["request_id"] == trace_id


async def test_concurrent_requests_keep_distinct_traces(raw_client):
    """并发请求各自持有自己的 trace，不得互相污染。"""
    values = [f"{index:032x}" for index in range(1, 13)]
    responses = await asyncio.gather(
        *(raw_client.get("/api/v1/health", headers={"x-trace-id": value}) for value in values)
    )
    assert [_assert_trace_pair(response) for response in responses] == values


async def test_request_context_is_cleared_after_response(raw_client):
    """请求结束后不能把 trace 留在当前上下文里。"""
    assert get_trace_id() is None
    await raw_client.get("/api/v1/health", headers={"x-trace-id": TRACE_A})
    assert get_trace_id() is None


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
