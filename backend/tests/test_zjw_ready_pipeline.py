"""按题就绪的离线回归：使用真实抓取器、受控传输和模拟的视觉网关。"""
import asyncio
from collections import Counter
from contextlib import closing
import threading
import time
from types import SimpleNamespace

import fitz
import httpx
import pytest

from app.services.imports.stages.prepare_pdf import ImportStageError, ImportStageSuperseded
from app.services.zjw import question_fetch, question_llm as pipeline, question_ready as ready
from app.services.zjw.javascript_challenge import ChallengeCookie, JavaScriptChallengeResult
from app.services.zjw.question_cookie import ZjwCookieJar
from app.services.zjw.question_fetch import QuestionFetcher, ZjwQuestionFetchError


class Resolver:
    async def resolve(self, _host, _port):
        return ["93.184.216.34"]


HEADER = "user_token=fake; bankId=11"
SHARED = "https://staticzujuan.xkw.com/figure.png"
INPUTS = {
    "pipeline_version": "zjw-question-llm-v1", "extract_prompt_version": "zjw-question-vision-v6",
    "source_edition": "annotated", "solution_locator": "zjw-mineru-v1", "zjw_ready_policy": "zjw-ready-v1",
}


def _questions(n=3):
    return [
        {
            "question_key": f"q{i:04}", "source_order": i, "question_no": str(i),
            "content_html": f'<p>{i}.</p><img src="{SHARED}">', "content_hash": str(i),
            "detail_url": f"https://zujuan.xkw.com/11q{i}.html",
        }
        for i in range(1, n + 1)
    ]


def _png(width):
    with fitz.open() as doc:
        return doc.new_page(width=width, height=16).get_pixmap().tobytes("png")


class Traffic:
    def __init__(self, *, blocked=None, status=200):
        self.calls = Counter()
        self.pictures = {str(i): _png(40 + i) for i in range(10)}
        self.blocked = blocked
        self.release = asyncio.Event()
        self.cancelled = asyncio.Event()
        self.status = status

    async def __call__(self, request):
        path = request.url.path
        self.calls[path] += 1
        if path == "/zujuan-api/base":
            return httpx.Response(
                200, text='window.answerAndParse="https://imzujuan.xkw.com/answer";',
                headers={"content-type": "text/javascript"},
            )
        if path == "/zujuan-api/check_ques_parse":
            assert request.headers.get("cookie") == HEADER
            return httpx.Response(200, json={"key": "fake"})
        assert "cookie" not in request.headers
        image_id = "0" if path == "/figure.png" else path.split("/")[2]
        if image_id == self.blocked:
            try:
                await self.release.wait()
            except asyncio.CancelledError:
                self.cancelled.set()
                raise
        if image_id == "2" and self.status != 200:
            return httpx.Response(self.status)
        return httpx.Response(200, content=self.pictures[image_id], headers={"content-type": "image/png"})

    def fetcher(self):
        return QuestionFetcher(transport=httpx.MockTransport(self), resolver=Resolver())


def test_ready_deduplicates_shared_image_and_preserves_individual_answers():
    traffic = Traffic(blocked="1")
    tasks = [(q, [SHARED]) for q in _questions()]
    with closing(ready.ReadySourceWindow(traffic.fetcher(), HEADER, tasks)) as source:
        result = []
        for _ in range(12):
            result.extend(source.poll(3))
            if result:
                break
        assert result and all(src.question["source_order"] != 1 for src in result)
        traffic.release.set()
        while source.waiting:
            result.extend(source.poll(3))
        assert sorted(src.question["source_order"] for src in result) == [1, 2, 3]
        for src in result:
            q = src.question
            assert src.fetch_answer(q["detail_url"], "", None) == traffic.pictures[str(q["source_order"])]
            assert src.fetch_image(SHARED, None) == traffic.pictures["0"]
        assert not source.data and not source.pending
    assert traffic.calls["/zujuan-api/base"] == traffic.calls["/figure.png"] == 1
    assert traffic.calls["/zujuan-api/check_ques_parse"] == 3


