"""Contract tests for normalized formal-question figure references."""

from contextlib import contextmanager
import json
import os
from pathlib import Path
import uuid

from alembic import command
from alembic.config import Config
from psycopg2 import sql
import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, OperationalError


BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _admin_database_url():
    configured_url = os.getenv("MIGRATION_CONTRACT_ADMIN_URL")
    if configured_url:
        admin_url = make_url(configured_url)
    else:
        from app.config import settings

        admin_url = make_url(
            os.getenv("DATABASE_URL_SYNC", settings.DATABASE_URL_SYNC)
        ).set(database="postgres")
    return admin_url.update_query_dict(
        {
            "connect_timeout": os.getenv(
                "MIGRATION_CONTRACT_CONNECT_TIMEOUT_SECONDS",
                "3",
            )
        }
    )


def _postgres_is_unreachable(error):
    message = str(error).lower()
    return any(
        marker in message
        for marker in (
            "connection refused",
            "connection timed out",
            "timeout expired",
            "could not connect to server",
            "could not translate host name",
            "network is unreachable",
            "no route to host",
        )
    )


def _execute_database_ddl(engine, statement, database_name):
    raw_connection = engine.raw_connection()
    try:
        raw_connection.autocommit = True
        with raw_connection.cursor() as cursor:
            cursor.execute(sql.SQL(statement).format(sql.Identifier(database_name)))
    finally:
        raw_connection.close()


@contextmanager
def _temporary_migration_database(prefix):
    admin_url = _admin_database_url()
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    database_name = f"questionbank_{prefix}_{uuid.uuid4().hex}"
    database_url = admin_url.set(database=database_name)
    database_engine = None
    database_created = False
    try:
        try:
            with admin_engine.connect() as connection:
                connection.execute(text("SELECT 1"))
        except OperationalError as exc:
            if _postgres_is_unreachable(exc):
                pytest.skip("PostgreSQL 完全不可连接，跳过 0021 迁移契约测试")
            raise

        _execute_database_ddl(admin_engine, "CREATE DATABASE {}", database_name)
        database_created = True
        alembic_config = Config()
        alembic_config.set_main_option(
            "script_location",
            str(BACKEND_ROOT / "alembic"),
        )
        alembic_config.set_main_option(
            "sqlalchemy.url",
            database_url.render_as_string(hide_password=False),
        )
        command.upgrade(alembic_config, "0020_binding_versions")
        database_engine = create_engine(database_url, pool_pre_ping=True)
        yield alembic_config, database_engine
    finally:
        if database_engine is not None:
            database_engine.dispose()
        if database_created:
            _execute_database_ddl(
                admin_engine,
                "DROP DATABASE {} WITH (FORCE)",
                database_name,
            )
        admin_engine.dispose()


def _seed_import_graph(connection):
    actor_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    paper_id = uuid.uuid4()
    job_id = uuid.uuid4()
    connection.execute(
        text(
            """
            INSERT INTO import_batches (id, created_by, source, input_payload)
            VALUES (:batch_id, :actor_id, 'local_upload', '{}'::jsonb)
            """
        ),
        {"batch_id": batch_id, "actor_id": actor_id},
    )
    connection.execute(
        text(
            """
            INSERT INTO papers (id, paper_title, source_provider)
            VALUES (:paper_id, '0021 题图迁移', 'local_upload')
            """
        ),
        {"paper_id": paper_id},
    )
    connection.execute(
        text(
            """
            INSERT INTO import_jobs (
                id, batch_id, paper_id, job_type, status,
                stage_inputs, stage_states, stage_outputs
            ) VALUES (
                :job_id, :batch_id, :paper_id, 'initial_import', 'succeeded',
                '{}'::jsonb, '{}'::jsonb, '{}'::jsonb
            )
            """
        ),
        {"job_id": job_id, "batch_id": batch_id, "paper_id": paper_id},
    )
    return job_id


def _insert_artifact(
    connection,
    job_id,
    *,
    artifact_type="mineru_image",
    mime_type="image/png",
):
    file_id = uuid.uuid4()
    artifact_id = uuid.uuid4()
    marker = uuid.uuid4().hex
    connection.execute(
        text(
            """
            INSERT INTO files (
                id, storage_key, original_filename, mime_type,
                size_bytes, sha256, file_type
            ) VALUES (
                :file_id, :storage_key, 'figure.png', :mime_type,
                8, :sha256, 'artifact'
            )
            """
        ),
        {
            "file_id": file_id,
            "storage_key": f"artifacts/{marker}.png",
            "mime_type": mime_type,
            "sha256": marker.ljust(64, "0"),
        },
    )
    connection.execute(
        text(
            """
            INSERT INTO processing_artifacts (
                id, import_job_id, file_id, stage, artifact_type,
                artifact_version, checksum
            ) VALUES (
                :artifact_id, :job_id, :file_id, 'mineru', :artifact_type,
                :artifact_version, :checksum
            )
            """
        ),
        {
            "artifact_id": artifact_id,
            "job_id": job_id,
            "file_id": file_id,
            "artifact_type": artifact_type,
            "artifact_version": f"1:{marker}",
            "checksum": marker.ljust(64, "0"),
        },
    )
    return artifact_id


