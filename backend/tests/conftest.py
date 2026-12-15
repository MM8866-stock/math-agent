"""
Shared fixtures for backend integration tests.

Requires PostgreSQL — the CI pipeline provides this via docker-compose.
Set env vars: DATABASE_URL_ASYNC, DATABASE_URL_SYNC
Tests are skipped if PostgreSQL is not reachable.
"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from pathlib import Path
import sys
from typing import TYPE_CHECKING, AsyncGenerator
import uuid

import pytest
import pytest_asyncio

if TYPE_CHECKING:
    from httpx import AsyncClient
    from sqlalchemy.ext.asyncio import AsyncSession


USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")

_DB_URL_EXPORTS = frozenset(
    {
        "_async_url",
        "_sync_url",
        "TEST_DATABASE_NAME",
        "TEST_DB_URL",
        "TEST_DB_SYNC_URL",
        "ADMIN_DB_SYNC_URL",
    }
)
_DB_GUARD_EXPORTS = frozenset(
    {
        "SlotError",
        "exclusive_test_slot",
        "guarded_transaction",
        "migration_guard",
        "validate_test_target",
        "verify_async_target",
        "verify_local_endpoint",
    }
)

_shared_sync_engine = None
_shared_sync_url: str | None = None
_shared_sync_session_factory = None


def _attr(name: str):
    if name in globals():
        return globals()[name]
    return __getattr__(name)


def _init_db_urls() -> None:
    # Use a separate test database to avoid polluting dev data.
    from sqlalchemy.engine import make_url

    cfg = _attr("settings")
    async_url = make_url(cfg.DATABASE_URL_ASYNC)
    sync_url = make_url(cfg.DATABASE_URL_SYNC)
    test_db_name = f"{async_url.database}_test"
    if test_db_name != "questionbank_test" or test_db_name == async_url.database:
        raise RuntimeError("Backend tests require the dedicated questionbank_test database")
    g = globals()
    g.setdefault("_async_url", async_url)
    g.setdefault("_sync_url", sync_url)
    g.setdefault("TEST_DATABASE_NAME", test_db_name)
    g.setdefault(
        "TEST_DB_URL",
        async_url.set(database=test_db_name).render_as_string(hide_password=False),
    )
    g.setdefault(
        "TEST_DB_SYNC_URL",
        sync_url.set(database=test_db_name).render_as_string(hide_password=False),
    )
    g.setdefault(
        "ADMIN_DB_SYNC_URL",
        sync_url.set(database="postgres").render_as_string(hide_password=False),
    )


def _init_async_engine() -> None:
    # NullPool prevents asyncpg connections created in one pytest event loop from
    # being reused in another loop.
    from sqlalchemy.ext.asyncio import (
        AsyncSession,
        async_sessionmaker,
        create_async_engine,
    )
    from sqlalchemy.pool import NullPool
    import app.models  # noqa: F401 - register ORM models on Base.metadata

    g = globals()
    if "engine" not in g:
        g["engine"] = create_async_engine(
            _attr("TEST_DB_URL"), echo=False, poolclass=NullPool
        )
    if "TestSessionLocal" not in g:
        g["TestSessionLocal"] = async_sessionmaker(
            bind=g["engine"], class_=AsyncSession, expire_on_commit=False
        )


def __getattr__(name: str):
    g = globals()
    if name == "settings":
        from app.config import settings as app_settings

        g["settings"] = app_settings
        return app_settings
    if name in _DB_URL_EXPORTS:
        _init_db_urls()
        return g[name]
    if name in ("engine", "TestSessionLocal"):
        _init_async_engine()
        return g[name]
    if name == "create_engine":
        from sqlalchemy import create_engine as sa_create_engine

        g["create_engine"] = sa_create_engine
        return sa_create_engine
    if name in _DB_GUARD_EXPORTS:
        from tests import db_guard

        value = getattr(db_guard, name)
        g[name] = value
        return value
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def _get_sync_session_factory():
    """返回复用会话级 NullPool 引擎的同步 sessionmaker，每会话仍各持独立连接。"""
    global _shared_sync_engine, _shared_sync_url, _shared_sync_session_factory
    sync_url = _attr("TEST_DB_SYNC_URL")
    if _shared_sync_session_factory is None or _shared_sync_url != sync_url:
        _dispose_shared_sync_engine()
        from sqlalchemy.orm import sessionmaker
        from sqlalchemy.pool import NullPool

        _shared_sync_engine = _attr("create_engine")(sync_url, poolclass=NullPool)
        _shared_sync_url = sync_url
        _shared_sync_session_factory = sessionmaker(
            bind=_shared_sync_engine, expire_on_commit=False
        )
    return _shared_sync_session_factory


def _dispose_shared_sync_engine() -> None:
    global _shared_sync_engine, _shared_sync_url, _shared_sync_session_factory
    engine_to_dispose = _shared_sync_engine
    _shared_sync_engine = None
    _shared_sync_url = None
    _shared_sync_session_factory = None
    if engine_to_dispose is not None:
        engine_to_dispose.dispose()


class _PostImportLoader:
    """包装目标模块 loader，在 exec_module 完成后立即应用隔离补丁。"""

    def __init__(self, loader, on_loaded):
        self._loader = loader
        self._on_loaded = on_loaded

    def create_module(self, spec):
        return self._loader.create_module(spec)

    def exec_module(self, module):
        self._loader.exec_module(module)
        self._on_loaded(module)

    def __getattr__(self, name: str):
        return getattr(self._loader, name)


class _DeferredPatchFinder:
    """延迟隔离钩子：仅当测试实际导入目标模块时才打补丁，避免纯单测加载重依赖。"""

    def __init__(self, target_name: str, on_loaded):
        self._target_name = target_name
        self._on_loaded = on_loaded
        self._active = False

    def find_spec(self, fullname: str, path=None, target=None):
        if self._active or fullname != self._target_name:
            return None
        self._active = True
        try:
            for finder in list(sys.meta_path):
                if finder is self or not hasattr(finder, "find_spec"):
                    continue
                spec = finder.find_spec(fullname, path, target)
                if spec is not None and spec.loader is not None:
                    spec.loader = _PostImportLoader(spec.loader, self._on_loaded)
                    return spec
            return None
        finally:
            self._active = False


@contextmanager
def _patch_when_imported(
    monkeypatch: pytest.MonkeyPatch, module_name: str, attr: str, value
):
    """目标模块已加载则立即 monkeypatch；未加载则挂轻量 import 钩子，加载瞬间生效并在 teardown 清理。"""
    loaded = sys.modules.get(module_name)
    if loaded is not None:
        monkeypatch.setattr(loaded, attr, value)
        yield
        return

    def apply(module) -> None:
        monkeypatch.setattr(module, attr, value)

    finder = _DeferredPatchFinder(module_name, apply)
    sys.meta_path.insert(0, finder)
    try:
        yield
    finally:
        try:
            sys.meta_path.remove(finder)
        except ValueError:
            pass


def _is_connection_refused(error) -> bool:
    current: BaseException | None = error
    while current is not None:
        message = str(current).lower()
        if "connection refused" in message or "connect call failed" in message:
            return True
        current = current.__cause__ or current.__context__
    return False


def _reset_test_schema(slot) -> None:
    from sqlalchemy import text

    with _attr("guarded_transaction")(slot, exclusive=True) as connection:
        connection.execute(text("DROP SCHEMA public CASCADE"))
        connection.execute(text("CREATE SCHEMA public"))


def _upgrade_test_database() -> None:
    from alembic import command
    from alembic.config import Config

    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    config.set_main_option(
        "sqlalchemy.url", _attr("TEST_DB_SYNC_URL").replace("%", "%%")
    )
    command.upgrade(config, "head")


def _ensure_test_database_exists() -> None:
    from psycopg2 import errors
    from sqlalchemy import text
    from sqlalchemy.exc import ProgrammingError
    from sqlalchemy.pool import NullPool
    from app._isolated_settings import current

    cfg = _attr("settings")
    if current() is not None:
        # Adapter pre-creates this slot. A test account must never get CREATEDB
        # merely to tolerate CREATE DATABASE on an already existing database.
        probe = _attr("create_engine")(_attr("TEST_DB_SYNC_URL"), poolclass=NullPool)
        try:
            with probe.connect() as connection:
                actual = connection.execute(
                    text("SELECT current_database(),current_user")
                ).one()
                if tuple(actual) != ("questionbank_test", cfg.POSTGRES_USER):
                    raise RuntimeError("TEST_BOOTSTRAP_DATABASE_IDENTITY")
        finally:
            probe.dispose()
        return
    admin_engine = _attr("create_engine")(
        _attr("ADMIN_DB_SYNC_URL"),
        isolation_level="AUTOCOMMIT",
        poolclass=NullPool,
    )
    try:
        with admin_engine.connect() as connection:
            _attr("verify_local_endpoint")(connection)
            identity = connection.execute(
                text("SELECT current_database(), current_user, session_user")
            ).one()
            if tuple(identity) != ("postgres", cfg.POSTGRES_USER, cfg.POSTGRES_USER):
                raise _attr("SlotError")("TEST_SLOT_ADMIN_MISMATCH")
            try:
                connection.execute(
                    text(f'CREATE DATABASE "{_attr("TEST_DATABASE_NAME")}"')
                )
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
    from sqlalchemy import text
    from app.models.model_purpose_control import KNOWN_MODEL_PURPOSES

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
    from sqlalchemy import text
    from app.clients.split_constants import CHAT_MODEL_ROLES
    from app.models.process_policy import ProcessPolicy
    from app.schemas.process_policy import parameter_defaults

    with _attr("guarded_transaction")(slot, exclusive=exclusive) as connection:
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
                    "parameters": {
                        key: value
                        for key, value in parameter_defaults(role).items()
                        if key.endswith("thinking_level")
                    },
                    "initialization_source": "purpose-default:test-migration-baseline",
                }
                for role in CHAT_MODEL_ROLES
            ],
        )


@pytest.fixture(autouse=True)
def isolate_zjw_source_gate(monkeypatch, tmp_path):
    """模拟受限响应不能暂停宿主的队列，宿主暂停也不得干扰离线测试。"""
    with _patch_when_imported(
        monkeypatch,
        "app.services.zjw.source_gate",
        "_root",
        lambda: tmp_path / "zjw_source_gate",
    ):
        yield


@pytest.fixture(autouse=True)
def isolate_model_call_history(request, monkeypatch):
    """模拟上游请求只能写隔离测试库；纯单测无需连接 PostgreSQL。"""
    if "setup_database" in request.fixturenames:
        lease = request.getfixturevalue("setup_database")
        try:
            with _attr("guarded_transaction")(lease):
                pass
        except Exception:
            request.session.shouldstop = "测试库锁已失效"
            raise
        with _patch_when_imported(
            monkeypatch,
            "app.services.settings.provider_gateway",
            "SyncSessionLocal",
            request.getfixturevalue("sync_session_factory"),
        ):
            yield
    else:
        with _patch_when_imported(
            monkeypatch,
            "app.services.settings.usage_accounting",
            "_persist",
            lambda _factory, _rows: None,
        ):
            yield


@pytest.fixture(scope="session")
def event_loop():
    """Create a session-scoped event loop."""
    loop = asyncio.new_event_loop()
    yield loop
    loop.close()


@pytest_asyncio.fixture(scope="session")
async def setup_database(request):
    """两个驱动指向同一个专用槽且本进程持有独占锁时，才允许重置。"""
    from sqlalchemy.engine import make_url
    from sqlalchemy.exc import OperationalError
    from sqlalchemy.pool import NullPool

    cfg = _attr("settings")
    slot_error = _attr("SlotError")
    sync_url = _attr("_sync_url")
    async_url = _attr("_async_url")
    if (
        cfg.ENV.strip().lower() == "production"
        or cfg.POSTGRES_DB != "questionbank"
        or sync_url.database != "questionbank"
        or async_url.database != "questionbank"
    ):
        raise slot_error("TEST_SLOT_INVALID_SOURCE")
    _attr("validate_test_target")(
        make_url(_attr("TEST_DB_SYNC_URL")),
        make_url(_attr("TEST_DB_URL")),
        user=cfg.POSTGRES_USER,
    )
    try:
        _ensure_test_database_exists()
    except OperationalError as error:
        if _is_connection_refused(error):
            pytest.skip("PostgreSQL not available")
        raise slot_error("TEST_SLOT_BOOTSTRAP_FAILED") from None

    guard = _attr("create_engine")(_attr("TEST_DB_SYNC_URL"), poolclass=NullPool)
    try:
        with _attr("exclusive_test_slot")(guard) as slot:
            try:
                await _attr("verify_async_target")(_attr("engine"), slot)
                _reset_test_schema(slot)
                with _attr("migration_guard")(slot):
                    _upgrade_test_database()
                with _attr("guarded_transaction")(slot, exclusive=True):
                    pass
                try:
                    yield slot
                finally:
                    _reset_test_schema(slot)
            finally:
                _dispose_shared_sync_engine()
                await _attr("engine").dispose()
    except slot_error:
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
    """同步会话工厂：复用会话级 NullPool 引擎，每会话仍各持独立连接，跨会话提交时序可见。"""
    return _get_sync_session_factory()


@pytest_asyncio.fixture
async def active_embedding_binding(clean_business_tables):
    """Persist the minimal active binding required when an import job is created."""
    from app.models import (
        ModelBinding,
        ModelBindingStatus,
        ModelProvider,
        ModelProviderRevision,
    )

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
    async with _attr("TestSessionLocal")() as session:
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
    async with _attr("TestSessionLocal")() as session:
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
    from httpx import ASGITransport, AsyncClient
    from app.api.dependencies import Identity, UserRole, get_current_identity
    from app.database import get_async_session, get_source_material_session
    from app.main import app

    # Existing API tests exercise business logic, not auth; inject the seed
    # identity so guarded write endpoints stay reachable without a real token.
    def override_get_current_identity() -> Identity:
        return Identity(user_id=USER_ID, role=UserRole.admin)

    app.dependency_overrides[get_async_session] = _make_session_override(db_session)
    app.dependency_overrides[get_source_material_session] = _make_session_override(
        db_session
    )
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
    from httpx import ASGITransport, AsyncClient
    from app.database import get_async_session, get_source_material_session
    from app.main import app

    app.dependency_overrides[get_async_session] = _make_session_override(db_session)
    app.dependency_overrides[get_source_material_session] = _make_session_override(
        db_session
    )
    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://test") as ac:
        yield ac
    app.dependency_overrides.clear()


# Task 4 与 Task 6 的组卷夹具按需惰性委托，避免纯单测在收集 conftest 时导入
# httpx / sqlalchemy / app.config 等重依赖，同时保持 pytest 夹具发现与语义不变。
@pytest.fixture
def composer_storage_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    from tests import paper_composer_support

    return paper_composer_support.composer_storage_root.__wrapped__(
        tmp_path, monkeypatch
    )


@pytest.fixture
def composer_actor():
    from tests import paper_composer_support

    return paper_composer_support.composer_actor.__wrapped__()


@pytest.fixture
def generate_in_test_db(
    clean_business_tables,
    composer_storage_root: Path,
    composer_actor,
):
    from tests import paper_composer_support

    return paper_composer_support.generate_in_test_db.__wrapped__(
        clean_business_tables, composer_storage_root, composer_actor
    )


@pytest_asyncio.fixture
async def composer_client(
    clean_business_tables,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    from tests import paper_composer_api_support

    generator = paper_composer_api_support.composer_client.__wrapped__(
        clean_business_tables, tmp_path, monkeypatch
    )
    client_instance = await anext(generator)
    try:
        yield client_instance
    finally:
        await generator.aclose()


@pytest.fixture
def real_jwt(
    composer_client,
    monkeypatch: pytest.MonkeyPatch,
):
    from tests import paper_composer_api_support

    yield from paper_composer_api_support.real_jwt.__wrapped__(
        composer_client, monkeypatch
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
