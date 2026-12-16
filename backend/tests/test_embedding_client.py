"""模块职责：后端自动化测试（backend/tests/test_embedding_client.py）。"""

import ast
import asyncio
import json
import math
from pathlib import Path
import uuid
from unittest import mock

import httpcore
import httpx
from pydantic import ValidationError
import pytest
from sqlalchemy.dialects import postgresql

from app.clients.embedding import (
    EMBEDDING_DIMENSION,
    EMBEDDING_MODEL,
    EmbeddingClient,
    EmbeddingClientConfig,
    EmbeddingError,
)
from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
from app.clients.split_constants import MODEL_SERVICE_ROLES
from app.models.question_embedding import QuestionEmbedding
from app.schemas.settings import (
    QuestionEmbeddingDraftCreate,
    QuestionEmbeddingParameters,
)
from app.services.settings.model_bindings import list_model_bindings
from app.services.settings.model_providers import (
    ModelProviderHttpGateway,
    ProviderProbeTarget,
    _probe_with_target,
)


class StaticResolver:
    """把 api.siliconflow.cn 固定解析到测试 IP 的假 DNS 解析器。"""
    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        """校验解析目标域名与端口后返回固定 IP。"""
        assert hostname == "api.siliconflow.cn"
        assert port == 443
        return ("93.184.216.34",)


def _config(**overrides: object) -> EmbeddingClientConfig:
    values = {
        "api_url": "https://api.siliconflow.cn/v1",
        "api_key": "test-key",
        "model_name": "Qwen/Qwen3-Embedding-8B",
        "api_path": "/embeddings",
        "max_input_tokens": 256,
        "batch_token_budget": 512,
        "batch_size": 16,
        "max_concurrency": 4,
        "timeout_seconds": 30,
        "max_attempts": 3,
    }
    values.update(overrides)
    return EmbeddingClientConfig(**values)


def _payload(inputs: list[str], *, invalid: str | None = None) -> dict:
    data = []
    for index, _text in enumerate(inputs):
        vector = [float(index + 1)] * EMBEDDING_DIMENSION
        if invalid == "nan" and index == 0:
            vector[0] = math.nan
        data.append({"object": "embedding", "index": index, "embedding": vector})
    if invalid == "wrong_index":
        data[0]["index"] = 1
    if invalid == "short_vector":
        data[0]["embedding"] = [1.0]
    if invalid == "zero_vector":
        data[0]["embedding"] = [0.0] * EMBEDDING_DIMENSION
    if invalid == "near_zero_vector":
        data[0]["embedding"] = [1e-15] * EMBEDDING_DIMENSION
    return {
        "object": "list",
        "model": "Qwen/Qwen3-Embedding-8B",
        "data": data,
        "usage": {"prompt_tokens": len(inputs), "total_tokens": len(inputs)},
    }


def _client(handler, **config_overrides: object) -> EmbeddingClient:
    gateway = ModelProviderHttpGateway(
        resolver=StaticResolver(),
        transport=httpx.MockTransport(handler),
        total_timeout=60.0,
    )
    return EmbeddingClient(config=_config(**config_overrides), gateway=gateway)


@pytest.mark.asyncio
async def test_siliconflow_request_uses_fixed_shape():
    """校验请求体结构固定，返回向量维度等于规范维度。"""
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        inputs = json.loads(request.content)["input"]
        return httpx.Response(200, json=_payload(inputs), request=request)

    vectors = await _client(handler).embed(["选择题\n题干\nA. 1"])

    request = requests[0]
    payload = json.loads(request.content)
    assert request.url == "https://api.siliconflow.cn/v1/embeddings"
    assert request.headers["Authorization"] == "Bearer test-key"
    assert payload == {
        "model": "Qwen/Qwen3-Embedding-8B",
        "input": ["选择题\n题干\nA. 1"],
        "dimensions": 1024,
        "encoding_format": "float",
    }
    assert len(vectors) == 1
    assert len(vectors[0]) == EMBEDDING_DIMENSION


