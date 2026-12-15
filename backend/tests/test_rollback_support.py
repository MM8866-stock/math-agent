"""必须在下一次模块清表之前从独立连接查证。"""
from contextlib import nullcontext
import uuid

import pytest
from sqlalchemy import create_engine, select, text
from sqlalchemy.pool import NullPool

from app.models import ImportBatch, ImportBatchItem, ImportJob, Paper
from tests.conftest import TEST_DB_SYNC_URL
from tests.rollback_support import IsolationError, rollback_session
from tests.zjw_title_support import _create_zjw_paper_and_item


@pytest.fixture
def db_engine(clean_business_tables):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        yield engine
    finally:
        engine.dispose()


def _exercise(db_engine, fail):
    with pytest.raises(AssertionError, match="controlled") if fail else nullcontext():
        with rollback_session(db_engine) as session:
            paper, item, job = _create_zjw_paper_and_item(session)
            target = {Paper: paper.id, ImportBatch: job.batch_id, ImportBatchItem: item.id, ImportJob: job.id}
            title = "rollback-" + uuid.uuid4().hex
            paper.paper_title = title
            session.commit()
            paper.paper_title = "discard"
            session.flush()
            session.rollback()
            assert session.get(Paper, target[Paper]).paper_title == title
            paper.paper_title = title + "-next"
            session.commit()
            assert session.scalar(select(Paper.paper_title).where(Paper.id == paper.id)) == title + "-next"
            if fail:
                raise AssertionError("controlled")
    with db_engine.connect() as new:
        for model, key in target.items():
            assert new.scalar(select(model.id).where(model.id == key)) is None


def test_two_commits_then_rollback_leave_no_rows(db_engine):
    _exercise(db_engine, False)


def test_exception_rolls_back_outer_transaction(db_engine):
    _exercise(db_engine, True)


def test_second_business_connection_is_rejected(db_engine):
    with pytest.raises(IsolationError, match="EXTRA_CONNECTION"):
        with rollback_session(db_engine):
            with pytest.raises(IsolationError, match="EXTRA_CONNECTION"):
                with db_engine.connect():
                    pytest.fail("unexpected second connection")
    with db_engine.connect() as new:
        assert new.scalar(text("SELECT 1")) == 1


@pytest.mark.parametrize("method", ["commit", "rollback", "raw"])
def test_lost_outer_transaction_fails(db_engine, method):
    with pytest.raises(IsolationError, match="OUTER_LOST"):
        with rollback_session(db_engine) as session:
            connection = session.get_bind()
            if method == "raw":
                connection.exec_driver_sql("COMMIT")
            else:
                getattr(connection, method)()



def test_lost_outer_after_savepoint_flush_is_reported(db_engine):
    with pytest.raises(IsolationError, match="OUTER_LOST"):
        with rollback_session(db_engine) as session:
            session.execute(text("SELECT 1"))
            assert session.get_bind().in_nested_transaction()
            session.get_bind().rollback()
