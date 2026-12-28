"""Celery 应用配置。"""

import logging
import uuid
from collections.abc import Mapping
from typing import Any

from celery import Celery, Task
from celery.schedules import crontab
from celery.signals import (
    after_setup_logger,
    after_setup_task_logger,
    before_task_publish,
    task_postrun,
    task_prerun,
    worker_init,
    worker_process_init,
    worker_process_shutdown,
)

from app.services.imports.worker_leases import initialize_worker

from app.config import settings
from app.services.settings.runtime_selection import runtime_selection_cache
from app.services.zjw.maintenance import CHECK_INTERVAL_HOURS, CHECK_MINUTE
from app.utils.tracing import get_trace_id, new_trace_id, normalize_trace_id, trace_context
from app.utils.tracing_logging import install_trace_logging

logger = logging.getLogger(__name__)
worker_init.connect(initialize_worker, weak=False)
install_trace_logging()


def _trace_headers(headers: Mapping[str, Any] | None) -> dict[str, Any]:
    selected = dict(headers or {})
    explicit = selected.get("trace_id")
    selected["trace_id"] = (
        normalize_trace_id(explicit)
        or (new_trace_id() if "trace_id" in selected else (get_trace_id() or new_trace_id()))
    )
    return selected


class TraceTask(Task):
    """统一发送/eager/直接调用边界；保留 Celery 本身的重试和异常语义。"""
    abstract = True

    def apply_async(
        self, args=None, kwargs=None, task_id=None, producer=None,
        link=None, link_error=None, shadow=None, **options,
    ):
        headers = _trace_headers(options.pop("headers", None))
        task_id = task_id or str(uuid.uuid4())
        with trace_context(headers["trace_id"], task_id=task_id, stage="celery.publish"):
            try:
                return super().apply_async(
                    args=args, kwargs=kwargs, task_id=task_id, producer=producer,
                    link=link, link_error=link_error, shadow=shadow, headers=headers, **options,
                )
            except Exception:
                logger.exception("Celery task publish failed")
                raise

    def apply(
        self, args=None, kwargs=None, link=None, link_error=None,
        task_id=None, retries=None, throw=None, logfile=None, loglevel=None,
        headers=None, **options,
    ):
        headers = _trace_headers(headers)
        task_id = task_id or str(uuid.uuid4())
        # task_postrun 并非进程异常时的通用 finally；eager 额外用词法上下文保护。
        with trace_context(headers["trace_id"], task_id=task_id, stage=self.name):
            try:
                return super().apply(
                    args=args, kwargs=kwargs, link=link, link_error=link_error,
                    task_id=task_id, retries=retries, throw=throw,
                    logfile=logfile, loglevel=loglevel, headers=headers, **options,
                )
            except BaseException:
                logger.exception("Celery eager task raised")
                raise

    def __call__(self, *args, **kwargs):
        # tracer 已准备真实 request 时不能调用未保护的 Task.__call__，否则会覆盖 header/id。
        request = self.request
        if not request.called_directly and not getattr(request, "_dsh_trace_call_active", False):
            request._dsh_trace_call_active = True
            protected = request._protected
            request._protected = True
            try:
                return self.run(*args, **kwargs)
            finally:
                request._protected = protected
                del request._dsh_trace_call_active
        with trace_context(task_id=str(uuid.uuid4()), stage=self.name):
            return super().__call__(*args, **kwargs)


@before_task_publish.connect(weak=False)
def _inject_trace_header(headers=None, **_: Any) -> None:
    # send_task / beat / canvas 和标准 .delay 都经过此信号；不依赖业务入口改签名。
    if headers is not None:
        headers.update(_trace_headers(headers))
        with trace_context(headers["trace_id"], task_id=headers.get("id"), stage="celery.publish"):
            logger.info("Celery task publishing")


@task_prerun.connect(weak=False)
def _enter_task_trace(task=None, task_id=None, **_: Any) -> None:
    if task is None:
        return
    install_trace_logging()
    request = task.request
    headers = dict(getattr(request, "headers", None) or {})
    # 执行入口不能将缺失 header 误当当前进程遗留上下文；无消息编号即新独立执行。
    headers["trace_id"] = normalize_trace_id(headers.get("trace_id")) or new_trace_id()
    request.headers = headers
    context = trace_context(headers["trace_id"], task_id=task_id, stage=task.name)
    context.__enter__()
    request._dsh_trace_context = context
    logger.info("Celery task started")


@task_postrun.connect(weak=False)
def _exit_task_trace(task=None, state=None, **_: Any) -> None:
    if task is None:
        return
    request = task.request
    context = getattr(request, "_dsh_trace_context", None)
    try:
        logger.info("Celery task finished state=%s", state or "-")
    finally:
        if context is not None:
            del request._dsh_trace_context
            context.__exit__(None, None, None)


