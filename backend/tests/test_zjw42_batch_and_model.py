"""批次失败确认和上游阶段日志的纯离线边界。"""
import asyncio
import logging
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import pytest

from app.services.imports.batch_execution import _require_failure_confirmation
from app.services.settings import usage_accounting as usage
from app.utils.errors import BusinessError, ErrorCode


@pytest.mark.parametrize("code,detail", [
    ("ZJW_ASSET_UNAVAILABLE", {"retryable": False}),
    ("ZJW_VISION_RESULT_UNKNOWN", None),
    ("ZJW_SOURCE_RESTRICTED", {"retryable": True}),
    ("ZJW_COOKIE_UNAVAILABLE", {}),
])
def test_old_retry_and_replayed_confirmation_do_not_reopen_failed_generation(code, detail):
    when = datetime.now(timezone.utc)
    item = SimpleNamespace(updated_at=when, error_code=code, error_detail=detail)
    with pytest.raises(BusinessError) as caught:
        _require_failure_confirmation(item, None)
    assert caught.value.code is ErrorCode.TASK_NOT_RETRYABLE
    with pytest.raises(BusinessError):
        _require_failure_confirmation(item, when - timedelta(microseconds=1))
    _require_failure_confirmation(item, when.astimezone(timezone(timedelta(hours=8))))


def test_transient_failure_keeps_ordinary_retry():
    item = SimpleNamespace(error_code="ZJW_ASSET_UNAVAILABLE", error_detail={"retryable": True})
    _require_failure_confirmation(item, None)


def _enable_logger_capture(monkeypatch: pytest.MonkeyPatch, logger_name: str) -> None:
    """解除 Alembic fileConfig 等前置配置留下的 disabled/propagate 阻断，确保 caplog 稳定捕获。"""
    current: logging.Logger | None = logging.getLogger(logger_name)
    while current is not None:
        monkeypatch.setattr(current, "disabled", False)
        monkeypatch.setattr(current, "propagate", True)
        current = current.parent


@pytest.mark.parametrize("exc,progress,phase", [
    (httpx.ConnectTimeout("secret-sample"), "request", "connect_timeout"),
    (httpx.PoolTimeout("secret-sample"), "request", "pool_timeout"),
    (httpx.WriteTimeout("secret-sample"), "request", "write_timeout"),
    (httpx.ReadTimeout("secret-sample"), "request", "response_headers_timeout"),
    (httpx.ReadTimeout("secret-sample"), "headers", "first_chunk_timeout"),
    (TimeoutError("secret-sample"), "stream", "stream_timeout"),
    (asyncio.CancelledError(), "stream", "cancelled"),
])
def test_safe_model_stages_do_not_change_billing_categories(exc, progress, phase, caplog, monkeypatch):
    context = usage.ModelCallContext(purpose="question_extract_vision", task_id=uuid.uuid4())
    rows = []
    marker = usage._pending.set(rows)
    _enable_logger_capture(monkeypatch, usage.logger.name)
    try:
        with caplog.at_level(logging.WARNING, logger=usage.logger.name), pytest.raises(type(exc)):
            with usage.observe_model_call(context, model="m", api_style="chat_completions", operation="production_chat") as recv:
                recv.progress = progress
                raise exc
    finally:
        usage._pending.reset(marker)
    assert len(rows) == 1
    assert rows[0].status == ("cancelled" if phase == "cancelled" else "upstream_timeout")
    assert f"phase={phase}" in caplog.text and str(context.logical_call_id) in caplog.text
    assert "secret-sample" not in caplog.text

@pytest.mark.parametrize(
    "kind",
    ["timeout", "stream", "http_500", "http_504", "http_502", "http_503", "connect", "rejected"],
)
async def test_approved_fallback_cannot_bypass_unknown_receipt_guard(monkeypatch, kind):
    from app.services.settings.provider_gateway import ModelProviderHttpGateway

    calls = []

    async def transport(request):
        calls.append(request.method)
        if kind == "timeout":
            raise httpx.ReadTimeout("secret", request=request)
        if kind == "connect":
            raise httpx.ConnectTimeout("secret", request=request)
        if kind == "stream":
            raise ValueError("incomplete_sse_stream")
        status_by_kind = {
            "http_500": 500,
            "http_504": 504,
            "http_502": 502,
            "http_503": 503,
            "rejected": 429,
        }
        return httpx.Response(status_by_kind[kind], request=request)

    gateway = ModelProviderHttpGateway(transport=httpx.MockTransport(transport), enable_fallback=True)
    lookups = []
    monkeypatch.setattr(gateway, "_load_approved_fallback", lambda *args, **kw: lookups.append(True))
    context = usage.ModelCallContext(purpose="question_extract_vision", binding_id=uuid.uuid4(), require_confirmed_failure=True)
    with pytest.raises((httpx.HTTPError, ValueError)):
        await gateway.chat(
            api_url="http://127.0.0.1:1/v1", api_key="test-only", model="m",
            messages=[{"role": "user", "content": "hi"}], context=context,
        )
    assert len(calls) == 1 and bool(lookups) == (
        kind in {"connect", "rejected", "http_502", "http_503"}
    )


