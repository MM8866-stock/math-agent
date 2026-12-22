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
_cleanup_plan_sql: str | None = None
_cleanup_plan_meta: dict[str, object] | None = None
_clean_baseline_slot_id: int | None = None
_slot_guard_depth: int = 0
_dirty_tracker_installed: bool = False
_cleanup_sql_executions: int = 0
_cleanup_sql_skipped: int = 0


def _invalidate_clean_baseline() -> None:
    global _clean_baseline_slot_id
    _clean_baseline_slot_id = None


@contextmanager
def _preserve_clean_baseline_during_guard():
    global _slot_guard_depth
    _slot_guard_depth += 1
    try:
        yield
    finally:
        _slot_guard_depth -= 1


def _ensure_dirty_tracker_installed() -> None:
    """惰性挂载 SQLAlchemy Engine SQL 监听：非守卫窗口内的任何 SQL 立即废止干净基线标记。"""
    global _dirty_tracker_installed
    if _dirty_tracker_installed:
        return
    from sqlalchemy import event
    from sqlalchemy.engine import Engine

    def _on_before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        if _slot_guard_depth == 0:
            _invalidate_clean_baseline()

    event.listen(Engine, "before_cursor_execute", _on_before_cursor_execute)
    _dirty_tracker_installed = True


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
    global _cleanup_plan_sql, _cleanup_plan_meta
    _invalidate_clean_baseline()
    engine_to_dispose = _shared_sync_engine
    _shared_sync_engine = None
    _shared_sync_url = None
    _shared_sync_session_factory = None
    _cleanup_plan_sql = None
    _cleanup_plan_meta = None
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
    global _cleanup_plan_sql, _cleanup_plan_meta
    from sqlalchemy import text

    _invalidate_clean_baseline()
    _cleanup_plan_sql = None
    _cleanup_plan_meta = None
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


def _find_multi_table_sccs(nodes: set[str], edges: dict[str, set[str]]) -> list[set[str]]:
    """Tarjan 强连通分量：找出外键图中所有跨表循环。"""
    counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    sccs: list[set[str]] = []

    def strongconnect(node: str) -> None:
        nonlocal counter
        indices[node] = lowlink[node] = counter
        counter += 1
        stack.append(node)
        on_stack.add(node)
        for target in sorted(edges.get(node, ())):
            if target not in nodes:
                continue
            if target not in indices:
                strongconnect(target)
                lowlink[node] = min(lowlink[node], lowlink[target])
            elif target in on_stack:
                lowlink[node] = min(lowlink[node], indices[target])
        if lowlink[node] == indices[node]:
            component: set[str] = set()
            while True:
                member = stack.pop()
                on_stack.remove(member)
                component.add(member)
                if member == node:
                    break
            if len(component) > 1:
                sccs.append(component)

    for node in sorted(nodes):
        if node not in indices:
            strongconnect(node)
    return sccs


