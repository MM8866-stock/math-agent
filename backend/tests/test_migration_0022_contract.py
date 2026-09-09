"""Compatibility contracts for databases that ran the legacy 0020 migration."""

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
from sqlalchemy.exc import OperationalError

from app.schemas.settings import QuestionEmbeddingParameters


BACKEND_ROOT = Path(__file__).resolve().parents[1]
EMBEDDING_PARAMETERS = {
    "dimension": 1024,
    "encoding_format": "float",
    "batch_size": 16,
    "max_concurrency": 4,
    "timeout_seconds": 30,
    "max_attempts": 3,
    "max_input_tokens": 8192,
    "batch_token_budget": 16384,
    "vector_text_version": "question-v1",
    "api_path": "/embeddings",
}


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
                pytest.skip("PostgreSQL 完全不可连接，跳过 0022 迁移契约测试")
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
        command.upgrade(alembic_config, "0019_provider_revisions")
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


def _apply_legacy_0020(connection):
    connection.execute(
        text(
            """
            ALTER TABLE model_bindings
            ADD COLUMN embedding_version varchar(256)
            """
        )
    )
    connection.execute(
        text(
            """
            UPDATE model_bindings
            SET embedding_version = CASE
                WHEN purpose = 'question_embedding' AND status = 'active'
                    THEN COALESCE(
                        NULLIF(parameters->>'vector_text_version', ''),
                        'question-v1'
                    )
                ELSE 'binding:' || id::text
            END
            """
        )
    )
    connection.execute(
        text(
            """
            DELETE FROM question_embeddings AS embedding
            USING model_bindings AS binding
            WHERE binding.purpose = 'question_embedding'
              AND binding.status = 'active'
              AND embedding.question_id IS NOT NULL
              AND embedding.embedding_version = COALESCE(
                  NULLIF(binding.parameters->>'vector_text_version', ''),
                  'question-v1'
              )
            """
        )
    )
    connection.execute(
        text(
            """
            UPDATE embedding_rebuild_jobs
            SET status = 'queued',
                processed_count = 0,
                failed_count = 0,
                progress = 0,
                current_error = NULL,
                started_at = NULL,
                completed_at = NULL
            WHERE status IN ('queued', 'running', 'ready_to_switch')
            """
        )
    )
    connection.execute(
        text(
            """
            ALTER TABLE model_bindings
                ALTER COLUMN embedding_version SET NOT NULL,
                ALTER COLUMN embedding_version
                    SET DEFAULT ('binding:' || gen_random_uuid()::text),
                ADD CONSTRAINT uq_model_bindings_embedding_version
                    UNIQUE (embedding_version)
            """
        )
    )
    connection.execute(
        text("UPDATE alembic_version SET version_num = '0020_binding_versions'")
    )


def _seed_provider(connection, provider_id, actor_id):
    connection.execute(
        text(
            """
            INSERT INTO model_providers (
                id, display_name, provider_type, api_base_url,
                api_key_ciphertext, api_key_mask, created_by, updated_by
            ) VALUES (
                :id, '0022 兼容服务商', 'siliconflow',
                'https://api.example.com/v1', :ciphertext, '****1234',
                :actor_id, :actor_id
            )
            """
        ),
        {
            "id": provider_id,
            "ciphertext": b"migration-ciphertext",
            "actor_id": actor_id,
        },
    )


def _seed_question(connection, question_id):
    connection.execute(
        text(
            """
            INSERT INTO questions (
                id, question_type, stem_text, content_fingerprint
            ) VALUES (
                :id, 'subjective', '0022 兼容迁移题目',
                'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
            )
            """
        ),
        {"id": question_id},
    )


def _insert_embedding(connection, question_id, embedding_version):
    connection.execute(
        text(
            """
            INSERT INTO question_embeddings (
                id, question_id, embedding_model, embedding_dimension,
                output_dtype, embedding_version, content_hash, embedding
            ) VALUES (
                :id, :question_id, 'Qwen/Qwen3-Embedding-8B', 1024,
                'float', :embedding_version,
                'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',
                ('[' || array_to_string(
                    array_fill(0.1::real, ARRAY[1024]), ','
                ) || ']')::vector
            )
            """
        ),
        {
            "id": uuid.uuid4(),
            "question_id": question_id,
            "embedding_version": embedding_version,
        },
    )


