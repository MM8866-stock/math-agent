"""材料 GET 的并发与连接契约：小连接池、取消/异常释放、负查找摘要。

覆盖：
- 8 个并发材料 GET 在 ``pool_size=1`` 的真实连接池上全部成功，不死锁也不泄漏连接；
- 读途中抛异常、请求在 body 冻结后被取消，都归还连接（``checkedout() == 0``）；
- GET 期间「此前访问过但不存在的 artifact」随后出现，会改变 fence 摘要并拒绝；
  未出现时 fence 正常通过；
- fence 在普通会话（无 GET context）仍是零 SQL 的 no-op，写路径不受影响。

所有用例都在真实 PostgreSQL questionbank_test 上跑：材料会话、fence、路由都是生产实现。
应用的材料会话工厂被替换为 conftest 的测试库工厂（NullPool），并逐条断言库身份，
避免误连业务库。
"""

from __future__ import annotations

import asyncio
from copy import deepcopy
import uuid
from contextlib import asynccontextmanager

import pytest
from httpx import ASGITransport, AsyncClient
from sqlalchemy import event, func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import app.database as database
from app.api.dependencies import Identity, UserRole, get_current_identity
from app.config import settings
from app.main import app
from app.models import File, ImportJob, ModelProvider, ProcessingArtifact, QuestionCandidate
from app.services.imports.question_source_bundle import load_confirmed_bundle
from app.services.imports.question_source_bundle_io import (
    SourceMaterialReadContext,
    prefetch_artifacts,
)
from app.services.imports.region_review import confirm_regions, region_detail
from app.services.imports.stages.embed import run_embedding
from app.services.imports.stages.extract import run_extracting_questions
from app.services.imports.stages.layout import run_locating_questions
from app.services.imports.stages.mineru import run_mineru
from app.services.imports.stages.route import run_route
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import USER_ID, TestSessionLocal, engine
from tests.mineru_region_fixtures import (
    ADMIN,
    FakeMinerUClient,
    RecordingGateway,
    confirm_kwargs,
    install_gateway,
    mineru_result,
    seed_region_job,
)
from tests.snapshot_support import (
    DbStorageSnapshot,
    capture_db_and_storage_snapshot,
    restore_db_and_storage_snapshot,
)

ADMIN_IDENTITY = Identity(user_id=USER_ID, role=UserRole.admin)
_CONCURRENCY_SNAPSHOT_CACHE: dict[str, DbStorageSnapshot] = {}
_DATABASE_IDENTITY_VERIFIED: bool = False


@pytest.fixture(scope="module", autouse=True)
def model_secret_key():
    """真实模型绑定写入需要一次性 Fernet 密钥，不读宿主配置。"""
    from cryptography.fernet import Fernet

    mp = pytest.MonkeyPatch()
    mp.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    try:
        yield
    finally:
        mp.undo()


@pytest.fixture(autouse=True)
def material_database(monkeypatch):
    """把应用的材料会话工厂指向测试库，并先验证库身份是 questionbank_test。"""
    global _DATABASE_IDENTITY_VERIFIED
    monkeypatch.setattr(database, "AsyncSessionLocal", TestSessionLocal)
    if not _DATABASE_IDENTITY_VERIFIED:
        async def probe():
            async with TestSessionLocal() as session:
                return (await session.execute(select(func.current_database()))).scalar_one()

        assert asyncio.run(probe()) == "questionbank_test"
        _DATABASE_IDENTITY_VERIFIED = True


@pytest.fixture
def sessions(clean_business_tables, sync_session_factory):
    """真实测试库的同步会话工厂，NullPool 保证各会话独占连接。"""
    del clean_business_tables
    return sync_session_factory


@pytest.fixture
def storage(monkeypatch, tmp_path):
    root = tmp_path / "storage"
    monkeypatch.setattr(settings, "STORAGE_ROOT", root)
    return root