@pytest.mark.asyncio
async def test_empty_api_key_is_rejected_before_http():
    """校验未配置 API Key 时在发请求前就报错。"""
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(500, request=request)

    with pytest.raises(EmbeddingError, match="not configured"):
        await _client(handler, api_key="  ").embed(["题干"])

    assert calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["zero_vector", "near_zero_vector"])
async def test_client_rejects_degenerate_embedding_vectors(invalid):
    """校验零向量或近零向量被拒绝。"""
    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json=_payload(["题干"], invalid=invalid), request=request
        )

    with pytest.raises(EmbeddingError, match="norm"):
        await _client(handler).embed(["题干"])


@pytest.mark.asyncio
async def test_cancel_during_remote_call_preserves_cancellation_code():
    """校验远端调用期间取消会保留 EMBEDDING_CANCELLED 错误码。"""
    started = asyncio.Event()
    cancellation_checks = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        started.set()
        await asyncio.sleep(5)
        return httpx.Response(200, json=_payload(["题干"]), request=request)

    def cancel_requested() -> bool:
        nonlocal cancellation_checks
        cancellation_checks += 1
        return cancellation_checks >= 3

    with pytest.raises(EmbeddingError) as raised:
        await _client(handler).embed(["题干"], cancel_requested=cancel_requested)

    assert started.is_set()
    assert raised.value.code == "EMBEDDING_CANCELLED"


