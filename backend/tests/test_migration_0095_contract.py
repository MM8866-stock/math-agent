"""组卷网原始分类列仅扩展结构，升级和降级都保留既有试卷及规范值。"""

from uuid import uuid4

from alembic import command
from sqlalchemy import inspect, text

from tests.migration_support import temporary_migration_database


def test_paper_source_raw_migration_preserves_existing_papers():
    parent = "0094_english_lookup_indexes"
    expected = {
        "source_raw_grade": 64,
        "source_raw_exam_type": 128,
        "source_raw_province": 128,
        "source_info_date": 32,
    }
    with temporary_migration_database("zjw_raw", target_revision=parent) as (cfg, engine):
        with engine.begin() as conn:
            conn.execute(text(
                "INSERT INTO papers (id, paper_title, source_provider, grade, exam_type) "
                "VALUES (:id, '高一模拟试卷', 'zjw', '高二', '期末')"
            ), {"id": uuid4()})
            before = conn.execute(text("SELECT * FROM papers")).mappings().one()
        command.upgrade(cfg, "0095_paper_source_raw")
        columns = {c["name"]: c for c in inspect(engine).get_columns("papers")}
        added = set(columns) - before.keys()
        assert added == expected.keys() | {"source_raw_captured_at"}
        assert all(columns[k]["nullable"] and columns[k]["default"] is None for k in added)
        assert columns["source_raw_captured_at"]["type"].timezone
        assert {k: columns[k]["type"].length for k in expected} == expected
        with engine.connect() as conn:
            after = conn.execute(text("SELECT * FROM papers")).mappings().one()
            assert dict(after) == {**before, **dict.fromkeys(added)}
        command.downgrade(cfg, parent)
        with engine.connect() as conn:
            assert conn.execute(text("SELECT * FROM papers")).mappings().one() == before
