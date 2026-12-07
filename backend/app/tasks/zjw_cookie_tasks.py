"""定期巡检本机组卷网登录态。"""

import asyncio

from app.services.zjw.cookie_session import check_cookie_session
from app.services.zjw.question_cookie import configured_cookie_owner
from app.tasks.celery_app import celery_app


@celery_app.task(name="app.tasks.check_zjw_cookie_session", ignore_result=True)
def check_zjw_cookie_session_task() -> None:
    """只有服务配置存在合法归属时才交给巡检服务。"""
    owner = configured_cookie_owner()
    if owner is not None:
        asyncio.run(check_cookie_session(owner, force=False))
