from alembic import command
from sqlalchemy import inspect

from tests.migration_support import temporary_migration_database


def test_lexicon_override_tables_round_trip():
    previous = "0100_english_manual_grade"
    target = "0101_english_lexicon_overrides"
    with temporary_migration_database(
        "english_lexicon_0101",
        target_revision=previous,
        unavailable_message="PostgreSQL 不可连接",
    ) as (config, engine):
        command.upgrade(config, target)
        inspector = inspect(engine)
        tables = set(inspector.get_table_names())
        assert {"english_curriculum_overrides", "english_family_overrides"} <= tables
        assert {
            col["name"] for col in inspector.get_columns("english_curriculum_overrides")
        } == {"lemma", "curriculum_level", "updated_by", "updated_at"}
        assert {
            col["name"] for col in inspector.get_columns("english_family_overrides")
        } == {"lemma", "headword", "updated_by", "updated_at"}
        command.downgrade(config, previous)
        tables_after = set(inspect(engine).get_table_names())
        assert not {"english_curriculum_overrides", "english_family_overrides"} & tables_after