@pytest.mark.asyncio
async def test_client_splits_more_than_sixty_four_inputs_and_preserves_order():
    """校验超过 64 条输入被分批且返回顺序不变。"""
    request_inputs: list[list[str]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        inputs = json.loads(request.content)["input"]
        request_inputs.append(inputs)
        return httpx.Response(200, json=_payload(inputs), request=request)

    inputs = [f"题目 {index}" for index in range(65)]
    vectors = await _client(
        handler,
        batch_size=64,
        batch_token_budget=10_000,
    ).embed(inputs)

    assert [len(batch) for batch in request_inputs] == [64, 1]
    assert [vector[0] for vector in vectors] == [
        float(index + 1) for index in range(64)
    ] + [1.0]


@pytest.mark.asyncio
async def test_client_splits_batches_at_token_budget():
    """校验按 token 预算切分批次。"""
    request_inputs: list[list[str]] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        inputs = json.loads(request.content)["input"]
        request_inputs.append(inputs)
        return httpx.Response(200, json=_payload(inputs), request=request)

    await _client(
        handler,
        max_input_tokens=3,
        batch_token_budget=6,
    ).embed(["abc", "def", "ghi"])

    assert request_inputs == [["abc", "def"], ["ghi"]]


@pytest.mark.asyncio
async def test_client_stops_before_next_batch_when_cancel_requested():
    """校验请求取消后不再发起下一批。"""
    request_inputs: list[list[str]] = []
    cancelled = False

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal cancelled
        inputs = json.loads(request.content)["input"]
        request_inputs.append(inputs)
        cancelled = True
        return httpx.Response(200, json=_payload(inputs), request=request)

    with pytest.raises(EmbeddingError, match="cancelled"):
        await _client(
            handler,
            max_input_tokens=3,
            batch_token_budget=3,
            max_concurrency=1,
        ).embed(["abc", "def"], cancel_requested=lambda: cancelled)

    assert request_inputs == [["abc"]]


@pytest.mark.asyncio
async def test_client_prioritizes_cancellation_when_heartbeat_stops():
    """校验心跳停止时优先按取消处理。"""
    cancel_checks = 0
    heartbeat_checks = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(2)
        return httpx.Response(200, json=_payload(["题干"]), request=request)

    def cancel_requested() -> bool:
        nonlocal cancel_checks
        cancel_checks += 1
        return cancel_checks >= 3

    def heartbeat() -> bool:
        nonlocal heartbeat_checks
        heartbeat_checks += 1
        return heartbeat_checks == 1

    with pytest.raises(EmbeddingError) as raised:
        await _client(handler).embed(
            ["题干"],
            cancel_requested=cancel_requested,
            heartbeat=heartbeat,
        )

    assert raised.value.code == "EMBEDDING_CANCELLED"


@pytest.mark.asyncio
async def test_client_rejects_overlong_single_input_before_http():
    """校验单条输入过长时在发请求前报错。"""
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(200, json=_payload(["unreachable"]), request=request)

    with pytest.raises(EmbeddingError, match="too long"):
        await _client(handler, max_input_tokens=3).embed(["四个汉字"])

    assert calls == 0


@pytest.mark.asyncio
async def test_client_retries_transient_network_errors_up_to_three_attempts(
    monkeypatch,
):
    """校验瞬时网络错误最多重试三次。"""
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls < 3:
            raise httpx.ConnectError("temporary", request=request)
        return httpx.Response(200, json=_payload(["题干"]), request=request)

    monkeypatch.setattr("app.clients.embedding.RETRY_DELAYS_SECONDS", (0.0, 0.0))
    vectors = await _client(handler).embed(["题干"])

    assert calls == 3
    assert len(vectors[0]) == EMBEDDING_DIMENSION


@pytest.mark.asyncio
async def test_client_honors_binding_batch_size_and_concurrency():
    """校验按绑定的批大小与并发度执行。"""
    active = 0
    peak_active = 0
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active, peak_active, calls
        calls += 1
        active += 1
        peak_active = max(peak_active, active)
        await asyncio.sleep(0.01)
        inputs = json.loads(request.content)["input"]
        active -= 1
        return httpx.Response(200, json=_payload(inputs), request=request)

    vectors = await _client(
        handler,
        batch_size=1,
        max_concurrency=2,
    ).embed(["题一", "题二", "题三", "题四"])

    assert calls == 4
    assert peak_active == 2
    assert len(vectors) == 4


@pytest.mark.asyncio
async def test_client_honors_binding_timeout_and_attempt_limit(monkeypatch):
    """校验按绑定配置的超时与尝试次数请求。"""
    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(503, request=request)

    monkeypatch.setattr("app.clients.embedding.RETRY_DELAYS_SECONDS", (0.0,))
    with pytest.raises(EmbeddingError, match="HTTP 503"):
        await _client(
            handler,
            timeout_seconds=7,
            max_attempts=2,
        ).embed(["题干"])

    assert len(requests) == 2
    assert requests[0].extensions["timeout"]["read"] == pytest.approx(7, abs=0.01)


@pytest.mark.asyncio
async def test_batch_failure_cancels_and_awaits_other_in_flight_requests():
    """校验某批失败会取消并等待其他在途请求。"""
    slow_started = asyncio.Event()
    slow_cancelled = asyncio.Event()

    async def handler(request: httpx.Request) -> httpx.Response:
        input_text = json.loads(request.content)["input"][0]
        if input_text == "失败批次":
            await slow_started.wait()
            return httpx.Response(400, request=request)
        slow_started.set()
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            slow_cancelled.set()
            raise
        return httpx.Response(200, json=_payload([input_text]), request=request)

    with pytest.raises(EmbeddingError, match="HTTP 400"):
        await _client(
            handler,
            batch_size=1,
            max_concurrency=2,
        ).embed(["失败批次", "慢批次"])

    assert slow_cancelled.is_set()


@pytest.mark.asyncio
async def test_client_does_not_retry_non_transient_http_error(monkeypatch):
    """校验非瞬时 HTTP 错误不重试。"""
    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            400, json={"error": {"message": "bad input"}}, request=request
        )

    monkeypatch.setattr("app.clients.embedding.RETRY_DELAYS_SECONDS", (0.0, 0.0))
    with pytest.raises(EmbeddingError, match="HTTP 400") as raised:
        await _client(handler).embed(["题干"])

    assert raised.value.retryable is False
    assert calls == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", ["wrong_index", "short_vector", "nan"])
async def test_client_rejects_malformed_embedding_response(invalid: str):
    """校验响应结构异常（索引错、向量短、NaN）被拒绝且不重试。"""
    async def handler(request: httpx.Request) -> httpx.Response:
        inputs = json.loads(request.content)["input"]
        return httpx.Response(
            200,
            content=json.dumps(_payload(inputs, invalid=invalid)).encode("utf-8"),
            request=request,
        )

    with pytest.raises(EmbeddingError, match="invalid embedding response") as raised:
        await _client(handler).embed(["题干"])

    assert raised.value.retryable is False


