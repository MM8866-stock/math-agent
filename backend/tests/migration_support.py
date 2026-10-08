"""迁移契约测试的独立临时数据库生命周期。"""

from contextlib import contextmanager
import os
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from psycopg2 import sql
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError


BACKEND_ROOT = Path(__file__).resolve().parents[1]


def current_migration_head():
    """返回迁移图当前的唯一 head。

    历史版本契约应钉住自身 revision；ORM/head 契约则在运行时求值，
    避免每新增一条迁移就把断言目标写死一次。
    """
    alembic_config = Config()
    alembic_config.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
    heads = ScriptDirectory.from_config(alembic_config).get_heads()
    assert len(heads) == 1, f"迁移图应只有一个 head，实际为 {sorted(heads)}"
    return heads[0]


def admin_database_url():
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
                "MIGRATION_CONTRACT_CONNECT_TIMEOUT_SECONDS", "3"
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


def execute_database_ddl(engine, statement, database_name):
    raw_connection = engine.raw_connection()
    try:
        raw_connection.autocommit = True
        with raw_connection.cursor() as cursor:
            cursor.execute(sql.SQL(statement).format(sql.Identifier(database_name)))
    finally:
        raw_connection.close()


@contextmanager
def temporary_migration_database(
    prefix, *, target_revision="head", unavailable_message=None
):
    """按调用方指定版本准备数据库；仅显式提供文案时跳过连接不可达。"""
    admin_url = admin_database_url()
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    database_name = f"questionbank_{prefix}_{uuid.uuid4().hex}"
    database_url = admin_url.set(database=database_name)
    database_engine = None
    database_created = False
    try:
        if unavailable_message is not None:
            try:
                with admin_engine.connect() as connection:
                    connection.execute(text("SELECT 1"))
            except OperationalError as exc:
                if _postgres_is_unreachable(exc):
                    pytest.skip(unavailable_message)
                raise

        execute_database_ddl(admin_engine, "CREATE DATABASE {}", database_name)
        database_created = True
        alembic_config = Config()
        alembic_config.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
        alembic_config.set_main_option(
            "sqlalchemy.url", database_url.render_as_string(hide_password=False)
        )
        if target_revision is not None:
            command.upgrade(alembic_config, target_revision)
        database_engine = create_engine(database_url, pool_pre_ping=True)
        yield alembic_config, database_engine
    finally:
        if database_engine is not None:
            database_engine.dispose()
        if database_created:
            execute_database_ddl(
                admin_engine, "DROP DATABASE {} WITH (FORCE)", database_name
            )
        admin_engine.dispose()
