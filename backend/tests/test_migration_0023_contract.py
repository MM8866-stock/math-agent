"""Schema contracts for the 0023 trigram index restoration."""

from functools import partial
from pathlib import Path

from alembic import command
from sqlalchemy import text

from tests.migration_support import temporary_migration_database


BACKEND_ROOT = Path(__file__).resolve().parents[1]
TRGM_INDEXES = ("idx_questions_stem_trgm", "idx_questions_answer_trgm")


_temporary_migration_database = partial(
    temporary_migration_database,
    target_revision=None,
    unavailable_message="PostgreSQL 完全不可连接，跳过 0023 迁移契约测试",
)


def _question_trgm_indexes(connection):
    return {
        row.indexname: row.indexdef
        for row in connection.execute(
            text(
                """
                SELECT indexname, indexdef
                FROM pg_indexes
                WHERE schemaname = 'public'
                  AND tablename = 'questions'
                  AND indexname = ANY(:names)
                """
            ),
            {"names": list(TRGM_INDEXES)},
        )
    }


def test_0023_declares_expected_revision_chain():
    """校验 0023 迁移声明了预期的 revision 链与 trgm 索引定义。"""
    migration = (
        BACKEND_ROOT / "alembic/versions/0023_restore_question_trgm_indexes.py"
    ).read_text()

    assert 'revision: str = "0023_question_trgm"' in migration
    assert 'down_revision: Union[str, None] = "0022_embedding_namespace_compat"' in migration
    assert "gin_trgm_ops" in migration


def test_0023_restores_trgm_indexes_and_downgrade_removes_them():
    """校验 0023 重建 trgm 索引，回退时删除它们。"""
    with _temporary_migration_database("trgm_restore") as (
        alembic_config,
        database_engine,
    ):
        # 钉在 0023 自身而非 head，避免随后续新增迁移改变断言目标。
        command.upgrade(alembic_config, "0023_question_trgm")

        with database_engine.connect() as connection:
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            indexes = _question_trgm_indexes(connection)

        assert revision == "0023_question_trgm"
        assert set(indexes) == set(TRGM_INDEXES)
        for definition in indexes.values():
            assert "USING gin" in definition
            assert "gin_trgm_ops" in definition

        # 幂等：重跑 upgrade 不应因索引已存在而失败。
        command.downgrade(alembic_config, "0022_embedding_namespace_compat")
        command.upgrade(alembic_config, "0023_question_trgm")

        with database_engine.connect() as connection:
            assert set(_question_trgm_indexes(connection)) == set(TRGM_INDEXES)

        command.downgrade(alembic_config, "0022_embedding_namespace_compat")

        with database_engine.connect() as connection:
            assert _question_trgm_indexes(connection) == {}


def test_0023_ilike_search_can_use_trgm_index():
    """校验 ILIKE 查询能命中重建的 trgm 索引。"""
    with _temporary_migration_database("trgm_plan") as (
        alembic_config,
        database_engine,
    ):
        command.upgrade(alembic_config, "head")

        with database_engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO questions (
                        id, question_type, stem_text, content_fingerprint
                    )
                    SELECT
                        gen_random_uuid(),
                        'subjective',
                        '已知函数样本 ' || value || ' 求最值',
                        lpad(value::text, 64, '0')
                    FROM generate_series(1, 200) AS value
                    """
                )
            )
            connection.execute(text("ANALYZE questions"))
            # 小表上优化器天然偏向顺扫；关闭 seqscan 只为验证索引可用。
            connection.execute(text("SET LOCAL enable_seqscan = off"))
            plan_rows = connection.execute(
                text(
                    """
                    EXPLAIN
                    SELECT id FROM questions
                    WHERE stem_text ILIKE '%函数样本 7%' ESCAPE '\\'
                    """
                )
            ).scalars().all()

        plan = "\n".join(plan_rows)
        assert "idx_questions_stem_trgm" in plan
