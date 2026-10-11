"""0041 图像选项标签迁移契约；只在独占 questionbank_test 演练。"""

from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.models import ProcessingArtifact
from tests.mineru_region_fixtures import seed_region_job
from tests.test_mineru_reuse_integration import sessions  # noqa: F401 — pytest fixture

BACKEND_ROOT = Path(__file__).resolve().parents[1]
REVISION = "0041_figure_option_label"
PARENT = "0040_process_policies"


def _option_label_constraints(connection):
    return connection.execute(text("""
        SELECT conname FROM pg_constraint
        WHERE conrelid = 'question_figure_references'::regclass
          AND contype = 'c'
          AND conname LIKE 'ck_question_figure_references_option_label%'
        ORDER BY conname
    """)).scalars().all()


def _column_exists(connection):
    return connection.execute(text("""
        SELECT is_nullable FROM information_schema.columns
        WHERE table_schema = 'public'
          AND table_name = 'question_figure_references'
          AND column_name = 'option_label'
    """)).scalar()


def test_0041_declares_expected_revision_chain():
    migration = (BACKEND_ROOT / "alembic/versions/0041_question_figure_option_label.py").read_text()
    assert f'revision = "{REVISION}"' in migration
    assert len(REVISION) <= 32
    assert f'down_revision = "{PARENT}"' in migration
    assert "'A','B','C','D','E','F','G','H'" in migration
    assert "option_label IS NULL OR (role IS NOT NULL AND role = 'stem')" in migration
    assert "UPDATE" not in migration


def test_0041_upgrade_downgrade_rehearsal_keeps_old_rows_unbackfilled(sessions, tmp_path):
    with sessions() as session:
        seeded = seed_region_job(session, tmp_path / "storage")
        artifact_id = session.scalar(select(ProcessingArtifact.id).where(
            ProcessingArtifact.import_job_id == seeded["job_id"]
        ))
        database_engine = session.get_bind()
    assert database_engine.url.database == "questionbank_test"
    config = Config(str(BACKEND_ROOT / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_engine.url.render_as_string(hide_password=False))
    command.downgrade(config, PARENT)
    try:
        with database_engine.begin() as connection:
            connection.execute(text("""
                INSERT INTO question_figure_references
                    (question_id, position, artifact_id, path, role)
                VALUES (:question, 0, :artifact, 'legacy.png', NULL)
            """), {"question": seeded["old_question_ids"][0], "artifact": artifact_id})
        command.upgrade(config, REVISION)
        with database_engine.begin() as connection:
            assert _column_exists(connection) == "YES"
            assert set(_option_label_constraints(connection)) == {
                "ck_question_figure_references_option_label",
                "ck_question_figure_references_option_label_stem",
            }
            assert connection.execute(text("SELECT option_label, role FROM question_figure_references")).one() == (None, None)
            for label, role in [("I", "stem"), ("A", "solution"), ("A", None)]:
                with pytest.raises(IntegrityError):
                    with connection.begin_nested():
                        connection.execute(text("UPDATE question_figure_references SET option_label=:label, role=:role"), {"label": label, "role": role})
            connection.execute(text("UPDATE question_figure_references SET option_label='A', role='stem'"))
            assert connection.execute(text("SELECT option_label FROM question_figure_references")).scalar_one() == "A"
        command.downgrade(config, PARENT)
        with database_engine.connect() as connection:
            assert _column_exists(connection) is None
            assert _option_label_constraints(connection) == []
            assert connection.execute(text("SELECT path, role FROM question_figure_references")).one() == ("legacy.png", "stem")
        command.upgrade(config, REVISION)
        with database_engine.connect() as connection:
            assert _column_exists(connection) == "YES"
            assert len(_option_label_constraints(connection)) == 2
            assert connection.execute(text("SELECT option_label FROM question_figure_references")).scalar_one() is None
    finally:
        command.upgrade(config, REVISION)
