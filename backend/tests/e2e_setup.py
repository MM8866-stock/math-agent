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
    ):
        raise RuntimeError(
            f"{variable} must target the local {E2E_DATABASE_NAME} database"
        )
    return url


def _require_testing_environment() -> tuple[URL, URL]:
    """Refuse destructive setup unless all runtime guards are enabled."""

    if os.environ.get("ENV", "").strip().lower() != "testing":
        raise RuntimeError("Browser E2E database setup requires ENV=testing")
    if os.environ.get("AUTH_BYPASS_FOR_TEST") != "1":
        raise RuntimeError(
            "Browser E2E database setup requires AUTH_BYPASS_FOR_TEST=1"
        )
    return (
        _require_e2e_database_url("DATABASE_URL_ASYNC"),
        _require_e2e_database_url("DATABASE_URL_SYNC"),
    )


def _ensure_e2e_database_exists(admin_url: URL) -> None:
    """Create the fixed E2E database if it does not already exist."""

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


def _paper_composer_enabled() -> bool:
    """组卷 E2E 的显式开关：只有 E2E_PAPER_COMPOSER=1 时才追加种子。"""

    return os.environ.get("E2E_PAPER_COMPOSER", "").strip() == "1"


def _difficulty_reference_enabled() -> bool:
    """参考批次 E2E 的显式开关：只有 E2E_DIFFICULTY_REFERENCE=1 时才追加种子。"""

    return os.environ.get("E2E_DIFFICULTY_REFERENCE", "").strip() == "1"


def _require_reference_preflight(sync_url: URL) -> None:
    """参考批次种子在任何建库/清 schema 前完成环境、路径与互斥校验。"""

    if not _difficulty_reference_enabled():
        return
    if _metadata_analysis_enabled() or _paper_composer_enabled():
        raise RuntimeError(
            "E2E_DIFFICULTY_REFERENCE cannot be combined with metadata or "
            "paper composer E2E seeds in one schema rebuild"
        )
    from app.config import settings
    from tests.difficulty_reference_e2e_seed import require_seed_environment

    engine = create_engine(sync_url, poolclass=NullPool)
    try:
        require_seed_environment(engine, settings.STORAGE_ROOT)
    finally:
        engine.dispose()


def _seed_difficulty_reference(sync_url: URL, storage_root: Path) -> None:
    """用独立引擎写入参考候选种子；失败时只释放引擎，不改其他种子。"""

    from tests.difficulty_reference_e2e_seed import seed_difficulty_reference_e2e

    engine = create_engine(sync_url, poolclass=NullPool)
    try:
        result = seed_difficulty_reference_e2e(engine, storage_root)
    finally:
        engine.dispose()
    print(
        "Difficulty reference E2E seed ready: "
        f"{result['pool_mode']} pool, "
        f"{result['hs_required_candidates']} required / "
        f"{result['selective_candidates']} selective candidates."
    )


def main() -> None:
    """Recreate the dedicated browser E2E schema without touching app data."""

    _async_url, sync_url = _require_testing_environment()
    _require_reference_preflight(sync_url)
    _ensure_e2e_database_exists(sync_url.set(database="postgres"))
    _reset_e2e_schema(sync_url)
    _upgrade_e2e_database(sync_url)
    if _metadata_analysis_enabled():
        _seed_metadata_analysis(sync_url)
    if _paper_composer_enabled():
        from app.config import settings
        from tests.paper_composer_e2e_seed import seed_paper_composer_e2e

        seed_paper_composer_e2e(sync_url, storage_root=settings.STORAGE_ROOT)
        print("Isolated paper composer E2E seed is ready.")
    if _difficulty_reference_enabled():
        from app.config import settings

        _seed_difficulty_reference(sync_url, settings.STORAGE_ROOT)
    # Never log connection strings: they may include a local test password.
    print("Isolated questionbank_e2e schema is ready.")


if __name__ == "__main__":
    main()
