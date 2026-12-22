"""迁移契约测试的独立临时数据库生命周期。"""

import atexit
from contextlib import contextmanager, suppress
import hashlib
import os
from pathlib import Path
import threading
import uuid

from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from psycopg2 import sql
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import OperationalError


BACKEND_ROOT = Path(__file__).resolve().parents[1]
_SCRIPT_DIR_CACHE: ScriptDirectory | None = None
_ANCESTOR_SETS_CACHE: dict[str, frozenset[str]] = {}
_TEMPLATE_LOCK = threading.Lock()
_TEMPLATE_OWNER_PID: int = os.getpid()
_TEMPLATE_RUN_TOKEN: str = uuid.uuid4().hex[:8]
_EPHEMERAL_TEMPLATES: dict[tuple[str, str], str] = {}
_TEMPLATE_ADMIN_URLS: dict[str, URL] = {}


def _get_script_directory() -> ScriptDirectory:
    global _SCRIPT_DIR_CACHE
    if _SCRIPT_DIR_CACHE is None:
        cfg = Config()
        cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
        _SCRIPT_DIR_CACHE = ScriptDirectory.from_config(cfg)
    return _SCRIPT_DIR_CACHE


def _reset_forked_template_state_unlocked() -> None:
    global _TEMPLATE_OWNER_PID, _TEMPLATE_RUN_TOKEN
    pid = os.getpid()
    if pid != _TEMPLATE_OWNER_PID:
        _TEMPLATE_OWNER_PID = pid
        _TEMPLATE_RUN_TOKEN = uuid.uuid4().hex[:8]
        _EPHEMERAL_TEMPLATES.clear()
        _TEMPLATE_ADMIN_URLS.clear()


def _resolve_single_target_revision(target_revision: str) -> str | None:
    script_dir = _get_script_directory()
    if target_revision in ("head", "heads"):
        heads = script_dir.get_heads()
        return heads[0] if len(heads) == 1 else None
    try:
        rev = script_dir.get_revision(target_revision)
    except Exception:
        return None
    return rev.revision if rev is not None else None


def _ancestor_set(revision: str) -> frozenset[str]:
    cached = _ANCESTOR_SETS_CACHE.get(revision)
    if cached is None:
        script_dir = _get_script_directory()
        cached = frozenset(item.revision for item in script_dir.iterate_revisions(revision, "base"))
        _ANCESTOR_SETS_CACHE[revision] = cached
    return cached


def _create_database_from_template(engine, database_name: str, template_name: str) -> None:
    raw_connection = engine.raw_connection()
    try:
        raw_connection.autocommit = True
        with raw_connection.cursor() as cursor:
            cursor.execute(
                sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                    sql.Identifier(database_name),
                    sql.Identifier(template_name),
                )
            )
    finally:
        raw_connection.close()


def _ensure_ephemeral_template(admin_engine, admin_url: URL, target_revision: str) -> str | None:
    """按需为当前进程构建只读迁移模板库，并支持从最近祖先模板增量升级。

    模板库仅在本 pytest 进程生命周期内有效，绝不交给任何测试用例直接读写；
    每个用例仍通过 ``CREATE DATABASE <db> TEMPLATE <tpl>`` 获得物理隔离新库并在结束时删除。
    """
    resolved_rev = _resolve_single_target_revision(target_revision)
    if not resolved_rev:
        return None
    admin_key = admin_url.set(database="postgres").render_as_string(hide_password=False)
    cache_key = (admin_key, resolved_rev)

    with _TEMPLATE_LOCK:
        _reset_forked_template_state_unlocked()
        existing = _EPHEMERAL_TEMPLATES.get(cache_key)
        if existing is not None:
            return existing

        target_ancestors = _ancestor_set(resolved_rev)
        best_ancestor_tpl: str | None = None
        best_ancestor_size = 0
        for (cand_admin, cand_rev), cand_tpl in _EPHEMERAL_TEMPLATES.items():
            if cand_admin != admin_key:
                continue
            cand_ancestors = _ancestor_set(cand_rev)
            if cand_ancestors < target_ancestors and len(cand_ancestors) > best_ancestor_size:
                best_ancestor_size = len(cand_ancestors)
                best_ancestor_tpl = cand_tpl

        rev_digest = hashlib.sha1(resolved_rev.encode("utf-8")).hexdigest()[:10]
        tpl_name = f"questionbank_migtpl_{_TEMPLATE_RUN_TOKEN}_{rev_digest}"
        tpl_created = False
        try:
            if best_ancestor_tpl is not None:
                _create_database_from_template(admin_engine, tpl_name, best_ancestor_tpl)
            else:
                execute_database_ddl(admin_engine, "CREATE DATABASE {}", tpl_name)
            tpl_created = True
            tpl_url = admin_url.set(database=tpl_name)
            tpl_cfg = Config()
            tpl_cfg.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
            tpl_cfg.set_main_option(
                "sqlalchemy.url", tpl_url.render_as_string(hide_password=False)
            )
            command.upgrade(tpl_cfg, resolved_rev)
        except BaseException:
            if tpl_created:
                with suppress(Exception):
                    execute_database_ddl(
                        admin_engine, "DROP DATABASE IF EXISTS {} WITH (FORCE)", tpl_name
                    )
            raise

        _TEMPLATE_ADMIN_URLS[admin_key] = admin_url
        _EPHEMERAL_TEMPLATES[cache_key] = tpl_name
        return tpl_name


def cleanup_ephemeral_migration_templates() -> None:
    """删除当前进程构建的全部临时迁移模板库（由 pytest_sessionfinish 与 atexit 双重兜底）。"""
    with _TEMPLATE_LOCK:
        if os.getpid() != _TEMPLATE_OWNER_PID or not _EPHEMERAL_TEMPLATES:
            return
        pending = list(_EPHEMERAL_TEMPLATES.items())
        urls = dict(_TEMPLATE_ADMIN_URLS)
        _EPHEMERAL_TEMPLATES.clear()
        _TEMPLATE_ADMIN_URLS.clear()

    by_admin: dict[str, list[str]] = {}
    for (admin_key, _rev), tpl_name in pending:
        by_admin.setdefault(admin_key, []).append(tpl_name)

    for admin_key, tpl_names in by_admin.items():
        url = urls.get(admin_key)
        if url is None:
            continue
        engine = create_engine(url, isolation_level="AUTOCOMMIT")
        try:
            for tpl_name in tpl_names:
                with suppress(Exception):
                    execute_database_ddl(
                        engine, "DROP DATABASE IF EXISTS {} WITH (FORCE)", tpl_name
                    )
        finally:
            engine.dispose()


atexit.register(cleanup_ephemeral_migration_templates)


def current_migration_head():
    """返回迁移图当前的唯一 head。

    历史版本契约应钉住自身 revision；ORM/head 契约则在运行时求值，
    避免每新增一条迁移就把断言目标写死一次。
    """
    heads = _get_script_directory().get_heads()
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

        alembic_config = Config()
        alembic_config.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
        alembic_config.set_main_option(
            "sqlalchemy.url", database_url.render_as_string(hide_password=False)
        )
        if target_revision is not None:
            template_name = _ensure_ephemeral_template(
                admin_engine, admin_url, target_revision
            )
            if template_name is not None:
                _create_database_from_template(admin_engine, database_name, template_name)
                database_created = True
            else:
                execute_database_ddl(admin_engine, "CREATE DATABASE {}", database_name)
                database_created = True
                command.upgrade(alembic_config, target_revision)
        else:
            execute_database_ddl(admin_engine, "CREATE DATABASE {}", database_name)
            database_created = True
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