@after_setup_logger.connect(weak=False)
@after_setup_task_logger.connect(weak=False)
@worker_process_init.connect(weak=False)
def _setup_trace_logging(**_: Any) -> None:
    # Celery 会清空并重建 root/task handler；fork 后继承同一幂等安装器。
    install_trace_logging()

celery_app = Celery(
    "questionbank",
    task_cls=TraceTask,
    broker=settings.REDIS_URL,
    backend=settings.REDIS_URL,
    include=[
        "app.tasks.batch_tasks",
        "app.tasks.discovery_tasks",
        "app.tasks.storage_tasks",
        "app.tasks.parse_tasks",
        "app.tasks.embedding_rebuild_tasks",
        "app.tasks.english_vocabulary_tasks",
        "app.tasks.question_embedding_tasks",
        "app.tasks.question_regeneration_tasks",
        "app.tasks.question_metadata_tasks",
        "app.tasks.textbook_tasks",
        "app.tasks.question_processing_tasks",
        "app.tasks.paper_composer_tasks",
        "app.tasks.learning_tasks",
        "app.tasks.zjw_cookie_tasks",
        "app.tasks.zjw_solution_backfill_tasks",
    ],
)

def build_beat_schedule(
    *, zjw_cookie_auto_check_enabled: bool | None = None,
) -> dict[str, dict[str, Any]]:
    """构造 Celery Beat 周期任务表；组卷网后台登录态巡检默认关闭。"""
    auto_check = (
        settings.ZJW_COOKIE_AUTO_CHECK_ENABLED
        if zjw_cookie_auto_check_enabled is None
        else zjw_cookie_auto_check_enabled
    )
    schedule: dict[str, dict[str, Any]] = {
        "refresh-english-rank-snapshot": {
            "task": "app.tasks.refresh_english_rank_snapshot",
            "schedule": 300.0,
            "options": {"expires": 290},
        },
        "reconcile-english-vocabulary": {
            "task": "app.tasks.reconcile_english_vocabulary",
            "schedule": 60.0,
            "options": {"expires": 55},
        },
        "reconcile-english-collocation-grading": {
            "task": "app.tasks.reconcile_english_collocation_grading",
            "schedule": 60.0,
            "options": {"expires": 55},
        },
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
        "reconcile-question-processing": {
            "task": "app.tasks.reconcile_question_processing",
            "schedule": 30.0,
        },
        "reconcile-metadata-runs": {
            "task": "app.tasks.reconcile_metadata_runs",
            "schedule": 60.0,
        },
        "tick-textbook-classification": {
            "task": "app.tasks.tick_textbook_classification",
            "schedule": 30.0,
        },
        "cleanup-expired-composer-previews": {
            "task": "app.tasks.paper_composer_tasks.cleanup_expired_previews",
            "schedule": 3600.0,
        },
        "reconcile-learning-runs": {
            "task": "app.tasks.reconcile_learning_runs",
            "schedule": 60.0,
        },
        "tick-zjw-solution-backfill": {
            "task": "app.tasks.tick_zjw_solution_backfill",
            "schedule": 30.0,
        },
    }
    if auto_check:
        schedule["check-zjw-cookie-session"] = {
            "task": "app.tasks.check_zjw_cookie_session",
            "schedule": crontab(minute=CHECK_MINUTE, hour=f"*/{CHECK_INTERVAL_HOURS}"),
        }
    return schedule


celery_app.conf.update(
    task_routes={
        "app.tasks.refresh_english_rank_snapshot": {"queue": "english_nlp"},
        "app.tasks.reconcile_english_vocabulary": {"queue": "english_nlp"},
        "app.tasks.refresh_question_english_vocabulary": {"queue": "english_nlp"},
    },
    task_serializer="json",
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
    beat_schedule=build_beat_schedule(),
)

@worker_process_init.connect(weak=False)
def _dispose_inherited_db_pools(**_: object) -> None:
    """Fork 后丢弃父进程遗留的连接池句柄，避免多个子进程共用同一条 PostgreSQL 套接字。"""
    from app.database import async_engine, sync_engine

    sync_engine.dispose(close=False)
    async_engine.sync_engine.dispose(close=False)


@worker_process_init.connect
def _start_runtime_selection_listener(**_: object) -> None:
    """Worker 子进程显式启动可选的缓存失效监听。"""

    runtime_selection_cache.start()


@worker_process_shutdown.connect
def _stop_runtime_selection_listener(**_: object) -> None:
    """Worker 子进程退出前停止监听器，不在模块导入时建立 Redis 连接。"""

    runtime_selection_cache.close()
