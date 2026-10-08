"""模块职责：后端自动化测试（backend/tests/test_runtime_integration.py）。"""

import builtins
import importlib
import inspect

from celery.signals import worker_ready
from httpx import ASGITransport, AsyncClient
import pytest


def test_app_main_imports_with_active_model_registry_only():
    """校验应用入口只依赖激活的模型注册表即可导入。"""
    main_module = importlib.import_module("app.main")

    assert main_module.app.title


def test_celery_runtime_includes_shared_bank_parse_tasks():
    """校验 Celery 运行配置包含共享题库解析任务。"""
    celery_module = importlib.import_module("app.tasks.celery_app")

    assert "app.tasks.parse_tasks" in celery_module.celery_app.conf.include
    importlib.import_module("app.tasks.parse_tasks")
    assert "app.tasks.dispatch_import_job" in celery_module.celery_app.tasks
    # UI regeneration must coexist with serialized manifests and metadata jobs.
    assert {"app.tasks.batch_tasks", "app.tasks.question_metadata_tasks", "app.tasks.question_regeneration_tasks"} <= set(celery_module.celery_app.conf.include)
    assert {"reconcile-import-batch-executions", "reconcile-question-regenerations", "reconcile-metadata-runs"} <= set(celery_module.celery_app.conf.beat_schedule)


def test_worker_ready_does_not_import_legacy_task_recovery_service(monkeypatch):
    """校验 worker ready 阶段不导入遗留任务恢复服务。"""
    celery_module = importlib.import_module("app.tasks.celery_app")
    imported_modules = []
    original_import = builtins.__import__
    # Signal receivers must not publish to the configured production broker or
    # recover production leases during this offline import-contract test.
    from celery.app.task import Task
    from app.services.imports import worker_leases

    monkeypatch.setattr(Task, "apply_async", lambda *args, **kwargs: None)
    monkeypatch.setattr(worker_leases, "recover_dead_leases", lambda *args, **kwargs: 0)

    def track_import(name, globals=None, locals=None, fromlist=(), level=0):
        if name == "app.services.task_recovery_service":
            imported_modules.append(name)
        return original_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", track_import)
    worker_ready.send(sender=celery_module.celery_app)

    assert imported_modules == []


@pytest.mark.parametrize(
    "path",
    (
        "/api/v1/files",
        "/api/v1/tasks/{task_id}",
        "/api/v1/question-drafts",
        "/api/v1/questions/search",
        "/api/v1/topics",
        "/api/v1/zjw/imports/{import_id}",
    ),
)
def test_legacy_routes_are_not_registered(path):
    """校验遗留路由未被注册到应用中。"""
    app = importlib.import_module("app.main").app
    assert path not in app.openapi()["paths"]


@pytest.mark.asyncio
async def test_health_route_remains_available():
    """校验健康检查路由仍可访问。"""
    app = importlib.import_module("app.main").app
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_database_setup_only_skips_connection_operational_errors():
    """校验数据库初始化只跳过连接类操作错误。"""
    from tests.conftest import setup_database

    source = inspect.getsource(setup_database.__wrapped__)

    assert "except OperationalError" in source
    assert "except Exception" not in source
    assert "raise" in source


def test_database_setup_uses_alembic_on_dedicated_test_database():
    """校验数据库初始化在专用测试库上使用 alembic。"""
    from tests import conftest

    source = inspect.getsource(conftest)

    assert "command.upgrade" in source
    assert '"head"' in source
    assert "Base.metadata.create_all" not in source
    assert "DROP SCHEMA public CASCADE" in source
    assert "questionbank_test" in source
    assert 'isolation_level="AUTOCOMMIT"' in source
    assert "CREATE DATABASE" in source
    assert "DuplicateDatabase" in source
    assert "create_engine" in source
    assert "psycopg2.connect" not in source