@pytest.fixture
def prepared(sessions, tmp_path, storage, monkeypatch):
    """跑真实流水线到已确认分流，返回路由所需 ID 与真实材料字节。"""
    install_gateway(monkeypatch, RecordingGateway())
    with sessions() as session:
        current_key = str(settings.MODEL_SECRET_ENCRYPTION_KEY or "")
        is_empty = (
            session.scalar(select(ImportJob.id).limit(1)) is None
            and session.scalar(select(ModelProvider.id).limit(1)) is None
        )
        cached = _CONCURRENCY_SNAPSHOT_CACHE.get(current_key) if is_empty else None
        if cached is not None:
            meta = restore_db_and_storage_snapshot(session, storage, cached)
            return meta["result"]

        seeded = seed_region_job(session, storage)
        job_id = seeded["job_id"]
        run_mineru(session, job_id, client=FakeMinerUClient(mineru_result(tmp_path)))
        run_locating_questions(session, job_id)
        detail = region_detail(session, job_id, ADMIN)
        assert detail["hard_errors"] == [], detail["hard_errors"]
        confirm_regions(
            session,
            job_id,
            detail["revision"],
            list(detail.get("warning_tokens") or []),
            ADMIN,
            **confirm_kwargs(detail),
        )
        run_extracting_questions(session, job_id)
        run_embedding(session, job_id)
        run_route(session, job_id)
        job = session.get(ImportJob, job_id)
        bundle = load_confirmed_bundle(session, job, "q0001")
        candidate = session.scalars(
            select(QuestionCandidate)
            .where(QuestionCandidate.import_job_id == job_id)
            .order_by(QuestionCandidate.source_order)
        ).first()
        result = {
            "job_id": job_id,
            "candidate_id": candidate.id,
            "bundle_hash": bundle["bundle_hash"],
            "part_id": bundle["parts"][0]["part_id"],
            "crop_pdf": (storage / _storage_key(session, bundle["crop_pdf_artifact_id"])).read_bytes(),
        }
        if is_empty and current_key not in _CONCURRENCY_SNAPSHOT_CACHE:
            _CONCURRENCY_SNAPSHOT_CACHE[current_key] = capture_db_and_storage_snapshot(
                session,
                storage,
                encryption_key=current_key,
                metadata={"result": result},
            )
        return deepcopy(result)


def _storage_key(session, artifact_id) -> str:
    artifact = session.get(ProcessingArtifact, artifact_id)
    return session.get(File, artifact.file_id).storage_key


def _candidate_pdf_path(prepared: dict) -> str:
    return f"/api/v1/question-candidates/{prepared['candidate_id']}/source-materials/pdf"


class _Http:
    """真实 ASGI 客户端，只覆盖登录态；材料会话依赖走生产实现。"""

    def __init__(self) -> None:
        app.dependency_overrides[get_current_identity] = lambda: ADMIN_IDENTITY
        self._transport = ASGITransport(app=app, raise_app_exceptions=False)
        self._client = AsyncClient(transport=self._transport, base_url="http://test")

    async def __aenter__(self):
        await self._client.__aenter__()
        return self._client

    async def __aexit__(self, *exc_info):
        try:
            await self._client.__aexit__(*exc_info)
        finally:
            app.dependency_overrides.pop(get_current_identity, None)


def _tiny_pool(monkeypatch):
    """一个真实连接的小池：任何「持旧连接再要新连接」都会超时失败。"""
    tiny = create_async_engine(engine.url, pool_size=1, max_overflow=0, pool_timeout=20)
    factory = async_sessionmaker(bind=tiny, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database, "AsyncSessionLocal", factory)
    return tiny, factory


@asynccontextmanager
async def _material_session():
    """驱动生产材料会话依赖，并在结束时驱动其 finally 清理。"""
    generator = database.get_source_material_session()
    session = await generator.__anext__()
    try:
        yield session
    finally:
        try:
            await generator.__anext__()
        except StopAsyncIteration:
            pass


async def test_concurrent_material_reads_are_serialized_on_one_connection(prepared, monkeypatch):
    """8 个并发材料 GET 共用 1 条连接全部成功：fence 前先释放旧连接，不互相饿死。"""
    tiny, _factory = _tiny_pool(monkeypatch)
    path = _candidate_pdf_path(prepared)
    try:
        async with _Http() as http:
            responses = await asyncio.gather(*(http.get(path) for _ in range(8)))
        assert [response.status_code for response in responses] == [200] * 8, [
            response.text[:200] for response in responses if response.status_code != 200
        ]
        bodies = {response.content for response in responses}
        assert len(bodies) == 1, "并发响应体应完全一致"
        assert responses[0].content == prepared["crop_pdf"]
        assert tiny.pool.checkedout() == 0
    finally:
        await tiny.dispose()