def _build_cleanup_plan(connection) -> tuple[str, dict[str, object]]:
    """从 PostgreSQL 系统目录一次性构建 L1 混合清理 PL/pgSQL DO 块。

    - 仅在事务内启用 `SET LOCAL synchronous_commit = off`；
    - 保留全部触发器，对含 `BEFORE DELETE` 触发器的追加表仅在非空时选择性 `TRUNCATE`；
    - 仅对存在跨表循环的可空外键先置空，再按子表先于父表的拓扑顺序对非空业务表执行 `DELETE`；
    - `model_purpose_controls` 与 `process_policies` 仅在偏离基线时重置/补种；
    - 全部序列按 `is_called OR last_value <> start_value` 按需 `setval(..., start, false)`。
    """
    import heapq
    import json
    from psycopg2 import sql
    from sqlalchemy import text
    from app.clients.split_constants import CHAT_MODEL_ROLES
    from app.models.model_purpose_control import KNOWN_MODEL_PURPOSES
    from app.schemas.process_policy import parameter_defaults

    raw_conn = connection.connection.driver_connection

    def qtable(name: str) -> sql.Composed:
        return sql.Identifier("public", name)

    all_tables = list(
        connection.execute(
            text(
                "SELECT tablename FROM pg_tables "
                "WHERE schemaname = 'public' AND tablename <> 'alembic_version' "
                "ORDER BY tablename"
            )
        ).scalars()
    )
    table_set = set(all_tables)

    # 仅识别启用的非内部 BEFORE DELETE 触发器（tgtype bit1=BEFORE(2), bit3=DELETE(8)）。
    trigger_tables: set[str] = set(
        connection.execute(
            text(
                "SELECT DISTINCT c.relname "
                "FROM pg_trigger t "
                "JOIN pg_class c ON c.oid = t.tgrelid "
                "JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'public' "
                "  AND NOT t.tgisinternal "
                "  AND t.tgenabled <> 'D' "
                "  AND (t.tgtype & 2) <> 0 "
                "  AND (t.tgtype & 8) <> 0 "
                "ORDER BY c.relname"
            )
        ).scalars()
    ) & table_set

    fk_rows = connection.execute(
        text(
            "SELECT "
            "  child.relname AS child_table, "
            "  parent.relname AS parent_table, "
            "  array_agg(att.attname ORDER BY u.ord) AS child_columns, "
            "  bool_and(NOT att.attnotnull) AS all_nullable, "
            "  con.confdeltype::text AS on_delete "
            "FROM pg_constraint con "
            "JOIN pg_class child ON child.oid = con.conrelid "
            "JOIN pg_namespace child_ns ON child_ns.oid = child.relnamespace "
            "JOIN pg_class parent ON parent.oid = con.confrelid "
            "JOIN pg_namespace parent_ns ON parent_ns.oid = parent.relnamespace "
            "JOIN LATERAL unnest(con.conkey) WITH ORDINALITY AS u(attnum, ord) ON true "
            "JOIN pg_attribute att ON att.attrelid = child.oid AND att.attnum = u.attnum "
            "WHERE con.contype = 'f' "
            "  AND child_ns.nspname = 'public' "
            "  AND parent_ns.nspname = 'public' "
            "GROUP BY con.oid, child.relname, parent.relname, con.confdeltype "
            "ORDER BY child.relname, parent.relname"
        )
    ).all()

    sequences = list(
        connection.execute(
            text(
                "SELECT sequencename, COALESCE(start_value, 1) AS start_value "
                "FROM pg_sequences "
                "WHERE schemaname = 'public' "
                "ORDER BY sequencename"
            )
        ).all()
    )

    seed_tables = {"model_purpose_controls", "process_policies"} & table_set
    cycle_break_cols: dict[str, set[str]] = {}
    truncate_tables: set[str] = set(trigger_tables)
    normal_tables: set[str] = table_set - seed_tables - truncate_tables

    # 处理自引用 RESTRICT 外键（若未来迁移新增，优先置空可空列，否则退回选择性 TRUNCATE）。
    inter_fks: list[tuple[str, str, tuple[str, ...], bool]] = []
    for row in fk_rows:
        child, parent = row.child_table, row.parent_table
        cols = tuple(row.child_columns)
        all_nullable = bool(row.all_nullable)
        if child not in normal_tables or parent not in normal_tables:
            continue
        if child == parent:
            if row.on_delete == "r":
                if all_nullable:
                    cycle_break_cols.setdefault(child, set()).update(cols)
                else:
                    normal_tables.discard(child)
                    truncate_tables.add(child)
            continue
        inter_fks.append((child, parent, cols, all_nullable))

    # 动态消解跨表外键循环：优先断开来自“被 NOT NULL 外键指向”的根表上的可空回指边
    # （如 papers.{created_by_job_id,current_result_job_id} 与 questions.current_*_assessment_id）。
    active_fks = [
        (c, p, cols, nullable)
        for c, p, cols, nullable in inter_fks
        if c in normal_tables and p in normal_tables
    ]
    while True:
        adj: dict[str, set[str]] = {t: set() for t in normal_tables}
        for c, p, _cols, _nullable in active_fks:
            adj[c].add(p)
        sccs = _find_multi_table_sccs(normal_tables, adj)
        if not sccs:
            break
        progressed = False
        for scc in sccs:
            notnull_incoming = {t: 0 for t in scc}
            nullable_edges = []
            for edge in active_fks:
                c, p, cols, nullable = edge
                if c in scc and p in scc:
                    if not nullable:
                        notnull_incoming[p] += 1
                    else:
                        nullable_edges.append(edge)
            if not nullable_edges:
                continue
            # 按入度降序、表名升序选出需要置空的回指表，并一次性断开该表指向同一父表的可空边。
            nullable_edges.sort(
                key=lambda item: (-notnull_incoming[item[0]], item[0], item[1], item[2])
            )
            chosen_child, chosen_parent, _, _ = nullable_edges[0]
            remaining = []
            for edge in active_fks:
                c, p, cols, nullable = edge
                if c == chosen_child and p == chosen_parent and nullable:
                    cycle_break_cols.setdefault(c, set()).update(cols)
                    progressed = True
                else:
                    remaining.append(edge)
            active_fks = remaining
        if not progressed:
            break

    # Kahn 拓扑排序：子表先于父表删除（边 child -> parent 表示 child 必须先删）。
    dag_children_to_parents: dict[str, set[str]] = {t: set() for t in normal_tables}
    in_degree: dict[str, int] = {t: 0 for t in normal_tables}
    for c, p, _cols, _nullable in active_fks:
        if p not in dag_children_to_parents[c]:
            dag_children_to_parents[c].add(p)
            in_degree[p] += 1

    ready = [t for t, deg in in_degree.items() if deg == 0]
    heapq.heapify(ready)
    delete_order: list[str] = []
    while ready:
        current_table = heapq.heappop(ready)
        delete_order.append(current_table)
        for parent in sorted(dag_children_to_parents[current_table]):
            in_degree[parent] -= 1
            if in_degree[parent] == 0:
                heapq.heappush(ready, parent)

    # 若未来出现不可断开的非空延迟循环，自动归入选择性 TRUNCATE 兜底。
    unresolved = sorted(normal_tables - set(delete_order))
    truncate_tables.update(unresolved)
    sorted_truncate_tables = sorted(truncate_tables)

    stmts: list[sql.Composable] = [
        sql.SQL("DO $ma_l1_cleanup$"),
        sql.SQL("DECLARE"),
        sql.SQL("    _truncate_tables text[] := ARRAY[]::text[];"),
        sql.SQL("    _seq_last bigint;"),
        sql.SQL("    _seq_called boolean;"),
        sql.SQL("BEGIN"),
        sql.SQL("    SET LOCAL synchronous_commit = off;"),
    ]

    # 1) 先归位 model_purpose_controls 的外键指针与变更列，使 model_bindings 可安全 DELETE。
    if "model_purpose_controls" in seed_tables:
        mpc = qtable("model_purpose_controls")
        stmts.extend(
            [
                sql.SQL(
                    "    IF EXISTS (SELECT 1 FROM {t} "
                    "WHERE mode <> 'legacy' OR generation <> 0 OR corpus_revision <> 0 "
                    "OR active_binding_id IS NOT NULL OR updated_by IS NOT NULL LIMIT 1) THEN"
                ).format(t=mpc),
                sql.SQL(
                    "        UPDATE {t} SET mode = 'legacy', generation = 0, "
                    "corpus_revision = 0, active_binding_id = NULL, updated_by = NULL "
                    "WHERE mode <> 'legacy' OR generation <> 0 OR corpus_revision <> 0 "
                    "OR active_binding_id IS NOT NULL OR updated_by IS NOT NULL;"
                ).format(t=mpc),
                sql.SQL("    END IF;"),
            ]
        )

    # 2) 仅当存在非空循环指针时置空跨表外键循环列。
    for tbl in sorted(cycle_break_cols):
        if tbl in truncate_tables:
            continue
        cols = sorted(cycle_break_cols[tbl])
        cond = sql.SQL(" OR ").join(
            sql.SQL("{} IS NOT NULL").format(sql.Identifier(col)) for col in cols
        )
        assigns = sql.SQL(", ").join(
            sql.SQL("{} = NULL").format(sql.Identifier(col)) for col in cols
        )
        qtbl = qtable(tbl)
        stmts.extend(
            [
                sql.SQL("    IF EXISTS (SELECT 1 FROM {t} WHERE {c} LIMIT 1) THEN").format(
                    t=qtbl, c=cond
                ),
                sql.SQL("        UPDATE {t} SET {a} WHERE {c};").format(
                    t=qtbl, a=assigns, c=cond
                ),
                sql.SQL("    END IF;"),
            ]
        )

    # 3) 对含 BEFORE DELETE 触发器的追加表仅在非空时合并为单条选择性 TRUNCATE（绝不禁用触发器）。
    for tbl in sorted_truncate_tables:
        qtbl = qtable(tbl)
        qtbl_text = qtbl.as_string(raw_conn)
        stmts.extend(
            [
                sql.SQL("    IF EXISTS (SELECT 1 FROM {t} LIMIT 1) THEN").format(t=qtbl),
                sql.SQL("        _truncate_tables := array_append(_truncate_tables, {lit});").format(
                    lit=sql.Literal(qtbl_text)
                ),
                sql.SQL("    END IF;"),
            ]
        )
    if sorted_truncate_tables:
        stmts.extend(
            [
                sql.SQL("    IF cardinality(_truncate_tables) > 0 THEN"),
                sql.SQL(
                    "        EXECUTE 'TRUNCATE TABLE ' || array_to_string(_truncate_tables, ', ') "
                    "|| ' RESTART IDENTITY CASCADE';"
                ),
                sql.SQL("    END IF;"),
            ]
        )

    # 4) 按子表先于父表的拓扑顺序，仅对非空业务表执行 DELETE。
    for tbl in delete_order:
        qtbl = qtable(tbl)
        stmts.extend(
            [
                sql.SQL("    IF EXISTS (SELECT 1 FROM {t} LIMIT 1) THEN").format(t=qtbl),
                sql.SQL("        DELETE FROM {t};").format(t=qtbl),
                sql.SQL("    END IF;"),
            ]
        )

    # 5) 清理并补齐 model_purpose_controls 基线（在 model_purpose_operations 清空之后安全删除未知用途）。
    if "model_purpose_controls" in seed_tables:
        mpc = qtable("model_purpose_controls")
        known_array = sql.SQL(", ").join(sql.Literal(p) for p in KNOWN_MODEL_PURPOSES)
        known_values = sql.SQL(", ").join(
            sql.SQL("({}, 'legacy', 0, 0, NULL)").format(sql.Literal(p))
            for p in KNOWN_MODEL_PURPOSES
        )
        stmts.extend(
            [
                sql.SQL(
                    "    IF EXISTS (SELECT 1 FROM {t} WHERE purpose <> ALL(ARRAY[{arr}]) LIMIT 1) THEN"
                ).format(t=mpc, arr=known_array),
                sql.SQL(
                    "        DELETE FROM {t} WHERE purpose <> ALL(ARRAY[{arr}]);"
                ).format(t=mpc, arr=known_array),
                sql.SQL("    END IF;"),
                sql.SQL("    IF (SELECT count(*) FROM {t}) <> {n} THEN").format(
                    t=mpc, n=sql.Literal(len(KNOWN_MODEL_PURPOSES))
                ),
                sql.SQL(
                    "        INSERT INTO {t} (purpose, mode, generation, corpus_revision, active_binding_id) "
                    "VALUES {vals} ON CONFLICT (purpose) DO NOTHING;"
                ).format(t=mpc, vals=known_values),
                sql.SQL("    END IF;"),
            ]
        )

    # 6) process_policies 仅在偏离基线时重写，避免无变更时额外写入。
    if "process_policies" in seed_tables:
        pp = qtable("process_policies")
        policy_values = sql.SQL(", ").join(
            sql.SQL("({role}, {params}::jsonb)").format(
                role=sql.Literal(role),
                params=sql.Literal(
                    json.dumps(
                        {
                            key: value
                            for key, value in parameter_defaults(role).items()
                            if key.endswith("thinking_level")
                        },
                        sort_keys=True,
                    )
                ),
            )
            for role in CHAT_MODEL_ROLES
        )
        baseline_source = sql.Literal("purpose-default:test-migration-baseline")
        expected_count = sql.Literal(len(CHAT_MODEL_ROLES))
        stmts.extend(
            [
                sql.SQL("    IF (SELECT count(*) FROM {t}) <> {n}").format(
                    t=pp, n=expected_count
                ),
                sql.SQL("       OR (SELECT count(DISTINCT purpose) FROM {t}) <> {n}").format(
                    t=pp, n=expected_count
                ),
                sql.SQL(
                    "       OR EXISTS (SELECT 1 FROM {t} p "
                    "WHERE p.created_by IS NOT NULL OR p.version <> 1 "
                    "OR p.initialization_source <> {src} "
                    "OR NOT EXISTS (SELECT 1 FROM (VALUES {vals}) AS b(purpose, parameters) "
                    "WHERE b.purpose = p.purpose AND b.parameters = p.parameters) LIMIT 1)"
                ).format(t=pp, src=baseline_source, vals=policy_values),
                sql.SQL("    THEN"),
                sql.SQL("        DELETE FROM {t};").format(t=pp),
                sql.SQL(
                    "        INSERT INTO {t} (id, purpose, version, parameters, initialization_source) "
                    "SELECT gen_random_uuid(), b.purpose, 1, b.parameters, {src} "
                    "FROM (VALUES {vals}) AS b(purpose, parameters);"
                ).format(t=pp, src=baseline_source, vals=policy_values),
                sql.SQL("    END IF;"),
            ]
        )

    # 7) 全部序列按需复位：回滚事务后的 nextval() 会令 is_called=true，绝不依赖表空判断。
    for seq_name, start_value in sequences:
        qseq = qtable(seq_name)
        qseq_text = qseq.as_string(raw_conn)
        start_lit = sql.Literal(int(start_value))
        stmts.extend(
            [
                sql.SQL(
                    "    SELECT last_value, is_called INTO _seq_last, _seq_called FROM {s};"
                ).format(s=qseq),
                sql.SQL("    IF _seq_called OR _seq_last <> {st} THEN").format(
                    st=start_lit
                ),
                sql.SQL("        PERFORM setval({slit}, {st}, false);").format(
                    slit=sql.Literal(qseq_text), st=start_lit
                ),
                sql.SQL("    END IF;"),
            ]
        )

    stmts.extend([sql.SQL("END"), sql.SQL("$ma_l1_cleanup$;")])
    plan_sql = sql.SQL("\n").join(stmts).as_string(raw_conn)

    meta: dict[str, object] = {
        "trigger_tables": tuple(sorted_truncate_tables),
        "cycle_break_columns": {k: tuple(sorted(v)) for k, v in sorted(cycle_break_cols.items())},
        "delete_order": tuple(delete_order),
        "sequences": tuple((seq, int(start)) for seq, start in sequences),
    }
    return plan_sql, meta