def _insert_question(connection, figures):
    question_id = uuid.uuid4()
    connection.execute(
        text(
            """
            INSERT INTO questions (
                id, question_type, stem_text, figures,
                content_fingerprint, quality_status
            ) VALUES (
                :question_id, 'subjective', '0021 迁移题目',
                CAST(:figures AS jsonb), :fingerprint, 'active'
            )
            """
        ),
        {
            "question_id": question_id,
            "figures": json.dumps(figures),
            "fingerprint": uuid.uuid4().hex.ljust(64, "0"),
        },
    )
    return question_id


def _set_figures(connection, question_id, figures):
    connection.execute(
        text(
            "UPDATE questions SET figures = CAST(:figures AS jsonb) "
            "WHERE id = :question_id"
        ),
        {"question_id": question_id, "figures": json.dumps(figures)},
    )


def _insert_candidate(connection, job_id, figures):
    candidate_id = uuid.uuid4()
    connection.execute(
        text(
            """
            INSERT INTO question_candidates (
                id, import_job_id, source_order, question_type,
                stem_text, figures, content_fingerprint
            ) VALUES (
                :candidate_id, :job_id, 1, 'subjective',
                '0021 迁移候选题', CAST(:figures AS jsonb), :fingerprint
            )
            """
        ),
        {
            "candidate_id": candidate_id,
            "job_id": job_id,
            "figures": json.dumps(figures),
            "fingerprint": uuid.uuid4().hex.ljust(64, "0"),
        },
    )
    return candidate_id


def test_0021_uses_portable_guarded_uuid_validation():
    """校验 0021 迁移使用可移植的 UUID 校验与 JSON 取键写法。"""
    migration = (
        BACKEND_ROOT / "alembic/versions/0021_question_figure_references.py"
    ).read_text()

    assert 'revision = "0021_question_figure_refs"' in migration
    assert 'down_revision = "0020_binding_versions"' in migration
    assert "pg_input_is_valid" not in migration
    assert "~ :uuid_pattern" in migration
    assert "figure.value - 'artifact_id' - 'path'" in migration


def test_0021_backfills_ordered_references_and_normalizes_json_mirror():
    """校验 0021 回填有序的图片引用并规范化 JSON 镜像。"""
    with _temporary_migration_database("figure_refs_backfill") as (
        alembic_config,
        database_engine,
    ):
        with database_engine.begin() as connection:
            job_id = _seed_import_graph(connection)
            artifact_id = _insert_artifact(connection, job_id)
            compact_upper = str(artifact_id).replace("-", "").upper()
            braced_upper = "{" + str(artifact_id).upper() + "}"
            question_id = _insert_question(
                connection,
                [
                    {"artifact_id": compact_upper, "path": "  first.png  "},
                    {"artifact_id": braced_upper, "path": "second.png"},
                ],
            )
            empty_question_id = _insert_question(connection, [])
            json_null_question_id = _insert_question(connection, None)

        command.upgrade(alembic_config, "0021_question_figure_refs")

        with database_engine.connect() as connection:
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            references = connection.execute(
                text(
                    """
                    SELECT position, artifact_id, path
                    FROM question_figure_references
                    WHERE question_id = :question_id
                    ORDER BY position
                    """
                ),
                {"question_id": question_id},
            ).all()
            mirrors = dict(
                connection.execute(
                    text(
                        "SELECT id, figures FROM questions "
                        "WHERE id IN (:question_id, :empty_id, :json_null_id)"
                    ),
                    {
                        "question_id": question_id,
                        "empty_id": empty_question_id,
                        "json_null_id": json_null_question_id,
                    },
                ).all()
            )

        assert revision == "0021_question_figure_refs"
        assert references == [
            (0, artifact_id, "first.png"),
            (1, artifact_id, "second.png"),
        ]
        assert mirrors[question_id] == [
            {"artifact_id": str(artifact_id), "path": "first.png"},
            {"artifact_id": str(artifact_id), "path": "second.png"},
        ]
        assert mirrors[empty_question_id] is None
        assert mirrors[json_null_question_id] is None

        with pytest.raises(IntegrityError):
            with database_engine.begin() as connection:
                connection.execute(
                    text("DELETE FROM processing_artifacts WHERE id = :artifact_id"),
                    {"artifact_id": artifact_id},
                )

        with database_engine.begin() as connection:
            connection.execute(
                text("DELETE FROM questions WHERE id = :question_id"),
                {"question_id": question_id},
            )
            remaining = connection.execute(
                text(
                    "SELECT count(*) FROM question_figure_references "
                    "WHERE question_id = :question_id"
                ),
                {"question_id": question_id},
            ).scalar_one()
            assert remaining == 0
            connection.execute(
                text("DELETE FROM processing_artifacts WHERE id = :artifact_id"),
                {"artifact_id": artifact_id},
            )


