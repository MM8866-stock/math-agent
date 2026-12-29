"""组卷网抓取瞬时重试、OSError 规整、模型 429 重试与 WAF 受限识别回归测试。"""
from __future__ import annotations

import asyncio
import base64
import logging
import threading
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import httpx
import pytest

from app.services.zjw import collector, javascript_challenge, question_fetch, question_llm, source_gate
from app.services.zjw.javascript_challenge import ChallengeCookie, JavaScriptChallengeResult
from app.services.zjw.question_fetch import QuestionFetcher, ZjwQuestionFetchError, fetch_image
from app.services.zjw.restrictions import challenge_reason, page_restriction

_PNG_1X1 = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


@pytest.fixture(autouse=True)
def _isolate_zjw_source_gate(monkeypatch, tmp_path):
    """确保 --noconftest 运行时同样隔离 zjw source_gate，不污染工作树存储目录。"""
    from app.services.zjw import source_gate

    monkeypatch.setattr(source_gate, "_root", lambda: tmp_path / "zjw_source_gate")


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
    sleeps: list[float] = []

    async def record_sleep(delay: float, *, deadline=None, cancel_requested=None) -> None:
        del deadline
        if cancel_requested is not None and cancel_requested():
            raise ZjwQuestionFetchError("cancelled")
        sleeps.append(delay)

    monkeypatch.setattr(question_fetch, "_interruptible_sleep", record_sleep)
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
    assert len(sleeps) == 2
    assert 0.5 <= sleeps[0] <= 0.625
    assert 1.5 <= sleeps[1] <= 1.75
    assert sleeps[1] > sleeps[0]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,expected_code",
    [(403, "source_restricted"), (429, "source_restricted"), (404, "fetch_failed"), (302, "unsafe_redirect")],
)
async def test_fetch_image_does_not_retry_non_transient_status(monkeypatch, status, expected_code):
    """403/429/404/302 等非瞬时响应不进行重试，直接按既定错误码失败。"""
    sleeps: list[float] = []

    async def record_sleep(delay: float, *, deadline=None, cancel_requested=None) -> None:
        del deadline, cancel_requested
        sleeps.append(delay)

    monkeypatch.setattr(question_fetch, "_interruptible_sleep", record_sleep)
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
    assert sleeps == []


@pytest.mark.asyncio
async def test_question_fetcher_html_retries_dns_oserror_and_wraps_exhausted_oserror(monkeypatch):
    """页面抓取遇到瞬时 DNS OSError 自动重试；耗尽后统一转为 ZjwQuestionFetchError(fetch_failed)。"""
    sleeps: list[float] = []

    async def record_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", record_sleep)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text="<html><body>ok</body></html>", headers={"content-type": "text/html"}, request=request)

    flaky_resolver = _FakeResolver(failures=2)
    fetcher = QuestionFetcher(transport=httpx.MockTransport(handler), resolver=flaky_resolver)
    html = await fetcher._html("https://zujuan.xkw.com/11p12345.html", None)
    assert "ok" in html
    assert flaky_resolver.calls == 4  # 2 次 DNS 失败重试 + 第 3 次建连与请求各校验一次目标
    assert sleeps == list(question_fetch._RETRY_DELAYS)

    sleeps.clear()
    dead_resolver = _FakeResolver(failures=10)
    failing_fetcher = QuestionFetcher(transport=httpx.MockTransport(handler), resolver=dead_resolver)
    with pytest.raises(ZjwQuestionFetchError) as caught:
        await failing_fetcher._html("https://zujuan.xkw.com/11p12345.html", None)
    assert caught.value.code == "fetch_failed"
    assert dead_resolver.calls == 3
    assert sleeps == list(question_fetch._RETRY_DELAYS)


@pytest.mark.asyncio
async def test_zjw_vision_model_429_recovers_on_first_retry(monkeypatch):
    """单题视觉识别遇到上游 HTTP 429 瞬时限流时补试一次并恢复。"""
    request = httpx.Request("POST", "https://model.example/chat?token=private")
    response = httpx.Response(429, request=request)
    gateway = SimpleNamespace(chat=AsyncMock(
        side_effect=[httpx.HTTPStatusError("private", request=request, response=response), {"ok": True}]
    ))
    sleep_mock = AsyncMock()
    monkeypatch.setattr(asyncio, "sleep", sleep_mock)
    assert await question_llm._chat_with_retry(gateway, cancelled=lambda: False) == {"ok": True}
    assert gateway.chat.await_count == 2
    assert sleep_mock.await_count == 1
    assert sleep_mock.await_args is not None and sleep_mock.await_args.args[0] > 0


def test_waf_challenge_and_page_kind_are_judged_by_structure_only():
    """校验页按 meta/脚本结构识别；正常页以题目节点或列表容器为准，可见文字不参与判定。"""
    waf_html = (
        '<textarea id="renderData" style="display:none">{"l1":"var arg1=\'abc\';"}</textarea>'
        '<!doctype html><html><head><meta name="aliyun_waf_aa" content="1234"></head>'
        '<script>function reload(e){setCookie("acw_sc__v2",e)}</script></html>'
    )
    check_html = '<html><body onload="check()"><input type="hidden" id="parm_0" value="1"><script>function check(){}</script></body></html>'
    assert challenge_reason(waf_html) == "javascript_challenge"
    assert challenge_reason(check_html) == "javascript_challenge"
    assert challenge_reason('<html><head><meta name="aliyun_waf_bb" content="1"></head><body>拦截</body></html>') == "access_restricted"
    assert page_restriction(waf_html, "paper") == "javascript_challenge"

    normal_html = '<section class="exam-list"><div class="tk-quest-item quesroot"><div class="exam-item__cnt">1. 求值</div></div></section>'
    assert page_restriction(normal_html + waf_html, "paper") is None
    assert page_restriction('<section class="exam-box"><div class="empty-ques-list">没有试卷</div></section>', "list") is None
    # 缺少预期结构时如实报告结构不符，不按文字猜测登录、验证码或频率限制。
    for text in ("请先登录", "请输入验证码", "访问过于频繁", "forbidden"):
        assert page_restriction(f"<html><body>{text}</body></html>", "paper") == "unexpected_page"
        assert page_restriction(f"<html><body>{text}</body></html>", "list") == "unexpected_page"