@pytest.mark.asyncio
async def test_client_sends_configured_model_name_verbatim():
    """校验请求中的模型名与配置完全一致。"""
    sent: list[dict] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.append(body)
        return httpx.Response(200, json=_payload(body["input"]), request=request)

    await _client(handler, model_name="BAAI/bge-m3").embed(["题干"])

    assert sent[0]["model"] == "BAAI/bge-m3"


@pytest.mark.asyncio
async def test_client_still_rejects_vectors_outside_the_canonical_dimension():
    """校验返回向量维度偏离规范维度时仍被拒绝。"""
    async def handler(request: httpx.Request) -> httpx.Response:
        inputs = json.loads(request.content)["input"]
        return httpx.Response(
            200,
            content=json.dumps(_payload(inputs, invalid="short_vector")).encode("utf-8"),
            request=request,
        )

    with pytest.raises(EmbeddingError, match="invalid embedding response"):
        await _client(handler, model_name="BAAI/bge-m3").embed(["题干"])


def _network_client(**config_overrides: object) -> EmbeddingClient:
    """不注入 MockTransport，让请求真正经过 PinnedAsyncHTTPTransport。"""
    gateway = ModelProviderHttpGateway(
        resolver=StaticResolver(),
        total_timeout=60.0,
    )
    return EmbeddingClient(config=_config(**config_overrides), gateway=gateway)


def _json_response(payload: dict) -> httpcore.Response:
    """构造 httpcore 原始响应；body 用异步生成器，像真实连接流一样带 aclose()。"""

    body = json.dumps(payload).encode("utf-8")

    async def body_stream():
        yield body

    return httpcore.Response(
        200,
        headers=[
            (b"content-type", b"application/json"),
            (b"content-length", str(len(body)).encode("ascii")),
        ],
        content=body_stream(),
    )


@pytest.mark.asyncio
async def test_httpcore_read_timeout_during_response_headers_is_retryable(monkeypatch):
    """拿到响应头之前的读超时必须映射成 httpx 超时并按 max_attempts 重试。"""

    monkeypatch.setattr("app.clients.embedding.RETRY_DELAYS_SECONDS", (0.0, 0.0))
    pool_call = mock.AsyncMock(side_effect=httpcore.ReadTimeout("read timeout"))

    with mock.patch.object(
        httpcore.AsyncConnectionPool,
        "handle_async_request",
        pool_call,
    ):
        with pytest.raises(EmbeddingError) as raised:
            await _network_client().embed(["题干"])

    assert pool_call.await_count == 3
    error = raised.value
    assert error.retryable is True
    assert error.code == "EMBEDDING_REQUEST_FAILED"
    assert str(error) == "embedding network request failed"
    assert isinstance(error.__cause__, httpx.ReadTimeout)


@pytest.mark.asyncio
async def test_httpcore_read_timeout_during_response_body_is_retryable(monkeypatch):
    """流式读响应体时 httpcore 超时同样要映射，并能在下一次尝试成功。"""

    monkeypatch.setattr("app.clients.embedding.RETRY_DELAYS_SECONDS", (0.0, 0.0))
    calls = 0

    async def timing_out_body():
        yield b""
        raise httpcore.ReadTimeout("read timeout")

    async def handle_async_request(pool, request):
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpcore.Response(
                200,
                headers=[(b"content-type", b"application/json")],
                content=timing_out_body(),
            )
        return _json_response(_payload(["题干"]))

    with mock.patch.object(
        httpcore.AsyncConnectionPool,
        "handle_async_request",
        handle_async_request,
    ):
        vectors = await _network_client().embed(["题干"])

    assert calls == 2
    assert len(vectors) == 1
    assert len(vectors[0]) == EMBEDDING_DIMENSION