def _truncate_business_tables(slot, *, exclusive=True) -> None:
    global _cleanup_plan_sql, _cleanup_plan_meta
    global _clean_baseline_slot_id, _cleanup_sql_executions, _cleanup_sql_skipped

    _ensure_dirty_tracker_installed()
    can_track = exclusive and hasattr(slot, "info") and isinstance(getattr(slot, "info", None), dict)
    already_clean = can_track and _clean_baseline_slot_id == id(slot) and _cleanup_plan_sql is not None

    with _preserve_clean_baseline_during_guard():
        with _attr("guarded_transaction")(slot, exclusive=exclusive) as connection:
            if already_clean:
                _cleanup_sql_skipped += 1
                return
            _invalidate_clean_baseline()
            if _cleanup_plan_sql is None:
                _cleanup_plan_sql, _cleanup_plan_meta = _build_cleanup_plan(connection)
            connection.exec_driver_sql(_cleanup_plan_sql)
            _cleanup_sql_executions += 1
    if can_track:
        _clean_baseline_slot_id = id(slot)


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
            with _preserve_clean_baseline_during_guard():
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


@pytest.hookimpl(tryfirst=True)
def pytest_collection_modifyitems(config, items):
    """按单一事实源自动为所有收集用例赋予互斥主分层标记（unit / db / offline_e2e / migration）。"""
    from tests.tier_router import classify_test_item

    for item in items:
        existing = {mark.name for mark in item.iter_markers()}
        primary_tier, is_slow = classify_test_item(
            item.path,
            getattr(item, "fixturenames", ()),
            existing,
        )
        if primary_tier not in existing:
            item.add_marker(getattr(pytest.mark, primary_tier))
        if is_slow and "slow" not in existing:
            item.add_marker(pytest.mark.slow)


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_call(item):
    """进入任一用例正文即废止干净基线标记（覆盖直连 asyncpg/psycopg2 等非 SQLAlchemy 路径）。"""
    _invalidate_clean_baseline()


def pytest_sessionfinish(session, exitstatus):
    """会话结束时自动回收本进程按需构建的临时迁移模板库（纯单测不触发重依赖导入）。"""
    _invalidate_clean_baseline()
    mig = sys.modules.get("tests.migration_support")
    if mig is not None and hasattr(mig, "cleanup_ephemeral_migration_templates"):
        mig.cleanup_ephemeral_migration_templates()
