"""Schema contracts for the 0024 stale-candidate partial index."""

from contextlib import contextmanager
import os
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config
from psycopg2 import sql
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError


BACKEND_ROOT = Path(__file__).resolve().parents[1]
INDEX_NAME = "idx_question_candidates_embedding_stale"


def _admin_database_url():
    configured_url = os.getenv("MIGRATION_CONTRACT_ADMIN_URL")
    if configured_url:
        admin_url = make_url(configured_url)
    else:
        from app.config import settings

        admin_url = make_url(
            os.getenv("DATABASE_URL_SYNC", settings.DATABASE_URL_SYNC)
        ).set(database="postgres")
    return admin_url.update_query_dict(
        {
            "connect_timeout": os.getenv(
                "MIGRATION_CONTRACT_CONNECT_TIMEOUT_SECONDS",
                "3",
            )
        }
    )


def _postgres_is_unreachable(error):
    message = str(error).lower()
    return any(
        marker in message
        for marker in (
            "connection refused",
            "connection timed out",
            "timeout expired",
            "could not connect to server",
            "could not translate host name",
            "network is unreachable",
            "no route to host",
        )
    )


def _execute_database_ddl(engine, statement, database_name):
    raw_connection = engine.raw_connection()
    try:
        raw_connection.autocommit = True
        with raw_connection.cursor() as cursor:
            cursor.execute(sql.SQL(statement).format(sql.Identifier(database_name)))
    finally:
        raw_connection.close()


@contextmanager
def _temporary_migration_database(prefix):
    admin_url = _admin_database_url()
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    database_name = f"questionbank_{prefix}_{uuid.uuid4().hex}"
    database_url = admin_url.set(database=database_name)
    database_engine = None
    database_created = False
    try:
        try:
            with admin_engine.connect() as connection:
                connection.execute(text("SELECT 1"))
        except OperationalError as exc:
            if _postgres_is_unreachable(exc):
                pytest.skip("PostgreSQL 完全不可连接，跳过 0024 迁移契约测试")
            raise

        _execute_database_ddl(admin_engine, "CREATE DATABASE {}", database_name)
        database_created = True
        alembic_config = Config()
        alembic_config.set_main_option(
            "script_location",
            str(BACKEND_ROOT / "alembic"),
        )
        alembic_config.set_main_option(
            "sqlalchemy.url",
            database_url.render_as_string(hide_password=False),
        )
        database_engine = create_engine(database_url, pool_pre_ping=True)
        yield alembic_config, database_engine
    finally:
        if database_engine is not None:
            database_engine.dispose()
        if database_created:
            _execute_database_ddl(
                admin_engine,
                "DROP DATABASE {} WITH (FORCE)",
                database_name,
            )
        admin_engine.dispose()


def _stale_index_definition(connection):
    return connection.execute(
        text(
            """
            SELECT indexdef
            FROM pg_indexes
            WHERE schemaname = 'public'
              AND tablename = 'question_candidates'
              AND indexname = :name
            """
        ),
        {"name": INDEX_NAME},
    ).scalar_one_or_none()


def test_0024_declares_expected_revision_chain():
    """校验 0024 迁移声明了预期的 revision 链与 stale 条件。"""
    migration = (
        BACKEND_ROOT / "alembic/versions/0024_candidate_stale_partial_index.py"
    ).read_text()

    assert 'revision: str = "0024_candidate_stale_idx"' in migration
    assert 'down_revision: Union[str, None] = "0023_question_trgm"' in migration
    assert "embedding_status = 'stale'" in migration


def test_0024_creates_partial_index_and_downgrade_removes_it():
    """校验 0024 建立 stale 部分索引，回退时删除。"""
    with _temporary_migration_database("candidate_stale_idx") as (
        alembic_config,
        database_engine,
    ):
        command.upgrade(alembic_config, "head")

        with database_engine.connect() as connection:
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            definition = _stale_index_definition(connection)

        assert revision == "0024_candidate_stale_idx"
        assert definition is not None
        assert "WHERE" in definition
        assert "embedding_status" in definition

        command.downgrade(alembic_config, "0023_question_trgm")

        with database_engine.connect() as connection:
            assert _stale_index_definition(connection) is None
