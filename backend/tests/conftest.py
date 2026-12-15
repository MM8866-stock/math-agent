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

from psycopg2 import errors
import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import create_engine, text
from sqlalchemy.pool import NullPool
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.engine import make_url
from sqlalchemy.orm import sessionmaker
from sqlalchemy.ext.asyncio import (
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from app.clients.split_constants import CHAT_MODEL_ROLES
from app.config import settings
from app.database import get_async_session, get_source_material_session
from app.models import (
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderRevision,
)
from app.models.model_purpose_control import KNOWN_MODEL_PURPOSES
from app.models.process_policy import ProcessPolicy
from app.schemas.process_policy import parameter_defaults
from tests.db_guard import (
    SlotError, exclusive_test_slot, guarded_transaction, migration_guard, validate_test_target,
    verify_async_target, verify_local_endpoint,
)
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


def _reset_test_schema(slot) -> None:
    with guarded_transaction(slot, exclusive=True) as connection:
        connection.execute(text("DROP SCHEMA public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))


def _upgrade_test_database() -> None:
    from alembic import command
    from alembic.config import Config

    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", TEST_DB_SYNC_URL.replace("%", "%%"))
    command.upgrade(config, "head")


def _ensure_test_database_exists() -> None:
    from app._isolated_settings import current

    if current() is not None:
        # Adapter pre-creates this slot. A test account must never get CREATEDB
        # merely to tolerate CREATE DATABASE on an already existing database.
        probe = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
        try:
            with probe.connect() as connection:
                actual = connection.execute(text("SELECT current_database(),current_user")).one()
                if tuple(actual) != ("questionbank_test", settings.POSTGRES_USER):
                    raise RuntimeError("TEST_BOOTSTRAP_DATABASE_IDENTITY")
        finally:
            probe.dispose()
        return
    admin_engine = create_engine(
        ADMIN_DB_SYNC_URL,
        isolation_level="AUTOCOMMIT",
        poolclass=NullPool,
    )
    try:
        with admin_engine.connect() as connection:
            verify_local_endpoint(connection)
            identity = connection.execute(text("SELECT current_database(), current_user, session_user")).one()
            if tuple(identity) != ("postgres", settings.POSTGRES_USER, settings.POSTGRES_USER):
                raise SlotError("TEST_SLOT_ADMIN_MISMATCH")
            try:
                connection.execute(text(f'CREATE DATABASE "{TEST_DATABASE_NAME}"'))
            except ProgrammingError as error:
                if not isinstance(error.orig, errors.DuplicateDatabase):
                    raise
    finally:
        admin_engine.dispose()


def _seed_model_purpose_controls(connection) -> None:
    """按迁移基线补种用途控制行。

    `model_purpose_controls` 是纯配置表：0025_model_purpose_controls 在空库上为
    每个已知用途回填一行 `mode='legacy'`、`generation=0`、`active_binding_id=NULL`，
    0027 再加 `corpus_revision=0`。它被 `model_bindings.active_binding_id` 外键引用，
    截断 `model_bindings` 会级联清掉它，而清掉后没有任何补种入口，业务代码随即以
    `CONFIG_UNAVAILABLE`（"Model purpose control is missing"）拒绝请求——例如
    `PATCH /api/v1/questions/{id}`。这里按同一内容确定性补种，使截断后的库等价于
    "刚跑完迁移、业务数据为空"，与迁移一致且幂等（重复调用不改变结果）。
    """

    connection.execute(
        text(
            "INSERT INTO model_purpose_controls "
            "(purpose, mode, generation, corpus_revision, active_binding_id) "
            "VALUES (:purpose, 'legacy', 0, 0, NULL) "
            "ON CONFLICT (purpose) DO NOTHING"
        ),
        [{"purpose": purpose} for purpose in KNOWN_MODEL_PURPOSES],
    )


def _truncate_business_tables(slot, *, exclusive=True) -> None:
    with guarded_transaction(slot, exclusive=exclusive) as connection:
        table_names = connection.execute(
            text(
                "SELECT tablename FROM pg_tables "
                "WHERE schemaname = 'public' AND tablename <> 'alembic_version'"
            )
        ).scalars()
        quote = connection.dialect.identifier_preparer.quote_identifier
        quoted_names = ", ".join("public." + quote(name) for name in table_names)
        if quoted_names:
            connection.execute(
                text(f"TRUNCATE TABLE {quoted_names} RESTART IDENTITY CASCADE")
            )
        _seed_model_purpose_controls(connection)
        connection.execute(
            ProcessPolicy.__table__.insert(),
            [
                {
                    "id": uuid.uuid4(),
                    "purpose": role,
                    "version": 1,
                    "parameters": {key: value for key, value in parameter_defaults(role).items() if key.endswith("thinking_level")},
                    "initialization_source": "purpose-default:test-migration-baseline",
                }
                for role in CHAT_MODEL_ROLES
            ],
        )


@pytest.fixture(autouse=True)
def isolate_zjw_source_gate(monkeypatch, tmp_path):
    """模拟受限响应不能暂停宿主的队列，宿主暂停也不得干扰离线测试。"""
    from app.services.zjw import source_gate

    monkeypatch.setattr(source_gate, "_root", lambda: tmp_path / "zjw_source_gate")


@pytest.fixture(autouse=True)
def isolate_model_call_history(request, monkeypatch):
    """模拟上游请求只能写隔离测试库；纯单测无需连接 PostgreSQL。"""
    from app.services.settings import provider_gateway, usage_accounting

    if "setup_database" in request.fixturenames:
        lease = request.getfixturevalue("setup_database")
        try:
            with guarded_transaction(lease):
                pass
        except Exception:
            request.session.shouldstop = "测试库锁已失效"
            raise
        monkeypatch.setattr(provider_gateway, "SyncSessionLocal", request.getfixturevalue("sync_session_factory"))
    else:
        monkeypatch.setattr(usage_accounting, "_persist", lambda _factory, _rows: None)


@pytest.fixture(scope="session")
def event_loop():
    """Create a session-scoped event loop."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest_asyncio.fixture(scope="session")
async def setup_database(request):
    """两个驱动指向同一个专用槽且本进程持有独占锁时，才允许重置。"""
    if (settings.ENV.strip().lower() == "production" or settings.POSTGRES_DB != "questionbank"
            or _sync_url.database != "questionbank" or _async_url.database != "questionbank"):
        raise SlotError("TEST_SLOT_INVALID_SOURCE")
    validate_test_target(make_url(TEST_DB_SYNC_URL), make_url(TEST_DB_URL), user=settings.POSTGRES_USER)
    try:
        _ensure_test_database_exists()
    except OperationalError as error:
        if _is_connection_refused(error):
            pytest.skip("PostgreSQL not available")
        raise SlotError("TEST_SLOT_BOOTSTRAP_FAILED") from None

    guard = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with exclusive_test_slot(guard) as slot:
            try:
                await verify_async_target(engine, slot)
                _reset_test_schema(slot)
                with migration_guard(slot):
                    _upgrade_test_database()
                with guarded_transaction(slot, exclusive=True):
                    pass
                try:
                    yield slot
                finally:
                    _reset_test_schema(slot)
            finally:
                await engine.dispose()
    except SlotError:
        request.session.shouldstop = "数据库独占校验失败，禁止继续执行"
        raise
    finally:
        guard.dispose()


@pytest.fixture
def clean_business_tables(setup_database, request):
    """默认保留每例双清。清理出错时不得继续消费可能受污染的基线。"""
    def clean():
        try:
            _truncate_business_tables(setup_database)
        except Exception:
            request.session.shouldstop = "测试库清理失败"
            raise

    clean()
    try:
        yield
    finally:
        clean()


@pytest.fixture
def sync_session_factory(setup_database):
    """同步会话工厂：NullPool 让每个会话各持一条真实连接，跨会话提交时序可见。"""

    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


@pytest_asyncio.fixture
async def active_embedding_binding(clean_business_tables):
    """Persist the minimal active binding required when an import job is created."""

    provider = ModelProvider(
        display_name=f"test-provider-{uuid.uuid4()}",
        provider_type="siliconflow",
        api_base_url="https://api.siliconflow.cn/v1",
        api_key_ciphertext=b"test-ciphertext",
        api_key_mask="***-test",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    async with TestSessionLocal() as session:
        session.add(provider)
        await session.flush()
        revision = ModelProviderRevision(
            provider_id=provider.id,
            provider_version=provider.version,
            provider_type=provider.provider_type,
            api_base_url=provider.api_base_url,
            api_key_ciphertext=provider.api_key_ciphertext,
            api_key_mask=provider.api_key_mask,
            created_by=USER_ID,
        )
        session.add(revision)
        await session.flush()
        binding = ModelBinding(
            purpose="question_embedding",
            provider_id=provider.id,
            provider_revision_id=revision.id,
            model_name="Qwen/Qwen3-Embedding-8B",
            parameters={
                "dimension": 1024,
                "encoding_format": "float",
                "batch_size": 16,
                "max_concurrency": 1,
                "timeout_seconds": 60,
                "max_attempts": 3,
                "max_input_tokens": 8192,
                "batch_token_budget": 32768,
                "vector_text_version": "question-v1",
                "api_path": "/embeddings",
            },
            embedding_version="question-v1",
            config_version=1,
            status=ModelBindingStatus.active,
            is_enabled=True,
            created_by=USER_ID,
            updated_by=USER_ID,
        )
        session.add(binding)
        await session.commit()
        yield binding.id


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
    app.dependency_overrides[get_source_material_session] = _make_session_override(db_session)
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
    app.dependency_overrides[get_source_material_session] = _make_session_override(db_session)
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")


# Task 4 的组卷服务夹具集中放在 tests/paper_composer_support.py，这里只做登记，
# 避免与 support 里惰性取得的 TestSessionLocal/USER_ID 形成导入环。
from tests.paper_composer_support import (  # noqa: E402,F401
    composer_actor,
    composer_storage_root,
    generate_in_test_db,
)

# Task 6 的 HTTP 夹具同样集中放在 tests/paper_composer_api_support.py，这里只登记。
from tests.paper_composer_api_support import (  # noqa: E402,F401
    composer_client,
    real_jwt,
)


@pytest.fixture
def no_outbound_model_calls(monkeypatch):
    from unittest.mock import AsyncMock
    from app.services.settings.provider_gateway import ModelProviderHttpGateway

    outbound = AsyncMock(side_effect=AssertionError("unexpected model request"))
    monkeypatch.setattr(ModelProviderHttpGateway, "chat", outbound)
    monkeypatch.setattr(ModelProviderHttpGateway, "embed", outbound)
    yield
    outbound.assert_not_called()