def test_0022_declares_legacy_0020_compatibility_revision():
    migration = (
        BACKEND_ROOT / "alembic/versions/0022_embedding_namespace_compat.py"
    ).read_text()

    assert 'revision = "0022_embedding_namespace_compat"' in migration
    assert 'down_revision = "0021_question_figure_refs"' in migration
    assert "legacy_0020_applied" in migration
    assert "embedding_refresh_failures" in migration


def test_0022_is_idempotent_after_enhanced_0020():
    with _temporary_migration_database("embedding_compat_current") as (
        alembic_config,
        database_engine,
    ):
        command.upgrade(alembic_config, "0021_question_figure_refs")

        with database_engine.connect() as connection:
            columns_before = (
                connection.execute(
                    text(
                        """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = 'model_bindings'
                    ORDER BY ordinal_position
                    """
                    )
                )
                .scalars()
                .all()
            )

        # 钉在 0022 自身而非 head：本测试验证 0022 的幂等性，
        # 不应随后续新增迁移改变断言目标。
        command.upgrade(alembic_config, "0022_embedding_namespace_compat")

        with database_engine.connect() as connection:
            revision = connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one()
            columns_after = (
                connection.execute(
                    text(
                        """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = 'model_bindings'
                    ORDER BY ordinal_position
                    """
                    )
                )
                .scalars()
                .all()
            )
            failure_table = connection.execute(
                text("SELECT to_regclass('public.embedding_refresh_failures')")
            ).scalar_one()

        assert revision == "0022_embedding_namespace_compat"
        assert columns_after == columns_before
        assert failure_table == "embedding_refresh_failures"


def test_0022_keeps_fully_restored_legacy_active_without_shadow_rebuild():
    with _temporary_migration_database("embedding_compat_stable") as (
        alembic_config,
        database_engine,
    ):
        provider_id = uuid.uuid4()
        active_id = uuid.uuid4()
        actor_id = uuid.uuid4()
        question_id = uuid.uuid4()
        parameters = json.dumps(EMBEDDING_PARAMETERS)

        with database_engine.begin() as connection:
            _seed_provider(connection, provider_id, actor_id)
            _seed_question(connection, question_id)
            connection.execute(
                text(
                    """
                    INSERT INTO model_bindings (
                        id, purpose, provider_id, model_name, parameters,
                        config_version, status, created_by, updated_by
                    ) VALUES (
                        :id, 'question_embedding', :provider_id,
                        'Qwen/Qwen3-Embedding-8B', CAST(:parameters AS jsonb),
                        1, 'active', :actor_id, :actor_id
                    )
                    """
                ),
                {
                    "id": active_id,
                    "provider_id": provider_id,
                    "parameters": parameters,
                    "actor_id": actor_id,
                },
            )
            _apply_legacy_0020(connection)
            _insert_embedding(connection, question_id, "question-v1")

        # 钉在 A1（0025）之前的最后一个版本：本组用例构造的是没有 provider revision 的
        # 合成历史数据，0025 会按设计以 MIGRATION_REVISION_UNPROVEN 中止升级。
        command.upgrade(alembic_config, "0024_candidate_stale_idx")

        with database_engine.connect() as connection:
            binding = (
                connection.execute(
                    text(
                        """
                    SELECT embedding_version, embedding_namespace_state, status
                    FROM model_bindings
                    WHERE id = :id
                    """
                    ),
                    {"id": active_id},
                )
                .mappings()
                .one()
            )
            rebuild_count = connection.execute(
                text("SELECT COUNT(*) FROM embedding_rebuild_jobs")
            ).scalar_one()
            audit_count = connection.execute(
                text(
                    "SELECT COUNT(*) FROM audit_events "
                    "WHERE action = 'embedding_namespace.quarantined'"
                )
            ).scalar_one()
            namespace_constraint = connection.execute(
                text(
                    """
                    SELECT COUNT(*)
                    FROM pg_constraint
                    WHERE conname =
                        'ck_model_bindings_embedding_namespace_state'
                    """
                )
            ).scalar_one()
            failure_table = connection.execute(
                text("SELECT to_regclass('public.embedding_refresh_failures')")
            ).scalar_one()
            embedding_default = connection.execute(
                text(
                    """
                    SELECT column_default
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = 'model_bindings'
                      AND column_name = 'embedding_version'
                    """
                )
            ).scalar_one()

        assert binding == {
            "embedding_version": "question-v1",
            "embedding_namespace_state": "trusted",
            "status": "active",
        }
        assert rebuild_count == 0
        assert audit_count == 0
        assert namespace_constraint == 1
        assert failure_table == "embedding_refresh_failures"
        assert "question-v1:binding:" in embedding_default

        command.downgrade(alembic_config, "0019_provider_revisions")

        with database_engine.connect() as connection:
            assert (
                connection.execute(
                    text("SELECT version_num FROM alembic_version")
                ).scalar_one()
                == "0019_provider_revisions"
            )
            assert (
                connection.execute(
                    text(
                        """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = 'model_bindings'
                      AND column_name IN (
                          'embedding_version', 'embedding_namespace_state'
                      )
                    """
                    )
                ).all()
                == []
            )
            assert (
                connection.execute(
                    text("SELECT to_regclass('public.embedding_refresh_failures')")
                ).scalar_one()
                is None
            )