def test_english_paper_option_text_is_not_access_restricted():
    """英语试卷选项含 forbidden、access denied、请先登录等文字时，带题目节点的页面仍是正常页。"""
    paper = (
        '<div class="tk-quest-item"><div class="exam-item__cnt">52. A．forbidden B．functioned '
        'access denied 请先登录 请输入验证码</div></div>'
    )
    assert page_restriction(paper, "paper") is None
    assert challenge_reason(paper) is None


def test_question_fetcher_prefetch_reuses_single_host_resolve_and_deduplicates_urls(monkeypatch):
    """整卷预取按主机仅解析一次 DNS、去重重复 URL，且后续 fetch_image 直接命中内存缓存零网络请求。"""
    monkeypatch.setattr(question_fetch, "_RETRY_DELAYS", (0.0, 0.0))
    png_bytes = b"\x89PNG\r\n\x1a\nok"
    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"}, request=request)

    resolver = _FakeResolver()
    fetcher = QuestionFetcher(transport=httpx.MockTransport(handler), resolver=resolver, enable_disk_cache=False)
    urls = [
        "https://staticzujuan.xkw.com/quesimg/Upload/formula/a.png",
        "https://staticzujuan.xkw.com/quesimg/Upload/formula/b.png",
        "https://staticzujuan.xkw.com/quesimg/Upload/formula/a.png",
        "https://img.xkw.com/dksih/QBM/fig1.png",
        "https://img.xkw.com/dksih/QBM/fig1.png",
    ]
    assert fetcher.prefetch_images(urls) is None
    assert len(fetcher._image_cache) == 3
    assert resolver.calls == 2  # staticzujuan.xkw.com + img.xkw.com 各解析一次
    assert len(requested_urls) == 3  # 5 个引用去重后仅发 3 次请求
    # 后续逐题读取直接命中内存缓存，不再发任何网络请求
    for url in urls:
        assert fetcher.fetch_image(url, None) == png_bytes
    assert len(requested_urls) == 3


def test_formula_disk_cache_reuses_across_fetchers_and_skips_content_or_query_urls(monkeypatch, tmp_path):
    """跨任务仅缓存无 query 的不可变 formula_asset；content_asset 与带 query 的链接绝不落盘缓存。"""
    from app.config import settings

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    png_bytes = _PNG_1X1
    requested_urls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested_urls.append(str(request.url))
        return httpx.Response(200, content=png_bytes, headers={"content-type": "image/png"}, request=request)

    formula_url = "https://staticzujuan.xkw.com/quesimg/Upload/formula/shared-alpha.png"
    signed_formula_url = "https://staticzujuan.xkw.com/quesimg/Upload/formula/shared-alpha.png?token=secret"
    content_url = "https://img.xkw.com/dksih/QBM/fig.png"

    fetcher1 = QuestionFetcher(transport=httpx.MockTransport(handler), resolver=_FakeResolver(), enable_disk_cache=True)
    assert fetcher1.fetch_image(formula_url, None) == png_bytes
    assert fetcher1.fetch_image(signed_formula_url, None) == png_bytes
    assert fetcher1.fetch_image(content_url, None) == png_bytes
    assert len(requested_urls) == 3

    # 新建第二个任务 fetcher：纯公式图命中磁盘缓存零网络请求，其余两类继续走网络
    fetcher2 = QuestionFetcher(transport=httpx.MockTransport(handler), resolver=_FakeResolver(), enable_disk_cache=True)
    assert fetcher2.fetch_image(formula_url, None) == png_bytes
    assert len(requested_urls) == 3
    assert fetcher2.fetch_image(signed_formula_url, None) == png_bytes
    assert fetcher2.fetch_image(content_url, None) == png_bytes
    assert len(requested_urls) == 5


@pytest.mark.offline_e2e
def test_batch_question_render_session_reuses_single_browser_and_enforces_limits():
    """单卷批量渲染会话复用同一个浏览器进程渲染多题（含长题降 DPR 与超限拒绝）并在退出时彻底清理。"""
    import fitz

    from app.services.zjw.question_render import QuestionRenderSession, ZjwQuestionRenderError

    with QuestionRenderSession() as session:
        img1 = session.render(question_llm._document("<p>1. 求 $1 + 1$</p>"))
        pid1 = session._proc.pid if session._proc is not None else None
        assert pid1 is not None
        pix1 = fitz.Pixmap(img1)
        assert pix1.width == 1832

        # 超长合法题在同一浏览器进程内自适应降 DPR
        img2 = session.render(question_llm._document("<div style='height:3600px'>统计大表</div>"))
        assert session._proc is not None and session._proc.pid == pid1
        pix2 = fitz.Pixmap(img2)
        assert 916 <= pix2.width < 1832 and pix2.width * pix2.height <= 8_000_000

        # 超出 1x 像素上限报错但不破坏会话，后续题目继续复用同一进程
        with pytest.raises(ZjwQuestionRenderError, match="超出像素上限"):
            session.render(question_llm._document("<div style='height:10000px'>异常超长</div>"))
        img3 = session.render(question_llm._document("<p>3. 正常续渲</p>"))
        assert session._proc is not None and session._proc.pid == pid1
        assert img3.startswith(b"\x89PNG\r\n\x1a\n")
        assert session._browser_pid is not None
        proc = session._proc
    assert proc.poll() is not None
    assert session._browser_pid is None