@pytest.mark.asyncio
@pytest.mark.parametrize("configured_timeout", [45, 60])
async def test_client_read_timeout_follows_binding_timeout_above_http_default(
    monkeypatch, configured_timeout
):
    """绑定配置的 timeout_seconds 是读取阶段的硬预算，不能被 20 秒默认值截短。"""

    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(503, request=request)

    monkeypatch.setattr("app.clients.embedding.RETRY_DELAYS_SECONDS", (0.0,))
    with pytest.raises(EmbeddingError, match="HTTP 503"):
        await _client(
            handler,
            timeout_seconds=configured_timeout,
            max_attempts=1,
        ).embed(["题干"])

    timeout = requests[0].extensions["timeout"]
    assert timeout["read"] == pytest.approx(configured_timeout, abs=0.01)
    assert timeout["connect"] == pytest.approx(10, abs=0.01)


@pytest.mark.asyncio
async def test_probe_embedding_honors_binding_timeout_above_gateway_default():
    """绑定测试要按绑定自己的预算发请求，不能被网关默认的 30 秒截短。"""

    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=_payload(["题干"]), request=request)

    gateway = ModelProviderHttpGateway(
        resolver=StaticResolver(),
        transport=httpx.MockTransport(handler),
    )
    probe = await gateway.probe_embedding(
        api_url="https://api.siliconflow.cn/v1",
        api_key="test-key",
        model="Qwen/Qwen3-Embedding-8B",
        input_text="题干",
        dimensions=1024,
        encoding_format="float",
        timeout_seconds=90,
    )

    assert probe.status == "success"
    assert probe.failure_reason is None
    assert requests[0].extensions["timeout"]["read"] == pytest.approx(90, abs=0.05)


@pytest.mark.asyncio
async def test_probe_embedding_falls_back_to_gateway_default():
    """调用方没给预算时才退回网关默认值。"""

    requests: list[httpx.Request] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json=_payload(["题干"]), request=request)

    gateway = ModelProviderHttpGateway(
        resolver=StaticResolver(),
        transport=httpx.MockTransport(handler),
    )
    probe = await gateway.probe_embedding(
        api_url="https://api.siliconflow.cn/v1",
        api_key="test-key",
        model="Qwen/Qwen3-Embedding-8B",
        input_text="题干",
        dimensions=1024,
        encoding_format="float",
        timeout_seconds=None,
    )

    assert probe.status == "success"
    assert requests[0].extensions["timeout"]["read"] == pytest.approx(30, abs=0.05)


def _models_handler(requests: list[httpx.Request]):
    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(
            200,
            json={"object": "list", "data": [{"id": "Qwen/Qwen3-Embedding-8B"}]},
            request=request,
        )

    return handler


@pytest.mark.asyncio
async def test_list_models_default_budget_is_sixty_seconds():
    """模型发现不传预算时用 60 秒默认值：20 秒对慢网关太短。"""

    requests: list[httpx.Request] = []
    gateway = ModelProviderHttpGateway(
        resolver=StaticResolver(),
        transport=httpx.MockTransport(_models_handler(requests)),
    )
    result = await gateway.list_models(
        api_url="https://api.siliconflow.cn/v1",
        api_key="test-key",
    )

    assert result.status == "success"
    assert requests[0].extensions["timeout"]["read"] == pytest.approx(60, abs=0.05)


@pytest.mark.asyncio
async def test_list_models_caller_budget_is_not_clamped_to_default():
    """调用方给的预算不再被默认值截短，慢网关可以要更长的读取时间。"""

    requests: list[httpx.Request] = []
    gateway = ModelProviderHttpGateway(
        resolver=StaticResolver(),
        transport=httpx.MockTransport(_models_handler(requests)),
    )
    result = await gateway.list_models(
        api_url="https://api.siliconflow.cn/v1",
        api_key="test-key",
        timeout_seconds=90,
    )

    assert result.status == "success"
    assert requests[0].extensions["timeout"]["read"] == pytest.approx(90, abs=0.05)