def test_0022_creates_repair_when_legacy_active_coverage_is_incomplete():
    with _temporary_migration_database("embedding_compat_missing") as (
        alembic_config,
        database_engine,
    ):
        provider_id = uuid.uuid4()
        active_id = uuid.uuid4()
        actor_id = uuid.uuid4()
        question_id = uuid.uuid4()
        parameters = json.dumps(EMBEDDING_PARAMETERS)

        with database_engine.begin() as connection:
            _seed_provider(connection, provider_id, actor_id)
            _seed_question(connection, question_id)
            connection.execute(
                text(
                    """
                    INSERT INTO model_bindings (
                        id, purpose, provider_id, model_name, parameters,
                        config_version, status, created_by, updated_by
                    ) VALUES (
                        :id, 'question_embedding', :provider_id,
                        'Qwen/Qwen3-Embedding-8B', CAST(:parameters AS jsonb),
                        1, 'active', :actor_id, :actor_id
                    )
                    """
                ),
                {
                    "id": active_id,
                    "provider_id": provider_id,
                    "parameters": parameters,
                    "actor_id": actor_id,
                },
            )
            _apply_legacy_0020(connection)

        # 钉在 A1（0025）之前的最后一个版本：本组用例构造的是没有 provider revision 的
        # 合成历史数据，0025 会按设计以 MIGRATION_REVISION_UNPROVEN 中止升级。
        command.upgrade(alembic_config, "0024_candidate_stale_idx")

        with database_engine.connect() as connection:
            bindings = (
                connection.execute(
                    text(
                        """
                        SELECT id, status, parameters, embedding_version,
                               embedding_namespace_state
                        FROM model_bindings
                        ORDER BY config_version
                        """
                    )
                )
                .mappings()
                .all()
            )
            repair_job = (
                connection.execute(
                    text(
                        """
                        SELECT old_binding_id, new_binding_id, status,
                               total_count
                        FROM embedding_rebuild_jobs
                        """
                    )
                )
                .mappings()
                .one()
            )
            repair_audit = connection.execute(
                text(
                    """
                    SELECT evidence
                    FROM audit_events
                    WHERE action = 'embedding_namespace.repair_created'
                    """
                )
            ).scalar_one()

        assert len(bindings) == 2
        active, repair = bindings
        assert active == {
            "id": active_id,
            "status": "active",
            "parameters": EMBEDDING_PARAMETERS,
            "embedding_version": "question-v1",
            "embedding_namespace_state": "quarantined",
        }
        assert repair["status"] == "rebuilding"
        assert repair["embedding_namespace_state"] == "trusted"
        assert repair["embedding_version"] == f"question-v1:binding:{repair['id']}"
        QuestionEmbeddingParameters.model_validate(repair["parameters"])
        assert repair_job == {
            "old_binding_id": active_id,
            "new_binding_id": repair["id"],
            "status": "queued",
            "total_count": 1,
        }
        assert repair_audit == {
            "source_binding_id": str(active_id),
            "migration_revision": "0022_embedding_namespace_compat",
        }


