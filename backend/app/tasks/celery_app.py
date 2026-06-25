"""Celery 应用配置和后台任务进程启动恢复钩子。"""

from celery import Celery
from celery.signals import worker_ready

from app.config import settings

celery_app = Celery(
    "questionbank",
    broker=settings.REDIS_URL,
    backend=settings.REDIS_URL,
    include=["app.tasks.parse_tasks"],
)

celery_app.conf.update(
    task_serializer="json",
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    task_acks_late=True,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
)


@worker_ready.connect
def recover_interrupted_tasks(**kwargs):
    """后台任务进程启动后恢复上一进程遗留的运行中任务。

    参数:
    kwargs: Celery 信号传入的上下文参数，本函数不直接使用。
    """
    from app.database import SyncSessionLocal
    from app.services.task_recovery_service import mark_interrupted_processing_tasks

    with SyncSessionLocal() as session:
        mark_interrupted_processing_tasks(session)
