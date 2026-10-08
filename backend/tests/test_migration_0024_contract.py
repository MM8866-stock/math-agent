"""Schema contracts for the 0024 stale-candidate partial index."""

from functools import partial
from pathlib import Path

from alembic import command
from sqlalchemy import text

from tests.migration_support import temporary_migration_database


BACKEND_ROOT = Path(__file__).resolve().parents[1]
INDEX_NAME = "idx_question_candidates_embedding_stale"


_temporary_migration_database = partial(
    temporary_migration_database,
    target_revision=None,
    unavailable_message="PostgreSQL 完全不可连接，跳过 0024 迁移契约测试",
)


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
        # 钉在 0024 自身而非 head：本测试验证 0024 建立的索引，
        # 不应随后续新增迁移改变升级目标。
        command.upgrade(alembic_config, "0024_candidate_stale_idx")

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
