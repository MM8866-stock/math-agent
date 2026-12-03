"""Initialize one fresh, live-owned browser E2E database; never reset an old one."""

import asyncio
import json
import os
import secrets
import stat
import sys
import uuid
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError
from sqlalchemy.pool import NullPool

# Import only the capability gate, not application settings, before authorization.
_CONTROL_ROOT = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(_CONTROL_ROOT))
from e2e_backend import require_setup_context as require_controlled_runtime  # noqa: E402

BACKEND_ROOT = Path(__file__).resolve().parents[1]
E2E_DATABASE_NAME = "questionbank_e2e"
AUTH_ACCOUNTS_FILE_NAME = "browser-auth-accounts.json"

if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))


def _require_e2e_database_url(variable: str) -> URL:
    """A URL is an exact live-grant selector, never evidence of ownership."""
    grant = require_controlled_runtime()
    expected = {"DATABASE_URL_ASYNC": grant["database_async"],
                "DATABASE_URL_SYNC": grant["database_sync"]}
    if variable not in expected or os.environ.get(variable) != expected[variable]:
        raise RuntimeError("E2E DB settings differ from the exact private grant")
    try:
        url = make_url(expected[variable])
    except ArgumentError:
        raise RuntimeError("E2E DB setting is not a valid PostgreSQL URL") from None
    if (url.host != "127.0.0.1" or type(url.port) is not int
            or not 1024 <= url.port <= 65535 or url.database != E2E_DATABASE_NAME
            or url.username != "e2e_user" or url.query
            or url.drivername != {"DATABASE_URL_ASYNC": "postgresql+asyncpg",
                                  "DATABASE_URL_SYNC": "postgresql+psycopg2"}[variable]):
        raise RuntimeError("E2E DB setting is not the exact owned database target")
    return url


def _require_testing_environment() -> tuple[URL, URL]:
    grant = require_controlled_runtime()
    if (os.environ.get("ENV") != "testing" or os.environ.get("E2E_ALLOW_RESET") != "1"
            or grant["metadata"] or os.environ.get("E2E_METADATA_ANALYSIS") != "0"):
        raise RuntimeError("E2E setup requires testing, explicit reset authorization, and metadata disabled")
    return (_require_e2e_database_url("DATABASE_URL_ASYNC"),
            _require_e2e_database_url("DATABASE_URL_SYNC"))


def _require_fresh_e2e_database(database_url: URL) -> None:
    """Only inspect; never CREATE DATABASE, DROP, truncate, or repair an old schema.

    The bootstrap's do_connect verifies final driver parameters and the independent
    server nonce/address/database/user BEFORE SQLAlchemy initialization and these
    catalog reads. This read transaction ends before Alembic owns its transaction.
    """
    if database_url != _require_e2e_database_url("DATABASE_URL_SYNC"):
        raise RuntimeError("Refusing an ungranted E2E initialization target")
    engine = create_engine(database_url, poolclass=NullPool, hide_parameters=True)
    try:
        with engine.connect() as connection:
            fresh = connection.execute(text("""
                SELECT
                  (SELECT pg_get_userbyid(datdba) = current_user
                   FROM pg_database WHERE datname = current_database())
                  AND EXISTS (SELECT 1 FROM pg_namespace WHERE nspname = 'public')
                  AND NOT EXISTS (
                    SELECT 1 FROM pg_namespace
                    WHERE nspname NOT IN ('pg_catalog', 'pg_toast', 'information_schema')
                      AND nspname <> 'public')
                  AND NOT EXISTS (
                    SELECT 1 FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
                    WHERE n.nspname NOT IN ('pg_catalog', 'pg_toast', 'information_schema'))
                  AND NOT EXISTS (
                    SELECT 1 FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace
                    WHERE n.nspname NOT IN ('pg_catalog', 'pg_toast', 'information_schema'))
                  AND NOT EXISTS (
                    SELECT 1 FROM pg_type t JOIN pg_namespace n ON n.oid = t.typnamespace
                    WHERE n.nspname NOT IN ('pg_catalog', 'pg_toast', 'information_schema'))
                  AND NOT EXISTS (
                     SELECT 1 FROM pg_depend d JOIN pg_namespace n
                       ON d.refclassid = 'pg_namespace'::regclass AND d.refobjid = n.oid
                     WHERE n.nspname NOT IN ('pg_catalog', 'pg_toast', 'information_schema'))
                   AND NOT EXISTS (SELECT 1 FROM pg_extension WHERE extname <> 'plpgsql')
                   AND NOT EXISTS (SELECT 1 FROM pg_foreign_server)
                   AND NOT EXISTS (SELECT 1 FROM pg_event_trigger)
                   AND NOT EXISTS (SELECT 1 FROM pg_publication)
                   AND NOT EXISTS (SELECT 1 FROM pg_subscription)
                   AND NOT EXISTS (SELECT 1 FROM pg_default_acl)
                   AND NOT EXISTS (SELECT 1 FROM pg_largeobject_metadata)
            """)).scalar_one()
            if fresh is not True:
                raise RuntimeError("E2E initialization requires a fresh owned database; no reset is permitted")
            require_controlled_runtime()
    finally:
        engine.dispose()


