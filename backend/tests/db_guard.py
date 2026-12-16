"""独占既有 questionbank_test 槽；不负责创建、提升权限或清退其他会话。"""

from contextlib import contextmanager
from ipaddress import ip_address
import os
import socket
import time
from uuid import uuid4

from sqlalchemy import event, text
from sqlalchemy.engine import Connection, Engine, URL, make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.pool import NullPool


class SlotError(RuntimeError):
    """错误只含固定分类，不携带连接串或原始驱动异常。"""


def validate_test_target(sync_url: URL, async_url: URL, *, user: str) -> None:
    """拒绝多目标或能重写连接身份的参数；不按后缀放宽库名。"""
    from app._isolated_settings import current

    # 连接串之外的路由/会话覆盖不能合法改变测试库身份，管理端建库前即拒绝。
    if any(os.getenv(k) for k in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PGOPTIONS")):
        raise SlotError("TEST_SLOT_INVALID_TARGET")
    frozen = current()
    if frozen is None:
        if sync_url.host not in {"localhost", "127.0.0.1", "::1"}:
            raise SlotError("TEST_SLOT_INVALID_TARGET")
    elif (
        user != frozen["POSTGRES_USER"]
        or sync_url != make_url(frozen["DATABASE_URL_SYNC"]).set(database="questionbank_test")
        or async_url != make_url(frozen["DATABASE_URL_ASYNC"]).set(database="questionbank_test")
    ):
        raise SlotError("TEST_SLOT_INVALID_TARGET")
    for url, drivers in (
        (sync_url, ("postgresql+psycopg2", "postgresql")),
        (async_url, ("postgresql+asyncpg",)),
    ):
        if (
            url.drivername not in drivers or not url.host or "," in url.host
            or not user or url.username != user or url.database != "questionbank_test"
            or (url.host, url.port or 5432) != (sync_url.host, sync_url.port or 5432)
            or (url.port is not None and not 1 <= url.port <= 65535)
            or (url.port is None and os.getenv("PGPORT", "5432") != "5432")
            or url.query
        ):
            raise SlotError("TEST_SLOT_INVALID_TARGET")


def verify_local_endpoint(connection: Connection):
    """在管理端 DDL 或申请槽之前验证实际 TCP 对端，拒绝意外 localhost 解析。"""
    from app._isolated_settings import current

    if current() is not None:
        return  # 受管环境使用已冻结的精确目标，而不是宿主机端口。
    try:
        descriptor = connection.connection.driver_connection.fileno()
        with socket.socket(fileno=os.dup(descriptor)) as peer:
            host, port, *_ = peer.getpeername()
        if ip_address(host).is_loopback and port == (connection.engine.url.port or 5432):
            return
    except (OSError, TypeError, ValueError, AttributeError):
        raise SlotError("TEST_SLOT_UNVERIFIED_ENDPOINT") from None
    raise SlotError("TEST_SLOT_UNVERIFIED_ENDPOINT")


# 随机会话标签 + 锁持有 PID 让异步连接从服务端见证同一个真实集群；
# 不要求受限账号读 pg_control_system()，也不把 NAT 外部端口当成服务端端口。
_WITNESS = text("""
    SELECT current_database() = 'questionbank_test'
       AND current_user = :expected AND session_user = :expected
       AND EXISTS (
           SELECT 1 FROM pg_catalog.pg_locks l
           JOIN pg_catalog.pg_stat_activity a ON a.pid = l.pid
           WHERE l.locktype = 'advisory' AND l.granted AND l.mode = 'ExclusiveLock'
             AND l.classid = 1296127048 AND l.objid = 1 AND l.objsubid = 2
             AND l.database = a.datid AND a.datname = current_database()
             AND a.pid = :owner AND a.application_name = :tag AND a.usename = :expected
       )
""")
_BUSY = text("""
    SELECT EXISTS (
        SELECT FROM pg_catalog.pg_stat_activity
        WHERE datname = current_database() AND pid <> pg_backend_pid()
          AND (backend_type = 'client backend' OR backend_type IS NULL)
    )
""")


def _verify(connection, marker):
    if not connection.scalar(_WITNESS, marker):
        raise SlotError("TEST_SLOT_LOST_OR_MISMATCHED")


_EXCLUSIVE_DRAIN_SECONDS = 1.5


def _exclusive_only(connection, *, wait_seconds: float = _EXCLUSIVE_DRAIN_SECONDS):
    if not connection.scalar(_BUSY):
        return
    if wait_seconds > 0:
        # 刚关闭的 NullPool/Alembic 连接在 Linux 高并发下可能尚未完成后端 proc_exit；
        # 仅在命中忙碌时短暂轮询并刷新本事务 stats 快照，避免误报同时仍拦截真实泄漏/并发占用。
        deadline = time.monotonic() + wait_seconds
        delay = 0.01
        while time.monotonic() < deadline:
            time.sleep(delay)
            connection.execute(text("SELECT pg_stat_clear_snapshot()"))
            if not connection.scalar(_BUSY):
                return
            delay = min(delay * 2, 0.05)
    raise SlotError("TEST_SLOT_BUSY")


@contextmanager
def exclusive_test_slot(engine: Engine):
    """专用 NullPool 物理连接关闭即解锁，即使初始化、测试或退出重置失败。"""
    if not isinstance(engine.pool, NullPool) or engine.url.database != "questionbank_test":
        raise SlotError("TEST_SLOT_INVALID_ENGINE")
    admitted = False
    try:
        with engine.connect() as connection:
            verify_local_endpoint(connection)
            with connection.begin():
                if not connection.scalar(text("SELECT pg_try_advisory_lock(1296127048, 1)")):
                    raise SlotError("TEST_SLOT_BUSY")
                tag = "ma_test_" + uuid4().hex
                connection.execute(text("SELECT set_config('application_name', :tag, false)"), {"tag": tag})
                marker = {
                    "owner": connection.scalar(text("SELECT pg_backend_pid()")),
                    "tag": tag,
                    "expected": engine.url.username,
                }
            with connection.begin():
                _verify(connection, marker)
                _exclusive_only(connection)
            connection.info["test_slot"] = marker
            admitted = True
            yield connection
    except SQLAlchemyError as exc:
        if not admitted or getattr(exc, "connection_invalidated", False):
            raise SlotError("TEST_SLOT_DISCONNECTED") from None
        raise


async def verify_async_target(engine, slot: Connection) -> None:
    import asyncpg

    try:
        async with engine.connect() as probe, probe.begin():
            await probe.execute(text("SET TRANSACTION READ ONLY"))
            await probe.run_sync(_verify, slot.info["test_slot"])
    except (asyncpg.PostgresError, SQLAlchemyError, OSError) as exc:
        raise SlotError(f"TEST_SLOT_ASYNC_PROBE_FAILED: {type(exc).__name__}") from None


@contextmanager
def migration_guard(slot: Connection):
    """Alembic 自建连接，第一条迁移 SQL 之前必须在该连接见证锁。"""
    if slot.closed or slot.invalidated:
        raise SlotError("TEST_SLOT_INVALID_CONNECTION")
    marker = dict(slot.info["test_slot"])

    def check(connection):
        # 此刻 Alembic 尚未进入 with；拒绝时必须在回调内归还签出的物理连接。
        try:
            with connection.begin():
                _verify(connection, marker)
        except BaseException:
            connection.close()
            raise

    event.listen(Engine, "engine_connect", check)
    try:
        yield
    finally:
        event.remove(Engine, "engine_connect", check)


@contextmanager
def guarded_transaction(slot: Connection, *, exclusive=False):
    """重置和清表本身使用锁连接，失锁后不能在重连得到的新会话继续执行。"""
    if slot.closed or slot.invalidated or slot.in_transaction():
        raise SlotError("TEST_SLOT_INVALID_CONNECTION")
    with slot.begin():
        _verify(slot, slot.info["test_slot"])
        if exclusive:
            _exclusive_only(slot)
            slot.execute(text("SET LOCAL lock_timeout = '2s'"))
        yield slot