@pytest.mark.offline_e2e
def test_batch_question_render_cancel_closes_process_and_clears_browser_pid():
    """批量协议在写入前响应取消时关闭 Node 进程并清空 browser_pid，不留下未读管道。"""
    from app.services.zjw.question_render import QuestionRenderSession, ZjwQuestionRenderError

    session = QuestionRenderSession()
    calls = {"count": 0}

    def cancel_requested() -> bool:
        calls["count"] += 1
        return calls["count"] >= 2

    with pytest.raises(ZjwQuestionRenderError):
        session.render(question_llm._document("<p>cancel</p>"), cancel_requested=cancel_requested)
    assert session._proc is None
    assert session._browser_pid is None
    session.close()


@pytest.mark.offline_e2e
def test_question_render_batch_uses_file_protocol_and_preserves_input_order():
    """真实 Node 批量协议按输入顺序返回并通过临时文件交付 PNG。"""
    from app.services.zjw.question_render import QuestionRenderSession

    with QuestionRenderSession() as session:
        rendered = session.render_batch([
            ("q2", question_llm._document("<p>第二题</p>")),
            ("q1", question_llm._document("<p>第一题</p>")),
        ], concurrency=2)
        assert list(rendered) == ["q2", "q1"]
        assert all(content.startswith(b"\x89PNG\r\n\x1a\n") for content in rendered.values())


def test_worker_render_session_pool_reuses_healthy_session_and_destroys_failed_one(monkeypatch):
    """常驻池正常归还后复用；借用范围异常会关闭并丢弃该会话。"""
    from app.services.zjw import question_render

    question_render._close_pooled_render_session()
    created = []

    class FakeSession:
        def __init__(self):
            self._proc = None
            self.closed = False
            created.append(self)

        def close(self):
            self.closed = True

    monkeypatch.setattr(question_render, "QuestionRenderSession", FakeSession)
    with question_render.acquire_render_session() as first:
        pass
    with question_render.acquire_render_session() as second:
        assert second is first
    with pytest.raises(RuntimeError, match="broken protocol"):
        with question_render.acquire_render_session() as failed:
            assert failed is first
            raise RuntimeError("broken protocol")
    assert cast(Any, first).closed is True
    with question_render.acquire_render_session() as replacement:
        assert replacement is not first
    question_render._close_pooled_render_session()


def test_truncated_formula_png_is_not_written_and_corrupt_cache_is_replaced(monkeypatch, tmp_path):
    """截断 PNG 绝不落盘；已损坏缓存读取时静默删除并回源，成功后再写回完整图片。"""
    from app.config import settings

    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    formula_url = "https://staticzujuan.xkw.com/quesimg/Upload/formula/truncated.png"
    target = question_fetch._formula_cache_path(formula_url)
    assert target is not None
    truncated = _PNG_1X1[:30]

    def truncated_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=truncated, headers={"content-type": "image/png"}, request=request)

    fetcher = QuestionFetcher(
        transport=httpx.MockTransport(truncated_handler), resolver=_FakeResolver(), enable_disk_cache=True
    )
    assert fetcher.fetch_image(formula_url, None) == truncated
    assert not target.exists()

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(truncated)
    requested: list[str] = []

    def good_handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, content=_PNG_1X1, headers={"content-type": "image/png"}, request=request)

    repaired = QuestionFetcher(
        transport=httpx.MockTransport(good_handler), resolver=_FakeResolver(), enable_disk_cache=True
    )
    assert repaired.fetch_image(formula_url, None) == _PNG_1X1
    assert len(requested) == 1
    assert target.read_bytes() == _PNG_1X1


def test_prefetch_source_restricted_stops_remaining_host_urls(monkeypatch):
    """预取遇到 403/429 时立即中止该主机剩余窗口并向上抛 source_restricted。"""
    monkeypatch.setattr(question_fetch, "_RETRY_DELAYS", (0.0, 0.0))
    monkeypatch.setattr(question_fetch, "_PREFETCH_WINDOW", 2)
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(403, request=request)

    fetcher = QuestionFetcher(
        transport=httpx.MockTransport(handler), resolver=_FakeResolver(), enable_disk_cache=False
    )
    urls = [f"https://img.xkw.com/dksih/QBM/{index}.png" for index in range(5)]
    with pytest.raises(ZjwQuestionFetchError) as caught:
        fetcher.prefetch_images(urls)
    assert caught.value.code == "source_restricted"
    assert 0 < len(requested) <= 2


def test_prefetch_skips_invalid_urls_without_affecting_valid_group(monkeypatch):
    """逐条非法 URL 只跳过自身；同组合法 URL 仍按 (hostname, port) 正常预取。"""
    monkeypatch.setattr(question_fetch, "_RETRY_DELAYS", (0.0, 0.0))
    valid = "https://img.xkw.com/dksih/QBM/valid.png"
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, content=_PNG_1X1, headers={"content-type": "image/png"}, request=request)

    fetcher = QuestionFetcher(
        transport=httpx.MockTransport(handler), resolver=_FakeResolver(), enable_disk_cache=False
    )
    fetcher.prefetch_images([
        valid,
        "http://img.xkw.com/dksih/QBM/plain.png",
        "https://user:pass@img.xkw.com/dksih/QBM/userinfo.png",
        "https://img.xkw.com:70000/dksih/QBM/port.png",
    ])
    assert requested == [valid]
    assert list(fetcher._image_cache) == [valid]


