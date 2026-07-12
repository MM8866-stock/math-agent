from pathlib import Path


def test_0018_declares_one_way_shared_bank_cutover():
    migration = Path(
        "alembic/versions/0018_shared_question_bank_foundation.py"
    ).read_text()

    assert 'revision = "0018_shared_bank_foundation"' in migration
    assert 'down_revision = "0017_fix_zjw_render_hash"' in migration
    assert "CREATE EXTENSION IF NOT EXISTS vector" in migration
    assert 'op.drop_table("processing_tasks")' in migration
    assert 'op.create_table("papers"' in migration
    papers_definition = migration.split('op.create_table("papers"', 1)[1].split(
        ")", 1
    )[0]
    assert "tenant_id" not in papers_definition
