"""
Shared fixtures for backend integration tests.

Requires PostgreSQL — the CI pipeline provides this via docker-compose.
Set env vars: DATABASE_URL_ASYNC, DATABASE_URL_SYNC
Tests are skipped if PostgreSQL is not reachable.
"""

import uuid
import asyncio
from pathlib import Path
from typing import AsyncGenerator

from alembic import command
from alembic.config import Config
from psycopg2 import errors
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.config import settings
from app.database import get_async_session
import app.models  # noqa: F401 - register ORM models on Base.metadata

# Use a separate test database to avoid polluting dev data.
# NullPool prevents asyncpg connections created in one pytest event loop from
# being reused in another loop.
_async_url = make_url(settings.DATABASE_URL_ASYNC)
_sync_url = make_url(settings.DATABASE_URL_SYNC)
TEST_DATABASE_NAME = f"{_async_url.database}_test"
TEST_DB_URL = _async_url.set(database=TEST_DATABASE_NAME).render_as_string(
    hide_password=False
)
TEST_DB_SYNC_URL = _sync_url.set(database=TEST_DATABASE_NAME).render_as_string(
    hide_password=False
)
ADMIN_DB_SYNC_URL = _sync_url.set(database="postgres").render_as_string(
    hide_password=False
)

if TEST_DATABASE_NAME != "questionbank_test" or TEST_DATABASE_NAME == _async_url.database:
    raise RuntimeError("Backend tests require the dedicated questionbank_test database")

engine = create_async_engine(TEST_DB_URL, echo=False, poolclass=NullPool)
TestSessionLocal = async_sessionmaker(
    bind=engine, class_=AsyncSession, expire_on_commit=False
)


def _is_connection_refused(error: OperationalError) -> bool:
    current: BaseException | None = error
    while current is not None:
        message = str(current).lower()
        if "connection refused" in message or "connect call failed" in message:
            return True
        current = current.__cause__ or current.__context__
    return False


async def _reset_test_schema() -> None:
    async with engine.begin() as connection:
        await connection.execute(text("DROP SCHEMA public CASCADE"))
        await connection.execute(text("CREATE SCHEMA public"))


def _upgrade_test_database() -> None:
    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", TEST_DB_SYNC_URL)
    command.upgrade(config, "head")


def _ensure_test_database_exists() -> None:
    admin_engine = create_engine(
        ADMIN_DB_SYNC_URL,
        isolation_level="AUTOCOMMIT",
        poolclass=NullPool,
    )
    try:
        with admin_engine.connect() as connection:
            try:
                connection.execute(text(f'CREATE DATABASE "{TEST_DATABASE_NAME}"'))
            except ProgrammingError as error:
                if not isinstance(error.orig, errors.DuplicateDatabase):
                    raise
    finally:
        admin_engine.dispose()


@pytest.fixture(scope="session")
def event_loop():
    """Create a session-scoped event loop."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest_asyncio.fixture(scope="session")
async def setup_database():
    """Rebuild the dedicated test schema with the real Alembic migrations.
    Only used by integration tests that explicitly depend on this fixture.
    """
    try:
        await asyncio.to_thread(_ensure_test_database_exists)
        await _reset_test_schema()
        await asyncio.to_thread(_upgrade_test_database)
    except OperationalError as error:
        if _is_connection_refused(error):
            pytest.skip(f"PostgreSQL not available: {error}")
        raise
    try:
        yield
    finally:
        await _reset_test_schema()
        await engine.dispose()


@pytest_asyncio.fixture
async def db_session(setup_database) -> AsyncGenerator[AsyncSession, None]:
    """Provide a transactional async session for each test."""
    async with TestSessionLocal() as session:
        yield session
        await session.rollback()


def _make_session_override(db_session: AsyncSession):
    """构造复用同一测试会话的 get_async_session 覆盖函数。

    参数:
        db_session: 当前测试的事务性异步会话。

    返回:
        供 FastAPI dependency override 使用的异步生成器函数。
    """

    async def override_get_session():
        try:
            yield db_session
            await db_session.commit()
        except Exception:
            await db_session.rollback()
            raise

    return override_get_session


@pytest_asyncio.fixture
async def client(db_session: AsyncSession) -> AsyncGenerator[AsyncClient, None]:
    """Provide an httpx AsyncClient with DB session and auth identity overridden."""
    from app.api.dependencies import Identity, UserRole, get_current_identity
    from app.main import app

    # Existing API tests exercise business logic, not auth; inject the seed
    # identity so guarded write endpoints stay reachable without a real token.
    def override_get_current_identity() -> Identity:
        return Identity(user_id=USER_ID, role=UserRole.admin)

    app.dependency_overrides[get_async_session] = _make_session_override(db_session)
    app.dependency_overrides[get_current_identity] = override_get_current_identity
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


@pytest_asyncio.fixture
async def unauthenticated_client(
    db_session: AsyncSession,
) -> AsyncGenerator[AsyncClient, None]:
    """Provide an AsyncClient with only the DB session overridden.

    Used to assert that guarded endpoints reject anonymous callers with 401.
    """
    from app.main import app

    app.dependency_overrides[get_async_session] = _make_session_override(db_session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