def _upgrade_e2e_database(database_url: URL) -> None:
    _require_fresh_e2e_database(database_url)
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(BACKEND_ROOT / "alembic").replace("%", "%%"))
    config.set_main_option("prepend_sys_path", str(BACKEND_ROOT).replace("%", "%%"))
    config.set_main_option("sqlalchemy.url", database_url.render_as_string(hide_password=False).replace("%", "%%"))
    require_controlled_runtime()
    # No externally supplied connection or transaction: migration 0035 uses its
    # own autocommit_block, and must not inherit our identity/catalog transaction.
    command.upgrade(config, "head")


async def _create_auth_accounts(database_url: URL, run_id: str) -> dict:
    grant = require_controlled_runtime()
    if (database_url != _require_e2e_database_url("DATABASE_URL_ASYNC")
            or run_id != grant["run_id"]):
        raise RuntimeError("Refusing an ungranted auth fixture target")
    from sqlalchemy.ext.asyncio import AsyncSession, create_async_engine
    from app.auth.identity import UserRole
    from app.auth.store import create_user
    engine = create_async_engine(database_url, poolclass=NullPool, hide_parameters=True)
    accounts = {}
    try:
        async with AsyncSession(engine, expire_on_commit=False) as session:
            for role in (UserRole.admin, UserRole.user):
                require_controlled_runtime()
                username = "e2e_" + role.value + "_" + run_id
                display_name = "E2E " + role.value
                password = secrets.token_urlsafe(32)
                user_id = await create_user(session, username, display_name, role, password)
                if not isinstance(user_id, uuid.UUID):
                    raise RuntimeError("E2E auth fixture insertion was not fresh")
                accounts[role.value] = dict(id=str(user_id), username=username,
                    display_name=display_name, role=role.value, password=password)
            if grant.get("fake_cases") in ("import_pipeline", "import_worker_takeover"):
                from app.auth.identity import Identity
                from e2e_import_seed import seed_import_configuration
                await seed_import_configuration(session, actor=Identity(
                    user_id=uuid.UUID(accounts[UserRole.admin.value]["id"]), role=UserRole.admin,
                ))
            require_controlled_runtime()
            await session.commit()
        return {"protocol": 1, "run_id": run_id, "accounts": accounts}
    finally:
        await engine.dispose()


def _seed_auth_accounts(database_url: URL) -> None:
    grant = require_controlled_runtime()
    if database_url != _require_e2e_database_url("DATABASE_URL_ASYNC"):
        raise RuntimeError("Refusing an ungranted auth fixture target")
    from e2e_control import _owned_directory
    storage = Path(grant["storage"])
    _owned_directory(storage)
    # Reserve before database writes. Existing/symlink output is a failed round,
    # never overwrite or unlink it. Partial failure likewise retains evidence.
    fd = os.open(storage / AUTH_ACCOUNTS_FILE_NAME,
                 os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        info = os.fstat(stream.fileno())
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            raise RuntimeError("E2E auth fixture output is not a private exclusive file")
        payload = asyncio.run(_create_auth_accounts(database_url, grant["run_id"]))
        require_controlled_runtime()
        json.dump(payload, stream, ensure_ascii=False)
        stream.flush()
        os.fsync(stream.fileno())


def main() -> None:
    async_url, sync_url = _require_testing_environment()
    _upgrade_e2e_database(sync_url)
    _seed_auth_accounts(async_url)
    # Supply only input, after the account/config transaction has returned. A
    # source failure prevents setup readiness; it does not undo that transaction.
    if require_controlled_runtime().get("fake_cases") in ("import_pipeline", "import_worker_takeover"):
        from e2e_import_source import write_import_source
        write_import_source()
    # No URL, credentials, private capability, or account fields enter the log.
    print("Owned browser E2E database initialization returned.")


if __name__ == "__main__":
    main()
