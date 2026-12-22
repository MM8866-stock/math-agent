"""只用隔离存储和模拟请求验证跨任务限流与公式复用。"""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import multiprocessing
import os
import threading
import time

import httpx
import pytest

from app.config import settings
from app.services.zjw import question_fetch as fetch
from app.services.zjw import source_gate
from tests.test_zjw_fetch_resilience import _FakeResolver, _PNG_1X1

FORMULA = "https://staticzujuan.xkw.com/quesimg/Upload/formula/shared.png"


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)


def test_prefetch_and_direct_share_one_download():
    entered = threading.Event()
    release = threading.Event()
    calls = []

    def handler(request):
        calls.append(request.url)
        entered.set()
        assert release.wait(5)
        return httpx.Response(200, content=_PNG_1X1, headers={"content-type": "image/png"})

    def client():
        return fetch.QuestionFetcher(transport=httpx.MockTransport(handler), resolver=_FakeResolver(),
                                     enable_disk_cache=True)

    first, other = client(), client()
    with ThreadPoolExecutor(2) as pool:
        writer = pool.submit(first.prefetch_images, [FORMULA])
        assert entered.wait(5)
        reader = pool.submit(other.fetch_image, FORMULA, None)
        release.set()
        writer.result(timeout=5)
        assert reader.result(timeout=5) == _PNG_1X1
    assert len(calls) == 1
    assert client().fetch_image(FORMULA, None) == _PNG_1X1
    assert len(calls) == 1


@pytest.mark.asyncio
async def test_first_page_of_next_batch_observes_shared_interval(monkeypatch):
    from app.services.zjw import source_gate as gate

    now = [1000.0]
    monkeypatch.setattr(gate, "_now", lambda: now[0])
    waits = []

    async def advance(seconds):
        waits.append(seconds)
        now[0] += seconds

    async with gate.page_slot(12, sleep=advance):
        assert not waits
        now[0] += 3
    async with gate.page_slot(12, sleep=advance):
        assert now[0] >= 1012
    assert sum(waits) == pytest.approx(9)


@pytest.mark.asyncio
async def test_pause_survives_new_caller_and_honors_retry_after(monkeypatch):
    from app.services.zjw import source_gate as gate

    now = [1000.0]
    monkeypatch.setattr(gate, "_now", lambda: now[0])
    async with gate.page_slot(10):
        gate.pause("120")
    gate.pause("1")
    with pytest.raises(gate.SourcePaused):
        async with gate.page_slot(10):
            pytest.fail("paused queue sent another request")
    assert gate.resume() is False
    now[0] += 121
    assert gate.paused()
    assert gate.resume() is True
    assert not gate.paused()


@pytest.mark.asyncio
async def test_cancel_releases_page_slot():
    from app.services.zjw import source_gate as gate

    async with gate.page_slot(0):
        blocked = asyncio.create_task(_enter_page(gate))
        await asyncio.sleep(0)
        assert not blocked.done()
        blocked.cancel()
        with pytest.raises(asyncio.CancelledError):
            await blocked
    await asyncio.wait_for(_enter_page(gate), timeout=1)


async def _enter_page(gate):
    async with gate.page_slot(0):
        return


@pytest.mark.parametrize("limit", ["entries", "bytes"])
def test_formula_cache_evicts_oldest_and_recovers_usage(monkeypatch, limit):
    if limit == "entries":
        monkeypatch.setattr(fetch, "_FORMULA_CACHE_MAX_ENTRIES", 2)
    else:
        monkeypatch.setattr(fetch, "_FORMULA_CACHE_MAX_BYTES", 2 * len(_PNG_1X1))
    urls = [FORMULA.replace("shared", str(i)) for i in range(4)]
    root = fetch._formula_cache_root()
    for i, url in enumerate(urls):
        if i == 2:
            (root / ".usage").write_text("interrupted")
        fetch._write_formula_cache(url, _PNG_1X1)
        os.utime(fetch._formula_cache_path(url), (i + 1, i + 1))
        assert len(list(root.glob("??/*.bin"))) <= 2
    assert [fetch._read_formula_cache(url) for url in urls] == [None, None, _PNG_1X1, _PNG_1X1]
    assert (root / ".usage").read_text() == f"2 {2 * len(_PNG_1X1)}"