def test_prefetch_stops_after_memory_budget(monkeypatch):
    """预取达到内存字节预算后停止继续请求，剩余图片留给逐题按需抓取。"""
    monkeypatch.setattr(question_fetch, "_RETRY_DELAYS", (0.0, 0.0))
    monkeypatch.setattr(question_fetch, "_PREFETCH_WINDOW", 1)
    monkeypatch.setattr(question_fetch, "_MAX_MEMORY_CACHE_BYTES", 10)
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(str(request.url))
        return httpx.Response(200, content=b"12345", headers={"content-type": "image/png"}, request=request)

    fetcher = QuestionFetcher(
        transport=httpx.MockTransport(handler), resolver=_FakeResolver(), enable_disk_cache=False
    )
    urls = [f"https://staticzujuan.xkw.com/quesimg/Upload/formula/{index}.png" for index in range(3)]
    fetcher.prefetch_images(urls)
    assert len(requested) == 2
    assert len(fetcher._image_cache) == 2


@pytest.mark.asyncio
async def test_pinned_backend_rejects_port_mismatch():
    """传输层同时钉扎主机名与端口，端口不符时拒绝连接。"""
    from app.services.safe_http import ResolvedHttpsTarget, _PinnedBackend

    target = ResolvedHttpsTarget(
        url="https://img.xkw.com/dksih/QBM/test.png",
        hostname="img.xkw.com",
        port=443,
        addresses=("93.184.216.34",),
    )
    backend = _PinnedBackend(target)
    with pytest.raises(OSError, match="unexpected_connection_target"):
        await backend.connect_tcp("img.xkw.com", 8443)


def test_student_pause_keys_only_include_questions_with_page_host_images(monkeypatch):
    """学生版仅对仍含 zujuan.xkw.com 主站图片的题目限速，CDN 图片题目跳过题间休眠。"""
    questions = [
        {"question_key": "page", "content_html": '<img src="https://zujuan.xkw.com/a.png">'},
        {"question_key": "cdn", "content_html": '<img src="https://img.xkw.com/b.png">'},
        {"question_key": "missing", "content_html": '<img src="https://zujuan.xkw.com/c.png" data-zjw-missing-asset="1">'},
    ]
    assert question_llm._page_host_image_question_keys(questions) == {"page"}
    assert question_llm._should_pause_between_questions("student", "page", {"page"}) is False
    monkeypatch.setenv("ZJW_QUESTION_PAUSE_ENABLED", "1")
    assert question_llm._should_pause_between_questions("student", "page", {"page"}) is True
    assert question_llm._should_pause_between_questions("student", "cdn", {"page"}) is False
    assert question_llm._should_pause_between_questions("annotated", "cdn", set()) is True


def test_answer_prefetch_is_concurrent_reuses_base_and_keeps_answer_cookie_free(monkeypatch):
    """答案预取并发执行 check+图片下载，base 只取一次且答案域请求不携带主站 Cookie。

    并发度受组卷网全局准入门控限制：解析授权 json 全局最多 2 个在途，因此即便本地
    预取并发设为 3，实测 check_ques_parse 峰值也只能到 2（见 source_gate 的 json 上限）。
    """
    monkeypatch.setenv("ZJW_ANSWER_PREFETCH_CONCURRENCY", "3")
    active = 0
    peak = 0
    base_calls = 0
    answer_cookies: list[str | None] = []
    reached_peak: asyncio.Event | None = None

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active, peak, base_calls, reached_peak
        if request.url.path == "/zujuan-api/base":
            base_calls += 1
            return httpx.Response(
                200,
                text='window.answerAndParse="https://imzujuan.xkw.com/answer";',
                headers={"content-type": "application/javascript"},
                request=request,
            )
        if request.url.path == "/zujuan-api/check_ques_parse":
            assert "user_token=secret" in request.headers.get("cookie", "")
            if reached_peak is None:
                reached_peak = asyncio.Event()
            active += 1
            peak = max(peak, active)
            if active >= 2:
                reached_peak.set()
            try:
                await asyncio.wait_for(reached_peak.wait(), timeout=2.0)
            finally:
                active -= 1
            question = request.content.decode().split("quesId=")[1].split("&", 1)[0]
            return httpx.Response(200, json={"key": f"key-{question}"}, request=request)
        answer_cookies.append(request.headers.get("cookie"))
        return httpx.Response(
            200, content=_PNG_1X1, headers={"content-type": "image/png"}, request=request,
        )

    fetcher = QuestionFetcher(
        transport=httpx.MockTransport(handler), resolver=_FakeResolver(), enable_disk_cache=False,
    )
    urls = [f"https://zujuan.xkw.com/11q{index}.html" for index in range(1, 5)]
    fetcher.prefetch_answers(urls, "user_token=secret; bankId=11")

    assert peak == 2
    assert base_calls == 1
    assert answer_cookies == [None] * 4
    request_count = len(answer_cookies)
    assert fetcher.fetch_answer(urls[0], "", None) == _PNG_1X1
    assert len(answer_cookies) == request_count


