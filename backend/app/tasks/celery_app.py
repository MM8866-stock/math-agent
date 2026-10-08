"""Celery 应用配置。"""

import logging

from celery import Celery
from celery.schedules import crontab
from celery.signals import worker_init, worker_process_init, worker_process_shutdown

from app.services.imports.worker_leases import initialize_worker

from app.config import settings
from app.services.settings.runtime_selection import runtime_selection_cache

worker_init.connect(initialize_worker, weak=False)

# Worker 与 API 进程一致禁用出站 SDK 的正文/URL 调试日志。
for _outbound_logger in ("httpx", "httpcore", "openai", "openai._base_client"):
    logging.getLogger(_outbound_logger).setLevel(logging.WARNING)

celery_app = Celery(
    "questionbank",
    broker=settings.REDIS_URL,
    backend=settings.REDIS_URL,
    include=[
        "app.tasks.batch_tasks",
        "app.tasks.discovery_tasks",
        "app.tasks.storage_tasks",
        "app.tasks.parse_tasks",
        "app.tasks.embedding_rebuild_tasks",
        "app.tasks.question_embedding_tasks",
        "app.tasks.question_regeneration_tasks",
        "app.tasks.model_metrics_tasks",
        "app.tasks.question_metadata_tasks",
    ],
)

celery_app.conf.update(
    task_serializer="json",
    task_routes={"app.tasks.maintain_model_metrics": {"queue": "model-metrics-maintenance"}},
    accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_track_started=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    task_acks_on_failure_or_timeout=False,
    worker_prefetch_multiplier=1,
    broker_connection_retry_on_startup=True,
    beat_schedule={
        "reconcile-import-batch-executions": {
            "task": "app.tasks.reconcile_import_batch_executions",
            "schedule": 30.0,
        },
        "reconcile-question-regenerations": {
            "task": "app.tasks.reconcile_question_regenerations",
            "schedule": 60.0,
        },
        "reconcile-zjw-discovery-batches": {
            "task": "app.tasks.reconcile_discovery_batches",
            "schedule": 60.0,
        },
        "reconcile-import-storage": {
            "task": "app.tasks.reconcile_import_storage",
            "schedule": 300.0,
        },
        "reconcile-import-jobs": {
            "task": "app.tasks.reconcile_import_jobs",
            "schedule": 60.0,
        },
        "reconcile-stale-embeddings": {
            "task": "app.tasks.reconcile_stale_embeddings",
            "schedule": 60.0,
        },
        "reconcile-embedding-rebuilds": {
            "task": "app.tasks.reconcile_embedding_rebuilds",
            "schedule": 60.0,
        },
        "reconcile-metadata-runs": {
            "task": "app.tasks.reconcile_metadata_runs",
            "schedule": 60.0,
        },
    },
)

if settings.MODEL_METRICS_MAINTENANCE_DATABASE_URL:
    # Hourly reruns pick up late arrivals; the current UTC day is never closed.
    celery_app.conf.beat_schedule["maintain-model-metrics"] = {
        "task": "app.tasks.maintain_model_metrics",
        "schedule": crontab(minute=15),
    }


@worker_process_init.connect
def _start_runtime_selection_listener(**_: object) -> None:
    """Worker 子进程显式启动可选的缓存失效监听。"""

    runtime_selection_cache.start()


@worker_process_shutdown.connect
def _stop_runtime_selection_listener(**_: object) -> None:
    """Worker 子进程退出前停止监听器，不在模块导入时建立 Redis 连接。"""

    runtime_selection_cache.close()
