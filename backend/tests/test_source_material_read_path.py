"""材料只读链路的权限等价、fence 与「不取写锁」契约。

覆盖：
- ``candidate_for_read`` 与 ``candidate_for_mutation`` 在各访问分支给出相同结论与错误码；
- 只读入口执行的 SQL 不含 ``FOR UPDATE``，写入口仍保留 ``FOR UPDATE``；
- ``finish_source_material_read`` 在普通会话（无材料上下文）是零 SQL 的 no-op；
- 材料读完后数据库发生变化时 fence 抛版本冲突，未变化时正常通过；
- fence 先释放旧快照连接再取新连接（小连接池不重叠占用），异常与取消路径都归还连接；
- ``read_source_material`` 的 ``context=None`` 旧调用不启用 GET 证明复用。
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import event, text

from app.api.dependencies import Identity, UserRole
from app.database import finish_source_material_read, get_source_material_session, source_material_context
from app.models import (
    CandidateStatus,
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    Paper,
    QuestionCandidate,
    QuestionType,
)
from app.services.imports.question_source_bundle_io import SourceMaterialReadContext
from app.services.questions.review import candidate_for_mutation, candidate_for_read
from app.utils.errors import BusinessError, ErrorCode
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import USER_ID, engine

ADMIN = Identity(user_id=USER_ID, role=UserRole.admin)
OTHER_USER = Identity(user_id=uuid.uuid4(), role=UserRole.user)

_uses_committed = pytest.mark.usefixtures("committed_case")
_uses_db = pytest.mark.usefixtures("setup_database")


async def _make_candidate(db_session, *, job_status=ImportJobStatus.succeeded,
                          current_result=True, cancel_requested=False):
    """建一条可审候选：批 + 论文 + 任务 + 候选，论文当前结果指向该任务。"""
    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(paper_title=f"材料只读-{uuid.uuid4().hex[:8]}",
                  source_provider="local_upload", source_external_id=uuid.uuid4().hex)
    db_session.add_all([batch, paper])
    await db_session.flush()
    job = ImportJob(batch_id=batch.id, paper_id=paper.id,
                    job_type=ImportJobType.initial_import, status=job_status,
                    stage_inputs={"recognition_review": {}},
                    cancel_requested=cancel_requested)
    db_session.add(job)
    await db_session.flush()
    paper.created_by_job_id = job.id
    if current_result:
        paper.current_result_job_id = job.id
    marker = uuid.uuid4().hex
    candidate = QuestionCandidate(
        import_job_id=job.id,
        source_order=1,
        question_no="1",
        question_type=QuestionType.choice,
        stem_text=f"材料只读候选题-{marker}",
        options_json=[{"key": "A", "text": "0"}],
        split_evidence={"bundle_hash": marker},
        content_fingerprint=marker.ljust(64, "0"),
        hard_gate_failed=True,
        status=CandidateStatus.review_required,
    )
    db_session.add(candidate)
    await db_session.flush()
    return paper, job, candidate


async def _outcome(call, *args, **kwargs):
    """把访问结果归一成（是否成功，错误码），便于两条入口逐项比对。"""
    try:
        await call(*args, **kwargs)
        return True, None
    except BusinessError as exc:
        return False, exc.code


@_uses_committed
@pytest.mark.parametrize(
    "scenario",
    ["ok", "missing", "historical", "cancelled", "not_owner", "anonymous"],
)
async def test_read_accessor_matches_mutation_accessor(db_session, scenario):
    """只读入口与写入口在同一候选上必须给出完全一致的权限/可见性结论。"""
    paper, job, candidate = await _make_candidate(
        db_session,
        job_status=ImportJobStatus.succeeded,
        current_result=scenario != "historical",
        cancel_requested=scenario == "cancelled",
    )
    await db_session.commit()
    target = uuid.uuid4() if scenario == "missing" else candidate.id
    identity = {"not_owner": OTHER_USER, "anonymous": None}.get(scenario, ADMIN)

    read_result = await _outcome(candidate_for_read, db_session, target, identity)
    mutation_result = await _outcome(candidate_for_mutation, db_session, target, identity)
    assert read_result == mutation_result


@_uses_committed
async def test_read_accessor_succeeds_for_active_candidate(db_session):
    """基准分支：可审候选在只读入口能取到，且不因缺少写锁而失败。"""
    _paper, _job, candidate = await _make_candidate(db_session)
    await db_session.commit()

    loaded = await candidate_for_read(db_session, candidate.id, ADMIN)
    assert loaded.id == candidate.id


@_uses_committed
async def test_read_accessor_issues_no_for_update(db_session):
    """只读入口不能拿写锁：收集执行语句断言没有 FOR UPDATE。"""
    _paper, _job, candidate = await _make_candidate(db_session)
    await db_session.commit()
    statements: list[str] = []

    def capture(_conn, _cursor, statement, _params, _context, _many):
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", capture)
    try:
        await candidate_for_read(db_session, candidate.id, ADMIN)
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", capture)

    assert statements, "只读入口应当至少执行一条查询"
    assert not [sql for sql in statements if "FOR UPDATE" in sql.upper()]


async def test_finish_is_noop_without_material_rows(db_session):
    """普通会话没有材料上下文时，fence 必须直接返回，不产生任何 SQL。"""
    statements: list[str] = []

    def capture(_conn, _cursor, statement, _params, _context, _many):
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", capture)
    try:
        await finish_source_material_read(
            db_session, candidate_id=uuid.uuid4(), identity=ADMIN,
        )
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", capture)

    assert statements == []


def _prime_material_rows(session, rows):
    """模拟材料 GET 期间被加载的 ORM 行集合。"""
    session.info["source_material_rows"] = {
        (type(row).__name__, row.id): row for row in rows
    }
    session.info["source_material_context"] = SourceMaterialReadContext()


@_uses_committed
async def test_finish_passes_when_rows_unchanged(db_session, monkeypatch):
    """快照内行未被改动时 fence 放行（用测试库会话工厂替换应用工厂）。"""
    from tests.conftest import TestSessionLocal

    import app.database as database

    monkeypatch.setattr(database, "AsyncSessionLocal", TestSessionLocal)
    _paper, _job, candidate = await _make_candidate(db_session)
    await db_session.commit()

    loaded = await db_session.get(QuestionCandidate, candidate.id)
    _prime_material_rows(db_session, [loaded])
    await finish_source_material_read(db_session, candidate_id=candidate.id, identity=ADMIN)


@_uses_committed
async def test_finish_rejects_changed_rows(db_session, monkeypatch):
    """读完后行被改动：fence 必须抛版本冲突，不能把旧材料当新结果返回。"""
    from tests.conftest import TestSessionLocal

    import app.database as database

    monkeypatch.setattr(database, "AsyncSessionLocal", TestSessionLocal)
    _paper, _job, candidate = await _make_candidate(db_session)
    await db_session.commit()

    # session.get 默认命中 identity map，不发 SQL，也就没有建立 PG 的 RR 快照。
    # 强制真实查询，确保测试顺序确实是「先读取旧值，再由另一连接提交修改」。
    await db_session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
    loaded = await db_session.get(QuestionCandidate, candidate.id, populate_existing=True)
    _prime_material_rows(db_session, [loaded])

    async with TestSessionLocal() as writer:
        row = await writer.get(QuestionCandidate, candidate.id)
        row.stem_text = "被并发改写的题干"
        await writer.commit()

    with pytest.raises(BusinessError) as excinfo:
        await finish_source_material_read(
            db_session, candidate_id=candidate.id, identity=ADMIN,
        )
    assert excinfo.value.code == ErrorCode.VERSION_CONFLICT


@_uses_committed
async def test_mutation_accessor_still_takes_write_locks(db_session):
    """写入口的锁不能被只读改造顺手去掉：任务与试卷仍要 FOR UPDATE。"""
    _paper, _job, candidate = await _make_candidate(db_session)
    await db_session.commit()
    statements: list[str] = []

    def capture(_conn, _cursor, statement, _params, _context, _many):
        statements.append(statement)

    event.listen(engine.sync_engine, "before_cursor_execute", capture)
    try:
        await candidate_for_mutation(db_session, candidate.id, ADMIN)
        await db_session.rollback()
    finally:
        event.remove(engine.sync_engine, "before_cursor_execute", capture)

    locking = [sql for sql in statements if "FOR UPDATE" in sql.upper()]
    assert len(locking) >= 2, statements


@_uses_db
async def test_material_session_is_repeatable_read_only(monkeypatch):
    """专用材料会话：真实 PG 上必须是 RR + READ ONLY，且 yield 出请求局部 context。

    模块级 ``AsyncSessionLocal`` 指向业务库，测试必须先换成 questionbank_test
    的会话工厂，再断言数据库身份，避免把业务库当测试库。
    """
    import app.database as database
    from tests.conftest import TestSessionLocal

    monkeypatch.setattr(database, "AsyncSessionLocal", TestSessionLocal)
    generator = get_source_material_session()
    session = await generator.__anext__()
    try:
        context = source_material_context(session)
        assert context is not None and context.cache_enabled is True
        row = (
            await session.execute(
                text("SELECT current_database(), current_setting('transaction_isolation'), "
                     "current_setting('transaction_read_only')")
            )
        ).one()
        assert row[0] == "questionbank_test", row
        assert row[1] == "repeatable read"
        assert row[2] == "on"
    finally:
        with pytest.raises(StopAsyncIteration):
            await generator.__anext__()
    # 结束后上下文与强引用都被清空，不留给下一条 SQL 复用证明。
    assert "source_material_context" not in session.info
    assert "source_material_rows" not in session.info


@_uses_db
async def test_material_session_rejects_writes(monkeypatch):
    """READ ONLY 快照上的业务写必须被数据库拒绝，GET 不能顺带改数据。"""
    from sqlalchemy.exc import DBAPIError

    import app.database as database
    from tests.conftest import TestSessionLocal

    monkeypatch.setattr(database, "AsyncSessionLocal", TestSessionLocal)
    generator = get_source_material_session()
    session = await generator.__anext__()
    try:
        identity = (
            await session.execute(text("SELECT current_database()"))
        ).scalar_one()
        assert identity == "questionbank_test", identity
        with pytest.raises(DBAPIError) as excinfo:
            await session.execute(
                text("UPDATE question_candidates SET stem_text = stem_text WHERE false")
            )
        assert "read-only" in str(excinfo.value).lower()
    finally:
        with pytest.raises(StopAsyncIteration):
            # 生成器的 finally 仍要正常清理，不把连接带进异常状态。
            await generator.__anext__()


@_uses_committed
async def test_fence_releases_old_snapshot_before_second_connection(db_session, monkeypatch):
    """fence 必须先在旧 RR 会话 rollback/close，再取新连接；小连接池不能自锁。

    这条用例用 pool_size=1 的真实异步引擎复现「旧连接未释放就申请第二条」的死锁：
    若实现顺序颠倒，fence 会在 pool_timeout 内超时失败。
    """
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    import app.database as database

    _paper, _job, candidate = await _make_candidate(db_session)
    await db_session.commit()

    tiny = create_async_engine(
        engine.url, pool_size=1, max_overflow=0, pool_timeout=5,
    )
    factory = async_sessionmaker(bind=tiny, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database, "AsyncSessionLocal", factory)
    try:
        async with factory() as session:
            await session.connection(
                execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True}
            )
            loaded = await session.get(QuestionCandidate, candidate.id, populate_existing=True)
            session.info["source_material_rows"] = {
                (type(loaded).__name__, loaded.id): loaded,
            }
            session.info["source_material_context"] = SourceMaterialReadContext()
            await finish_source_material_read(session, candidate_id=candidate.id, identity=ADMIN)
        assert tiny.pool.checkedout() == 0
    finally:
        await tiny.dispose()


@_uses_committed
async def test_fence_returns_connection_after_failure(db_session, monkeypatch):
    """fence 失败（行已变更）也必须释放两条连接，不能占用后泄漏。"""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    import app.database as database
    from tests.conftest import TestSessionLocal

    _paper, _job, candidate = await _make_candidate(db_session)
    await db_session.commit()

    tiny = create_async_engine(engine.url, pool_size=1, max_overflow=0, pool_timeout=5)
    factory = async_sessionmaker(bind=tiny, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database, "AsyncSessionLocal", factory)
    try:
        async with factory() as session:
            await session.connection(
                execution_options={"isolation_level": "REPEATABLE READ", "postgresql_readonly": True}
            )
            loaded = await session.get(QuestionCandidate, candidate.id, populate_existing=True)
            session.info["source_material_rows"] = {(type(loaded).__name__, loaded.id): loaded}
            session.info["source_material_context"] = SourceMaterialReadContext()
            async with TestSessionLocal() as writer:
                row = await writer.get(QuestionCandidate, candidate.id)
                row.stem_text = "并发改写"
                await writer.commit()
            with pytest.raises(BusinessError) as excinfo:
                await finish_source_material_read(session, candidate_id=candidate.id, identity=ADMIN)
            assert excinfo.value.code == ErrorCode.VERSION_CONFLICT
        assert tiny.pool.checkedout() == 0
    finally:
        await tiny.dispose()


@_uses_db
async def test_fence_times_out_when_old_connection_is_held():
    """反例锚点：持有旧连接不放时 pool_size=1 会超时——证明上面的顺序断言有区分力。"""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
    from sqlalchemy.exc import TimeoutError as PoolTimeout

    tiny = create_async_engine(engine.url, pool_size=1, max_overflow=0, pool_timeout=0.05)
    factory = async_sessionmaker(bind=tiny, class_=AsyncSession, expire_on_commit=False)
    try:
        async with factory() as first:
            await first.execute(text("SELECT 1"))
            with pytest.raises(PoolTimeout):
                async with factory() as second:
                    await second.execute(text("SELECT 1"))
        assert tiny.pool.checkedout() == 0
    finally:
        await tiny.dispose()


@_uses_db
async def test_cancelled_material_session_returns_connection(monkeypatch):
    """请求被取消时依赖生成器的 finally 仍要 rollback 并归还连接。"""
    from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

    import app.database as database

    tiny = create_async_engine(engine.url, pool_size=1, max_overflow=0, pool_timeout=5)
    factory = async_sessionmaker(bind=tiny, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(database, "AsyncSessionLocal", factory)
    try:
        generator = get_source_material_session()
        session = await generator.__anext__()
        await session.execute(text("SELECT 1"))
        assert tiny.pool.checkedout() == 1
        # 模拟请求取消：向生成器抛 GeneratorExit，finally 仍必须释放连接。
        with pytest.raises(BaseException):
            await generator.athrow(GeneratorExit())
        assert tiny.pool.checkedout() == 0
    finally:
        await tiny.dispose()


def test_read_source_material_defaults_to_no_get_context():
    """``read_source_material`` 默认不创建 GET 证明上下文，旧调用保持强校验。"""
    import inspect

    from app.services.questions.source_review import read_source_material

    parameter = inspect.signature(read_source_material).parameters["context"]
    assert parameter.default is None
    # 关键字专用：调用方必须显式传 context，不能靠位置参数误开缓存。
    assert parameter.kind is inspect.Parameter.KEYWORD_ONLY