@pytest.mark.parametrize("status", [403, 429])
def test_answer_prefetch_restricted_response_cancels_siblings(status):
    """任一权限请求受限时向上熔断，未拿到信号量的兄弟任务不会继续发请求。"""
    checks = 0

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal checks
        if request.url.path == "/zujuan-api/base":
            return httpx.Response(
                200,
                text='window.answerAndParse="https://imzujuan.xkw.com/answer";',
                headers={"content-type": "application/javascript"},
                request=request,
            )
        if request.url.path == "/zujuan-api/check_ques_parse":
            checks += 1
            if checks == 1:
                return httpx.Response(status, request=request)
            await asyncio.wait_for(asyncio.Event().wait(), timeout=2.0)
        return httpx.Response(200, content=_PNG_1X1, headers={"content-type": "image/png"}, request=request)

    fetcher = QuestionFetcher(
        transport=httpx.MockTransport(handler), resolver=_FakeResolver(), enable_disk_cache=False,
    )
    urls = [f"https://zujuan.xkw.com/11q{index}.html" for index in range(1, 8)]
    with pytest.raises(ZjwQuestionFetchError) as caught:
        fetcher.prefetch_answers(urls, "user_token=secret; bankId=11")
    assert caught.value.code == "source_restricted"
    assert checks <= 6


PAPER_OK = "<div class='tk-quest-item'><div class='exam-item__cnt'>ok</div></div>"
CHECK_PAGE = (
    '<html><body onload="check()"><input type="hidden" id="parm_0" value="1">'
    "<script>function check(){}</script></body></html>"
)


def _waf_challenge_html() -> str:
    return (
        '<textarea id="renderData" style="display:none">{"l1":"var arg1=\'abc\';"}</textarea>'
        '<!doctype html><html><head><meta name="aliyun_waf_aa" content="1234"></head>'
        '<script>function reload(e){document.cookie="acw_sc__v2="+e+";path=/";location.reload(true);}</script>'
        "</html>"
    )


def test_fetch_answer_renews_waf_challenge_updates_acw_cookies_protects_auth_and_reuses_session(monkeypatch, caplog):
    """单题 check_ques_parse 命中 WAF 挑战时离线续签、覆盖旧 acw Cookie、保护鉴权凭据，且后续题目直接复用。"""
    challenge_sleeps: list[float] = []

    async def record_sleep(delay: float, *, deadline=None, cancel_requested=None) -> None:
        del deadline
        if cancel_requested is not None and cancel_requested():
            raise ZjwQuestionFetchError("cancelled")
        challenge_sleeps.append(delay)

    monkeypatch.setattr(question_fetch, "_interruptible_sleep", record_sleep)
    stale_header = "user_token=secret-auth; zujuan-core=core-auth; bankId=11; acw_sc__v2=stale-v2; acw_tc=stale-tc"
    runner_calls: list[dict[str, str]] = []
    check_requests: list[dict[str, str]] = []
    base_cookies: list[str] = []
    answer_cookies: list[str | None] = []

    class FakeChallengeRunner:
        def resolve(self, *, url: str, html: str, user_agent: str, cancel_requested=None):
            del cancel_requested
            runner_calls.append({"url": url, "html": html, "user_agent": user_agent})
            return JavaScriptChallengeResult(
                cookies=(
                    ChallengeCookie("acw_sc__v2", "fresh-v2"),
                    ChallengeCookie("user_token", "evil-token"),
                    ChallengeCookie("zujuan-core", "evil-core"),
                    ChallengeCookie("bankId", "99"),
                )
            )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/zujuan-api/check_ques_parse":
            cookie = request.headers.get("cookie", "")
            check_requests.append({"cookie": cookie, "ua": request.headers.get("user-agent", "")})
            assert "user_token=secret-auth" in cookie
            assert "zujuan-core=core-auth" in cookie
            assert "bankId=11" in cookie
            assert "evil-token" not in cookie
            assert "evil-core" not in cookie
            assert "bankId=99" not in cookie
            assert "header-evil" not in cookie
            assert "cross-domain" not in cookie
            if "acw_sc__v2=fresh-v2" in cookie and "acw_tc=fresh-tc" in cookie:
                assert "stale-v2" not in cookie
                assert "stale-tc" not in cookie
                question = request.content.decode().split("quesId=")[1].split("&", 1)[0]
                return httpx.Response(200, json={"key": f"secret-key-{question}"}, request=request)
            return httpx.Response(
                200,
                text=_waf_challenge_html(),
                headers=[
                    ("content-type", "text/html; charset=utf-8"),
                    ("set-cookie", "acw_tc=fresh-tc; Path=/; HttpOnly"),
                    ("set-cookie", "user_token=header-evil; Path=/"),
                    ("set-cookie", "acw_sc__v3=cross-domain; Domain=evil.example; Path=/"),
                ],
                request=request,
            )
        if request.url.path == "/zujuan-api/base":
            base_cookies.append(request.headers.get("cookie", ""))
            return httpx.Response(
                200,
                text='window.answerAndParse="https://imzujuan.xkw.com/answer";',
                headers={"content-type": "application/javascript"},
                request=request,
            )
        answer_cookies.append(request.headers.get("cookie"))
        return httpx.Response(200, content=_PNG_1X1, headers={"content-type": "image/png"}, request=request)

    fetcher = QuestionFetcher(
        transport=httpx.MockTransport(handler),
        resolver=_FakeResolver(),
        challenge_runner=FakeChallengeRunner(),
        enable_disk_cache=False,
    )
    with caplog.at_level(logging.INFO, logger=question_fetch.__name__):
        assert fetcher.fetch_answer("https://zujuan.xkw.com/11q1.html", "", stale_header) == _PNG_1X1
        # 后续题目即使仍传入磁盘上的旧 header，也应复用内存中新续签的挑战 Cookie，不再触发 challenge_runner。
        assert fetcher.fetch_answer("https://zujuan.xkw.com/11q2.html", "", stale_header) == _PNG_1X1

    assert len(runner_calls) == 1
    assert len(challenge_sleeps) == 1
    assert 0 < challenge_sleeps[0] <= question_fetch._CHALLENGE_RETRY_INTERVAL_SECONDS
    assert runner_calls[0]["url"] == "https://zujuan.xkw.com/zujuan-api/check_ques_parse"
    assert runner_calls[0]["user_agent"] == collector.DEFAULT_USER_AGENT
    assert runner_calls[0]["user_agent"] == check_requests[0]["ua"]
    assert len(check_requests) == 3
    assert len(base_cookies) == 1
    assert "acw_sc__v2=fresh-v2" in base_cookies[0] and "acw_tc=fresh-tc" in base_cookies[0]
    assert answer_cookies == [None, None]
    for secret in ("secret-auth", "core-auth", "fresh-v2", "fresh-tc", "secret-key-1", "secret-key-2"):
        assert secret not in caplog.text