async def test_read_failure_releases_connection(prepared, monkeypatch):
    """读服务抛错时连接必须归还：pool_size=1 下不归还就会让后续请求饿死。"""
    import app.api.reviews as reviews_api

    def boom(*_args, **_kwargs):
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Source material unavailable")

    monkeypatch.setattr(reviews_api, "read_source_material", boom)
    tiny, factory = _tiny_pool(monkeypatch)
    try:
        async with _Http() as http:
            response = await http.get(_candidate_pdf_path(prepared))
        assert response.status_code == 404, response.text[:300]
        assert response.json()["error"]["code"] == "RESOURCE_NOT_FOUND"
        assert tiny.pool.checkedout() == 0
        async with factory() as session:
            count = (
                await session.execute(select(func.count()).select_from(QuestionCandidate))
            ).scalar_one()
        assert count >= 1
    finally:
        await tiny.dispose()


async def test_cancelled_request_releases_connection(prepared, monkeypatch):
    """body 冻结后、fence 完成前取消请求：依赖清理仍归还连接与上下文。"""
    import app.api.reviews as reviews_api

    gate = asyncio.Event()
    original = reviews_api.finish_source_material_read
    entered = asyncio.Event()

    async def slow_fence(*args, **kwargs):
        entered.set()
        await gate.wait()
        return await original(*args, **kwargs)

    monkeypatch.setattr(reviews_api, "finish_source_material_read", slow_fence)
    tiny, factory = _tiny_pool(monkeypatch)
    try:
        async with _Http() as http:
            task = asyncio.create_task(http.get(_candidate_pdf_path(prepared)))
            await asyncio.wait_for(entered.wait(), timeout=10)
            assert not task.done(), "用例前提：请求应停在 fence 前"
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        gate.set()
        assert tiny.pool.checkedout() == 0
        async with factory() as session:
            count = (
                await session.execute(select(func.count()).select_from(QuestionCandidate))
            ).scalar_one()
        assert count >= 1
    finally:
        gate.set()
        await tiny.dispose()


async def test_negative_lookup_artifact_appearing_invalidates_fence(prepared, sessions):
    """GET 期间「已访问但不存在的 artifact」随后出现，必须让 fence 拒绝旧快照。

    figure 唯一性判断允许 confirmed 损坏时回退 draft，一次负查找也是选择依据：
    旧摘要若只记已加载的 ORM 行，missing → present 就会漏报。
    """
    missing_id = uuid.uuid4()
    async with _material_session() as session:
        context = database.source_material_context(session)
        assert isinstance(context, SourceMaterialReadContext)
        await session.run_sync(
            lambda sync: prefetch_artifacts(sync, [missing_id], context=context)
        )
        assert context.metadata[missing_id] == (None, None)

        with sessions() as writer:
            file_rec = File(
                storage_key=f"uploads/{uuid.uuid4().hex}.bin",
                original_filename="appeared.bin",
                mime_type="application/octet-stream",
                size_bytes=4,
                sha256="0" * 64,
                file_type="question_figure",
            )
            writer.add(file_rec)
            writer.flush()
            writer.add(
                ProcessingArtifact(
                    id=missing_id,
                    import_job_id=prepared["job_id"],
                    file_id=file_rec.id,
                    stage="routing",
                    artifact_type="question_figure",
                    artifact_version=1,
                    checksum="0" * 64,
                    artifact_metadata={},
                )
            )
            writer.commit()

        with pytest.raises(BusinessError) as excinfo:
            await database.finish_source_material_read(
                session, job_id=prepared["job_id"], identity=ADMIN_IDENTITY
            )
        assert excinfo.value.code == ErrorCode.VERSION_CONFLICT, excinfo.value


async def test_negative_lookup_without_appearance_passes_fence(prepared):
    """同一次负查找若 artifact 始终没出现，fence 正常通过（不制造假冲突）。"""
    missing_id = uuid.uuid4()
    async with _material_session() as session:
        context = database.source_material_context(session)
        await session.run_sync(
            lambda sync: prefetch_artifacts(sync, [missing_id], context=context)
        )
        assert context.metadata[missing_id] == (None, None)
        await database.finish_source_material_read(
            session, job_id=prepared["job_id"], identity=ADMIN_IDENTITY
        )


async def test_fence_is_noop_on_plain_session(prepared):
    """普通（非材料）会话调用 fence 不得发 SQL：写路径/旧依赖覆盖语义不变。"""
    statements: list[str] = []

    def capture(_conn, _cursor, statement, _params, _context, _many):
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", capture)
    try:
        async with TestSessionLocal() as session:
            await database.finish_source_material_read(
                session, job_id=prepared["job_id"], identity=ADMIN_IDENTITY
            )
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", capture)
    assert statements == []
