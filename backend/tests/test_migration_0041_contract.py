"""0041 图像选项标签迁移契约；在独立临时数据库演练，不改动共享 questionbank_test。"""

import json
from pathlib import Path
import uuid

from alembic import command
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from tests.migration_support import temporary_migration_database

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


def _seed_legacy_figure_parent(connection):
    actor_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    paper_id = uuid.uuid4()
    job_id = uuid.uuid4()
    file_id = uuid.uuid4()
    artifact_id = uuid.uuid4()
    question_id = uuid.uuid4()
    marker = uuid.uuid4().hex
    digest = marker.ljust(64, "0")

    connection.execute(
        text("""
            INSERT INTO import_batches (id, created_by, source, input_payload)
            VALUES (:batch_id, :actor_id, 'local_upload', '{}'::jsonb)
        """),
        {"batch_id": batch_id, "actor_id": actor_id},
    )
    connection.execute(
        text("""
            INSERT INTO papers (id, paper_title, source_provider)
            VALUES (:paper_id, '0041 迁移演练试卷', 'local_upload')
        """),
        {"paper_id": paper_id},
    )
    connection.execute(
        text("""
            INSERT INTO import_jobs (
                id, batch_id, paper_id, job_type, status,
                stage_inputs, stage_states, stage_outputs
            ) VALUES (
                :job_id, :batch_id, :paper_id, 'initial_import', 'succeeded',
                '{}'::jsonb, '{}'::jsonb, '{}'::jsonb
            )
        """),
        {"job_id": job_id, "batch_id": batch_id, "paper_id": paper_id},
    )
    connection.execute(
        text("""
            INSERT INTO files (
                id, storage_key, original_filename, mime_type,
                size_bytes, sha256, file_type
            ) VALUES (
                :file_id, :storage_key, 'legacy.png', 'image/png',
                8, :sha256, 'artifact'
            )
        """),
        {
            "file_id": file_id,
            "storage_key": f"artifacts/{marker}.png",
            "sha256": digest,
        },
    )
    connection.execute(
        text("""
            INSERT INTO processing_artifacts (
                id, import_job_id, file_id, stage, artifact_type,
                artifact_version, checksum
            ) VALUES (
                :artifact_id, :job_id, :file_id, 'mineru', 'mineru_image',
                :artifact_version, :checksum
            )
        """),
        {
            "artifact_id": artifact_id,
            "job_id": job_id,
            "file_id": file_id,
            "artifact_version": f"1:{marker}",
            "checksum": digest,
        },
    )
    connection.execute(
        text("""
            INSERT INTO questions (
                id, question_type, stem_text, figures,
                content_fingerprint, quality_status
            ) VALUES (
                :question_id, 'choice', '0041 历史题干',
                CAST(:figures AS jsonb), :fingerprint, 'active'
            )
        """),
        {
            "question_id": question_id,
            "figures": json.dumps([]),
            "fingerprint": uuid.uuid4().hex.ljust(64, "0"),
        },
    )
    return question_id, artifact_id


def test_0041_declares_expected_revision_chain():
    migration = (BACKEND_ROOT / "alembic/versions/0041_question_figure_option_label.py").read_text()
    assert f'revision = "{REVISION}"' in migration
    assert len(REVISION) <= 32
    assert f'down_revision = "{PARENT}"' in migration
    assert "'A','B','C','D','E','F','G','H'" in migration
    assert "option_label IS NULL OR (role IS NOT NULL AND role = 'stem')" in migration
    assert "UPDATE" not in migration


def test_0041_upgrade_downgrade_rehearsal_keeps_old_rows_unbackfilled():
    with temporary_migration_database(
        "figure_option_label",
        target_revision=PARENT,
        unavailable_message="PostgreSQL 完全不可连接，跳过 0041 迁移契约测试",
    ) as (config, database_engine):
        with database_engine.begin() as connection:
            question_id, artifact_id = _seed_legacy_figure_parent(connection)
            connection.execute(
                text("""
                    INSERT INTO question_figure_references
                        (question_id, position, artifact_id, path, role)
                    VALUES (:question, 0, :artifact, 'legacy.png', NULL)
                """),
                {"question": question_id, "artifact": artifact_id},
            )
        command.upgrade(config, REVISION)
        with database_engine.begin() as connection:
            assert _column_exists(connection) == "YES"
            assert set(_option_label_constraints(connection)) == {
                "ck_question_figure_references_option_label",
                "ck_question_figure_references_option_label_stem",
            }
            assert connection.execute(
                text("SELECT option_label, role FROM question_figure_references")
            ).one() == (None, None)
            for label, role in [("I", "stem"), ("A", "solution"), ("A", None)]:
                with pytest.raises(IntegrityError):
                    with connection.begin_nested():
                        connection.execute(
                            text(
                                "UPDATE question_figure_references "
                                "SET option_label=:label, role=:role"
                            ),
                            {"label": label, "role": role},
                        )
            connection.execute(
                text("UPDATE question_figure_references SET option_label='A', role='stem'")
            )
            assert (
                connection.execute(
                    text("SELECT option_label FROM question_figure_references")
                ).scalar_one()
                == "A"
            )
        command.downgrade(config, PARENT)
        with database_engine.connect() as connection:
            assert _column_exists(connection) is None
            assert _option_label_constraints(connection) == []
            assert connection.execute(
                text("SELECT path, role FROM question_figure_references")
            ).one() == ("legacy.png", "stem")
        command.upgrade(config, REVISION)
        with database_engine.connect() as connection:
            assert _column_exists(connection) == "YES"
            assert len(_option_label_constraints(connection)) == 2
            assert (
                connection.execute(
                    text("SELECT option_label FROM question_figure_references")
                ).scalar_one()
                is None
            )
