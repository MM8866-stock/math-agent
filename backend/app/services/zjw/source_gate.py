"""共享存储上的组卷网页面串行队列。暂停状态独立于页面锁，素材响应也能立即叫停采集。"""

import asyncio
from collections.abc import Callable
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from email.utils import parsedate_to_datetime
import fcntl
from hashlib import sha256
import json
import logging
import math
import random
from time import monotonic
import os
from pathlib import Path
from time import time as _now
from typing import Literal
from uuid import uuid4

from app.config import settings

logger = logging.getLogger(__name__)


class SourcePaused(RuntimeError):
    """本次尚未发起请求，保留原任务等待人工恢复。"""


def _root() -> Path:
    return Path(settings.STORAGE_ROOT) / "zjw_source_gate"


@dataclass(frozen=True)
class GateStatus:
    paused: bool
    reason: Literal["manual", "restricted"] | None
    retry_after_seconds: int
    revision: str


class GateConflict(RuntimeError):
    """当前版本或来源等待期限不允许执行操作。"""


@contextmanager
def _state_lock():
    root = _root()
    root.mkdir(parents=True, exist_ok=True)
    with (root / "state.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield root


def _present(path: Path) -> bool:
    try:
        path.stat()
    except FileNotFoundError:
        return False
    return True


def restricted() -> bool:
    """已开始的试卷仍可读取素材，除非来源已明确限制访问。"""
    return _present(_root() / "paused")


def paused() -> bool:
    return restricted() or _present(_root() / "manual")


def _retry_at(hint: str | None) -> float:
    text = (hint or "").strip()
    if not text or len(text) > 80:
        return 0.0
    if text.isascii() and text.isdigit():
        return _now() + int(text)
    try:
        return parsedate_to_datetime(text).timestamp()
    except (ValueError, TypeError, OverflowError, OSError):
        return 0.0


def _timestamp(path: Path) -> float:
    try:
        value = float(path.read_text(encoding="ascii"))
    except FileNotFoundError:
        return 0.0
    if not math.isfinite(value) or value < 0:
        raise ValueError("invalid ZJW gate timestamp")
    return value


def _publish(path: Path, value: float | str) -> None:
    # 同一状态的写者已互斥。原子替换避免进程中断留下空时间戳。
    pending = path.with_suffix(".tmp")
    pending.write_text(str(value), encoding="ascii")
    os.replace(pending, path)


def _status(root: Path) -> GateStatus:
    # 兼容只有时间戳的旧标记。版本不随倒计时变化，且包含标记身份，
    # 即使写入限制后进程中断、尚未更新版本，也不能凭旧界面恢复。
    reason: Literal["manual", "restricted"] | None = None
    deadline = 0.0
    if restricted():
        reason = "restricted"
        deadline = _timestamp(root / "paused")
    elif _present(root / "manual"):
        reason = "manual"
    try:
        generation = (root / "revision").read_bytes()
    except FileNotFoundError:
        generation = b""
    revision = sha256(generation)
    if reason:
        marker = (root / ("paused" if reason == "restricted" else "manual")).stat()
        revision.update(f"{reason}:{marker.st_ino}:{marker.st_ctime_ns}:{deadline}".encode())
    return GateStatus(reason is not None, reason, max(0, math.ceil(deadline - _now())), revision.hexdigest())


def pause(retry_after: str | None = None) -> None:
    with _state_lock() as root:
        marker = root / "paused"
        _publish(marker, max(_timestamp(marker), _retry_at(retry_after)))
        # 即使截止时间没有延长，每次新限制都要作废旧的恢复请求。
        _publish(root / "revision", uuid4().hex)
    logger.warning("组卷网采集已暂停，请确认来源可用后在导入中心或执行 zjw-source-resume 恢复")


def _resume(root: Path, current: GateStatus) -> bool:
    if current.retry_after_seconds:
        return False
    if current.paused:
        _publish(root / "revision", uuid4().hex)
        (root / "manual").unlink(missing_ok=True)
        (root / "paused").unlink(missing_ok=True)
    return True


def resume() -> bool:
    """命令行显式恢复，不能提前结束服务端要求的等待。"""
    with _state_lock() as root:
        return _resume(root, _status(root))


def status() -> GateStatus:
    with _state_lock() as root:
        return _status(root)


def set_paused(*, desired: bool, revision: str) -> GateStatus:
    """在同一状态锁内比较版本、变更标记并返回新快照。"""
    with _state_lock() as root:
        current = _status(root)
        if current.revision != revision:
            raise GateConflict("组卷网采集状态已变化，请刷新后重试")
        if current.paused == desired:
            return current
        if desired:
            _publish(root / "manual", uuid4().hex)
        elif not _resume(root, current):
            raise GateConflict("来源要求的等待时间尚未结束，请稍后再恢复采集")
        return _status(root)


RequestKind = Literal["page", "image", "json", "probe"]
_LIMIT = 6
_CAPS = {"image": 4, "json": 2, "page": 1, "probe": _LIMIT}
_POLL = 0.05
_WAITER_TTL = 0.5


def _try_lock(root: Path, index: int):
    lock = (root / f"request-{index}.lock").open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        return None
    return lock


def _admit(kind, ticket, interval, probe_revision: str | None = None):
    # 仅在准入时串行更新。网络期间只持独立槽锁，进程退出后由内核释放。
    with _state_lock() as root:
        if probe_revision is not None:
            # 只有登录态核验可按原暂停版本排队。排队期间再次受限或人工恢复均使许可失效。
            gate = _status(root)
            if (kind != "probe" or gate.reason != "restricted" or gate.retry_after_seconds
                    or gate.revision != probe_revision):
                raise SourcePaused
        elif restricted() or (kind == "page" and paused()):
            raise SourcePaused
        state = root / "requests.json"
        try:
            data = json.loads(state.read_text(encoding="ascii"))
        except FileNotFoundError:
            data = {"starts": [], "active": {}, "queue": {}}
        now = monotonic()
        starts = [t for t in data["starts"] if 0 <= now - t < 1]
        active = data["active"]
        for index in list(active):
            free = _try_lock(root, int(index))
            if free is not None:
                free.close()
                del active[index]

        # 分段驱动的 Runner 可能长时间不调度队首。仅等待位置需要续期，
        # 在途名额永远不按时间回收。恢复调度后保留原先的排队顺序。
        queue = {key: row for key, row in data["queue"].items() if 0 <= now - row[0] < _WAITER_TTL}
        queue[ticket] = [now, kind, interval]
        previous = _timestamp(root / "last_start")
        wall = _now()
        first_page = min((key for key, row in queue.items() if row[1] == "page"), default=None)
        eligible = [
            (category != "page", key)
            for key, (_, category, delay) in queue.items()
            if list(active.values()).count(category) < _CAPS[category]
            and (category != "page" or (key == first_page and not paused() and (not previous or wall >= previous + delay)))
        ]
        lock = None
        try:
            if len(starts) < _LIMIT and len(active) < _LIMIT and eligible and min(eligible)[1] == ticket:
                index = next(i for i in range(_LIMIT) if str(i) not in active)
                lock = _try_lock(root, index)
                if lock is None:
                    raise RuntimeError("inconsistent ZJW request slot")
                active[str(index)] = kind
                del queue[ticket]
                if kind == "page":
                    _publish(root / "last_start", _now())
                starts.append(monotonic())
            _publish(state, json.dumps({"starts": starts, "active": active, "queue": queue}))
            delay = max(0, previous + interval - wall) if previous and kind == "page" else 0
            return lock, len(active), min(_POLL, delay) if delay else _POLL
        except BaseException:
            if lock is not None:
                lock.close()
            raise


_page_policy = ContextVar("zjw_page_policy", default=None)
_budget = ContextVar("zjw_http_budget", default=None)


@contextmanager
def page_policy(interval, *, sleep=asyncio.sleep, check=None):
    """只传递页面配置，真正发送时（含挑战重试）才排队。"""
    token = _page_policy.set((interval, sleep, check))
    try:
        yield
    finally:
        _page_policy.reset(token)


@asynccontextmanager
async def page_timeout(seconds: float):
    async with asyncio.timeout(seconds) as budget:
        token = _budget.set(budget)
        try:
            yield budget.when()
        finally:
            _budget.reset(token)


def page_deadline(default):
    budget = _budget.get()
    return budget.when() if budget is not None else default


@asynccontextmanager
async def request_slot(kind: RequestKind, *, interval=None, sleep=asyncio.sleep, check=None,
                       probe_revision: str | None = None):
    """每次真实 HTTP 发起前排队，响应流关闭后释放。"""
    if kind not in _CAPS:
        raise ValueError("invalid ZJW request kind")
    if kind == "page" and interval is None and (policy := _page_policy.get()):
        interval, sleep, check = policy
    if interval is None:
        interval = random.randint(10, 20) if kind == "page" else 0
    elif callable(interval):
        interval = interval()
    start = monotonic()
    ticket = f"{start:025.9f}-{uuid4().hex}"
    next_check = 0.0
    while True:
        if check is not None and monotonic() >= next_check:
            await check()
            next_check = monotonic() + 2
        lock, in_flight, delay = _admit(kind, ticket, interval, probe_revision)
        if lock is not None:
            break
        budget = _budget.get()
        if budget is None:
            await sleep(delay)
        else:
            before = asyncio.get_running_loop().time()
            deadline = budget.when()
            budget.reschedule(None)
            try:
                await sleep(delay)
            finally:
                budget.reschedule(deadline + (asyncio.get_running_loop().time() - before))
    with lock:
        wait_ms = round((monotonic() - start) * 1000)
        failed = True
        try:
            yield
            failed = False
        finally:
            logger.info("ZJW HTTP kind=%s in_flight=%s wait_ms=%s failed=%s", kind, in_flight, wait_ms, failed)


def page_slot(interval: float | Callable[[], float], *, sleep=asyncio.sleep, check=None):
    return request_slot("page", interval=interval, sleep=sleep, check=check)
