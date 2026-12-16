"""模型调用传输层弹性回归测试：SSE 断流分类、分片空闲超时、4xx 快速失败、退避与租约余量。"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from app.clients.retry_policy import (
    compute_backoff_seconds,
    is_non_retryable_http_status,
    is_retryable_transport_error,
)
from app.services.imports.stages import extract as extract_stage
from app.services.imports.stages import layout as layout_stage
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.settings import model_providers
from app.services.zjw import question_llm
from tests.test_region_layout_labels import _locate_env, v4_sample


class _DirectRetryAfterError(Exception):
    """本地鸭子类型桩：验证退避策略直接读取 retry_after_seconds，不依赖已废弃网关类。"""

    def __init__(self, retry_after_seconds: float) -> None:
        super().__init__("rate limited")
        self.retry_after_seconds = retry_after_seconds


def _status_error(status: int, *, retry_after: str | None = None) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "https://models.example.invalid/v1/chat/completions")
    headers = {"Retry-After": retry_after} if retry_after is not None else {}
    response = httpx.Response(status, request=request, headers=headers)
    return httpx.HTTPStatusError(f"HTTP {status}", request=request, response=response)


def test_retry_policy_classification_and_backoff():
    for code in (400, 401, 402, 403, 404, 422):
        assert is_non_retryable_http_status(code) is True
        assert is_retryable_transport_error(_status_error(code)) is False

    for code in (408, 429, 500, 502, 503, 504):
        assert is_non_retryable_http_status(code) is False
        assert is_retryable_transport_error(_status_error(code)) is True

    assert is_retryable_transport_error(ValueError("incomplete_sse_stream")) is True
    assert is_retryable_transport_error(ValueError("sse_stream_error")) is True
    assert is_retryable_transport_error(ValueError("unexpected_validation_bug")) is False

    d0 = compute_backoff_seconds(_status_error(503), 0, rng=lambda _a, _b: 0.0)
    d1 = compute_backoff_seconds(_status_error(503), 1, rng=lambda _a, _b: 0.0)
    assert d1 > d0 >= 2.0

    ra = compute_backoff_seconds(_status_error(429, retry_after="7"), 0, rng=lambda _a, _b: 0.0)
    assert ra == 7.0

    direct = _DirectRetryAfterError(12.0)
    assert compute_backoff_seconds(direct, 0, rng=lambda _a, _b: 0.0) == 12.0


class _ChunkedAsyncStream(httpx.AsyncByteStream):
    def __init__(self, chunks: list[tuple[float, bytes]]):
        self._chunks = chunks

    async def __aiter__(self):
        for delay, chunk in self._chunks:
            if delay > 0:
                await asyncio.sleep(delay)
            yield chunk


def test_sse_chunk_idle_timeout_aborts_stalled_stream_quickly(monkeypatch):
    monkeypatch.setattr(model_providers, "_SSE_CHUNK_IDLE_TIMEOUT_SECONDS", 0.06)
    stream = _ChunkedAsyncStream([
        (0.0, b'data: {"id":"cmpl-1","choices":[{"index":0,"delta":{"content":"hi"}}]}\n\n'),
        (0.3, b"data: [DONE]\n\n"),
    ])
    transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=stream)
    )
    gateway = model_providers.ModelProviderHttpGateway(transport=transport)

    with pytest.raises(TimeoutError):
        asyncio.run(
            gateway.chat(
                api_url="http://127.0.0.1:7863/v1",
                api_key="test-key",
                model="global:deepseek-v4.1-flash",
                messages=[{"role": "user", "content": "hi"}],
                temperature=0.0,
                top_p=1.0,
                max_output_tokens=1024,
                response_format="json_object",
                api_path="/chat/completions",
                timeout_seconds=5.0,
                supports_reasoning=True,
            )
        )


def test_sse_active_stream_exceeding_single_idle_window_still_succeeds(monkeypatch):
    monkeypatch.setattr(model_providers, "_SSE_CHUNK_IDLE_TIMEOUT_SECONDS", 0.08)
    stream = _ChunkedAsyncStream([
        (0.03, b'data: {"id":"cmpl-1","choices":[{"index":0,"delta":{"content":"{"}}]}\n\n'),
        (0.03, b'data: {"id":"cmpl-1","choices":[{"index":0,"delta":{"content":"\\"ok\\":true"}}]}\n\n'),
        (0.03, b'data: {"id":"cmpl-1","choices":[{"index":0,"delta":{"content":"}"},"finish_reason":"stop"}]}\n\n'),
        (0.03, b"data: [DONE]\n\n"),
    ])
    transport = httpx.MockTransport(
        lambda _req: httpx.Response(200, headers={"Content-Type": "text/event-stream"}, stream=stream)
    )
    gateway = model_providers.ModelProviderHttpGateway(transport=transport)

    payload = asyncio.run(
        gateway.chat(
            api_url="http://127.0.0.1:7863/v1",
            api_key="test-key",
            model="global:deepseek-v4.1-flash",
            messages=[{"role": "user", "content": "hi"}],
            temperature=0.0,
            top_p=1.0,
            max_output_tokens=1024,
            response_format="json_object",
            api_path="/chat/completions",
            timeout_seconds=5.0,
            supports_reasoning=True,
        )
    )
    assert payload["choices"][0]["message"]["content"] == '{"ok":true}'


def test_layout_safe_error_and_lease_margin():
    assert "流式响应中途中断" in layout_stage._safe_error(ValueError("incomplete_sse_stream"))
    assert "流式响应返回上游错误" in layout_stage._safe_error(ValueError("sse_stream_error"))
    assert layout_stage._lease_seconds({"layout_binding": {"request_parameters": {"timeout_seconds": 600}}}) == 720
    assert layout_stage._lease_seconds({"layout_binding": {"request_parameters": {"timeout_seconds": 120}}}) == 600


def test_layout_fast_fails_on_non_retryable_402_without_burning_budget(monkeypatch):
    blocks, _payload = v4_sample()
    calls = 0

    class _Gateway:
        async def chat(self, **kwargs):
            nonlocal calls
            calls += 1
            raise _status_error(402)

    sleeps: list[float] = []
    layout, attempt = _locate_env(monkeypatch, blocks, _Gateway(), label_attempts=3)
    monkeypatch.setattr(layout, "_sleep", sleeps.append)

    with pytest.raises(ImportStageError) as caught:
        layout._locate_mineru(None, attempt, b"pdf")

    assert calls == 1
    assert attempt["external_calls"] == 1
    assert sleeps == []
    assert caught.value.code == "REGION_LAYOUT_TRANSPORT_FAILED"
    assert "HTTP 402" in caught.value.safe_message
    assert caught.value.retryable is False


def test_layout_backs_off_between_retryable_sse_interruptions(monkeypatch):
    blocks, _payload = v4_sample()
    calls = 0

    class _Gateway:
        async def chat(self, **kwargs):
            nonlocal calls
            calls += 1
            raise ValueError("incomplete_sse_stream")

    sleeps: list[float] = []
    layout, attempt = _locate_env(monkeypatch, blocks, _Gateway(), label_attempts=3)
    monkeypatch.setattr(layout, "_sleep", sleeps.append)

    with pytest.raises(ImportStageError) as caught:
        layout._locate_mineru(None, attempt, b"pdf")

    assert calls == 3
    assert len(sleeps) == 2
    assert sleeps[1] >= sleeps[0] > 0
    assert "流式响应中途中断" in caught.value.safe_message


def test_zjw_chat_preserves_unknown_sse_outcome_and_fast_fails_402(monkeypatch):
    sleep_mock = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep_mock)

    gateway_ok = SimpleNamespace(
        chat=AsyncMock(side_effect=[ValueError("incomplete_sse_stream"), {"choices": []}])
    )
    assert asyncio.run(question_llm._chat_with_retry(gateway_ok, cancelled=lambda: False, model="m")) == {"choices": []}
    assert gateway_ok.chat.await_count == 2
    assert sleep_mock.await_count == 1

    sleep_mock.reset_mock()
    gateway_exhausted = SimpleNamespace(
        chat=AsyncMock(side_effect=[ValueError("incomplete_sse_stream")] * 3)
    )
    with pytest.raises(ImportStageError) as unknown:
        asyncio.run(question_llm._chat_with_retry(gateway_exhausted, cancelled=lambda: False, model="m"))
    assert unknown.value.code == "ZJW_VISION_RESULT_UNKNOWN" and not unknown.value.retryable
    assert gateway_exhausted.chat.await_count == 3
    assert sleep_mock.await_count == 2

    sleep_mock.reset_mock()
    gateway_402 = SimpleNamespace(chat=AsyncMock(side_effect=_status_error(402)))
    with pytest.raises(ImportStageError) as caught:
        asyncio.run(question_llm._chat_with_retry(gateway_402, cancelled=lambda: False, model="m"))
    assert gateway_402.chat.await_count == 1
    assert sleep_mock.await_count == 0
    assert caught.value.retryable is False


def test_extract_transient_retry_recovers_from_sse_and_fast_fails_402(monkeypatch):
    sleep_mock = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep_mock)

    gateway_ok = SimpleNamespace(
        chat=AsyncMock(side_effect=[ValueError("incomplete_sse_stream"), {"choices": []}])
    )
    monkeypatch.setattr(extract_stage, "get_model_http_gateway", lambda: gateway_ok)
    assert asyncio.run(extract_stage._chat_with_transient_retry(model="m")) == {"choices": []}
    assert gateway_ok.chat.await_count == 2
    assert sleep_mock.await_count == 1

    sleep_mock.reset_mock()
    gateway_402 = SimpleNamespace(chat=AsyncMock(side_effect=_status_error(402)))
    monkeypatch.setattr(extract_stage, "get_model_http_gateway", lambda: gateway_402)
    with pytest.raises(httpx.HTTPStatusError):
        asyncio.run(extract_stage._chat_with_transient_retry(model="m"))
    assert gateway_402.chat.await_count == 1
    assert sleep_mock.await_count == 0
