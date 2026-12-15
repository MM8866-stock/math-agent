"""仅用于确认所有业务访问都经过传入 Session 的模块。"""
from contextlib import contextmanager

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool, Pool

from tests import conftest


class IsolationError(RuntimeError):
    """不可安全继续执行当前回滚隔离组。"""


@contextmanager
def rollback_session(engine):
    """真实外层事务 + 保存点。原生驱动、锁可见性、序列语义不适用。"""
    extra = False

    def forbid_checkout(*args):
        nonlocal extra
        extra = True
        raise IsolationError("ROLLBACK_EXTRA_CONNECTION")

    with engine.connect() as connection:
        outer = connection.begin()
        try:
            # 强制实际 BEGIN；同时捕获 SQLAlchemy 看不到的原生 COMMIT 或 ROLLBACK。
            marker = connection.scalar(text("SELECT txid_current()"))
            event.listen(Pool, "checkout", forbid_checkout)
            try:
                with Session(
                    bind=connection, join_transaction_mode="create_savepoint",
                    expire_on_commit=False,
                ) as session:
                    yield session
            finally:
                event.remove(Pool, "checkout", forbid_checkout)
                if extra:
                    raise IsolationError("ROLLBACK_EXTRA_CONNECTION")
                if (connection.closed or connection.invalidated or not outer.is_active
                        or connection.scalar(text("SELECT txid_current()")) != marker):
                    raise IsolationError("ROLLBACK_OUTER_LOST")
        finally:
            if outer.is_active:
                outer.rollback()


@pytest.fixture(scope="module")
def title_db_baseline(setup_database, request):
    """仅在已审计的标题同步模块入口和出口恢复与实提交测试相同的种子。"""
    try:
        conftest._truncate_business_tables(setup_database)
        engine = create_engine(conftest.TEST_DB_SYNC_URL, poolclass=NullPool)
        try:
            yield engine
        finally:
            try:
                engine.dispose()
            finally:
                conftest._truncate_business_tables(setup_database)
    except Exception:
        request.session.shouldstop = "标题回滚组基线异常，不再继续运行"
        raise


@pytest.fixture(name="rollback_db")
def rollback_db(title_db_baseline, request):
    try:
        with rollback_session(title_db_baseline) as db:
            yield db
    except Exception:
        request.session.shouldstop = "回滚隔离失效，不再运行后续用例"
        raise
