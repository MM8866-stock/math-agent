from alembic import command
from sqlalchemy import inspect

from tests.migration_support import temporary_migration_database


def test_rank_tables_round_trip():
    previous = "0095_paper_source_raw"
    tables = {
        "english_family_counts",
        "english_collocation_counts",
        "english_rank_snapshot",
    }
    with temporary_migration_database(
        "english_rank_0096",
        target_revision=previous,
        unavailable_message="PostgreSQL 不可连接",
    ) as (config, engine):
        command.upgrade(config, "0096_english_rank_counts")
        assert tables <= set(inspect(engine).get_table_names())
        command.downgrade(config, previous)
        assert not tables.intersection(inspect(engine).get_table_names())