@pytest.mark.asyncio
async def test_check_parse_challenge_failure_auth_only_and_cancel_interrupt(monkeypatch):
    """续签失败或仅返回鉴权键时抛 source_restricted；等待期间取消可及时中断。"""
    monkeypatch.setattr(question_fetch, "_CHALLENGE_RETRY_INTERVAL_SECONDS", 0.0)
    header = "user_token=secret-auth; bankId=11; acw_sc__v2=stale-v2"
    check_calls = 0

    def waf_handler(request: httpx.Request) -> httpx.Response:
        nonlocal check_calls
        check_calls += 1
        return httpx.Response(
            200,
            text=_waf_challenge_html(),
            headers={"content-type": "text/html"},
            request=request,
        )

    none_runner = SimpleNamespace(resolve=lambda **_: None)
    fetcher_none = QuestionFetcher(
        transport=httpx.MockTransport(waf_handler),
        resolver=_FakeResolver(),
        challenge_runner=none_runner,
        enable_disk_cache=False,
    )
    with pytest.raises(ZjwQuestionFetchError) as caught_none:
        await fetcher_none._answer("https://zujuan.xkw.com/11q1.html", header)
    assert caught_none.value.code == "source_restricted"
    assert caught_none.value.request_kind == "json"
    assert caught_none.value.http_status == 200
    assert check_calls == 1
    # 续签失败会全局暂停来源；本用例三段互相独立，先显式恢复再跑下一段。
    assert source_gate.resume()

    auth_only_runner = SimpleNamespace(
        resolve=lambda **_: JavaScriptChallengeResult(cookies=(ChallengeCookie("user_token", "evil"),))
    )
    fetcher_auth_only = QuestionFetcher(
        transport=httpx.MockTransport(waf_handler),
        resolver=_FakeResolver(),
        challenge_runner=auth_only_runner,
        enable_disk_cache=False,
    )
    with pytest.raises(ZjwQuestionFetchError) as caught_auth:
        await fetcher_auth_only._answer("https://zujuan.xkw.com/11q2.html", header)
    assert caught_auth.value.code == "source_restricted"
    assert check_calls == 2
    assert "user_token=secret-auth" in (fetcher_auth_only.page_cookie or "")
    assert "evil" not in (fetcher_auth_only.page_cookie or "")
    assert source_gate.resume()

    # 验证重试等待遵守 cancel_requested 中断，不必等满重试间隔。
    monkeypatch.setattr(question_fetch, "_CHALLENGE_RETRY_INTERVAL_SECONDS", 5.0)
    cancel_checks = 0

    def cancel_after_one_tick() -> bool:
        nonlocal cancel_checks
        cancel_checks += 1
        return cancel_checks >= 3

    good_runner = SimpleNamespace(
        resolve=lambda **_: JavaScriptChallengeResult(cookies=(ChallengeCookie("acw_sc__v2", "fresh-v2"),))
    )
    fetcher_cancel = QuestionFetcher(
        transport=httpx.MockTransport(waf_handler),
        resolver=_FakeResolver(),
        challenge_runner=good_runner,
        enable_disk_cache=False,
    )
    fetcher_cancel._answer_credentials(header, {"11"})
    loop = asyncio.get_running_loop()
    started = loop.time()
    with pytest.raises(ZjwQuestionFetchError) as caught_cancel:
        await fetcher_cancel._check_answer_key(
            check_url="https://zujuan.xkw.com/zujuan-api/check_ques_parse",
            detail_url="https://zujuan.xkw.com/11q3.html",
            bank="11",
            question="3",
            cancel_requested=cancel_after_one_tick,
        )
    assert caught_cancel.value.code == "cancelled"
    assert loop.time() - started < 1.0


def _enable_logger_capture(monkeypatch: pytest.MonkeyPatch, logger_name: str) -> None:
    """解除 Alembic fileConfig 等前置配置留下的 disabled/propagate 阻断，确保 caplog 稳定捕获。"""
    current: logging.Logger | None = logging.getLogger(logger_name)
    while current is not None:
        monkeypatch.setattr(current, "disabled", False)
        monkeypatch.setattr(current, "propagate", True)
        current = current.parent