def _load_from_process(root, start, requests):
    settings.STORAGE_ROOT = root

    def get(request):
        with requests.get_lock():
            requests.value += 1
        return httpx.Response(200, content=_PNG_1X1, headers={"content-type": "image/png"})

    client = fetch.QuestionFetcher(transport=httpx.MockTransport(get), resolver=_FakeResolver(),
                                   enable_disk_cache=True)
    start.wait(timeout=45)
    assert client.fetch_image(FORMULA, None) == _PNG_1X1


def test_two_processes_share_same_formula(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    calls = ctx.Value("i", 0)
    start = ctx.Barrier(2, timeout=45)
    children = [ctx.Process(target=_load_from_process, args=(tmp_path, start, calls)) for _ in range(2)]
    for process in children:
        process.start()
    try:
        deadline = time.monotonic() + 60.0
        for process in children:
            process.join(timeout=max(0.5, deadline - time.monotonic()))
            assert process.exitcode == 0, f"SpawnProcess 未在时限内正常退出: exitcode={process.exitcode}"
        assert calls.value == 1
    finally:
        for process in children:
            if process.is_alive():
                process.terminate()
                process.join(timeout=5)


@pytest.mark.parametrize("status", [401, 403, 429, 200])
def test_paper_stops_other_fetchers_but_cached_material_stays_readable(status, monkeypatch):
    from app.cli import main

    now = [1000.0]
    monkeypatch.setattr(source_gate, "_now", lambda: now[0])
    calls = []

    def handler(request):
        calls.append(request.url.host)
        return httpx.Response(status, text="<html>请先登录</html>", headers={
            "content-type": "text/html", "retry-after": "60",
        })

    def client():
        return fetch.QuestionFetcher(transport=httpx.MockTransport(handler), resolver=_FakeResolver(),
                                     enable_disk_cache=True)

    fetch._write_formula_cache(FORMULA, _PNG_1X1)
    url = "https://zujuan.xkw.com/11p1234567.html"
    with pytest.raises(fetch.ZjwQuestionFetchError, match="source_restricted"):
        client().fetch_html(url, None)
    assert source_gate.paused()
    with pytest.raises(source_gate.SourcePaused):
        client().fetch_html(url, None)
    assert client().fetch_image(FORMULA, None) == _PNG_1X1
    with pytest.raises(fetch.ZjwQuestionFetchError, match="source_restricted"):
        client().fetch_image(FORMULA.replace("shared", "other"), None)
    assert calls == ["zujuan.xkw.com"]
    if status == 429:
        assert main(["zjw-source-resume"]) == 2
        assert source_gate.paused()
    now[0] += 61
    assert main(["zjw-source-resume"]) == 0
    assert not source_gate.paused()


def test_manual_pause_keeps_current_materials_but_holds_new_papers():
    calls = []

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, content=_PNG_1X1, headers={"content-type": "image/png"})

    client = fetch.QuestionFetcher(transport=httpx.MockTransport(handler), resolver=_FakeResolver())
    current = source_gate.set_paused(desired=True, revision=source_gate.status().revision)
    assert current.reason == "manual"
    with pytest.raises(source_gate.SourcePaused):
        client.fetch_html("https://zujuan.xkw.com/11p1234567.html", None)
    assert client.fetch_image(FORMULA, None) == _PNG_1X1
    assert calls == [FORMULA]
    source_gate.pause()
    with pytest.raises(fetch.ZjwQuestionFetchError, match="source_restricted"):
        client.fetch_image(FORMULA.replace("shared", "other"), None)
    assert calls == [FORMULA]