@pytest.mark.asyncio
async def test_probe_with_target_keeps_models_probe_inside_frontend_budget():
    """provider 级连接测试仍收敛在前端 30 秒预算内，不跟模型发现一起变长。"""

    requests: list[httpx.Request] = []
    gateway = ModelProviderHttpGateway(
        resolver=StaticResolver(),
        transport=httpx.MockTransport(_models_handler(requests)),
    )
    probe = await _probe_with_target(
        gateway,
        api_url="https://api.siliconflow.cn/v1",
        api_key="test-key",
        target=ProviderProbeTarget(),
        provider_id=uuid.uuid4(),
    )

    assert probe.status == "success"
    assert requests[0].extensions["timeout"]["read"] == pytest.approx(25, abs=0.05)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "exc_factory",
    [
        lambda req: httpx.RemoteProtocolError("server disconnected", request=req),
        lambda req: httpx.ProxyError("proxy hiccup", request=req),
        lambda _req: OSError("temporary socket failure"),
        lambda _req: json.JSONDecodeError("Expecting value", "", 0),
    ],
)
async def test_client_retries_transient_protocol_proxy_os_and_json_errors(
    monkeypatch, exc_factory
):
    """校验协议断开、代理故障、底层 socket 错误与截断 JSON 均会自动重试并恢复。"""

    calls = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls < 3:
            raise exc_factory(request)
        return httpx.Response(200, json=_payload(["题干"]), request=request)

    monkeypatch.setattr("app.clients.embedding.RETRY_DELAYS_SECONDS", (0.0, 0.0))
    vectors = await _client(handler).embed(["题干"])

    assert calls == 3
    assert len(vectors[0]) == EMBEDDING_DIMENSION


@pytest.mark.asyncio
async def test_client_retries_transient_dns_business_error_and_fails_fast_on_non_dns_validation(
    monkeypatch,
):
    """校验 DNS 解析抖动包装出的校验错误可自动重试恢复；非 DNS URL 错误仍快速失败。"""

    class _FlakyDnsResolver:
        def __init__(self) -> None:
            self.attempts = 0

        async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
            self.attempts += 1
            if self.attempts < 3:
                raise OSError("temporary dns failure")
            return ("93.184.216.34",)

    resolver = _FlakyDnsResolver()

    async def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=_payload(["题干"]), request=request)

    gateway = ModelProviderHttpGateway(
        resolver=resolver,
        transport=httpx.MockTransport(handler),
        total_timeout=60.0,
    )
    monkeypatch.setattr("app.clients.embedding.RETRY_DELAYS_SECONDS", (0.0, 0.0))

    vectors = await EmbeddingClient(config=_config(), gateway=gateway).embed(["题干"])
    assert resolver.attempts == 3
    assert len(vectors[0]) == EMBEDDING_DIMENSION

    non_dns_calls = 0

    async def non_dns_handler(request: httpx.Request) -> httpx.Response:
        nonlocal non_dns_calls
        non_dns_calls += 1
        return httpx.Response(200, json=_payload(["题干"]), request=request)

    invalid_gateway = ModelProviderHttpGateway(
        resolver=StaticResolver(),
        transport=httpx.MockTransport(non_dns_handler),
        total_timeout=60.0,
    )
    with pytest.raises(EmbeddingError) as raised:
        await EmbeddingClient(
            config=_config(api_url="ftp://api.siliconflow.cn/v1"),
            gateway=invalid_gateway,
        ).embed(["题干"])

    assert raised.value.retryable is False
    assert non_dns_calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("retry_after", "expected_sleep"),
    [("7", 7.0), ("120", 30.0)],
)
async def test_client_honors_retry_after_on_429_capped_at_thirty_seconds(
    monkeypatch, retry_after, expected_sleep
):
    """校验 HTTP 429 优先按 Retry-After 退避并受 30 秒上限约束。"""

    calls = 0
    sleeps: list[float] = []

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            return httpx.Response(429, headers={"Retry-After": retry_after}, request=request)
        return httpx.Response(200, json=_payload(["题干"]), request=request)

    async def fake_sleep(seconds: float) -> None:
        sleeps.append(seconds)

    monkeypatch.setattr("app.clients.embedding.asyncio.sleep", fake_sleep)
    vectors = await _client(handler, max_attempts=2).embed(["题干"])

    assert calls == 2
    assert sleeps == [pytest.approx(expected_sleep, abs=0.01)]
    assert len(vectors[0]) == EMBEDDING_DIMENSION


