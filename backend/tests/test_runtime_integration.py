import importlib
import inspect

from httpx import ASGITransport, AsyncClient
import pytest


def test_app_main_imports_with_active_model_registry_only():
    main_module = importlib.import_module("app.main")

    assert main_module.app.title


@pytest.mark.parametrize(
    "path",
    (
        "/api/v1/files",
        "/api/v1/tasks/00000000-0000-0000-0000-000000000001",
        "/api/v1/question-drafts",
        "/api/v1/questions/search",
        "/api/v1/topics",
        "/api/v1/zjw/imports/00000000-0000-0000-0000-000000000001",
    ),
)
@pytest.mark.asyncio
async def test_legacy_routes_are_not_registered(path):
    app = importlib.import_module("app.main").app
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get(path)

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_health_route_remains_available():
    app = importlib.import_module("app.main").app
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as client:
        response = await client.get("/api/v1/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_database_setup_only_skips_connection_operational_errors():
    from tests.conftest import setup_database

    source = inspect.getsource(setup_database.__wrapped__)

    assert "except OperationalError" in source
    assert "except Exception" not in source
    assert "raise" in source


def test_database_setup_uses_alembic_on_dedicated_test_database():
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