async def test_model_slot_timeout_is_before_transfer(caplog, monkeypatch):
    from contextlib import asynccontextmanager

    from app.services.settings import provider_gateway
    from app.services.settings.provider_gateway import ModelProviderHttpGateway

    class Busy:
        @asynccontextmanager
        async def slot(self, **_):
            raise TimeoutError("secret-sample")
            yield

    gateway = ModelProviderHttpGateway(
        transport=httpx.MockTransport(lambda _: pytest.fail("must not reach transport")),
        concurrency_limiter=Busy(),
    )
    _enable_logger_capture(monkeypatch, provider_gateway.logger.name)
    with caplog.at_level(logging.WARNING, logger=provider_gateway.logger.name), pytest.raises(usage.BeforeModelSendTimeout):
        await gateway.chat(
            api_url="http://127.0.0.1:1/v1", api_key="test-only", model="m", messages=[],
            context=usage.ModelCallContext(purpose="question_extract_vision", require_confirmed_failure=True),
        )
    assert "phase=queue_timeout" in caplog.text and "model transfer" not in caplog.text


def test_asset_metadata_is_bounded_and_does_not_echo_external_text():
    from app.services.zjw.asset_diagnostics import describe, safe_diagnostic

    failure = SimpleNamespace(code="unexpected_content", request_kind="answer_endpoint", http_status=200,
                              content_type="secret-sample", response_bytes=42)
    detail = safe_diagnostic(failure, affected=[{"question_key": "secret-sample", "source_order": 7}])
    assert "secret-sample" not in str(detail)
    assert detail["content_type"] == "other" and detail["http_status"] == 200
    assert "非预期内容" in describe(detail)[1]


@pytest.mark.parametrize(("backup", "hint", "wait", "budget"), [
    ("https://MODEL.example:443/other", None, 1, 120),
    ("https://model.example/v2", "5", 5, 120),
    ("https://model.example/v2", "5", None, 4),
    ("https://backup.example/v1", None, 0, 120),
    ("https://model.example/v1", "90", None, 120),
])
async def test_confirmed_vision_fallback_respects_same_gateway_wait(monkeypatch, backup, hint, wait, budget):
    from unittest.mock import AsyncMock
    from app.services.settings.provider_gateway import ModelProviderHttpGateway, _ApprovedFallbackTarget

    request = httpx.Request("POST", "https://model.example/v1")
    headers = {"retry-after": hint} if hint else {}
    error = httpx.HTTPStatusError("private", request=request, response=httpx.Response(502, headers=headers))
    target = _ApprovedFallbackTarget(
        provider_id=uuid.uuid4(), revision_id=uuid.uuid4(), api_url=backup, api_key="fake",
        api_style="chat_completions", custom_headers={}, model="backup", max_output_tokens=100,
        default_thinking_level=None, supports_reasoning=False, parameters={},
    )
    gateway = ModelProviderHttpGateway(enable_fallback=True)
    attempt = AsyncMock(side_effect=[error, "ok"])
    sleep = AsyncMock()
    monkeypatch.setattr(gateway, "_execute_chat_attempt", attempt)
    monkeypatch.setattr(gateway, "_load_approved_fallback", lambda *a, **kw: target)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    call = gateway.chat(
        api_url="https://model.example/v1", api_key="fake", model="primary", messages=[], timeout_seconds=budget,
        context=usage.ModelCallContext(purpose="question_extract_vision", binding_id=uuid.uuid4(),
                                       require_confirmed_failure=True),
    )
    if wait is None:
        with pytest.raises(httpx.HTTPStatusError):
            await call
        assert attempt.await_count == 1
    else:
        assert await call == "ok" and attempt.await_count == 2
    assert [item.args[0] for item in sleep.await_args_list] == ([wait] if wait else [])