@pytest.mark.asyncio
async def test_embedding_consumers_follow_the_canonical_constants():
    """校验嵌入模型、维度与用途在 Schema、客户端、ORM 约束与绑定查询间保持单一事实源。"""
    backend_root = Path(__file__).resolve().parents[1]
    expected_imports = {
        "app/clients/embedding.py": {"EMBEDDING_DIMENSION", "EMBEDDING_MODEL"},
        "app/models/question_embedding.py": {"EMBEDDING_DIMENSION"},
        "app/schemas/settings.py": {"EMBEDDING_DIMENSION", "EMBEDDING_MODEL"},
        "app/clients/split_constants.py": {"QUESTION_EMBEDDING_PURPOSE"},
        "app/services/settings/model_bindings.py": {"QUESTION_EMBEDDING_PURPOSE"},
    }
    for rel_path, symbols in expected_imports.items():
        tree = ast.parse((backend_root / rel_path).read_text(encoding="utf-8"), filename=rel_path)
        imported = {
            alias.name
            for node in ast.walk(tree)
            if isinstance(node, ast.ImportFrom) and node.module == "app.clients.embedding_constants"
            for alias in node.names
        }
        assert symbols <= imported, f"{rel_path} 缺少对 app.clients.embedding_constants 的引用: {symbols - imported}"

    parameters = QuestionEmbeddingParameters(dimension=EMBEDDING_DIMENSION)
    assert parameters.dimension == EMBEDDING_DIMENSION
    with pytest.raises(ValidationError):
        QuestionEmbeddingParameters(dimension=EMBEDDING_DIMENSION + 1)

    draft = QuestionEmbeddingDraftCreate(
        provider_id=uuid.UUID(int=0),
        model_name=EMBEDDING_MODEL,
    )
    assert draft.model_name == EMBEDDING_MODEL
    assert QuestionEmbeddingDraftCreate(provider_id=uuid.UUID(int=0)).model_name == EMBEDDING_MODEL

    def _response(request: httpx.Request, dimension: int) -> httpx.Response:
        body = json.loads(request.content)
        vectors = [
            {
                "object": "embedding",
                "index": index,
                "embedding": [1.0] * dimension,
            }
            for index, _ in enumerate(body["input"])
        ]
        return httpx.Response(
            200,
            json={"object": "list", "model": body["model"], "data": vectors},
            request=request,
        )

    sent_models: list[str] = []

    async def _recording(request: httpx.Request) -> httpx.Response:
        sent_models.append(json.loads(request.content)["model"])
        return _response(request, EMBEDDING_DIMENSION)

    await _client(
        _recording,
        model_name="custom/other-model",
        max_input_tokens=100,
        batch_token_budget=100,
    ).embed(["test input"])
    assert sent_models == ["custom/other-model"]

    async def _wrong_dimension(request: httpx.Request) -> httpx.Response:
        return _response(request, EMBEDDING_DIMENSION + 1)

    with pytest.raises(EmbeddingError):
        await _client(
            _wrong_dimension,
            model_name=EMBEDDING_MODEL,
            max_input_tokens=100,
            batch_token_budget=100,
        ).embed(["test input"])

    table = QuestionEmbedding.__table__
    assert table.c.embedding.type.dim == EMBEDDING_DIMENSION
    constraint = next(
        item
        for item in table.constraints
        if item.name == f"ck_question_embeddings_dimension_{EMBEDDING_DIMENSION}"
    )
    assert str(constraint.sqltext) == f"embedding_dimension = {EMBEDDING_DIMENSION}"

    class _ScalarsResult:
        def all(self):
            return []

    class _RecordingSession:
        statement = None

        async def scalars(self, statement):
            self.statement = statement
            return _ScalarsResult()

    session = _RecordingSession()
    response = await list_model_bindings(session)
    purposes = [item.purpose for item in response]
    assert purposes == list(MODEL_SERVICE_ROLES)
    assert QUESTION_EMBEDDING_PURPOSE in purposes
    query = str(
        session.statement.compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )
    assert QUESTION_EMBEDDING_PURPOSE in query
