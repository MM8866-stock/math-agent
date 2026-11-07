"""模块职责：后端自动化测试（backend/tests/e2e_setup.py）。"""

import os
import sys
from pathlib import Path

from alembic import command
from alembic.config import Config
from psycopg2 import errors
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError, ProgrammingError
from sqlalchemy.pool import NullPool

# Load the context gate without importing application settings. Every mutating
# helper below requires the single claimed setup process before creating engines.
_CONTROL_ROOT = Path(__file__).resolve().parents[2] / "scripts"
sys.path.insert(0, str(_CONTROL_ROOT))
from e2e_backend import require_setup_context as require_controlled_runtime  # noqa: E402

BACKEND_ROOT = Path(__file__).resolve().parents[1]
E2E_DATABASE_NAME = "questionbank_e2e"
_LOCAL_DATABASE_HOSTS = {"localhost", "127.0.0.1", "::1"}

if str(BACKEND_ROOT) not in sys.path:
    sys.path.insert(0, str(BACKEND_ROOT))



def _require_e2e_database_url(variable: str) -> URL:
    """Read one explicitly configured, local-only E2E database URL."""

    value = os.environ.get(variable, "").strip()
    if not value:
        raise RuntimeError(f"{variable} must be configured for browser E2E tests")
    try:
        url = make_url(value)
    except ArgumentError as exc:
        raise RuntimeError(f"{variable} must be a valid PostgreSQL URL") from exc

    if (
        url.get_backend_name() != "postgresql"
        or url.host not in _LOCAL_DATABASE_HOSTS
        or url.database != E2E_DATABASE_NAME
        or url.query
        or url.drivername not in {"postgresql+asyncpg", "postgresql+psycopg2"}
    ):
        raise RuntimeError(
            f"{variable} must target the local {E2E_DATABASE_NAME} database"
        )
    return url


def _require_testing_environment() -> tuple[URL, URL]:
    """Refuse destructive setup unless all runtime guards are enabled."""

    require_controlled_runtime()
    if os.environ.get("ENV", "").strip().lower() != "testing":
        raise RuntimeError("Browser E2E database setup requires ENV=testing")
    if os.environ.get("E2E_ALLOW_RESET") != "1":
        raise RuntimeError("Browser E2E database setup requires explicit E2E_ALLOW_RESET=1")
    grant = require_controlled_runtime()
    if (os.environ.get("DATABASE_URL_ASYNC") != grant["database_async"]
            or os.environ.get("DATABASE_URL_SYNC") != grant["database_sync"]):
        raise RuntimeError("E2E DB settings differ from supervisor grant")
    return (
        _require_e2e_database_url("DATABASE_URL_ASYNC"),
        _require_e2e_database_url("DATABASE_URL_SYNC"),
    )


def _ensure_e2e_database_exists(admin_url: URL) -> None:
    """Create the fixed E2E database if it does not already exist."""

    grant = require_controlled_runtime()
    expected = make_url(grant["database_sync"]).set(database="postgres")
    if admin_url != expected or admin_url.query:
        raise RuntimeError("Refusing ungranted E2E admin target")
    admin_engine = create_engine(
        admin_url,
        isolation_level="AUTOCOMMIT",
        poolclass=NullPool,
    )
    try:
        with admin_engine.connect() as connection:
            try:
                connection.execute(text(f'CREATE DATABASE "{E2E_DATABASE_NAME}"'))
            except ProgrammingError as exc:
                if not isinstance(exc.orig, errors.DuplicateDatabase):
                    raise
    finally:
        admin_engine.dispose()


def _reset_e2e_schema(database_url: URL) -> None:
    """Reset only the schema after verifying the exact connected database."""

    grant = require_controlled_runtime()
    if database_url != make_url(grant["database_sync"]) or database_url.query:
        raise RuntimeError("Refusing ungranted E2E reset target")
    database_engine = create_engine(database_url, poolclass=NullPool)
    try:
        with database_engine.begin() as connection:
            connected_database = connection.execute(
                text("SELECT current_database()")
            ).scalar_one()
            if connected_database != E2E_DATABASE_NAME:
                raise RuntimeError(
                    "Refusing to reset a database other than questionbank_e2e"
                )
            connection.execute(text("DROP SCHEMA public CASCADE"))
            connection.execute(text("CREATE SCHEMA public"))
    finally:
        database_engine.dispose()


def _upgrade_e2e_database(database_url: URL) -> None:
    """Build the empty E2E schema through the project migrations."""

    grant = require_controlled_runtime()
    if database_url != make_url(grant["database_sync"]) or database_url.query:
        raise RuntimeError("Refusing ungranted E2E migration target")
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option(
        "sqlalchemy.url",
        database_url.render_as_string(hide_password=False).replace("%", "%%"),
    )
    command.upgrade(config, "head")


def _metadata_analysis_enabled() -> bool:
    """元数据 E2E 链路的显式开关：只有 E2E_METADATA_ANALYSIS=1 时才追加种子。"""

    return os.environ.get("E2E_METADATA_ANALYSIS", "").strip() == "1"


def _seed_metadata_analysis(sync_url: URL) -> None:
    """目录发布、假模型绑定与题目种子；只在开关开启且库为 questionbank_e2e 时执行。"""

    from tests.metadata_e2e_seed import seed_metadata_e2e

    seed = seed_metadata_e2e(sync_url)
    print(f"Metadata analysis E2E seed ready for question {seed['question_id']}.")


def main() -> None:
    """Recreate the dedicated browser E2E schema without touching app data."""

    _async_url, sync_url = _require_testing_environment()
    _ensure_e2e_database_exists(sync_url.set(database="postgres"))
    _reset_e2e_schema(sync_url)
    _upgrade_e2e_database(sync_url)
    if _metadata_analysis_enabled():
        _seed_metadata_analysis(sync_url)
    # Never log connection strings: they may include a local test password.
    print("Isolated questionbank_e2e schema is ready.")


if __name__ == "__main__":
    main()
