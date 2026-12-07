"""组卷网抓取瞬时重试、OSError 规整、模型 429 重试与 WAF 受限识别回归测试。"""
from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock

import httpx
import pytest

from app.services.zjw import question_fetch, question_llm
from app.services.zjw.question_fetch import QuestionFetcher, ZjwQuestionFetchError, fetch_image
from app.services.zjw.restrictions import restriction_reason_from_html


class _FakeResolver:
    def __init__(self, failures: int = 0) -> None:
        self.calls = 0
        self.failures = failures

    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        del hostname, port
        self.calls += 1
        if self.calls <= self.failures:
            raise OSError("temporary dns failure")
        return ("93.184.216.34",)


@pytest.mark.asyncio
async def test_fetch_image_retries_transient_transport_and_503_errors(monkeypatch):
    """图片抓取遇到瞬时连接断开或 503 时自动重试并在第三次内恢复。"""
    monkeypatch.setattr(question_fetch, "_RETRY_DELAYS", (0.0, 0.0))
    attempts = 0
    png_bytes = b"\x89PNG\r\n\x1a\nok"

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx.ConnectError("transient network blip", request=request)
        if attempts == 2:
            return httpx.Response(503, request=request)
        return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"}, request=request)

    body = await fetch_image(
        "https://img.xkw.com/dksih/QBM/test.png",
        transport=httpx.MockTransport(handler),
        resolver=_FakeResolver(),
    )
    assert body == png_bytes
    assert attempts == 3


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,expected_code",
    [(403, "source_restricted"), (429, "source_restricted"), (404, "fetch_failed"), (302, "unsafe_redirect")],
)
async def test_fetch_image_does_not_retry_non_transient_status(monkeypatch, status, expected_code):
    """403/429/404/302 等非瞬时响应不进行重试，直接按既定错误码失败。"""
    monkeypatch.setattr(question_fetch, "_RETRY_DELAYS", (0.0, 0.0))
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        headers = {"location": "https://img.xkw.com/other.png"} if status == 302 else {}
        return httpx.Response(status, headers=headers, request=request)

    with pytest.raises(ZjwQuestionFetchError) as caught:
        await fetch_image(
            "https://img.xkw.com/dksih/QBM/test.png",
            transport=httpx.MockTransport(handler),
            resolver=_FakeResolver(),
        )
    assert caught.value.code == expected_code
    assert attempts == 1


@pytest.mark.asyncio
async def test_question_fetcher_html_retries_dns_oserror_and_wraps_exhausted_oserror(monkeypatch):
    """页面抓取遇到瞬时 DNS OSError 自动重试；耗尽后统一转为 ZjwQuestionFetchError(fetch_failed)。"""
    monkeypatch.setattr(question_fetch, "_RETRY_DELAYS", (0.0, 0.0))

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html><body>ok</body></html>", headers={"content-type": "text/html"}, request=request)

    flaky_resolver = _FakeResolver(failures=2)
    fetcher = QuestionFetcher(transport=httpx.MockTransport(handler), resolver=flaky_resolver)
    html = await fetcher._html("https://zujuan.xkw.com/11p12345.html", None)
    assert "ok" in html
    assert flaky_resolver.calls == 4  # 2 次 DNS 失败重试 + 第 3 次建连与请求各校验一次目标

    dead_resolver = _FakeResolver(failures=10)
    failing_fetcher = QuestionFetcher(transport=httpx.MockTransport(handler), resolver=dead_resolver)
    with pytest.raises(ZjwQuestionFetchError) as caught:
        await failing_fetcher._html("https://zujuan.xkw.com/11p12345.html", None)
    assert caught.value.code == "fetch_failed"
    assert dead_resolver.calls == 3


@pytest.mark.asyncio
async def test_zjw_vision_model_429_is_retried_once(monkeypatch):
    """单题视觉识别遇到上游 HTTP 429 瞬时限流时补试一次并恢复。"""
    request = httpx.Request("POST", "https://model.example/chat?token=private")
    response = httpx.Response(429, request=request)
    gateway = type("Gateway", (), {})()
    gateway.chat = AsyncMock(
        side_effect=[httpx.HTTPStatusError("private", request=request, response=response), {"ok": True}]
    )
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    assert await question_llm._chat_with_retry(gateway, cancelled=lambda: False) == {"ok": True}
    assert gateway.chat.await_count == 2


def test_aliyun_waf_challenge_page_is_classified_as_access_restricted():
    """含隐藏 textarea 的 Aliyun WAF 挑战页识别为 access_restricted（不触发脚本绕过，也不误报无法分题）。"""
    waf_html = (
        '<textarea id="renderData" style="display:none">{"l1":"var arg1=\'abc\';"}</textarea>'
        '<!doctype html><html><head><meta name="aliyun_waf_aa" content="1234"></head>'
        '<script>function reload(e){setCookie("acw_sc__v2",e)}</script></html>'
    )
    visible = '{"l1":"var arg1=\'abc\';"}'
    assert restriction_reason_from_html(visible, waf_html) == "access_restricted"

    normal_html = '<section class="exam-list"><div class="tk-quest-item quesroot"><div class="exam-item__cnt">1. 求值</div></div></section>'
    assert restriction_reason_from_html("1. 求值", normal_html) is None
