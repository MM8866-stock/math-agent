"""数据库引擎、会话工厂和 FastAPI 依赖。"""

from sqlalchemy import create_engine, event, inspect, select, func, Text, cast
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.config import settings

# 异步引擎供 FastAPI 接口使用。
async_engine = create_async_engine(
    settings.DATABASE_URL_ASYNC,
    echo=settings.SQLALCHEMY_ECHO,
    hide_parameters=True,  # Credentials and session digests must not enter SQL logs.
    pool_pre_ping=True,
    pool_size=20,
    max_overflow=10,
)

AsyncSessionLocal = async_sessionmaker(
    bind=async_engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


# 同步引擎供 Celery 任务使用，避免后台任务里额外处理事件循环。
sync_engine = create_engine(
    settings.DATABASE_URL_SYNC,
    echo=settings.SQLALCHEMY_ECHO,
    hide_parameters=True,  # Credentials and session digests must not enter SQL logs.
    pool_pre_ping=True,
    pool_size=10,
    max_overflow=5,
)

SyncSessionLocal = sessionmaker(
    bind=sync_engine,
    class_=Session,
    expire_on_commit=False,
)


class Base(DeclarativeBase):
    """所有 ORM 模型共享的声明式基类。"""
    pass


async def get_async_session():
    """为每个 FastAPI 请求提供一个异步数据库会话。

    返回:
    可在接口中通过依赖注入使用的异步会话。

    说明:
    请求正常结束时提交事务，出现异常时回滚事务。
    """
    async with AsyncSessionLocal() as session:
        try:
            yield session
            await session.commit()
        except Exception:
            await session.rollback()
            raise


def _snapshot_fingerprint_queries(rows, *, context=None):
    """只传参与读取的 ID，只回摘要；缺失产物/文件的出现也会使 fence 失效。"""
    by_model = {}
    for row in rows:
        by_model.setdefault(type(row), set()).add(inspect(row).identity[0])
    if context is not None:
        from app.models import File, ProcessingArtifact

        # figure 唯一性核验允许损坏 confirmed 回退到 draft；一次负查找也是
        # 选择依据，不能只保留已加载的 ORM 行而漏掉 missing -> present。
        for artifact_id, (artifact, _file) in context.metadata.items():
            by_model.setdefault(ProcessingArtifact, set()).add(artifact_id)
            if artifact is not None and artifact.file_id is not None:
                by_model.setdefault(File, set()).add(artifact.file_id)
    queries = []
    for model, ids in sorted(by_model.items(), key=lambda item: item[0].__tablename__):
        table = model.__table__
        # to_jsonb(row) 把 SQL NULL 和 JSON null 都表示成 null；额外绑定 JSON
        # 列的 IS NULL 位，避免 fence 在这两种存储状态切换时漏报。
        json_nulls = [column.is_(None) for column in table.c
                      if column.type.__class__.__name__ in {"JSON", "JSONB"}]
        row_value = func.jsonb_build_array(
            func.to_jsonb(table.table_valued()), func.jsonb_build_array(*json_nulls),
        )
        queries.append(select(func.jsonb_agg(func.jsonb_build_array(
            table.c.id, func.encode(func.sha256(func.convert_to(cast(row_value, Text), "UTF8")), "hex"),
        ))).where(table.c.id.in_(sorted(ids, key=str))).correlate(None).scalar_subquery())
    return queries


def _fingerprint_values(values):
    return tuple(tuple(sorted(tuple(item) for item in (value or []))) for value in values)


async def get_source_material_session():
    """材料 GET 专用，一条连接 RR READ ONLY；结束旧事务后才能开 fence。"""
    from app.services.imports.question_source_bundle_io import SourceMaterialReadContext
    async with AsyncSessionLocal(autoflush=False) as session:
        retained = {}
        def retain(_session, row):
            retained[inspect(row).identity_key] = row
        event.listen(session.sync_session, "loaded_as_persistent", retain)
        session.info["source_material_rows"] = retained
        session.info["source_material_context"] = SourceMaterialReadContext()
        try:
            options = {"isolation_level": "REPEATABLE READ"}
            if session.bind.dialect.name == "postgresql":
                options["postgresql_readonly"] = True
            await session.connection(execution_options=options)
            yield session
        finally:
            session.info.pop("source_material_context").clear()
            session.info.pop("source_material_rows", None)
            retained.clear()
            event.remove(session.sync_session, "loaded_as_persistent", retain)
            await session.rollback()


def source_material_context(session):
    return session.info.get("source_material_context")


async def finish_source_material_read(session, *, candidate_id=None, identity=None,
                                      job_id=None, figure_artifact_id=None):
    """响应已冻结后执行。新连接单条参数化语句核对全部身份和最新授权/可见性。"""
    from app.models import ImportBatch, ImportJob, Paper, QuestionCandidate
    from app.services.questions.source_review import (
        assert_mineru_actor, is_active_candidate, is_mineru_region_candidate,
        private_review_candidate, reviewable_job_clause,
    )
    from app.services.imports.region_review import _assert_job_actor
    from app.utils.errors import BusinessError, ErrorCode

    retained = session.info.get("source_material_rows")
    if retained is None:
        # 原有依赖覆盖/非材料内部调用不改变其测试或写事务协议。
        return
    fingerprints = _snapshot_fingerprint_queries(
        retained.values(), context=source_material_context(session),
    )
    # 同一 RR 快照中的 DB 规范化表示；这里不使用文件摘要替代真实 bytes 检查。
    expected = _fingerprint_values((await session.execute(select(*fingerprints))).one())
    # 同一 SQL 快照中额外取回授权/可见性主体；避免 fence 自身跨语句撕裂。
    if candidate_id is not None:
        statement = select(QuestionCandidate, ImportJob, Paper, ImportBatch,
                           reviewable_job_clause().label("visible"), *fingerprints)
        statement = (statement.select_from(QuestionCandidate)
                     .outerjoin(ImportJob, ImportJob.id == QuestionCandidate.import_job_id)
                     .outerjoin(Paper, Paper.id == ImportJob.paper_id)
                     .outerjoin(ImportBatch, ImportBatch.id == ImportJob.batch_id)
                     .where(QuestionCandidate.id == candidate_id))
    else:
        statement = (select(ImportJob, ImportBatch, *fingerprints).select_from(ImportJob)
                     .outerjoin(ImportBatch, ImportBatch.id == ImportJob.batch_id)
                     .where(ImportJob.id == job_id))
    # 先释放旧连接和所有局部 bytes/ORM，不能在持有它时再向同一池要第二条连接。
    await session.rollback()
    session.info["source_material_context"].clear()
    retained.clear()
    await session.close()
    async with AsyncSessionLocal(autoflush=False) as fresh:
        options = {"isolation_level": "READ COMMITTED"}
        if fresh.bind.dialect.name == "postgresql":
            options["postgresql_readonly"] = True
        await fresh.connection(execution_options=options)
        row = (await fresh.execute(statement)).first()
        if row is None:
            message = ("Candidate source evidence not found" if figure_artifact_id is not None
                       else "Question candidate not found" if candidate_id is not None
                       else "Import job not found")
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, message)
        if candidate_id is not None:
            candidate, job, paper, batch, visible, *checks = row
            # 补图旧入口先用当前结果过滤候选，再授权；保留其隐藏历史资源的 404
            # 语义，且不把主材料 GET 的 active/cancel 门禁套到这条独立读取路径。
            if figure_artifact_id is not None and (job is None or paper is None or not visible):
                raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Candidate source evidence not found")
            if job is None:
                raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
            if private_review_candidate(candidate, job):
                if identity is None:
                    raise BusinessError(ErrorCode.PERMISSION_DENIED, "无权访问该导入任务的未发布材料")
                await fresh.run_sync(lambda sync: assert_mineru_actor(sync, job, identity, batch=batch))
                if figure_artifact_id is None and (getattr(job, "cancel_requested", False) or job.status.value == "cancelled"):
                    raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "Import job is no longer reviewable")
            if paper is None:
                raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Paper not found")
            if not visible or (figure_artifact_id is None and
                    is_mineru_region_candidate(candidate) and not is_active_candidate(candidate)):
                raise BusinessError(ErrorCode.DRAFT_NOT_PUBLISHABLE, "Candidate belongs to a historical import result")
            if figure_artifact_id is not None and not any(
                    isinstance(item, dict) and item.get("artifact_id") == str(figure_artifact_id)
                    for item in candidate.figures or []):
                raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Candidate source evidence not found")
        else:
            job, batch, *checks = row
            await fresh.run_sync(lambda sync: _assert_job_actor(sync, job, identity, batch=batch))
        if _fingerprint_values(checks) != expected:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "Source material changed; refresh required")


def get_sync_session() -> Session:
    """创建同步数据库会话。

    返回:
    Celery 任务和同步服务函数可直接使用的 Session。
    """
    return SyncSessionLocal()
