"""组卷网全局请求准入（source_gate.request_slot）的隔离验收用例。

覆盖：总在途上限、图片/解析 JSON 分类上限、1 秒滑动窗口、页面串行与开始间隔、
页面到期优先、等待者 FIFO 公平、取消/异常/进程退出回收、人工暂停与来源受限的全局生效，
多进程共享同一 STORAGE_ROOT 时的实际准入峰值，以及列表/详情/素材/解析/探活入口
经模拟 HTTP 观察到的名额占用、重试计数、预取与缓存行为。
"""

import asyncio
import contextlib
import json
import multiprocessing
import signal
import time
import uuid
from pathlib import Path

import httpx
import pytest

from app.config import settings
from app.services.imports.stages import prepare_pdf
from app.services.zjw import asset_localizer, collector, cookie_session, source_gate
from app.services.zjw import question_fetch as zjw_fetch
from tests.test_zjw_cookie_session import OWNER, PROFILE, _Network
from tests.test_zjw_fetch_resilience import _FakeResolver, _PNG_1X1
from tests.test_zjw_question_mvp import DETAIL
from tests.test_zjw_source_gate import FORMULA


class _Recorder:
    """从外部记录每次准入的开始/结束时刻，用于观察峰值与速率。"""

    def __init__(self) -> None:
        self.events: list[tuple[str, str, str, float]] = []
        self.inflight = 0
        self.peak = 0

    def enter(self, kind: str, label: str) -> None:
        self.inflight += 1
        self.peak = max(self.peak, self.inflight)
        self.events.append((label, kind, "start", time.monotonic()))

    def leave(self, kind: str, label: str) -> None:
        self.inflight -= 1
        self.events.append((label, kind, "end", time.monotonic()))

    @property
    def order(self) -> list[str]:
        return [label for label, _, phase, _ in self.events if phase == "start"]

    def starts(self, kind: str | None = None) -> list[float]:
        return [t for _, k, phase, t in self.events if phase == "start" and (kind is None or k == kind)]

    def start_of(self, label: str) -> float:
        return next(t for lab, _, phase, t in self.events if phase == "start" and lab == label)

    def end_of(self, label: str) -> float:
        return next(t for lab, _, phase, t in self.events if phase == "end" and lab == label)

    def peak_for(self, kind: str) -> int:
        active = peak = 0
        for _, k, phase, _ in self.events:
            if k != kind:
                continue
            active += 1 if phase == "start" else -1
            peak = max(peak, active)
        return peak


async def _request(kind: str, recorder: _Recorder, *, label: str | None = None, release: asyncio.Event | None = None,
                   interval: float | None = None, hold: float = 0.0) -> None:
    kwargs = {} if interval is None else {"interval": interval}
    name = label or kind
    async with source_gate.request_slot(kind, **kwargs):
        recorder.enter(kind, name)
        try:
            if release is not None:
                await release.wait()
            elif hold:
                await asyncio.sleep(hold)
        finally:
            recorder.leave(kind, name)


