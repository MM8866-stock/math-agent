from alembic import command
from sqlalchemy import inspect

from tests.migration_support import temporary_migration_database


def test_manual_grade_columns_round_trip():
    previous = "0099_learning_archive_handout"
    target = "0100_english_manual_grade"
    with temporary_migration_database(
        "english_grade_0100",
        target_revision=previous,
        unavailable_message="PostgreSQL 不可连接",
    ) as (config, engine):
        command.upgrade(config, target)
        columns = {col["name"] for col in inspect(engine).get_columns("english_collocation_grades")}
        assert {"source", "updated_by"} <= columns
        command.downgrade(config, previous)
        columns_after = {col["name"] for col in inspect(engine).get_columns("english_collocation_grades")}
        assert not {"source", "updated_by"} & columns_after