@pytest.mark.parametrize("status", [401, 403, 429])
def test_ready_stops_restricted_source_and_cancels_slow_sibling(status):
    traffic = Traffic(blocked="1", status=status)
    with pytest.raises(ZjwQuestionFetchError, match="source_restricted"):
        with closing(ready.ReadySourceWindow(traffic.fetcher(), HEADER, [(q, []) for q in _questions()])) as source:
            for _ in range(12):
                source.poll(2)
    assert traffic.cancelled.is_set()
    assert traffic.calls["/answer/2/11/fake"] == 1


def test_ready_subsequent_window_is_bounded_when_consumption_stalls(monkeypatch):
    monkeypatch.setattr(ready, "_MAX_BYTES", ready.MAX_ASSET_BYTES)
    traffic = Traffic()
    with closing(ready.ReadySourceWindow(traffic.fetcher(), HEADER, [(q, []) for q in _questions(8)])) as source:
        source.poll(0)
        assert len(source.data) == 1
        for _ in range(3):
            assert source.poll(0) == []
        assert traffic.calls["/zujuan-api/check_ques_parse"] == 1
        result = []
        while source.waiting:
            result.extend(source.poll(1))
        assert len(result) == 8


def test_ready_does_not_override_pauses_historical_or_student_jobs(monkeypatch):
    monkeypatch.delenv("ZJW_QUESTION_PAUSE_ENABLED", raising=False)
    assert pipeline._uses_ready_pipeline(INPUTS)
    assert not pipeline._uses_ready_pipeline({**INPUTS, "source_edition": "student"})
    assert not pipeline._uses_ready_pipeline({**INPUTS, "zjw_ready_policy": None})
    assert not pipeline._uses_ready_pipeline({**INPUTS, "extract_prompt_version": "zjw-question-vision-v5"})
    monkeypatch.setenv("ZJW_QUESTION_PAUSE_ENABLED", "true")
    assert not pipeline._uses_ready_pipeline(INPUTS)


def _run(monkeypatch, traffic, *, cancel=False, cached=False, protected=False):
    """从真实并发入口跑到按题保存；数据库和模型用测试替身，来源只用内存传输。"""
    monkeypatch.delenv("ZJW_QUESTION_PAUSE_ENABLED", raising=False)
    owner = threading.get_ident()
    calls, saved, hooks = [], [], []
    job = SimpleNamespace(id=1, stage_inputs=INPUTS)
    def lock(*_):
        assert threading.get_ident() == owner
        if cancel and calls:
            raise ImportStageSuperseded("EXTRACT_CANCELLED", "已取消", retryable=False)
        return job
    monkeypatch.setattr(pipeline, "_locked", lock)
    monkeypatch.setattr(pipeline, "_cancel_requested", lambda *_: False)
    monkeypatch.setattr(pipeline, "_cached", lambda _, q: {"question_key": q["question_key"]} if cached else None)
    monkeypatch.setattr(pipeline, "get_model_http_gateway", lambda: object())
    monkeypatch.setattr(pipeline, "_build_vision_request", lambda db, key, src, **kw: src["bundle"])
    monkeypatch.setattr(pipeline, "_reserve_question_call", lambda *args: calls.append(args[3]))
    monkeypatch.setattr(pipeline, "_set_substage", lambda *_: None)
    monkeypatch.setattr(pipeline, "_validate_parsed_response", lambda bundle, raw, **kw: raw)
    monkeypatch.setattr(pipeline, "_save_question", lambda *args: saved.append(args[3]))
    locator_started = threading.Event()

    def on_sources_ready(done, active):
        hooks.append((len(done), len(active)))
        locator_started.set()

    def recognize(_gateway, bundle):
        assert threading.get_ident() != owner
        if bundle["question_key"] == "q0001":
            assert locator_started.wait(timeout=5)
        return {"question_key": bundle["question_key"]}
    monkeypatch.setattr(pipeline, "_call_vision_once", recognize)
    def render(_document, **_):
        if calls and not cancel:
            traffic.release.set()
        return traffic.pictures["0"]
    rows = [SimpleNamespace(split_evidence={"question_key": "q0003", "human_approval": True})] if protected else []
    db = SimpleNamespace(commit=lambda: None, rollback=lambda: None, scalars=lambda _: SimpleNamespace(all=lambda: rows))
    result, count = pipeline._run_concurrent_pipeline(
        db, 1, "token", _questions(), frozen_inputs=INPUTS, edition="annotated",
        jar=ZjwCookieJar({"zujuan.xkw.com": HEADER}), fetcher=traffic.fetcher(),
        active_renderer=render, use_pooled_batch_render=False,
        policy={}, sleeper=None, page_host_keys=set(), image_cache={}, concurrency=3,
        on_sources_ready=on_sources_ready,
    )
    assert [q["question_key"] for q in result] == ["q0001", "q0002", "q0003"]
    if cached:
        assert count == 0 and not calls and not saved and not traffic.calls
    else:
        assert calls[0] != "q0001"
        assert count == len(calls) == len(saved) == 3
        assert len(hooks) == 1 and sum(hooks[0]) == 3


