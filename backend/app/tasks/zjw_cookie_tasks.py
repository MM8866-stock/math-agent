"""定时巡检本机组卷网登录态，失效或临期时按开关自动续登（默认关闭）。"""

import asyncio

from app.config import settings
from app.services.zjw.cookie_session import run_background_check
from app.services.zjw.question_cookie import configured_cookie_owner
from app.tasks.celery_app import celery_app


@celery_app.task(name="app.tasks.check_zjw_cookie_session", ignore_result=True)
def check_zjw_cookie_session_task() -> None:
    """仅当显式开启后台巡检且服务配置存在合法归属时才执行。"""
    if not settings.ZJW_COOKIE_AUTO_CHECK_ENABLED:
        return
    owner = configured_cookie_owner()
    if owner is not None:
        asyncio.run(run_background_check(owner))