@pytest.mark.asyncio
async def test_cancellation_drains_failed_worker_without_logging_exception_text(caplog, monkeypatch):
    loop = asyncio.get_running_loop()
    started = asyncio.Event()
    release_worker = threading.Event()
    saw_cancellation = threading.Event()
    secret = "synthetic-cookie-secret"

    def resolve(*, url, html, user_agent, cancel_requested):
        loop.call_soon_threadsafe(started.set)
        if not release_worker.wait(timeout=3):
            raise TimeoutError("test did not release worker")
        if cancel_requested():
            saw_cancellation.set()
        raise ValueError(secret)

    _enable_logger_capture(monkeypatch, javascript_challenge.__name__)
    with caplog.at_level("DEBUG", logger=javascript_challenge.__name__):
        task = asyncio.create_task(javascript_challenge.resolve_javascript_challenge(
            SimpleNamespace(resolve=resolve),
            url="https://example.invalid",
            html="<html></html>",
            user_agent="test-worker",
        ))
        try:
            await asyncio.wait_for(started.wait(), timeout=3)
            task.cancel("caller cancelled")
            loop.call_soon(release_worker.set)
            with pytest.raises(asyncio.CancelledError, match="caller cancelled"):
                await asyncio.wait_for(task, timeout=3)
        finally:
            release_worker.set()

    assert saw_cancellation.is_set()
    assert "ValueError" in caplog.text
    assert secret not in caplog.text


@pytest.mark.parametrize(("html", "reason"), [
    ("<p>请先登录</p>", "unexpected_page"),
    ("<p>访问限制</p>", "unexpected_page"),
    (CHECK_PAGE, "javascript_challenge"),
    (CHECK_PAGE, "challenge_runner_timeout"),
])
def test_restricted_paper_preserves_only_safe_reason(html, reason, caplog):
    from app.services.zjw import source_gate
    from app.services.zjw.asset_diagnostics import safe_diagnostic

    def resolve(**_):
        if reason == "challenge_runner_timeout":
            raise TimeoutError("private-exception")
        return None

    fetcher = QuestionFetcher(
        resolver=_FakeResolver(), challenge_runner=SimpleNamespace(resolve=resolve),
        transport=httpx.MockTransport(lambda _: httpx.Response(
            200, text=html + "<!-- private-body -->", headers={"content-type": "text/html"},
        )),
    )
    with pytest.raises(question_llm.ImportStageError) as caught:
        question_llm._fetch_page(fetcher, "https://zujuan.xkw.com/11p12345.html?token=private-url", None)
    assert caught.value.code == "ZJW_SOURCE_RESTRICTED" and not caught.value.retryable
    detail = caught.value.asset_diagnostic
    assert detail["restriction_reason"] == reason and detail["http_status"] == 200
    assert source_gate.restricted()
    if reason == "javascript_challenge":
        assert "challenge_runner_empty" in caplog.text
    if reason == "challenge_runner_timeout":
        assert reason in caplog.text
    assert "private-" not in str(detail) + str(caught.value) + caplog.text
    bad = ZjwQuestionFetchError("source_restricted", restriction_reason="private-body")
    assert "restriction_reason" not in safe_diagnostic(bad)


def test_paper_two_challenges_share_only_short_lived_tickets(monkeypatch, caplog):
    from app.services.zjw import cookie_session, session_cookies

    monkeypatch.setattr(collector, "MIN_CHALLENGE_RETRY_INTERVAL_SECONDS", 0)
    clock = [1000.0]
    monkeypatch.setattr(session_cookies, "time", SimpleNamespace(
        monotonic=lambda: clock[0], time=session_cookies.time.time,
    ))
    requests, agents = [], []
    url = "https://zujuan.xkw.com/11p12345.html"

    def resolve(**kwargs):
        agents.append(kwargs["user_agent"])
        return JavaScriptChallengeResult((
            ChallengeCookie("acw_sc__v2", f"ticket-{len(agents)}"),
            ChallengeCookie("user_token", "private-injected"),
        ))

    def handle(request):
        assert request.headers["user-agent"] == cookie_session.PROBE_USER_AGENT
        requests.append(request.headers.get("cookie", ""))
        if len(requests) <= 2:
            return httpx.Response(200, text=_waf_challenge_html(), headers=[
                ("content-type", "text/html"),
                ("set-cookie", "acw_tc=private-tc; Secure; Path=/"),
                ("set-cookie", "sid=private-session; HttpOnly; Path=/"),
                ("set-cookie", "other=private-foreign; Domain=other.example; Path=/"),
                ("set-cookie", "wrong=private-path; Path=/elsewhere"),
                ("set-cookie", "gone=private-deleted; Max-Age=0; Path=/"),
                ("set-cookie", "user_token=private-overwrite; Path=/"),
            ])
        return httpx.Response(200, text=PAPER_OK, headers={"content-type": "text/html"})

    def load(header=None, *, share=True):
        fetcher = QuestionFetcher(
            resolver=_FakeResolver(), page_interval=lambda: 0, transport=httpx.MockTransport(handle),
            challenge_runner=SimpleNamespace(resolve=resolve), share_challenge_cookies=share,
        )
        assert fetcher.fetch_html(url, header) == PAPER_OK

    session_cookies.clear_shared_challenge_cookies()
    try:
        with caplog.at_level(logging.INFO, logger="app.services.zjw"):
            load("user_token=private-owner; acw_sc__v2=stale")
            assert agents == [cookie_session.PROBE_USER_AGENT] * 2
            for index in (1, 2):
                assert set(requests[index].split("; ")) == {
                    "user_token=private-owner", "sid=private-session", "acw_tc=private-tc", f"acw_sc__v2=ticket-{index}",
                }
            load(share=False)
            assert not requests[-1]
            clock[0] += session_cookies.CHALLENGE_COOKIE_TTL_SECONDS - 1
            load()
            assert set(requests[-1].split("; ")) == {"acw_sc__v2=ticket-2", "acw_tc=private-tc"}
            clock[0] += 1
            load()
            assert not requests[-1]
        assert "private-" not in caplog.text and "ticket-" not in caplog.text
        assert len(requests) == 6
    finally:
        session_cookies.clear_shared_challenge_cookies()