def test_ready_calls_before_slow_answer_and_joins_in_source_order(monkeypatch):
    _run(monkeypatch, Traffic(blocked="1"))


def test_ready_cancel_before_new_dispatch(monkeypatch):
    traffic = Traffic(blocked="1")
    with pytest.raises(ImportStageSuperseded):
        _run(monkeypatch, traffic, cancel=True)
    assert traffic.cancelled.is_set()


def test_ready_cached_questions_make_no_source_or_model_calls(monkeypatch):
    _run(monkeypatch, Traffic(), cached=True)


def test_ready_protected_question_stops_before_first_fetch(monkeypatch):
    traffic = Traffic()
    with pytest.raises(ImportStageError):
        _run(monkeypatch, traffic, protected=True)
    assert not traffic.calls


@pytest.mark.parametrize("answer_limit", [1, 4, 6, 9])
def test_ready_combined_source_ceiling_and_six_question_lookahead(monkeypatch, answer_limit):
    monkeypatch.setenv("ZJW_ANSWER_PREFETCH_CONCURRENCY", str(answer_limit))
    active, peaks = Counter(), Counter()
    entered = asyncio.Event()
    expected = min(max(4, answer_limit), ready._MAX_BYTES // ready.MAX_ASSET_BYTES, 1 + min(4, answer_limit))
    tasks = [(q, [f"https://staticzujuan.xkw.com/{q['source_order']}.png"]) for q in _questions(8)]
    traffic = Traffic()

    async def handler(request):
        if request.url.path == "/zujuan-api/base":
            return await traffic(request)
        kind = "image" if request.url.host == "staticzujuan.xkw.com" else "answer"
        check = request.url.path == "/zujuan-api/check_ques_parse"
        active[kind] += 1
        active["all"] += 1
        if check:
            active["json"] += 1
            peaks["json"] = max(peaks["json"], active["json"])
        for name in ("image", "answer", "all"):
            peaks[name] = max(peaks[name], active[name])
        if active["all"] == expected:
            entered.set()
        try:
            await entered.wait()
            if kind == "image":
                return httpx.Response(200, content=traffic.pictures["0"], headers={"content-type": "image/png"})
            return await traffic(request)
        finally:
            active[kind] -= 1
            active["all"] -= 1
            if check:
                active["json"] -= 1

    fetcher = QuestionFetcher(transport=httpx.MockTransport(handler), resolver=Resolver())
    with closing(ready.ReadySourceWindow(fetcher, HEADER, tasks)) as source:
        # 源门对每个进程共享：滑动 1 秒最多放行 6 次新请求、授权检查 json 并发≤2，最后 6 题共 12 个资源
        # 需要按秒分批放行，所以按真实时间驱动 poll 直到窗口取完，而不是假设固定 16 次 0.1 秒轮询够用。
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            assert not source.poll(0)
            if not source.pending and len(source.data) == 12:
                break
        assert peaks["all"] <= min(max(4, answer_limit), 6)
        assert peaks["image"] <= 4 and peaks["answer"] <= answer_limit
        assert peaks["json"] <= 2
        assert traffic.calls["/zujuan-api/check_ques_parse"] == 6
        assert len(source.data) == 12


def test_ready_restriction_does_not_start_waiting_answer_requests(monkeypatch):
    monkeypatch.setenv("ZJW_ANSWER_PREFETCH_CONCURRENCY", "1")
    traffic = Traffic(status=429)
    with pytest.raises(ZjwQuestionFetchError, match="source_restricted"):
        with closing(ready.ReadySourceWindow(traffic.fetcher(), HEADER, [(q, []) for q in _questions(6)])) as source:
            for _ in range(12):
                source.poll(1)
    assert traffic.calls["/zujuan-api/check_ques_parse"] == 2


def _ready_waf_challenge_html() -> str:
    return (
        '<textarea id="renderData" style="display:none">{"l1":"var arg1=\'xyz\';"}</textarea>'
        '<!doctype html><html><head><meta name="aliyun_waf_aa" content="5678"></head>'
        '<script>function reload(e){document.cookie="acw_sc__v2="+e+";path=/";location.reload(true);}</script>'
        "</html>"
    )


def test_ready_single_flight_waf_challenge_renews_once_and_reuses_cookie_across_window(monkeypatch):
    """ReadySourceWindow 并发 2 题同时命中 WAF 挑战时仅触发 1 次离线续签，全部重试成功且后续请求复用新 Cookie。"""
    monkeypatch.setattr(question_fetch, "_CHALLENGE_RETRY_INTERVAL_SECONDS", 0.0)
    # 授权检查走全局 json 通道（并发≤2），预取并发也收到 2，首波才会稳定凑成 2 题。
    monkeypatch.setenv("ZJW_ANSWER_PREFETCH_CONCURRENCY", "2")
    stale_header = f"{HEADER}; acw_sc__v2=stale-v2; acw_tc=stale-tc"
    page_image_url = "https://zujuan.xkw.com/asset/fig7.png"
    pictures = {str(i): _png(40 + i) for i in range(10)}
    check_calls = 0
    initial_wave_arrived = 0
    wave_ready: asyncio.Event | None = None
    runner_calls = 0
    runner_lock = threading.Lock()
    page_image_cookies: list[str] = []
    cdn_or_answer_cookies: list[str | None] = []

    class FakeChallengeRunner:
        def resolve(self, *, url: str, html: str, user_agent: str, cancel_requested=None):
            nonlocal runner_calls
            del url, html, user_agent, cancel_requested
            with runner_lock:
                runner_calls += 1
            time.sleep(0.05)
            return JavaScriptChallengeResult(
                cookies=(
                    ChallengeCookie("acw_sc__v2", "fresh-v2"),
                    ChallengeCookie("user_token", "hijack"),
                )
            )

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal check_calls, initial_wave_arrived, wave_ready
        path = request.url.path
        if path == "/zujuan-api/base":
            return httpx.Response(
                200,
                text='window.answerAndParse="https://imzujuan.xkw.com/answer";',
                headers={"content-type": "text/javascript"},
                request=request,
            )
        if path == "/zujuan-api/check_ques_parse":
            check_calls += 1
            cookie = request.headers.get("cookie", "")
            assert "user_token=fake" in cookie and "bankId=11" in cookie
            assert "hijack" not in cookie
            if "acw_sc__v2=fresh-v2" in cookie and "acw_tc=fresh-tc" in cookie:
                assert "stale-v2" not in cookie and "stale-tc" not in cookie
                question = request.content.decode().split("quesId=")[1].split("&", 1)[0]
                return httpx.Response(200, json={"key": f"key-{question}"}, request=request)
            if wave_ready is None:
                wave_ready = asyncio.Event()
            initial_wave_arrived += 1
            if initial_wave_arrived >= 2:
                wave_ready.set()
            await asyncio.wait_for(wave_ready.wait(), timeout=5.0)
            return httpx.Response(
                200,
                text=_ready_waf_challenge_html(),
                headers=[
                    ("content-type", "text/html; charset=utf-8"),
                    ("set-cookie", "acw_tc=fresh-tc; Path=/; HttpOnly"),
                ],
                request=request,
            )
        if request.url.host == "zujuan.xkw.com":
            page_image_cookies.append(request.headers.get("cookie", ""))
            return httpx.Response(200, content=pictures["0"], headers={"content-type": "image/png"}, request=request)
        cdn_or_answer_cookies.append(request.headers.get("cookie"))
        image_id = "0" if path == "/figure.png" else path.split("/")[2]
        return httpx.Response(200, content=pictures[image_id], headers={"content-type": "image/png"}, request=request)

    questions = _questions(8)
    tasks = [
        (q, [page_image_url] if q["source_order"] == 7 else [])
        for q in questions
    ]
    fetcher = QuestionFetcher(
        transport=httpx.MockTransport(handler),
        resolver=Resolver(),
        challenge_runner=FakeChallengeRunner(),
        enable_disk_cache=False,
    )
    results = []
    with closing(ready.ReadySourceWindow(fetcher, stale_header, tasks)) as source:
        deadline = time.monotonic() + 30
        while source.waiting and time.monotonic() < deadline:
            results.extend(source.poll(2))
            assert not source.restricted.is_set()
        assert not source.restricted.is_set()

    assert sorted(item.question["source_order"] for item in results) == list(range(1, 9))
    assert runner_calls == 1
    assert check_calls == 10  # 首波 2 题挑战 + 2 题重试 + 其余 6 题直接成功
    assert len(page_image_cookies) == 1
    assert "acw_sc__v2=fresh-v2" in page_image_cookies[0]
    assert "acw_tc=fresh-tc" in page_image_cookies[0]
    assert cdn_or_answer_cookies == [None] * 8


@pytest.mark.parametrize("mode", ["runner_returns_none", "retry_still_challenged"])
def test_ready_waf_challenge_failure_or_persistent_challenge_sets_restricted(monkeypatch, mode):
    """并发挑战续签失败或重试一次后仍受限时，仅调用 1 次 runner、抛 source_restricted 并置 restricted。"""
    monkeypatch.setattr(question_fetch, "_CHALLENGE_RETRY_INTERVAL_SECONDS", 0.0)
    monkeypatch.setenv("ZJW_ANSWER_PREFETCH_CONCURRENCY", "2")
    initial_wave_arrived = 0
    wave_ready: asyncio.Event | None = None
    runner_calls = 0
    runner_lock = threading.Lock()

    class FakeChallengeRunner:
        def resolve(self, *, url: str, html: str, user_agent: str, cancel_requested=None):
            nonlocal runner_calls
            del url, html, user_agent, cancel_requested
            with runner_lock:
                runner_calls += 1
            time.sleep(0.05)
            if mode == "runner_returns_none":
                return None
            return JavaScriptChallengeResult(cookies=(ChallengeCookie("acw_sc__v2", "fresh-v2"),))

    async def handler(request: httpx.Request) -> httpx.Response:
        nonlocal initial_wave_arrived, wave_ready
        if request.url.path == "/zujuan-api/base":
            return httpx.Response(
                200,
                text='window.answerAndParse="https://imzujuan.xkw.com/answer";',
                headers={"content-type": "text/javascript"},
                request=request,
            )
        if request.url.path == "/zujuan-api/check_ques_parse":
            cookie = request.headers.get("cookie", "")
            if "acw_sc__v2=fresh-v2" not in cookie:
                if wave_ready is None:
                    wave_ready = asyncio.Event()
                initial_wave_arrived += 1
                if initial_wave_arrived >= 2:
                    wave_ready.set()
                await asyncio.wait_for(wave_ready.wait(), timeout=5.0)
            return httpx.Response(
                200,
                text=_ready_waf_challenge_html(),
                headers={"content-type": "text/html; charset=utf-8"},
                request=request,
            )
        raise AssertionError(f"unexpected request: {request.url}")

    fetcher = QuestionFetcher(
        transport=httpx.MockTransport(handler),
        resolver=Resolver(),
        challenge_runner=FakeChallengeRunner(),
        enable_disk_cache=False,
    )
    with closing(ready.ReadySourceWindow(fetcher, HEADER, [(q, []) for q in _questions(4)])) as source:
        with pytest.raises(ZjwQuestionFetchError) as caught:
            for _ in range(30):
                source.poll(2)
        assert caught.value.code == "source_restricted"
        assert source.restricted.is_set()
    assert runner_calls == 1

