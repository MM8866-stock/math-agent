"""定期巡检本机组卷网登录态（默认关闭）。"""

import asyncio
from time import time
from typing import Literal

from celery.signals import worker_ready

from app.config import settings
from app.services.zjw.cookie_session import run_background_check
from app.services.zjw.question_cookie import configured_cookie_owner
from app.tasks.celery_app import celery_app

_HEARTBEAT_SECONDS = 30
_WAKE_GAP_SECONDS = 120


@celery_app.task(name="app.tasks.check_zjw_cookie_session", ignore_result=True)
def check_zjw_cookie_session_task(
    source: Literal["scheduled", "startup", "wake"] = "scheduled",
) -> None:
    """仅当显式开启后台巡检且服务配置存在合法归属时才执行。"""
    if not settings.ZJW_COOKIE_AUTO_CHECK_ENABLED:
        return
    if source not in ("scheduled", "startup", "wake"):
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

    last_tick = time()

    def heartbeat() -> None:
        # macOS 单调时钟在休眠期间可能暂停，用墙钟识别两次回调间的长中断。
        nonlocal last_tick
        now = time()
        gap = now - last_tick
        last_tick = now
        if gap >= _WAKE_GAP_SECONDS:
            check_zjw_cookie_session_task.delay(source="wake")

    sender.timer.call_repeatedly(_HEARTBEAT_SECONDS, heartbeat)
    check_zjw_cookie_session_task.delay(source="startup")