async def _wait_until(predicate, *, timeout: float = 2.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        await asyncio.sleep(0.01)
    raise AssertionError("条件在超时内未满足")


@pytest.fixture(autouse=True)
def isolated_storage(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    return tmp_path


async def test_total_inflight_is_capped_at_six():
    recorder = _Recorder()
    releases = [asyncio.Event() for _ in range(6)]
    holders = [
        asyncio.create_task(_request(kind, recorder, label=f"hold-{i}", release=releases[i]))
        for i, kind in enumerate(["image"] * 4 + ["json"] * 2)
    ]
    try:
        await _wait_until(lambda: recorder.inflight == 6)
        # 等 1 秒滑动窗口空出：第 7 个请求仍必须因在途上限排队。
        await asyncio.sleep(1.15)
        assert recorder.inflight == 6
        waiter = asyncio.create_task(_request("image", recorder, label="waiter"))
        await asyncio.sleep(0.3)
        assert "waiter" not in recorder.order
        releases[0].set()
        await _wait_until(lambda: "waiter" in recorder.order, timeout=1.5)
        assert recorder.peak == 6
        for event in releases:
            event.set()
        await asyncio.gather(*holders, waiter)
    finally:
        for event in releases:
            event.set()
        for task in holders:
            task.cancel()
        await asyncio.gather(*holders, return_exceptions=True)


async def test_all_question_and_solution_images_share_four_slots():
    recorder = _Recorder()
    releases = [asyncio.Event() for _ in range(4)]
    holders = [
        asyncio.create_task(_request("image", recorder, label=f"img-{i}", release=releases[i]))
        for i in range(4)
    ]
    try:
        await _wait_until(lambda: recorder.inflight == 4)
        # 探活不是图片，不受图片上限约束。
        await asyncio.wait_for(_request("probe", recorder, label="probe"), timeout=1.0)
        assert recorder.peak_for("image") == 4
        waiter = asyncio.create_task(_request("image", recorder, label="img-waiter"))
        await asyncio.sleep(1.15)
        assert "img-waiter" not in recorder.order
        releases[0].set()
        await _wait_until(lambda: "img-waiter" in recorder.order, timeout=1.5)
        assert recorder.peak_for("image") == 4
        for event in releases:
            event.set()
        await asyncio.gather(*holders, waiter)
    finally:
        for event in releases:
            event.set()
        for task in holders:
            task.cancel()
        await asyncio.gather(*holders, return_exceptions=True)


async def test_answer_authorization_json_cap_is_two():
    recorder = _Recorder()
    json_releases = [asyncio.Event() for _ in range(2)]
    image_releases = [asyncio.Event() for _ in range(4)]
    json_holders = [
        asyncio.create_task(_request("json", recorder, label=f"json-{i}", release=json_releases[i]))
        for i in range(2)
    ]
    image_holders = [
        asyncio.create_task(_request("image", recorder, label=f"img-{i}", release=image_releases[i]))
        for i in range(4)
    ]
    try:
        await _wait_until(lambda: recorder.inflight == 6)
        waiter = asyncio.create_task(_request("json", recorder, label="json-waiter"))
        await asyncio.sleep(1.15)
        assert "json-waiter" not in recorder.order
        json_releases[0].set()
        await _wait_until(lambda: "json-waiter" in recorder.order, timeout=1.5)
        assert recorder.peak_for("json") == 2
        assert recorder.peak_for("image") == 4
        for event in json_releases + image_releases:
            event.set()
        await asyncio.gather(*json_holders, *image_holders, waiter)
    finally:
        for event in json_releases + image_releases:
            event.set()
        for task in json_holders + image_holders:
            task.cancel()
        await asyncio.gather(*json_holders, *image_holders, return_exceptions=True)


async def test_sliding_window_admits_at_most_six_new_requests_per_second():
    recorder = _Recorder()
    kinds = ["page", "image", "json", "probe", "image", "json", "image", "image", "probe", "json", "page", "image"]
    await asyncio.gather(*[
        _request(kind, recorder, label=f"r-{i}", hold=0.1, interval=0 if kind == "page" else None)
        for i, kind in enumerate(kinds)
    ])
    starts = sorted(recorder.starts())
    assert len(starts) == len(kinds)
    assert starts[5] - starts[0] < 0.5  # 首秒确实放满 6 个
    assert starts[6] - starts[0] >= 0.95  # 第 7 个要等第 1 个滑出窗口
    for index in range(len(starts) - 6):
        assert starts[index + 6] - starts[index] >= 0.95
    # 释放名额不退速率：第一个请求结束很久之后才允许第 7 个开始。
    assert starts[6] - min(t for _, _, phase, t in recorder.events if phase == "end") > 0.8


async def test_pages_are_serial_and_keep_configured_start_interval():
    recorder = _Recorder()
    await asyncio.gather(*[
        _request("page", recorder, label=f"page-{i}", interval=0.4, hold=0.15) for i in range(3)
    ])
    assert recorder.peak_for("page") == 1
    starts = sorted(recorder.starts("page"))
    assert len(starts) == 3
    for earlier, later in zip(starts, starts[1:]):
        assert later - earlier >= 0.37
    labels = [label for label in recorder.order if label.startswith("page-")]
    for previous, current in zip(labels, labels[1:]):
        assert recorder.start_of(current) >= recorder.end_of(previous)  # 串行：前一个结束后才开始下一个


async def test_waiting_page_holds_no_inflight_slot():
    recorder = _Recorder()
    await _request("page", recorder, label="page-first", interval=2.0, hold=0.05)
    first_start = recorder.start_of("page-first")
    waiter = asyncio.create_task(_request("page", recorder, label="page-second", interval=2.0, hold=0.0))
    await asyncio.sleep(0.05)
    releases = [asyncio.Event() for _ in range(6)]
    holders = [
        asyncio.create_task(_request(kind, recorder, label=f"hold-{i}", release=releases[i]))
        for i, kind in enumerate(["image"] * 4 + ["json"] * 2)
    ]
    try:
        await _wait_until(lambda: recorder.inflight == 6, timeout=2.0)
        assert "page-second" not in recorder.order  # 页面还在等间隔
        await asyncio.sleep(0.1)
        assert recorder.inflight == 6
        releases[0].set()
        await asyncio.wait_for(waiter, timeout=2.0)
        assert recorder.start_of("page-second") - first_start >= 1.9
        for event in releases:
            event.set()
        await asyncio.gather(*holders)
    finally:
        for event in releases:
            event.set()
        for task in holders:
            task.cancel()
        await asyncio.gather(*holders, return_exceptions=True)
        if not waiter.done():
            waiter.cancel()
            await asyncio.gather(waiter, return_exceptions=True)


async def test_due_page_is_admitted_before_queued_images():
    recorder = _Recorder()
    await _request("page", recorder, label="page-first", interval=0.5, hold=0.05)
    await asyncio.sleep(1.1)  # 让页面间隔到期、速率窗口清空
    releases = [asyncio.Event() for _ in range(6)]
    holders = [
        asyncio.create_task(_request(kind, recorder, label=f"hold-{i}", release=releases[i]))
        for i, kind in enumerate(["image"] * 4 + ["json"] * 2)
    ]
    image_waiter = asyncio.create_task(_request("image", recorder, label="image-waiter"))
    page_release = asyncio.Event()
    page_waiter = asyncio.create_task(
        _request("page", recorder, label="page-second", interval=0.5, release=page_release)
    )
    try:
        await _wait_until(lambda: recorder.inflight == 6, timeout=2.0)
        await asyncio.sleep(1.1)  # 窗口清空后两者都只因分类上限排队
        assert "image-waiter" not in recorder.order
        assert "page-second" not in recorder.order
        releases[0].set()
        await _wait_until(lambda: "page-second" in recorder.order, timeout=1.5)
        await asyncio.sleep(0.2)
        assert "image-waiter" not in recorder.order  # 空出的名额先给到期的页面
        page_release.set()
        await _wait_until(lambda: "image-waiter" in recorder.order, timeout=1.5)
        assert recorder.order.index("page-second") < recorder.order.index("image-waiter")
        for event in releases:
            event.set()
        await asyncio.gather(*holders, image_waiter, page_waiter)
    finally:
        page_release.set()
        for event in releases:
            event.set()
        for task in [*holders, image_waiter, page_waiter]:
            task.cancel()
        await asyncio.gather(*holders, image_waiter, page_waiter, return_exceptions=True)


async def test_queued_requests_are_admitted_first_come_first_served():
    recorder = _Recorder()
    releases = [asyncio.Event() for _ in range(6)]
    holders = [
        asyncio.create_task(_request(kind, recorder, label=f"hold-{i}", release=releases[i]))
        for i, kind in enumerate(["image"] * 4 + ["json"] * 2)
    ]
    waiters: list[tuple[str, asyncio.Task]] = []
    try:
        await _wait_until(lambda: recorder.inflight == 6)
        await asyncio.sleep(1.15)
        for name in ["w-1", "w-2", "w-3", "n-1", "n-2"]:
            event = asyncio.Event()
            releases.append(event)
            waiters.append((name, asyncio.create_task(_request("image", recorder, label=name, release=event))))
            await asyncio.sleep(0.05)
        await asyncio.sleep(0.2)
        expected = ["w-1", "w-2", "w-3", "n-1", "n-2"]
        assert recorder.order == [f"hold-{i}" for i in range(6)]
        for index, name in enumerate(expected[:4]):
            releases[index].set()
            await _wait_until(lambda: name in recorder.order, timeout=1.5)
            admitted = [label for label in recorder.order if label in expected]
            assert admitted == expected[: index + 1]
        releases[6].set()  # 释放 w-1 的名额，最后一位才被准入
        await _wait_until(lambda: "n-2" in recorder.order, timeout=1.5)
        assert [label for label in recorder.order if label in expected] == expected
        assert recorder.peak_for("image") == 4
        for event in releases:
            event.set()
        await asyncio.gather(*holders, *[task for _, task in waiters])
    finally:
        for event in releases:
            event.set()
        for task in [*holders, *[task for _, task in waiters]]:
            task.cancel()
        await asyncio.gather(*holders, *[task for _, task in waiters], return_exceptions=True)


async def test_cancelled_waiter_and_cancelled_holder_return_their_place():
    recorder = _Recorder()
    releases = [asyncio.Event() for _ in range(4)]
    holders = [
        asyncio.create_task(_request("image", recorder, label=f"hold-{i}", release=releases[i]))
        for i in range(4)
    ]
    waiter = asyncio.create_task(_request("image", recorder, label="cancelled-waiter"))
    try:
        await _wait_until(lambda: recorder.inflight == 4)
        await asyncio.sleep(0.2)
        assert "cancelled-waiter" not in recorder.order
        waiter.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiter
        releases[0].set()
        await asyncio.wait_for(_request("image", recorder, label="after-cancel"), timeout=1.5)
        assert "after-cancel" in recorder.order
        holders[1].cancel()
        with pytest.raises(asyncio.CancelledError):
            await holders[1]
        await asyncio.wait_for(_request("image", recorder, label="after-holder-cancel"), timeout=1.5)
        assert recorder.peak_for("image") <= 4
    finally:
        for event in releases:
            event.set()
        for task in holders:
            task.cancel()
        await asyncio.gather(*holders, return_exceptions=True)


async def test_exception_inside_slot_releases_budget():
    with pytest.raises(RuntimeError, match="boom"):
        async with source_gate.request_slot("json"):
            raise RuntimeError("boom")
    recorder = _Recorder()
    releases = [asyncio.Event() for _ in range(2)]
    holders = [
        asyncio.create_task(_request("json", recorder, label=f"json-{i}", release=releases[i]))
        for i in range(2)
    ]
    try:
        await _wait_until(lambda: recorder.inflight == 2, timeout=1.0)
        assert recorder.order == ["json-0", "json-1"]
        for event in releases:
            event.set()
        await asyncio.gather(*holders)
    finally:
        for event in releases:
            event.set()
        for task in holders:
            task.cancel()
        await asyncio.gather(*holders, return_exceptions=True)


async def test_manual_pause_blocks_new_pages_but_lets_open_paper_finish():
    gate = source_gate
    entered = asyncio.Event()
    finish = asyncio.Event()

    async def running_page() -> str:
        async with gate.request_slot("page", interval=0):
            entered.set()
            await finish.wait()
        return "done"

    running = asyncio.create_task(running_page())
    try:
        await asyncio.wait_for(entered.wait(), timeout=1.0)
        gate.set_paused(desired=True, revision=gate.status().revision)
        with pytest.raises(gate.SourcePaused):
            async with gate.request_slot("page", interval=0):
                pytest.fail("人工暂停后仍放行了新页面")
        for kind in ("image", "json", "probe"):
            async with gate.request_slot(kind):
                pass
        finish.set()
        assert await asyncio.wait_for(running, timeout=1.0) == "done"
    finally:
        finish.set()
        if not running.done():
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
        gate.set_paused(desired=False, revision=gate.status().revision)
    async with gate.request_slot("page", interval=0):
        pass


async def test_manual_pause_stops_queued_page_while_open_assets_continue():
    gate = source_gate
    recorder = _Recorder()
    releases = [asyncio.Event() for _ in range(6)]
    holders = [
        asyncio.create_task(_request(kind, recorder, label=f"hold-{i}", release=releases[i]))
        for i, kind in enumerate(["image"] * 4 + ["json"] * 2)
    ]
    page = asyncio.create_task(_request("page", recorder, label="queued-page", interval=0))
    try:
        await _wait_until(lambda: recorder.inflight == 6)
        await asyncio.sleep(0.2)
        assert "queued-page" not in recorder.order
        gate.set_paused(desired=True, revision=gate.status().revision)
        with pytest.raises(gate.SourcePaused):
            await asyncio.wait_for(page, timeout=1.5)
        assert recorder.inflight == 6  # 已开始的素材请求继续运行
        releases[0].set()
        releases[4].set()
        await asyncio.wait_for(_request("image", recorder, label="after-pause-image"), timeout=1.5)
        await asyncio.wait_for(_request("json", recorder, label="after-pause-json"), timeout=1.5)
    finally:
        gate.set_paused(desired=False, revision=gate.status().revision)
        for event in releases:
            event.set()
        if not page.done():
            page.cancel()
        await asyncio.gather(*holders, page, return_exceptions=True)


async def test_source_restriction_stops_every_kind_and_honors_retry_after():
    gate = source_gate
    recorder = _Recorder()
    releases = [asyncio.Event() for _ in range(6)]
    holders = [
        asyncio.create_task(_request(kind, recorder, label=f"hold-{i}", release=releases[i]))
        for i, kind in enumerate(["image"] * 4 + ["json"] * 2)
    ]
    waiter = asyncio.create_task(_request("image", recorder, label="queued-image"))
    try:
        await _wait_until(lambda: recorder.inflight == 6)
        await asyncio.sleep(0.2)
        gate.pause("1")
        with pytest.raises(gate.SourcePaused):
            await asyncio.wait_for(waiter, timeout=1.5)
        status = gate.status()
        assert status.paused and status.reason == "restricted"
        assert 0 < status.retry_after_seconds <= 1
        for kind in ("page", "image", "json", "probe"):
            with pytest.raises(gate.SourcePaused):
                async with gate.request_slot(kind, interval=0):
                    pytest.fail("来源受限时仍放行了新请求")
        assert gate.resume() is False  # Retry-After 未到不得提前恢复
        for event in releases:
            event.set()
        await asyncio.gather(*holders)
        deadline = time.monotonic() + 3
        while gate.status().retry_after_seconds > 0 and time.monotonic() < deadline:
            await asyncio.sleep(0.05)
        assert gate.status().retry_after_seconds == 0
        assert gate.paused()  # 退避结束仍需显式恢复
        assert gate.resume() is True
        assert not gate.paused()
        for kind in ("page", "image", "json", "probe"):
            async with gate.request_slot(kind, interval=0):
                pass
    finally:
        for event in releases:
            event.set()
        if not waiter.done():
            waiter.cancel()
        await asyncio.gather(*holders, waiter, return_exceptions=True)


# ---- 多进程：共享同一 STORAGE_ROOT 的全局准入 ----


def _paper_process(root: str, paper: int, events_dir: str, barrier, timeout: float) -> None:
    settings.STORAGE_ROOT = root
    asyncio.run(_paper_requests(paper, Path(events_dir), barrier, timeout))


async def _paper_requests(paper: int, events_dir: Path, barrier, timeout: float) -> None:
    handle = (events_dir / f"paper-{paper}.jsonl").open("a", encoding="utf-8")
    counter = iter(range(10**6))

    def emit(phase: str, rid: str, kind: str) -> None:
        handle.write(json.dumps({"id": rid, "kind": kind, "phase": phase, "t": time.time()}) + "\n")
        handle.flush()

    async def request(kind: str, hold: float, *, interval: float | None = None) -> None:
        rid = f"{paper}-{next(counter)}"
        emit("enqueue", rid, kind)
        kwargs = {} if interval is None else {"interval": interval}
        async with source_gate.request_slot(kind, **kwargs):
            emit("start", rid, kind)
            await asyncio.sleep(hold)
            emit("end", rid, kind)

    async def pages() -> None:
        await request("page", 0.05, interval=0.3)
        await request("page", 0.05, interval=0.3)

    barrier.wait(timeout=timeout)
    await asyncio.gather(
        pages(),
        request("image", 0.25),
        request("image", 0.25),
        request("image", 0.25),
        # json 在共享 6/秒 窗口下约每秒才放行一个，持有时间必须长于放行间隔，
        # 才能在五进程里真实观测到「解析授权 json ≤ 2」的上限。
        request("json", 2.5),
        request("probe", 0.1),
    )
    handle.close()


def _read_events(events_dir: Path) -> list[dict]:
    events: list[dict] = []
    for path in sorted(events_dir.glob("paper-*.jsonl")):
        events.extend(json.loads(line) for line in path.read_text(encoding="utf-8").splitlines())
    return events


def _peak(events: list[dict], kinds: set[str] | None = None) -> int:
    timeline = sorted(
        (e["t"], 1 if e["phase"] == "start" else -1)
        for e in events
        if e["phase"] in ("start", "end") and (kinds is None or e["kind"] in kinds)
    )
    active = peak = 0
    for _, delta in timeline:
        active += delta
        peak = max(peak, active)
    return peak


def test_five_papers_in_five_processes_share_one_global_gate(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    events_dir = tmp_path / "events"
    events_dir.mkdir()
    barrier = ctx.Barrier(5)
    processes = [
        ctx.Process(target=_paper_process, args=(str(tmp_path), paper, str(events_dir), barrier, 40.0))
        for paper in range(5)
    ]
    for process in processes:
        process.start()
    try:
        for process in processes:
            process.join(timeout=60)
            assert process.exitcode == 0, f"子进程异常退出: {process.exitcode}"
    finally:
        for process in processes:
            if process.is_alive():
                process.terminate()
                process.join()
    events = _read_events(events_dir)
    starts = sorted((e for e in events if e["phase"] == "start"), key=lambda e: e["t"])
    assert len(starts) == 35
    assert len([e for e in events if e["phase"] == "end"]) == 35
    # 独立测得的并发峰值
    assert _peak(events) == 6
    assert _peak(events, {"image"}) == 4
    assert _peak(events, {"json"}) == 2
    assert _peak(events, {"page"}) == 1
    # 任意 1 秒内最多 6 次新请求
    times = [e["t"] for e in starts]
    for index in range(len(times) - 6):
        assert times[index + 6] - times[index] >= 0.95
    # 列表/详情页面开始间隔保留配置值（0.3 秒），且串行
    page_events = sorted((e for e in events if e["kind"] == "page"), key=lambda e: e["t"])
    page_starts = [e["t"] for e in page_events if e["phase"] == "start"]
    assert len(page_starts) == 10
    for earlier, later in zip(page_starts, page_starts[1:]):
        assert later - earlier >= 0.27
    # 公平防饥饿：FIFO 准入下最坏延迟由更早入队的请求数决定。这里 35 个请求按 6/秒 放行，
    # 页面在共享速率窗口下约 1 个/秒（10 个页面最多排到第 5 个 ≈ 4 秒），因此每份试卷
    # 都必须在首个请求入队后 5 秒内拿到第一次准入；若某进程被饿到只剩它自己就不会满足。
    enqueued = {e["id"]: e["t"] for e in events if e["phase"] == "enqueue"}
    for paper in range(5):
        first_start = min(e["t"] for e in starts if e["id"].startswith(f"{paper}-"))
        assert first_start - min(enqueued.values()) <= 5.0
    last_end = max(e["t"] for e in events if e["phase"] == "end")
    assert last_end - min(enqueued.values()) <= 15.0
    # 吞吐没有被串行化：35 个请求远少于串行耗时
    assert times[-1] - times[0] <= 12.0


def _hold_image_slots(root: str, ready: str, count: int) -> None:
    settings.STORAGE_ROOT = root

    async def main() -> None:
        admitted: list[int] = []

        async def hold(index: int) -> None:
            async with source_gate.request_slot("image"):
                admitted.append(index)
                await asyncio.Event().wait()

        tasks = [asyncio.create_task(hold(i)) for i in range(count)]
        while len(admitted) < count:
            await asyncio.sleep(0.01)
        Path(ready).write_text("ready", encoding="utf-8")
        await asyncio.gather(*tasks)

    asyncio.run(main())


def test_killed_process_releases_its_inflight_slots(tmp_path):
    ctx = multiprocessing.get_context("spawn")
    ready = tmp_path / "ready"
    process = ctx.Process(target=_hold_image_slots, args=(str(tmp_path), str(ready), 4))
    process.start()
    try:
        deadline = time.monotonic() + 40
        while not ready.exists() and time.monotonic() < deadline:
            assert process.exitcode is None, "子进程提前退出"
            time.sleep(0.05)
        assert ready.exists()
        time.sleep(1.1)  # 让这 4 次开始滑出 1 秒速率窗口
        process.kill()
        process.join(timeout=10)
        assert process.exitcode == -signal.SIGKILL
    finally:
        if process.is_alive():
            process.terminate()
            process.join()

    async def check() -> _Recorder:
        recorder = _Recorder()
        releases = [asyncio.Event() for _ in range(4)]
        tasks = [
            asyncio.create_task(_request("image", recorder, label=f"after-{i}", release=releases[i]))
            for i in range(4)
        ]
        try:
            await _wait_until(lambda: recorder.inflight == 4, timeout=3.0)
        finally:
            for event in releases:
                event.set()
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
        return recorder

    recorder = asyncio.run(check())
    assert recorder.inflight == 0
    assert sorted(recorder.order) == ["after-0", "after-1", "after-2", "after-3"]


def _probe_process(root: str, result_path: str, now: float) -> None:
    settings.STORAGE_ROOT = root
    # spawn 导入模块需要时间，子进程使用父进程发起探测时的时钟。
    source_gate._now = lambda: now

    async def main() -> None:
        outcome: dict[str, str] = {}
        for kind in ("page", "image", "json", "probe"):
            try:
                async with source_gate.request_slot(kind, interval=0):
                    outcome[kind] = "admitted"
            except source_gate.SourcePaused:
                outcome[kind] = "paused"
        Path(result_path).write_text(json.dumps(outcome), encoding="utf-8")

    asyncio.run(main())


def _run_probe(ctx, tmp_path: Path, name: str) -> dict[str, str]:
    result_path = tmp_path / f"probe-{name}.json"
    process = ctx.Process(target=_probe_process, args=(str(tmp_path), str(result_path), source_gate._now()))
    process.start()
    process.join(timeout=60)
    assert process.exitcode == 0, f"子进程异常退出: {process.exitcode}"
    return json.loads(result_path.read_text(encoding="utf-8"))


def test_manual_pause_and_source_restriction_apply_across_processes(tmp_path, monkeypatch):
    ctx = multiprocessing.get_context("spawn")
    gate = source_gate
    gate.set_paused(desired=True, revision=gate.status().revision)
    assert _run_probe(ctx, tmp_path, "manual") == {
        "page": "paused", "image": "admitted", "json": "admitted", "probe": "admitted",
    }
    gate.set_paused(desired=False, revision=gate.status().revision)
    assert _run_probe(ctx, tmp_path, "open") == {
        "page": "admitted", "image": "admitted", "json": "admitted", "probe": "admitted",
    }
    now = gate._now()
    monkeypatch.setattr(gate, "_now", lambda: now)
    gate.pause("1")
    assert _run_probe(ctx, tmp_path, "restricted") == {
        "page": "paused", "image": "paused", "json": "paused", "probe": "paused",
    }
    assert not gate.resume()
    now += 1
    # 冷却结束后允许登录探测，内容采集仍须显式恢复。
    assert _run_probe(ctx, tmp_path, "cooled") == {
        "page": "paused", "image": "paused", "json": "paused", "probe": "admitted",
    }
    assert gate.resume() is True
    assert _run_probe(ctx, tmp_path, "resumed") == {
        "page": "admitted", "image": "admitted", "json": "admitted", "probe": "admitted",
    }

# ---------------------------------------------------------------------------
# 真实入口接线：模拟 HTTP 观察名额、重试计数、预取与缓存
# ---------------------------------------------------------------------------

PAGE_HTML = (
    "<html><body><section class='exam-box'>组卷网模拟试卷"
    "<div class='tk-quest-item'><div class='exam-item__cnt'>1. 求值。</div></div></section></body></html>"
)
ANSWER_BASE = "https://imzujuan.xkw.com/answer"
ANSWER_HEADER = "user_token=probe-token; bankId=11"


class _SlotSpy:
    """记录经过 request_slot 的排队与准入，验证真实入口共用同一名额。"""

    def __init__(self) -> None:
        self.queued: list[str] = []
        self.entered: list[str] = []

    def count(self, kind: str) -> int:
        return self.entered.count(kind)

    def queued_count(self, kind: str) -> int:
        return self.queued.count(kind)


@pytest.fixture
def slot_spy(monkeypatch):
    spy = _SlotSpy()
    original = source_gate.request_slot

    @contextlib.asynccontextmanager
    async def spy_slot(kind, **kwargs):
        spy.queued.append(kind)
        async with original(kind, **kwargs):
            spy.entered.append(kind)
            yield

    monkeypatch.setattr(source_gate, "request_slot", spy_slot)
    return spy


@pytest.fixture
def short_page_budget(monkeypatch):
    """把 question_fetch 固定的 50 秒页面预算缩到 0.4 秒，用于验证排队不占网络预算。"""
    original = source_gate.page_timeout

    @contextlib.asynccontextmanager
    async def scaled(seconds):
        async with original(min(seconds, 0.4)) as deadline:
            yield deadline

    monkeypatch.setattr(source_gate, "page_timeout", scaled)
    return 0.4


async def _hold(kind: str, release: asyncio.Event, *, started: asyncio.Event, interval: float = 0) -> None:
    async with source_gate.request_slot(kind, interval=interval):
        started.set()
        await release.wait()


def _fetcher(handler, *, page_interval=lambda: 0):
    return zjw_fetch.QuestionFetcher(
        transport=httpx.MockTransport(handler),
        resolver=_FakeResolver(),
        enable_disk_cache=False,
        page_interval=page_interval,
    )


def _html_ok(calls: list[str]):
    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, content=PAGE_HTML.encode(), headers={"content-type": "text/html"})

    return handler


def _png_ok(calls: list[str]):
    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(200, content=_PNG_1X1, headers={"content-type": "image/png"})

    return handler


async def test_fetch_html_waits_for_the_global_page_slot(slot_spy):
    calls: list[str] = []
    fetcher = _fetcher(_html_ok(calls))
    started, release = asyncio.Event(), asyncio.Event()
    holder = asyncio.create_task(_hold('page', release, started=started))
    await asyncio.wait_for(started.wait(), timeout=2)
    try:
        pending = asyncio.create_task(asyncio.to_thread(fetcher.fetch_html, DETAIL, None))
        await asyncio.sleep(0.3)
        assert calls == []
        release.set()
        html = await asyncio.wait_for(pending, timeout=5)
    finally:
        release.set()
        await holder

    assert "组卷网模拟试卷" in html
    assert calls == [DETAIL]
    assert slot_spy.count("page") == 2


async def test_fetch_html_retry_reacquires_the_page_slot_for_every_http(slot_spy):
    calls: list[float] = []

    def handler(request):
        calls.append(time.monotonic())
        if len(calls) <= 2:
            return httpx.Response(503, headers={"content-type": "text/html"})
        return httpx.Response(200, content=PAGE_HTML.encode(), headers={"content-type": "text/html"})

    fetcher = _fetcher(handler, page_interval=lambda: 1.0)
    html = await asyncio.wait_for(asyncio.to_thread(fetcher.fetch_html, DETAIL, None), timeout=20)

    assert "组卷网模拟试卷" in html
    # 每次真实 HTTP（含重试）都重新排队占一个页面名额，并保持开始间隔。
    assert len(calls) == 3
    assert slot_spy.count("page") == 3
    for previous, current in zip(calls, calls[1:]):
        assert current - previous >= 0.9


async def test_fetch_html_completes_after_queueing_past_the_http_budget(short_page_budget, slot_spy):
    calls: list[str] = []
    fetcher = _fetcher(_html_ok(calls))
    started, release = asyncio.Event(), asyncio.Event()
    holder = asyncio.create_task(_hold('page', release, started=started))
    await asyncio.wait_for(started.wait(), timeout=2)
    try:
        pending = asyncio.create_task(asyncio.to_thread(fetcher.fetch_html, DETAIL, None))
        await asyncio.sleep(1.0)
        assert calls == []
        release.set()
        html = await asyncio.wait_for(pending, timeout=6)
    finally:
        release.set()
        await holder

    assert "组卷网模拟试卷" in html
    assert calls == [DETAIL]
    assert slot_spy.count("page") == 2


async def test_fetch_image_waits_for_image_slots_and_memory_cache_skips_them(slot_spy):
    calls: list[str] = []
    fetcher = _fetcher(_png_ok(calls))
    started, release = asyncio.Event(), asyncio.Event()
    holders = [asyncio.create_task(_hold('image', release, started=started)) for _ in range(4)]
    await asyncio.wait_for(started.wait(), timeout=2)
    try:
        pending = asyncio.create_task(asyncio.to_thread(fetcher.fetch_image, FORMULA, None))
        await asyncio.sleep(0.3)
        assert calls == []
        release.set()
        content = await asyncio.wait_for(pending, timeout=6)
    finally:
        release.set()
        for task in holders:
            await task

    assert content == _PNG_1X1
    assert calls == [FORMULA]
    assert slot_spy.count("image") == 5

    # 同一公式再次命中内存缓存：不发 HTTP，也不再占用图片名额。
    cached = await asyncio.to_thread(fetcher.fetch_image, FORMULA, None)
    assert cached == content
    assert calls == [FORMULA]
    assert slot_spy.count("image") == 5


async def test_prefetch_images_uses_the_image_slots(slot_spy):
    calls: list[str] = []
    fetcher = _fetcher(_png_ok(calls))
    urls = [f'https://staticzujuan.xkw.com/quesimg/Upload/formula/prefetch-{index}.png' for index in range(3)]
    started, release = asyncio.Event(), asyncio.Event()
    holders = [asyncio.create_task(_hold('image', release, started=started)) for _ in range(4)]
    await asyncio.wait_for(started.wait(), timeout=2)
    try:
        pending = asyncio.create_task(asyncio.to_thread(fetcher.prefetch_images, urls))
        await asyncio.sleep(0.3)
        assert calls == []
        release.set()
        await asyncio.wait_for(pending, timeout=20)
    finally:
        release.set()
        for task in holders:
            await task

    assert sorted(calls) == sorted(urls)
    assert slot_spy.count("image") == 7


async def test_fetch_answer_waits_for_the_two_json_slots(slot_spy):
    calls: list[str] = []

    def handler(request):
        calls.append(str(request.url))
        if request.method == "POST":
            return httpx.Response(200, json={"key": "signed-key"})
        return httpx.Response(200, content=_PNG_1X1, headers={"content-type": "image/png"})

    fetcher = _fetcher(handler)
    fetcher.answer_base = ANSWER_BASE
    started, release = asyncio.Event(), asyncio.Event()
    holders = [asyncio.create_task(_hold('json', release, started=started)) for _ in range(2)]
    await asyncio.wait_for(started.wait(), timeout=2)
    try:
        pending = asyncio.create_task(
            asyncio.to_thread(fetcher.fetch_answer, DETAIL, None, ANSWER_HEADER)
        )
        await asyncio.sleep(0.3)
        assert calls == []
        release.set()
        content = await asyncio.wait_for(pending, timeout=10)
    finally:
        release.set()
        for task in holders:
            await task

    assert content == _PNG_1X1
    assert any('/check_ques_parse' in url for url in calls)
    assert slot_spy.count("json") == 3
    assert slot_spy.count("image") == 1


async def test_image_rate_limit_pauses_the_global_gate_with_retry_after():
    calls: list[str] = []

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(429, headers={"content-type": "image/png", "retry-after": "7"})

    fetcher = _fetcher(handler)
    with pytest.raises(zjw_fetch.ZjwQuestionFetchError) as raised:
        await asyncio.to_thread(fetcher.fetch_image, FORMULA, None)

    assert raised.value.code == "source_restricted"
    assert raised.value.request_kind == "image"
    assert calls == [FORMULA]
    status = source_gate.status()
    assert status.paused is True and status.reason == "restricted"
    assert 5 <= status.retry_after_seconds <= 7
    with pytest.raises(source_gate.SourcePaused):
        async with source_gate.request_slot('page', interval=0):
            pass
    with pytest.raises(source_gate.SourcePaused):
        async with source_gate.request_slot('image'):
            pass


async def test_image_waiter_paused_by_another_worker_reports_source_restricted(slot_spy):
    calls: list[str] = []
    fetcher = _fetcher(_png_ok(calls))
    started, release = asyncio.Event(), asyncio.Event()
    holders = [asyncio.create_task(_hold('image', release, started=started)) for _ in range(4)]
    await asyncio.wait_for(started.wait(), timeout=2)
    pending = asyncio.create_task(asyncio.to_thread(fetcher.fetch_image, FORMULA, None))
    try:
        await _wait_until(lambda: slot_spy.queued_count('image') == 5)
        assert calls == []
        source_gate.pause('4')
        with pytest.raises(zjw_fetch.ZjwQuestionFetchError) as raised:
            await asyncio.wait_for(pending, timeout=5)
    finally:
        release.set()
        for task in holders:
            await task
        if not pending.done():
            pending.cancel()

    assert raised.value.code == "source_restricted"
    assert raised.value.request_kind == "image"
    assert calls == []


async def test_collector_page_fetch_uses_the_shared_page_slot(slot_spy):
    calls: list[str] = []
    fetcher = collector.SafeHtmlFetcher(
        transport=httpx.MockTransport(_html_ok(calls)), resolver=_FakeResolver()
    )
    started, release = asyncio.Event(), asyncio.Event()
    holder = asyncio.create_task(_hold('page', release, started=started))
    await asyncio.wait_for(started.wait(), timeout=2)
    try:
        with source_gate.page_policy(0):
            pending = asyncio.create_task(fetcher(DETAIL))
            await asyncio.sleep(0.3)
            assert calls == []
            release.set()
            fetched = await asyncio.wait_for(pending, timeout=6)
    finally:
        release.set()
        await holder

    assert "组卷网模拟试卷" in fetched.html
    assert calls == [DETAIL]
    assert slot_spy.count("page") == 2


async def test_collector_page_completes_after_queueing_past_its_http_timeout(slot_spy):
    calls: list[str] = []
    fetcher = collector.SafeHtmlFetcher(
        transport=httpx.MockTransport(_html_ok(calls)), resolver=_FakeResolver(), timeout_seconds=0.4
    )
    started, release = asyncio.Event(), asyncio.Event()
    holder = asyncio.create_task(_hold('page', release, started=started))
    await asyncio.wait_for(started.wait(), timeout=2)
    try:
        with source_gate.page_policy(0):
            pending = asyncio.create_task(fetcher(DETAIL))
            await asyncio.sleep(1.0)
            assert calls == []
            release.set()
            fetched = await asyncio.wait_for(pending, timeout=6)
    finally:
        release.set()
        await holder

    assert "组卷网模拟试卷" in fetched.html
    assert calls == [DETAIL]
    assert slot_spy.count("page") == 2


async def test_collector_rate_limit_pauses_the_global_gate_with_retry_after():
    calls: list[str] = []

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(429, headers={"content-type": "text/html", "retry-after": "9"})

    fetcher = collector.SafeHtmlFetcher(transport=httpx.MockTransport(handler), resolver=_FakeResolver())
    with source_gate.page_policy(0):
        with pytest.raises((httpx.HTTPError, collector.CollectorFetchError, source_gate.SourcePaused)):
            await asyncio.wait_for(fetcher(DETAIL), timeout=6)

    assert calls == [DETAIL]
    status = source_gate.status()
    assert status.paused is True and status.reason == "restricted"
    assert 7 <= status.retry_after_seconds <= 9


async def test_asset_localizer_downloads_use_the_image_slots(monkeypatch, slot_spy):
    calls: list[str] = []
    monkeypatch.setattr(
        asset_localizer, "PinnedAsyncHTTPTransport", lambda *args, **kwargs: httpx.MockTransport(_png_ok(calls))
    )
    fetcher = asset_localizer.SafeAssetFetcher(resolver=_FakeResolver())
    started, release = asyncio.Event(), asyncio.Event()
    holders = [asyncio.create_task(_hold('image', release, started=started)) for _ in range(4)]
    await asyncio.wait_for(started.wait(), timeout=2)
    try:
        pending = asyncio.create_task(fetcher.fetch(FORMULA))
        await asyncio.sleep(0.3)
        assert calls == []
        release.set()
        asset = await asyncio.wait_for(pending, timeout=6)
    finally:
        release.set()
        for task in holders:
            await task

    assert asset.content == _PNG_1X1
    assert calls == [FORMULA]
    assert slot_spy.count("image") == 5


@pytest.fixture
def probe_session(tmp_path, monkeypatch):
    path = tmp_path / "private-session.json"
    path.write_text("user_token=probe-token", encoding="utf-8")
    path.chmod(0o600)
    monkeypatch.setattr(settings, "ZJW_COOKIE_FILE", str(path))
    monkeypatch.setattr(settings, "ZJW_COOKIE_OWNER_ID", str(OWNER))
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_CHECK_ENABLED", False)
    monkeypatch.setattr(settings, "ZJW_COOKIE_AUTO_RENEW_ENABLED", False)
    monkeypatch.setattr(settings, "ZJW_CREDENTIALS_FILE", "")
    monkeypatch.setattr(settings, "ZJW_BROWSER_PROFILE_DIR", "")
    monkeypatch.setattr(settings, "ZJW_COOKIE_RENEW_LEAD_MINUTES", 60)
    return path


@pytest.fixture
def probe_network(monkeypatch):
    return _Network(monkeypatch)


async def test_probe_uses_the_probe_slot_and_source_restriction_aborts_before_http(
    probe_session, probe_network, slot_spy
):
    probe_network.reply(body=PROFILE)
    checked = []

    def check_version():
        checked.append((slot_spy.count("probe"), len(probe_network.requests)))

    assert await cookie_session._probe("user_token=probe-token", check_version=check_version) == ("valid", None, ())
    assert checked == [(1, 0)]
    assert slot_spy.count("probe") == 1

    # 来源受限停全部：探测同样被准入挡下，不占用名额也不发 HTTP，
    # 由调用方（巡检/登录观察）自行决定如何记录。
    source_gate.pause('6')
    probe_network.requests.clear()
    with pytest.raises(source_gate.SourcePaused):
        await cookie_session._probe('user_token=probe-token', check_version=check_version)

    assert checked == [(1, 0)]
    assert probe_network.requests == []
    assert slot_spy.count("probe") == 1


async def test_probe_rate_limit_pauses_the_global_gate_with_retry_after(probe_session, probe_network, slot_spy):
    probe_network.reply(status=429, headers=[("Retry-After", "8")], body=b"")

    status, reason, _ = await cookie_session._probe('user_token=probe-token', check_version=lambda: None)

    assert status == "restricted"
    assert reason == "rate_limited"
    assert slot_spy.count("probe") == 1
    gate_status = source_gate.status()
    assert gate_status.paused is True and gate_status.reason == "restricted"
    assert 6 <= gate_status.retry_after_seconds <= 8
    with pytest.raises(source_gate.SourcePaused):
        async with source_gate.request_slot('page', interval=0):
            pass


class _StubJob:
    cancel_requested = False


class _StubDb:
    """只提供 prepare_pdf 错误分类需要的两次调用，不连接任何业务库。"""

    def __init__(self) -> None:
        self.rollbacks = 0

    def rollback(self) -> None:
        self.rollbacks += 1

    def get(self, model, key):
        del model, key
        return _StubJob()


def _snapshot() -> prepare_pdf._AttemptSnapshot:
    return prepare_pdf._AttemptSnapshot(
        job_id=uuid.uuid4(),
        paper_id=uuid.uuid4(),
        attempt_token="token",
        artifact_version="v1",
        paper_version=1,
        source_provider="zjw",
        source_external_id=None,
        source_url=DETAIL,
        canonical_url=DETAIL,
        source_title=None,
        paper_title="模拟试卷",
        original_filename=None,
        standard_file_id=None,
        content_hash=None,
        source_html_file_id=None,
        batch_id=None,
    )


async def test_legacy_import_fetch_reports_gate_restriction_as_non_retryable():
    calls: list[str] = []
    fetcher = collector.SafeHtmlFetcher(transport=httpx.MockTransport(_html_ok(calls)), resolver=_FakeResolver())
    source_gate.pause()

    with source_gate.page_policy(0):
        with pytest.raises(prepare_pdf.ImportStageError) as raised:
            await asyncio.to_thread(prepare_pdf._run_zjw_source_fetch, _StubDb(), _snapshot(), fetcher, DETAIL)

    assert calls == []
    assert raised.value.retryable is False
    assert raised.value.code in {"ZJW_ACCESS_RESTRICTED", "ZJW_SOURCE_RESTRICTED"}


async def test_legacy_import_fetch_honors_retry_after_from_the_response():
    calls: list[str] = []

    def handler(request):
        calls.append(str(request.url))
        return httpx.Response(429, headers={"content-type": "text/html", "retry-after": "9"})

    fetcher = collector.SafeHtmlFetcher(transport=httpx.MockTransport(handler), resolver=_FakeResolver())
    with source_gate.page_policy(0):
        with pytest.raises(prepare_pdf.ImportStageError) as raised:
            await asyncio.to_thread(prepare_pdf._run_zjw_source_fetch, _StubDb(), _snapshot(), fetcher, DETAIL)

    assert calls == [DETAIL]
    assert raised.value.retryable is False
    assert raised.value.code in {"ZJW_ACCESS_RESTRICTED", "ZJW_SOURCE_RESTRICTED"}
    status = source_gate.status()
    assert status.paused is True and status.reason == "restricted"
    assert 7 <= status.retry_after_seconds <= 9


async def test_earlier_long_interval_page_is_not_overtaken_by_a_later_short_page():
    """先到且间隔更长的页面排在队首，后到的短间隔页面不得插队。"""
    recorder = _Recorder()
    await _request('page', recorder, label='seed', interval=0)
    first = asyncio.create_task(
        _request('page', recorder, label='first-long', interval=1.0, hold=0.05)
    )
    await _wait_until(lambda: recorder.order == ['seed', 'first-long'], timeout=4.0)
    second = asyncio.create_task(
        _request('page', recorder, label='second-short', interval=0.5, hold=0.05)
    )
    try:
        await asyncio.wait_for(first, timeout=6)
        await asyncio.wait_for(second, timeout=6)
    finally:
        for task in (first, second):
            if not task.done():
                task.cancel()

    assert recorder.order == ['seed', 'first-long', 'second-short']
    assert recorder.start_of('first-long') - recorder.end_of('seed') >= 0.9


async def test_legacy_page_slot_still_queues_pages_with_their_start_interval():
    """兼容保留的 page_slot 仍转调 request_slot('page')：页面串行、开始间隔生效，支持可调用间隔。"""
    recorder = _Recorder()

    async def legacy(label: str, interval) -> None:
        async with source_gate.page_slot(interval):
            recorder.enter('page', label)
            recorder.leave('page', label)

    await asyncio.gather(
        legacy('first', 0.3),
        legacy('second', 0.3),
        legacy('third', lambda: 0.3),
    )

    assert recorder.order == ['first', 'second', 'third']
    starts = recorder.starts('page')
    assert starts[1] - starts[0] >= 0.25
    assert starts[2] - starts[1] >= 0.25