def test_0022_does_not_quarantine_restored_active_for_rebuild_history_alone():
    with _temporary_migration_database("embedding_compat_history") as (
        alembic_config,
        database_engine,
    ):
        provider_id = uuid.uuid4()
        active_id = uuid.uuid4()
        target_id = uuid.uuid4()
        rebuild_id = uuid.uuid4()
        actor_id = uuid.uuid4()
        question_id = uuid.uuid4()
        parameters = json.dumps(EMBEDDING_PARAMETERS)

        with database_engine.begin() as connection:
            _seed_provider(connection, provider_id, actor_id)
            _seed_question(connection, question_id)
            connection.execute(
                text(
                    """
                    INSERT INTO model_bindings (
                        id, purpose, provider_id, model_name, parameters,
                        config_version, status, created_by, updated_by
                    ) VALUES
                        (:active_id, 'question_embedding', :provider_id,
                         'Qwen/Qwen3-Embedding-8B', CAST(:parameters AS jsonb),
                         1, 'active', :actor_id, :actor_id),
                        (:target_id, 'question_embedding', :provider_id,
                         'Qwen/Qwen3-Embedding-8B', CAST(:parameters AS jsonb),
                         2, 'ready', :actor_id, :actor_id)
                    """
                ),
                {
                    "active_id": active_id,
                    "target_id": target_id,
                    "provider_id": provider_id,
                    "parameters": parameters,
                    "actor_id": actor_id,
                },
            )
            connection.execute(
                text(
                    """
                    INSERT INTO embedding_rebuild_jobs (
                        id, old_binding_id, new_binding_id, status,
                        total_count, processed_count, progress,
                        current_error, created_by, started_at
                    ) VALUES (
                        :id, :active_id, :target_id, 'running',
                        1, 1, 1, 'legacy evidence', :actor_id, now()
                    )
                    """
                ),
                {
                    "id": rebuild_id,
                    "active_id": active_id,
                    "target_id": target_id,
                    "actor_id": actor_id,
                },
            )
            _apply_legacy_0020(connection)
            _insert_embedding(connection, question_id, "question-v1")

        # 钉在 A1（0025）之前的最后一个版本：本组用例构造的是没有 provider revision 的
        # 合成历史数据，0025 会按设计以 MIGRATION_REVISION_UNPROVEN 中止升级。
        command.upgrade(alembic_config, "0024_candidate_stale_idx")

        with database_engine.connect() as connection:
            bindings = (
                connection.execute(
                    text(
                        """
                        SELECT id, status, embedding_version,
                               embedding_namespace_state
                        FROM model_bindings
                        ORDER BY config_version
                        """
                    )
                )
                .mappings()
                .all()
            )
            rebuild = (
                connection.execute(
                    text(
                        """
                        SELECT status, processed_count, current_error
                        FROM embedding_rebuild_jobs
                        WHERE id = :id
                        """
                    ),
                    {"id": rebuild_id},
                )
                .mappings()
                .one()
            )
            quarantine_count = connection.execute(
                text(
                    "SELECT COUNT(*) FROM audit_events "
                    "WHERE action = 'embedding_namespace.quarantined'"
                )
            ).scalar_one()

        assert bindings == [
            {
                "id": active_id,
                "status": "active",
                "embedding_version": "question-v1",
                "embedding_namespace_state": "trusted",
            },
            {
                "id": target_id,
                "status": "ready",
                "embedding_version": f"binding:{target_id}",
                "embedding_namespace_state": "trusted",
            },
        ]
        assert rebuild == {
            "status": "queued",
            "processed_count": 0,
            "current_error": None,
        }
        assert quarantine_count == 0


