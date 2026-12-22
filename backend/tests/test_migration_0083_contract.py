"""在独立迁移库验证题图凭证表可逆。"""

from alembic import command
from sqlalchemy import inspect

from tests.migration_support import temporary_migration_database


def test_0083_upgrade_downgrade():
    parent = "0082_import_semantic_bucket"
    table = "reviewed_figure_pair_proofs"
    with temporary_migration_database("proofs", target_revision=parent) as (cfg, engine):
        assert not inspect(engine).has_table(table)
        command.upgrade(cfg, "0083_reviewed_figure_pair_proofs")
        schema = inspect(engine)
        assert {fk["constrained_columns"][0]: fk["options"]["ondelete"]
                for fk in schema.get_foreign_keys(table)} == {
            "short_question_id": "CASCADE", "long_question_id": "CASCADE",
        }
        assert [u["column_names"] for u in schema.get_unique_constraints(table)] == [["digest"]]
        assert len(schema.get_check_constraints(table)) == 3
        command.downgrade(cfg, parent)
        assert not inspect(engine).has_table(table)