def test_0021_rejects_every_invalid_existing_reference_shape():
    """校验 0021 拒绝所有非法的既有引用形状。"""
    with _temporary_migration_database("figure_refs_invalid") as (
        alembic_config,
        database_engine,
    ):
        with database_engine.begin() as connection:
            job_id = _seed_import_graph(connection)
            image_artifact_id = _insert_artifact(connection, job_id)
            wrong_type_id = _insert_artifact(
                connection,
                job_id,
                artifact_type="mineru_raw_json",
            )
            wrong_mime_id = _insert_artifact(
                connection,
                job_id,
                mime_type="application/json",
            )
            question_id = _insert_question(connection, None)

        invalid_figures = [
            {"artifact_id": str(image_artifact_id), "path": "top-level.png"},
            [{"artifact_id": "not-a-uuid", "path": "bad-uuid.png"}],
            [{"artifact_id": 123, "path": "numeric-id.png"}],
            [{"artifact_id": True, "path": "boolean-id.png"}],
            [{"artifact_id": str(uuid.uuid4()), "path": "missing.png"}],
            [{"artifact_id": str(image_artifact_id)}],
            [{"artifact_id": str(image_artifact_id), "path": 123}],
            [{"artifact_id": str(image_artifact_id), "path": True}],
            [{"artifact_id": str(image_artifact_id), "path": "x" * 2049}],
            [{"artifact_id": str(wrong_type_id), "path": "wrong-type.png"}],
            [{"artifact_id": str(wrong_mime_id), "path": "wrong-mime.png"}],
            [
                {
                    "artifact_id": str(image_artifact_id),
                    "path": "extra.png",
                    "unexpected": True,
                }
            ],
        ]
        for figures in invalid_figures:
            with database_engine.begin() as connection:
                _set_figures(connection, question_id, figures)

            with pytest.raises(
                RuntimeError,
                match="invalid or missing image artifact references",
            ):
                command.upgrade(alembic_config, "0021_question_figure_refs")

            with database_engine.connect() as connection:
                assert connection.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalar_one() == "0020_binding_versions"
                assert connection.execute(
                    text("SELECT to_regclass('public.question_figure_references')")
                ).scalar_one() is None


def test_0021_rejects_candidate_figure_owned_by_another_job():
    """校验 0021 拒绝属于其他任务的候选图片。"""
    with _temporary_migration_database("candidate_cross_job_figure") as (
        alembic_config,
        database_engine,
    ):
        with database_engine.begin() as connection:
            candidate_job_id = _seed_import_graph(connection)
            artifact_job_id = _seed_import_graph(connection)
            artifact_id = _insert_artifact(connection, artifact_job_id)
            _insert_candidate(
                connection,
                candidate_job_id,
                [{"artifact_id": str(artifact_id), "path": "foreign.png"}],
            )

        with pytest.raises(
            RuntimeError,
            match="invalid or missing image artifact references",
        ):
            command.upgrade(alembic_config, "0021_question_figure_refs")

        with database_engine.connect() as connection:
            assert connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one() == "0020_binding_versions"
            assert connection.execute(
                text("SELECT to_regclass('public.question_figure_references')")
            ).scalar_one() is None


def test_0021_downgrade_keeps_normalized_json_and_only_removes_reference_table():
    """校验 0021 回退只删除引用表，保留已规范化的 JSON。"""
    with _temporary_migration_database("figure_refs_downgrade") as (
        alembic_config,
        database_engine,
    ):
        with database_engine.begin() as connection:
            job_id = _seed_import_graph(connection)
            artifact_id = _insert_artifact(connection, job_id)
            question_id = _insert_question(
                connection,
                [
                    {
                        "artifact_id": str(artifact_id).upper(),
                        "path": "  retained.png  ",
                    }
                ],
            )

        command.upgrade(alembic_config, "0021_question_figure_refs")
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE question_figure_references SET path = 'canonical.png' "
                    "WHERE question_id = :question_id"
                ),
                {"question_id": question_id},
            )
            _set_figures(
                connection,
                question_id,
                [{"artifact_id": str(artifact_id), "path": "stale.png"}],
            )
        command.downgrade(alembic_config, "0020_binding_versions")

        with database_engine.connect() as connection:
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            reference_table = connection.execute(
                text("SELECT to_regclass('public.question_figure_references')")
            ).scalar_one()
            figures = connection.execute(
                text("SELECT figures FROM questions WHERE id = :question_id"),
                {"question_id": question_id},
            ).scalar_one()

        assert revision == "0020_binding_versions"
        assert reference_table is None
        assert figures == [
            {"artifact_id": str(artifact_id), "path": "canonical.png"}
        ]