def test_0022_reuses_live_target_when_legacy_active_coverage_is_incomplete():
    with _temporary_migration_database("embedding_compat_rebuild") as (
        alembic_config,
        database_engine,
    ):
        provider_id = uuid.uuid4()
        active_id = uuid.uuid4()
        target_id = uuid.uuid4()
        rebuild_id = uuid.uuid4()
        actor_id = uuid.uuid4()
        question_id = uuid.uuid4()
        batch_id = uuid.uuid4()
        paper_id = uuid.uuid4()
        import_id = uuid.uuid4()
        parameters = json.dumps(EMBEDDING_PARAMETERS)
        old_target_version = f"binding:{target_id}"

        with database_engine.begin() as connection:
            _seed_provider(connection, provider_id, actor_id)
            _seed_question(connection, question_id)
            connection.execute(
                text(
                    """
                    INSERT INTO model_bindings (
                        id, purpose, provider_id, model_name, parameters,
                        config_version, status, created_by, updated_by
                    ) VALUES
                        (:active_id, 'question_embedding', :provider_id,
                         'Qwen/Qwen3-Embedding-8B', CAST(:parameters AS jsonb),
                         1, 'active', :actor_id, :actor_id),
                        (:target_id, 'question_embedding', :provider_id,
                         'Qwen/Qwen3-Embedding-8B', CAST(:parameters AS jsonb),
                         2, 'ready', :actor_id, :actor_id)
                    """
                ),
                {
                    "active_id": active_id,
                    "target_id": target_id,
                    "provider_id": provider_id,
                    "parameters": parameters,
                    "actor_id": actor_id,
                },
            )
            connection.execute(
                text(
                    """
                    INSERT INTO embedding_rebuild_jobs (
                        id, old_binding_id, new_binding_id, status,
                        total_count, processed_count, progress,
                        current_error, created_by, started_at
                    ) VALUES (
                        :id, :active_id, :target_id, 'running',
                        1, 1, 1, 'legacy evidence', :actor_id, now()
                    )
                    """
                ),
                {
                    "id": rebuild_id,
                    "active_id": active_id,
                    "target_id": target_id,
                    "actor_id": actor_id,
                },
            )
            _apply_legacy_0020(connection)
            _insert_embedding(connection, question_id, old_target_version)
            connection.execute(
                text(
                    """
                    INSERT INTO import_batches (
                        id, created_by, source, input_payload
                    ) VALUES (
                        :id, :actor_id, 'local_upload', '{}'::jsonb
                    )
                    """
                ),
                {"id": batch_id, "actor_id": actor_id},
            )
            connection.execute(
                text(
                    """
                    INSERT INTO papers (id, paper_title, source_provider)
                    VALUES (:id, '0022 兼容试卷', 'local_upload')
                    """
                ),
                {"id": paper_id},
            )
            connection.execute(
                text(
                    """
                    INSERT INTO import_jobs (
                        id, batch_id, paper_id, job_type, status, stage_inputs
                    ) VALUES (
                        :id, :batch_id, :paper_id, 'initial_import', 'queued',
                        CAST(:stage_inputs AS jsonb)
                    )
                    """
                ),
                {
                    "id": import_id,
                    "batch_id": batch_id,
                    "paper_id": paper_id,
                    "stage_inputs": json.dumps(
                        {
                            "embedding_binding_snapshot": {
                                "binding_id": str(target_id),
                                "embedding_version": old_target_version,
                            }
                        }
                    ),
                },
            )

        # 钉在 A1（0025）之前的最后一个版本：本组用例构造的是没有 provider revision 的
        # 合成历史数据，0025 会按设计以 MIGRATION_REVISION_UNPROVEN 中止升级。
        command.upgrade(alembic_config, "0024_candidate_stale_idx")

        with database_engine.connect() as connection:
            bindings = (
                connection.execute(
                    text(
                        """
                    SELECT id, status, embedding_version,
                           embedding_namespace_state
                    FROM model_bindings
                    ORDER BY config_version
                    """
                    )
                )
                .mappings()
                .all()
            )
            rebuild = (
                connection.execute(
                    text(
                        """
                    SELECT status, processed_count, current_error,
                           cancel_requested
                    FROM embedding_rebuild_jobs
                    WHERE id = :id
                    """
                    ),
                    {"id": rebuild_id},
                )
                .mappings()
                .one()
            )
            stored_version = connection.execute(
                text(
                    """
                    SELECT embedding_version
                    FROM question_embeddings
                    WHERE question_id = :question_id
                    """
                ),
                {"question_id": question_id},
            ).scalar_one()
            snapshot_version = connection.execute(
                text(
                    """
                    SELECT stage_inputs->'embedding_binding_snapshot'->>
                           'embedding_version'
                    FROM import_jobs
                    WHERE id = :id
                    """
                ),
                {"id": import_id},
            ).scalar_one()
            quarantine = connection.execute(
                text(
                    """
                    SELECT evidence
                    FROM audit_events
                    WHERE entity_id = :active_id
                      AND action = 'embedding_namespace.quarantined'
                    """
                ),
                {"active_id": active_id},
            ).scalar_one_or_none()
            rebuild_count = connection.execute(
                text("SELECT COUNT(*) FROM embedding_rebuild_jobs")
            ).scalar_one()

        assert bindings == [
            {
                "id": active_id,
                "status": "active",
                "embedding_version": "question-v1",
                "embedding_namespace_state": "quarantined",
            },
            {
                "id": target_id,
                "status": "rebuilding",
                "embedding_version": old_target_version,
                "embedding_namespace_state": "trusted",
            },
        ]
        assert rebuild == {
            "status": "queued",
            "processed_count": 0,
            "current_error": None,
            "cancel_requested": False,
        }
        assert stored_version == old_target_version
        assert snapshot_version == old_target_version
        assert quarantine["reason"] == (
            "legacy 0020 removed active vectors; coverage incomplete"
        )
        assert quarantine["repair_rebuild_id"] == str(rebuild_id)
        assert quarantine["repair_binding_id"] == str(target_id)
        assert rebuild_count == 1