def test_persistent_paper_challenge_stops_after_two_hops(monkeypatch):
    from app.services.zjw import source_gate

    monkeypatch.setattr(collector, "MIN_CHALLENGE_RETRY_INTERVAL_SECONDS", 0)
    requests = []

    def handle(request):
        requests.append(request.url.path)
        return httpx.Response(200, text=_waf_challenge_html(), headers={"content-type": "text/html"})

    fetcher = QuestionFetcher(
        resolver=_FakeResolver(), transport=httpx.MockTransport(handle), page_interval=lambda: 0,
        challenge_runner=SimpleNamespace(resolve=lambda **_: JavaScriptChallengeResult((
            ChallengeCookie("acw_sc__v2", "ticket"),
        ))),
    )
    with pytest.raises(ZjwQuestionFetchError) as caught:
        fetcher.fetch_html("https://zujuan.xkw.com/11p12345.html", None)
    assert len(requests) == 3 and source_gate.restricted()
    assert caught.value.restriction_reason == "javascript_challenge"


def test_page_cookie_scope_expiry_and_deletion_survive_followup_requests(monkeypatch):
    from app.services.zjw import session_cookies

    now = [1000]
    monkeypatch.setattr(session_cookies, "time", SimpleNamespace(time=lambda: now[0]))
    seen = []

    def handle(request):
        seen.append(request.headers.get("cookie", ""))
        if request.url.path.endswith(".html"):
            return httpx.Response(200, text=PAPER_OK, headers=[
                ("content-type", "text/html"),
                ("set-cookie", "acw_tc=new; Path=/; Max-Age=5"),
                ("set-cookie", "sid=gone; Path=/; Max-Age=0"),
                ("set-cookie", "local=scoped; Path=/paper"),
            ])
        return httpx.Response(200, content=_PNG_1X1, headers={"content-type": "image/png"})

    fetcher = QuestionFetcher(
        resolver=_FakeResolver(), transport=httpx.MockTransport(handle), page_interval=lambda: 0,
        share_challenge_cookies=False,
    )
    header = "user_token=owner; sid=stale; acw_tc=old"
    host = "https://zujuan.xkw.com"
    fetcher.fetch_html(host + "/paper/11p1.html", header)
    fetcher.fetch_image(host + "/paper/1.png", header)
    assert set(seen[-1].split("; ")) == {"user_token=owner", "acw_tc=new", "local=scoped"}
    now[0] += 5
    fetcher._answer_credentials(header, {"11"})
    fetcher.fetch_image(host + "/paper-other/2.png", header)
    assert seen[-1] == "user_token=owner"


def test_runner_timeout_is_an_explicit_boolean_only():
    parse = javascript_challenge._parse_runner_output
    assert parse(b'{"ok":false,"timedOut":true}') == javascript_challenge.JavaScriptChallengeResult((), timed_out=True)
    assert parse(b'{"ok":false,"timedOut":"true"}') is None
    assert parse(b'{"ok":false}') is None


def test_browser_ticket_path_expiry_and_server_revocation(monkeypatch):
    from app.services.zjw import session_cookies as session

    now = [1000]
    monkeypatch.setattr(session, "time", SimpleNamespace(time=lambda: now[0], monotonic=lambda: now[0]))
    session.clear_shared_challenge_cookies()
    try:
        result = javascript_challenge._parse_runner_output(b'''{"ok":true,"cookies":[
            {"name":"acw_sc__v2","value":"scoped","domain":"zujuan.xkw.com","path":"/paper","expires":-1},
            {"name":"acw_tc","value":"short","domain":"zujuan.xkw.com","path":"/","expires":1015}
        ]}''')
        jar = session.PageCookies(share=True)
        assert jar.accept_script(result, "/paper/1")
        assert jar.header("/paper/1") == "acw_sc__v2=scoped; acw_tc=short"
        assert jar.header("/paper-other") == "acw_tc=short"
        jar.publish()
        assert session.PageCookies(share=True).header("/paper/1") == "acw_tc=short"
        now[0] += 15
        assert not session.PageCookies(share=True).header()
        assert jar.accept(["acw_tc=rotated; Path=/; Max-Age=20"], "/")
        jar.publish()
        assert session.PageCookies(share=True).header() == "acw_tc=rotated"
        jar.accept(["acw_tc=gone; Path=/; Max-Age=0"], "/")
        jar.publish()
        assert not session.PageCookies(share=True).header()
    finally:
        session.clear_shared_challenge_cookies()


def test_render_process_cleanup_tolerates_macos_zombie_group_eperm(monkeypatch):
    """macOS 对仅剩僵尸进程的进程组 killpg 返回 EPERM，清理须继续回收而不是击穿整卷。"""
    from app.services.zjw import question_render

    waits: list[float] = []

    def denied(_pgid, _sig):
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(question_render.os, "killpg", denied)
    proc = SimpleNamespace(pid=4321, poll=lambda: None, wait=lambda timeout: waits.append(timeout))
    question_render._kill_process_group(cast(Any, proc))
    assert waits == [2.0]
