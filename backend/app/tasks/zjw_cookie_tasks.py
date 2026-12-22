"""定期巡检本机组卷网登录态（默认关闭）。"""

import asyncio
from time import time
from typing import cast

from celery import Task
from celery.signals import worker_ready

from app.config import settings
from app.services.zjw.cookie_session import pending_cookie_update, run_background_check
from app.services.zjw.maintenance import DUPLICATE_WINDOW, BackgroundSource
from app.services.zjw.question_cookie import configured_cookie_owner
from app.tasks.celery_app import celery_app

_HEARTBEAT_SECONDS = 30
_WAKE_GAP_SECONDS = 120


@celery_app.task(name="app.tasks.check_zjw_cookie_session", ignore_result=True)
def check_zjw_cookie_session_task(
    source: BackgroundSource = "scheduled",
) -> None:
    """仅当显式开启后台巡检且服务配置存在合法归属时才执行。"""
    if not settings.ZJW_COOKIE_AUTO_CHECK_ENABLED:
        return
    if source not in ("scheduled", "startup", "wake", "update"):
        raise ValueError("无效的后台巡检来源")
    owner = configured_cookie_owner()
    if owner is not None:
        asyncio.run(run_background_check(owner, source=source))


@worker_ready.connect(weak=False)
def _start_background_checks(sender, **_: object) -> None:
    """仅在本应用 worker 主进程注册，子进程执行任务时再核对开关与归属。"""
    if sender.app is not celery_app or not settings.ZJW_COOKIE_AUTO_CHECK_ENABLED:
        return
    if configured_cookie_owner() is None:
        return

    task = cast(Task, check_zjw_cookie_session_task)
    last_tick = time()
    # 启动任务已覆盖启动时可检测的版本。来源受限时返回 None，恢复后重新发现。
    dispatched = pending_cookie_update()
    dispatched_at = last_tick

    def heartbeat() -> None:
        # macOS 单调时钟在休眠期间可能暂停，用墙钟识别两次回调间的长中断。
        nonlocal last_tick, dispatched, dispatched_at
        now = time()
        gap = now - last_tick
        last_tick = now
        pending = pending_cookie_update()
        # 派发不等于核验完成。任务丢失或锁等待超时后，只重新派发仍无结果的版本。
        expired = not 0 <= now - dispatched_at < DUPLICATE_WINDOW.total_seconds()
        if pending is not None and (pending != dispatched or (expired and gap < _WAKE_GAP_SECONDS)):
            task.delay(source="update")
            dispatched_at = now
        elif gap >= _WAKE_GAP_SECONDS:
            task.delay(source="wake")
            dispatched_at = now
        dispatched = pending

    sender.timer.call_repeatedly(_HEARTBEAT_SECONDS, heartbeat)
    task.delay(source="startup")
