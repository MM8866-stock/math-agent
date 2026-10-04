"""模块职责：后端自动化测试（backend/tests/test_migration_0018_contract.py）。"""

from contextlib import contextmanager
import importlib.util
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


BACKEND_ROOT = Path(__file__).resolve().parents[1]
EXPECTED_BUSINESS_TABLES = {
    "audit_events",
    "difficulty_dimensions",
    "difficulty_grade_mapping",
    "difficulty_levels",
    "difficulty_rubrics",
    "embedding_rebuild_jobs",
    "embedding_refresh_failures",
    "files",
    "import_batches",
    "import_jobs",
    "model_bindings",
    "model_providers",
    "model_provider_revisions",
    "paper_questions",
    "papers",
    "processing_artifacts",
    "question_candidates",
    "question_embeddings",
    "question_figure_references",
    "questions",
    "review_policies",
}
OBSOLETE_TABLES = {
    "llm_call_logs",
    "ocr_blocks",
    "parsed_pages",
    "processing_tasks",
    "question_drafts",
    "question_ingestion_issues",
    "question_lineage",
    "question_metadata_suggestions",
    "topics",
    "zjw_import_url_inputs",
    "zjw_paper_renders",
    "zjw_question_draft_links",
    "zjw_source_papers",
    "zjw_source_questions",
    "zjw_split_runs",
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
                "MIGRATION_CONTRACT_CONNECT_TIMEOUT_SECONDS", "3"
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


@pytest.fixture(scope="module")
def migrated_database():
    """创建临时数据库并迁移到最新版本，供本模块用例复用同一连接。"""
    admin_url = _admin_database_url()
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    database_name = f"questionbank_migration_contract_{uuid.uuid4().hex}"
    database_url = admin_url.set(database=database_name)
    database_engine = None
    database_created = False

    try:
        try:
            with admin_engine.connect() as connection:
                connection.execute(text("SELECT 1"))
        except OperationalError as exc:
            if _postgres_is_unreachable(exc):
                pytest.skip("PostgreSQL 完全不可连接，跳过迁移元数据契约测试")
            raise

        _execute_database_ddl(admin_engine, "CREATE DATABASE {}", database_name)
        database_created = True

        alembic_config = Config()
        alembic_config.set_main_option(
            "script_location", str(BACKEND_ROOT / "alembic")
        )
        alembic_config.set_main_option(
            "sqlalchemy.url", database_url.render_as_string(hide_password=False)
        )
        command.upgrade(alembic_config, "head")

        database_engine = create_engine(database_url, pool_pre_ping=True)
        with database_engine.connect() as connection:
            yield connection
    finally:
        if database_engine is not None:
            database_engine.dispose()
        if database_created:
            _execute_database_ddl(
                admin_engine, "DROP DATABASE {} WITH (FORCE)", database_name
            )
        admin_engine.dispose()


def test_0018_declares_one_way_shared_bank_cutover():
    """确认 0018 迁移声明共享题库单向切换的版本链与 pgvector 扩展。"""
    migration = Path(
        BACKEND_ROOT / "alembic/versions/0018_shared_question_bank_foundation.py"
    ).read_text()

    assert 'revision = "0018_shared_bank_foundation"' in migration
    assert 'down_revision = "0017_fix_zjw_render_hash"' in migration
    assert "CREATE EXTENSION IF NOT EXISTS vector" in migration


def test_0019_declares_provider_revision_cutover():
    """确认 0019 迁移声明 provider 修订表的版本链。"""
    migration = Path(
        BACKEND_ROOT / "alembic/versions/0019_embedding_provider_revisions.py"
    ).read_text()

    assert 'revision = "0019_provider_revisions"' in migration
    assert 'down_revision = "0018_shared_bank_foundation"' in migration
    assert "model_provider_revisions" in migration


def test_0020_declares_unique_binding_embedding_namespaces():
    """确认 0020 迁移声明绑定级嵌入命名空间唯一约束与版本链。"""
    migration = Path(
        BACKEND_ROOT / "alembic/versions/0020_binding_embedding_versions.py"
    ).read_text()

    assert 'revision = "0020_binding_versions"' in migration
    assert 'down_revision = "0019_provider_revisions"' in migration
    assert "uq_model_bindings_embedding_version" in migration


def test_0019_requires_pgvector_0_8_or_newer():
    """确认 0019 迁移源码要求 pgvector 0.8 及以上。"""
    migration = Path(
        BACKEND_ROOT / "alembic/versions/0019_embedding_provider_revisions.py"
    ).read_text()

    assert "extversion" in migration
    assert "0.8" in migration
    assert "upgrade pgvector" in migration.lower()


def test_0019_rejects_pgvector_older_than_0_8():
    """确认 0019 在 pgvector 版本过低时抛错提示升级。"""
    migration = _load_0019_migration_module()

    class Result:
        def scalar_one_or_none(self):
            return "0.7.4"

    class Connection:
        def execute(self, statement):
            assert "extversion" in str(statement)
            return Result()

    with pytest.raises(RuntimeError, match="upgrade pgvector"):
        migration._require_pgvector_0_8(Connection())


def _load_0019_migration_module():
    path = BACKEND_ROOT / "alembic/versions/0019_embedding_provider_revisions.py"
    spec = importlib.util.spec_from_file_location("migration_0019", path)
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_0018_replaces_old_tables_and_removes_tenant_scope(migrated_database):
    """确认迁移后旧表被替换、版本升到最新，且业务表不再带 tenant_id。"""
    revision = migrated_database.execute(
        text("SELECT version_num FROM alembic_version")
    ).scalar_one()
    tables = set(
        migrated_database.execute(
            text("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
        ).scalars()
    )
    tenant_tables = set(
        migrated_database.execute(
            text(
                """
                SELECT table_name
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND column_name = 'tenant_id'
                """
            )
        ).scalars()
    )

    assert revision == "0024_candidate_stale_idx"
    assert EXPECTED_BUSINESS_TABLES <= tables
    assert not OBSOLETE_TABLES & tables
    assert not EXPECTED_BUSINESS_TABLES & tenant_tables


def test_0018_import_batches_have_discovery_lease_columns_and_index(migrated_database):
    """确认 import_batches 具备发现租约列与对应索引。"""
    columns = set(
        migrated_database.execute(
            text(
                "SELECT column_name FROM information_schema.columns "
                "WHERE table_schema='public' AND table_name='import_batches'"
            )
        ).scalars()
    )
    indexes = set(
        migrated_database.execute(
            text(
                "SELECT indexname FROM pg_indexes "
                "WHERE schemaname='public' AND tablename='import_batches'"
            )
        ).scalars()
    )
    assert {"discovery_run_token", "discovery_lease_expires_at"} <= columns
    assert "idx_import_batches_discovery_lease" in indexes


def test_0018_questions_use_identity_without_legacy_difficulty(migrated_database):
    """确认 questions 使用自增 identity 主键并移除遗留 difficulty 字段，只保留新的难度字段。"""
    question_columns = {
        row.column_name: row
        for row in migrated_database.execute(
            text(
                """
                SELECT column_name, data_type, is_identity, identity_generation
                FROM information_schema.columns
                WHERE table_schema = 'public'
                  AND table_name = 'questions'
                """
            )
        )
    }
    question_number = question_columns["question_number"]

    assert question_number.data_type == "bigint"
    assert question_number.is_identity == "YES"
    assert question_number.identity_generation == "BY DEFAULT"
    assert "difficulty" not in question_columns
    assert {
        "difficulty_score",
        "difficulty_label",
        "difficulty_rubric_id",
        "current_difficulty_assessment_id",
    } <= question_columns.keys()


def test_0018_embeddings_use_vector_and_exactly_one_owner(migrated_database):
    """确认 question_embeddings 使用 vector(1024) 且约束保证只有一个归属。"""
    embedding_type = migrated_database.execute(
        text(
            """
            SELECT format_type(attribute.atttypid, attribute.atttypmod)
            FROM pg_attribute AS attribute
            JOIN pg_class AS table_row ON table_row.oid = attribute.attrelid
            JOIN pg_namespace AS namespace ON namespace.oid = table_row.relnamespace
            WHERE namespace.nspname = 'public'
              AND table_row.relname = 'question_embeddings'
              AND attribute.attname = 'embedding'
              AND attribute.attnum > 0
            """
        )
    ).scalar_one()
    owner_check = migrated_database.execute(
        text(
            """
            SELECT pg_get_constraintdef(oid)
            FROM pg_constraint
            WHERE conname = 'ck_question_embeddings_exactly_one_owner'
            """
        )
    ).scalar_one()

    assert embedding_type == "vector(1024)"
    assert "question_id IS NOT NULL" in owner_check
    assert "candidate_id IS NOT NULL" in owner_check
    assert "<>" in owner_check


def test_0019_backfills_revision_for_existing_provider():
    """确认 0019 为既有 provider 回填修订记录。"""
    admin_url = _admin_database_url()
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    database_name = f"questionbank_provider_revision_{uuid.uuid4().hex}"
    database_url = admin_url.set(database=database_name)
    database_engine = None
    database_created = False
    provider_id = uuid.uuid4()
    actor_id = uuid.uuid4()

    try:
        _execute_database_ddl(admin_engine, "CREATE DATABASE {}", database_name)
        database_created = True
        alembic_config = Config()
        alembic_config.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
        alembic_config.set_main_option(
            "sqlalchemy.url", database_url.render_as_string(hide_password=False)
        )
        command.upgrade(alembic_config, "0018_shared_bank_foundation")
        database_engine = create_engine(database_url, pool_pre_ping=True)
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO model_providers (
                        id, display_name, provider_type, api_base_url,
                        api_key_ciphertext, api_key_mask, is_enabled, version,
                        created_by, updated_by
                    ) VALUES (
                        :id, :display_name, :provider_type, :api_base_url,
                        :api_key_ciphertext, :api_key_mask, true, 7,
                        :created_by, :updated_by
                    )
                    """
                ),
                {
                    "id": provider_id,
                    "display_name": "迁移服务商",
                    "provider_type": "siliconflow",
                    "api_base_url": "https://api.example.com/v1",
                    "api_key_ciphertext": b"legacy-ciphertext",
                    "api_key_mask": "****1234",
                    "created_by": actor_id,
                    "updated_by": actor_id,
                },
            )
        command.upgrade(alembic_config, "head")
        with database_engine.connect() as connection:
            revision = connection.execute(
                text(
                    """
                    SELECT provider_version, provider_type, api_base_url,
                           api_key_ciphertext, api_key_mask, created_by
                    FROM model_provider_revisions
                    WHERE provider_id = :provider_id
                    """
                ),
                {"provider_id": provider_id},
            ).mappings().one()

        assert {
            **dict(revision),
            "api_key_ciphertext": bytes(revision["api_key_ciphertext"]),
        } == {
            "provider_version": 7,
            "provider_type": "siliconflow",
            "api_base_url": "https://api.example.com/v1",
            "api_key_ciphertext": b"legacy-ciphertext",
            "api_key_mask": "****1234",
            "created_by": actor_id,
        }
    finally:
        if database_engine is not None:
            database_engine.dispose()
        if database_created:
            _execute_database_ddl(
                admin_engine, "DROP DATABASE {} WITH (FORCE)", database_name
            )
        admin_engine.dispose()


def test_0019_downgrade_rejects_import_job_snapshot_references():
    """确认 0019 降级时遇到导入任务快照引用 provider 修订会被拒绝。"""
    with _temporary_migration_database("provider_revision_downgrade_blocked") as (
        alembic_config,
        database_engine,
    ):
        batch_id = uuid.uuid4()
        paper_id = uuid.uuid4()
        job_id = uuid.uuid4()
        actor_id = uuid.uuid4()
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO import_batches (id, created_by, source, input_payload)
                    VALUES (:id, :created_by, 'local_upload', '{}'::jsonb)
                    """
                ),
                {"id": batch_id, "created_by": actor_id},
            )
            connection.execute(
                text(
                    """
                    INSERT INTO papers (id, paper_title, source_provider)
                    VALUES (:id, '迁移回退引用试卷', 'local_upload')
                    """
                ),
                {"id": paper_id},
            )
            connection.execute(
                text(
                    """
                    INSERT INTO import_jobs (id, batch_id, paper_id, job_type, stage_inputs)
                    VALUES (
                        :id, :batch_id, :paper_id, 'initial_import',
                        CAST(:stage_inputs AS jsonb)
                    )
                    """
                ),
                {
                    "id": job_id,
                    "batch_id": batch_id,
                    "paper_id": paper_id,
                    "stage_inputs": json.dumps(
                        {
                            "embedding_binding_snapshot": {
                                "provider_revision_id": str(uuid.uuid4())
                            }
                        }
                    ),
                },
            )

        with pytest.raises(RuntimeError, match="snapshots reference"):
            command.downgrade(alembic_config, "0018_shared_bank_foundation")


def test_0019_downgrade_succeeds_without_snapshot_references():
    """确认没有快照引用时 0019 可正常降级并移除修订表。"""
    with _temporary_migration_database("provider_revision_downgrade_allowed") as (
        alembic_config,
        database_engine,
    ):
        command.downgrade(alembic_config, "0018_shared_bank_foundation")

        with database_engine.connect() as connection:
            assert connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one() == "0018_shared_bank_foundation"
            assert connection.execute(
                text("SELECT to_regclass('public.model_provider_revisions')")
            ).scalar_one() is None


def test_0020_preserves_active_namespace_and_isolates_other_bindings():
    """确认 0020 保留活跃命名空间、隔离其他绑定，并写隔离审计与修复重建。"""
    with _temporary_migration_database(
        "binding_embedding_versions",
        target_revision="0019_provider_revisions",
    ) as (alembic_config, database_engine):
        provider_id = uuid.uuid4()
        active_id = uuid.uuid4()
        ready_id = uuid.uuid4()
        rebuild_id = uuid.uuid4()
        batch_id = uuid.uuid4()
        paper_id = uuid.uuid4()
        job_id = uuid.uuid4()
        question_id = uuid.uuid4()
        candidate_id = uuid.uuid4()
        actor_id = uuid.uuid4()
        parameters = json.dumps(
            {
                "dimension": 1024,
                "encoding_format": "float",
                "vector_text_version": "question-v1",
            }
        )
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO model_providers (
                        id, display_name, provider_type, api_base_url,
                        api_key_ciphertext, api_key_mask, is_enabled, version,
                        created_by, updated_by
                    ) VALUES (
                        :id, '迁移向量服务商', 'siliconflow',
                        'https://api.example.com/v1', :ciphertext, '****1234',
                        true, 1, :actor_id, :actor_id
                    )
                    """
                ),
                {
                    "id": provider_id,
                    "ciphertext": b"migration-ciphertext",
                    "actor_id": actor_id,
                },
            )
            connection.execute(
                text(
                    """
                    INSERT INTO import_batches (id, created_by, source, input_payload)
                    VALUES (:id, :actor_id, 'local_upload', '{}'::jsonb)
                    """
                ),
                {"id": batch_id, "actor_id": actor_id},
            )
            connection.execute(
                text(
                    """
                    INSERT INTO papers (id, paper_title, source_provider)
                    VALUES (:id, '迁移向量题库', 'local_upload')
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
                        :id, :batch_id, :paper_id, 'initial_import',
                        'succeeded', '{}'::jsonb
                    )
                    """
                ),
                {"id": job_id, "batch_id": batch_id, "paper_id": paper_id},
            )
            connection.execute(
                text(
                    """
                    INSERT INTO questions (
                        id, question_type, stem_text, content_fingerprint
                    ) VALUES (
                        :id, 'subjective', '迁移正式题',
                        'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
                    )
                    """
                ),
                {"id": question_id},
            )
            connection.execute(
                text(
                    """
                    INSERT INTO question_candidates (
                        id, import_job_id, source_order, question_type,
                        stem_text, content_fingerprint
                    ) VALUES (
                        :id, :job_id, 1, 'subjective', '迁移候选题',
                        'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb'
                    )
                    """
                ),
                {"id": candidate_id, "job_id": job_id},
            )
            connection.execute(
                text(
                    """
                    INSERT INTO question_embeddings (
                        id, question_id, candidate_id, embedding_model, embedding_dimension,
                        output_dtype, embedding_version, content_hash, embedding
                    ) VALUES (
                        :formal_id, :question_id, NULL, 'Qwen/Qwen3-Embedding-8B',
                        1024, 'float', 'question-v1', 'cccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccccc',
                        ('[' || array_to_string(array_fill(0.1::real, ARRAY[1024]), ',') || ']')::vector
                    ), (
                        :candidate_embedding_id, NULL, :candidate_id, 'Qwen/Qwen3-Embedding-8B',
                        1024, 'float', 'question-v1', 'dddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddddd',
                        ('[' || array_to_string(array_fill(0.2::real, ARRAY[1024]), ',') || ']')::vector
                    )
                    """
                ),
                {
                    "formal_id": uuid.uuid4(),
                    "question_id": question_id,
                    "candidate_embedding_id": uuid.uuid4(),
                    "candidate_id": candidate_id,
                },
            )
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
                        (:ready_id, 'question_embedding', :provider_id,
                         'Qwen/Qwen3-Embedding-8B', CAST(:parameters AS jsonb),
                         2, 'ready', :actor_id, :actor_id)
                    """
                ),
                {
                    "active_id": active_id,
                    "ready_id": ready_id,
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
                        total_count, processed_count, failed_count, progress,
                        current_error, created_by, started_at
                    ) VALUES (
                        :id, :old_binding_id, :new_binding_id, 'running',
                        2, 1, 1, 0.5000, 'legacy partial namespace',
                        :actor_id, now()
                    )
                    """
                ),
                {
                    "id": rebuild_id,
                    "old_binding_id": active_id,
                    "new_binding_id": ready_id,
                    "actor_id": actor_id,
                },
            )

        command.upgrade(alembic_config, "0020_binding_versions")

        with database_engine.connect() as connection:
            binding_rows = connection.execute(
                text(
                    "SELECT id, embedding_version, embedding_namespace_state "
                    "FROM model_bindings ORDER BY config_version"
                )
            ).mappings().all()
            versions = {row["id"]: row["embedding_version"] for row in binding_rows}
            namespace_states = {
                row["id"]: row["embedding_namespace_state"] for row in binding_rows
            }
            nullable = connection.execute(
                text(
                    """
                    SELECT is_nullable
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = 'model_bindings'
                      AND column_name = 'embedding_version'
                    """
                )
            ).scalar_one()
            rebuild = (
                connection.execute(
                    text(
                        """
                    SELECT status, processed_count, failed_count, progress,
                           current_error, started_at
                    FROM embedding_rebuild_jobs
                    WHERE id = :id
                    """
                    ),
                    {"id": rebuild_id},
                )
                .mappings()
                .one()
            )
            owners = connection.execute(
                text(
                    """
                    SELECT question_id, candidate_id
                    FROM question_embeddings
                    WHERE embedding_version = 'question-v1'
                    """
                )
            ).all()

        assert versions[active_id] == "question-v1"
        assert versions[ready_id] == f"question-v1:binding:{ready_id}"
        assert namespace_states == {
            active_id: "quarantined",
            ready_id: "trusted",
        }
        assert len(set(versions.values())) == 2
        assert nullable == "NO"
        assert rebuild["status"] == "queued"
        assert rebuild["processed_count"] == 0
        assert rebuild["failed_count"] == 0
        assert float(rebuild["progress"]) == 0
        assert rebuild["current_error"] is None
        assert rebuild["started_at"] is None
        assert set(owners) == {
            (question_id, None),
            (None, candidate_id),
        }

        with database_engine.connect() as connection:
            quarantine_audit = connection.execute(
                text(
                    """
                    SELECT evidence
                    FROM audit_events
                    WHERE entity_id = :active_id
                      AND action = 'embedding_namespace.quarantined'
                    """
                ),
                {"active_id": active_id},
            ).scalar_one()
        assert quarantine_audit["repair_rebuild_id"] == str(rebuild_id)
        assert quarantine_audit["repair_binding_id"] == str(ready_id)


def test_0020_keeps_stable_active_without_paid_rebuild_and_allows_rollback():
    """确认 0020 对稳定的活跃绑定不做付费重建，且降级可回滚相关列与表。"""
    with _temporary_migration_database(
        "binding_namespace_repair",
        target_revision="0019_provider_revisions",
    ) as (alembic_config, database_engine):
        provider_id = uuid.uuid4()
        provider_revision_id = uuid.uuid4()
        active_id = uuid.uuid4()
        question_id = uuid.uuid4()
        actor_id = uuid.uuid4()
        parameters = json.dumps(
            {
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
        )
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO model_providers (
                        id, display_name, provider_type, api_base_url,
                        api_key_ciphertext, api_key_mask, is_enabled, version,
                        created_by, updated_by
                    ) VALUES (
                        :id, '稳定向量服务商', 'siliconflow',
                        'https://api.example.com/v1', :ciphertext, '****1234',
                        true, 1, :actor_id, :actor_id
                    )
                    """
                ),
                {
                    "id": provider_id,
                    "ciphertext": b"migration-ciphertext",
                    "actor_id": actor_id,
                },
            )
            connection.execute(
                text(
                    """
                    INSERT INTO model_provider_revisions (
                        id, provider_id, provider_version, provider_type,
                        api_base_url, api_key_ciphertext, api_key_mask, created_by
                    ) VALUES (
                        :id, :provider_id, 1, 'siliconflow',
                        'https://api.example.com/v1', :ciphertext, '****1234',
                        :actor_id
                    )
                    """
                ),
                {
                    "id": provider_revision_id,
                    "provider_id": provider_id,
                    "ciphertext": b"migration-ciphertext",
                    "actor_id": actor_id,
                },
            )
            connection.execute(
                text(
                    """
                    INSERT INTO questions (
                        id, question_type, stem_text, content_fingerprint
                    ) VALUES (
                        :id, 'subjective', '稳定 active 题目',
                        'aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa'
                    )
                    """
                ),
                {"id": question_id},
            )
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
            connection.execute(
                text(
                    """
                    INSERT INTO question_embeddings (
                        id, question_id, embedding_model, embedding_dimension,
                        output_dtype, embedding_version, content_hash, embedding
                    ) VALUES (
                        :id, :question_id, 'Qwen/Qwen3-Embedding-8B', 1024,
                        'float', 'question-v1',
                        'bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb',
                        ('[' || array_to_string(
                            array_fill(0.1::real, ARRAY[1024]), ','
                        ) || ']')::vector
                    )
                    """
                ),
                {"id": uuid.uuid4(), "question_id": question_id},
            )

        command.upgrade(alembic_config, "0020_binding_versions")

        with database_engine.connect() as connection:
            active = connection.execute(
                text(
                    """
                    SELECT id, status, embedding_version,
                           embedding_namespace_state, config_version
                    FROM model_bindings
                    """
                )
            ).mappings().one()
            rebuild_count = connection.execute(
                text("SELECT COUNT(*) FROM embedding_rebuild_jobs")
            ).scalar_one()
            stored_versions = connection.execute(
                text(
                    """
                    SELECT embedding_version
                    FROM question_embeddings
                    WHERE question_id = :question_id
                    """
                ),
                {"question_id": question_id},
            ).scalars().all()
            failure_table = connection.execute(
                text("SELECT to_regclass('public.embedding_refresh_failures')")
            ).scalar_one()

        assert active["id"] == active_id
        assert active["status"] == "active"
        assert active["embedding_version"] == "question-v1"
        assert active["embedding_namespace_state"] == "trusted"
        assert rebuild_count == 0
        assert stored_versions == ["question-v1"]
        assert failure_table == "embedding_refresh_failures"

        command.downgrade(alembic_config, "0019_provider_revisions")

        with database_engine.connect() as connection:
            assert connection.execute(
                text("SELECT version_num FROM alembic_version")
            ).scalar_one() == "0019_provider_revisions"
            embedding_version_column = connection.execute(
                text(
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = 'model_bindings'
                      AND column_name = 'embedding_version'
                    """
                )
            ).scalar_one_or_none()
            namespace_state_column = connection.execute(
                text(
                    """
                    SELECT column_name
                    FROM information_schema.columns
                    WHERE table_schema = 'public'
                      AND table_name = 'model_bindings'
                      AND column_name = 'embedding_namespace_state'
                    """
                )
            ).scalar_one_or_none()
            remaining_versions = connection.execute(
                text(
                    """
                    SELECT embedding_version
                    FROM question_embeddings
                    WHERE question_id = :question_id
                    """
                ),
                {"question_id": question_id},
            ).scalars().all()
            failure_table = connection.execute(
                text("SELECT to_regclass('public.embedding_refresh_failures')")
            ).scalar_one()

        assert embedding_version_column is None
        assert namespace_state_column is None
        assert remaining_versions == ["question-v1"]
        assert failure_table is None


def test_0020_quarantines_failed_legacy_rebuild_and_creates_repair_clone():
    """确认 0020 把重建失败的旧绑定隔离并创建修复克隆。"""
    with _temporary_migration_database(
        "binding_namespace_quarantine",
        target_revision="0019_provider_revisions",
    ) as (alembic_config, database_engine):
        provider_id = uuid.uuid4()
        active_id = uuid.uuid4()
        failed_target_id = uuid.uuid4()
        failed_rebuild_id = uuid.uuid4()
        actor_id = uuid.uuid4()
        parameters = {
            "dimension": 1024,
            "encoding_format": "float",
            "vector_text_version": "question-v1",
        }
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO model_providers (
                        id, display_name, provider_type, api_base_url,
                        api_key_ciphertext, api_key_mask, created_by, updated_by
                    ) VALUES (
                        :id, '污染修复服务商', 'siliconflow',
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
                        (:failed_target_id, 'question_embedding', :provider_id,
                         'Qwen/Qwen3-Embedding-8B', CAST(:parameters AS jsonb),
                         2, 'failed', :actor_id, :actor_id)
                    """
                ),
                {
                    "active_id": active_id,
                    "failed_target_id": failed_target_id,
                    "provider_id": provider_id,
                    "parameters": json.dumps(parameters),
                    "actor_id": actor_id,
                },
            )
            connection.execute(
                text(
                    """
                    INSERT INTO embedding_rebuild_jobs (
                        id, old_binding_id, new_binding_id, status,
                        total_count, current_error, created_by
                    ) VALUES (
                        :id, :active_id, :failed_target_id, 'failed',
                        1, 'legacy rebuild failed', :actor_id
                    )
                    """
                ),
                {
                    "id": failed_rebuild_id,
                    "active_id": active_id,
                    "failed_target_id": failed_target_id,
                    "actor_id": actor_id,
                },
            )

        command.upgrade(alembic_config, "0020_binding_versions")

        with database_engine.connect() as connection:
            bindings = connection.execute(
                text(
                    """
                    SELECT id, status, parameters, embedding_version,
                           embedding_namespace_state
                    FROM model_bindings
                    ORDER BY config_version
                    """
                )
            ).mappings().all()
            repair_job = connection.execute(
                text(
                    """
                    SELECT id, old_binding_id, new_binding_id, status
                    FROM embedding_rebuild_jobs
                    WHERE id <> :failed_rebuild_id
                    """
                ),
                {"failed_rebuild_id": failed_rebuild_id},
            ).mappings().one()
            repair_audit = connection.execute(
                text(
                    """
                    SELECT evidence
                    FROM audit_events
                    WHERE action = 'embedding_namespace.repair_created'
                    """
                )
            ).scalar_one()

        assert len(bindings) == 3
        active, failed_target, repair = bindings
        assert active["id"] == active_id
        assert active["embedding_namespace_state"] == "quarantined"
        assert active["parameters"] == parameters
        assert failed_target["id"] == failed_target_id
        assert repair["status"] == "rebuilding"
        assert repair["parameters"] == parameters
        assert repair["embedding_namespace_state"] == "trusted"
        assert repair["embedding_version"] == f"question-v1:binding:{repair['id']}"
        assert repair_job["old_binding_id"] == active_id
        assert repair_job["new_binding_id"] == repair["id"]
        assert repair_job["status"] == "queued"
        assert repair_audit == {
            "source_binding_id": str(active_id),
            "migration_revision": "0020_binding_versions",
        }

        with pytest.raises(RuntimeError, match="quarantined or binding-specific"):
            command.downgrade(alembic_config, "0019_provider_revisions")

        with database_engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE model_bindings "
                    "SET embedding_namespace_state = 'trusted' WHERE id = :id"
                ),
                {"id": active_id},
            )
            connection.execute(
                text(
                    "UPDATE embedding_rebuild_jobs "
                    "SET status = 'cancelled' WHERE id IN (:failed_id, :repair_id)"
                ),
                {
                    "failed_id": failed_rebuild_id,
                    "repair_id": repair_job["id"],
                },
            )

        command.downgrade(alembic_config, "0019_provider_revisions")

        with database_engine.connect() as connection:
            remaining_binding_ids = set(
                connection.execute(text("SELECT id FROM model_bindings")).scalars()
            )
            remaining_rebuild_ids = set(
                connection.execute(
                    text("SELECT id FROM embedding_rebuild_jobs")
                ).scalars()
            )
        assert repair["id"] not in remaining_binding_ids
        assert repair_job["id"] not in remaining_rebuild_ids
        assert {active_id, failed_target_id} <= remaining_binding_ids


def test_0020_downgrade_rejects_binding_specific_pending_work():
    """确认 0020 降级遇到绑定相关未完成工作时被拒绝，处理完后可降级。"""
    with _temporary_migration_database(
        "binding_namespace_pending_work",
        target_revision="0019_provider_revisions",
    ) as (alembic_config, database_engine):
        provider_id = uuid.uuid4()
        active_id = uuid.uuid4()
        target_id = uuid.uuid4()
        rebuild_id = uuid.uuid4()
        actor_id = uuid.uuid4()
        batch_id = uuid.uuid4()
        paper_id = uuid.uuid4()
        import_id = uuid.uuid4()
        parameters = json.dumps(
            {
                "dimension": 1024,
                "encoding_format": "float",
                "vector_text_version": "question-v1",
            }
        )
        with database_engine.begin() as connection:
            connection.execute(
                text(
                    """
                    INSERT INTO model_providers (
                        id, display_name, provider_type, api_base_url,
                        api_key_ciphertext, api_key_mask, created_by, updated_by
                    ) VALUES (
                        :id, '回滚守卫服务商', 'siliconflow',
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
                        cancel_requested, created_by
                    ) VALUES (
                        :id, :active_id, :target_id, 'queued', true, :actor_id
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
            connection.execute(
                text(
                    """
                    INSERT INTO import_batches (id, created_by, source, input_payload)
                    VALUES (:id, :actor_id, 'local_upload', '{}'::jsonb)
                    """
                ),
                {"id": batch_id, "actor_id": actor_id},
            )
            connection.execute(
                text(
                    """
                    INSERT INTO papers (id, paper_title, source_provider)
                    VALUES (:id, '回滚守卫试卷', 'local_upload')
                    """
                ),
                {"id": paper_id},
            )

        command.upgrade(alembic_config, "0020_binding_versions")

        with database_engine.connect() as connection:
            active_state = connection.execute(
                text(
                    "SELECT embedding_namespace_state "
                    "FROM model_bindings WHERE id = :id"
                ),
                {"id": active_id},
            ).scalar_one()
            cancel_requested = connection.execute(
                text(
                    "SELECT cancel_requested "
                    "FROM embedding_rebuild_jobs WHERE id = :id"
                ),
                {"id": rebuild_id},
            ).scalar_one()
        assert active_state == "trusted"
        assert cancel_requested is True

        with pytest.raises(RuntimeError, match="rebuild or import work"):
            command.downgrade(alembic_config, "0019_provider_revisions")

        with database_engine.begin() as connection:
            target_version = connection.execute(
                text("SELECT embedding_version FROM model_bindings WHERE id = :id"),
                {"id": target_id},
            ).scalar_one()
            connection.execute(
                text(
                    "UPDATE embedding_rebuild_jobs "
                    "SET status = 'cancelled' WHERE id = :id"
                ),
                {"id": rebuild_id},
            )
            connection.execute(
                text(
                    """
                    INSERT INTO import_jobs (
                        id, batch_id, paper_id, job_type, status, stage_inputs
                    ) VALUES (
                        :id, :batch_id, :paper_id, 'initial_import', 'failed',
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
                                "embedding_version": target_version,
                            }
                        }
                    ),
                },
            )

        with pytest.raises(RuntimeError, match="rebuild or import work"):
            command.downgrade(alembic_config, "0019_provider_revisions")

        with database_engine.begin() as connection:
            connection.execute(
                text("UPDATE import_jobs SET status = 'succeeded' WHERE id = :id"),
                {"id": import_id},
            )

        command.downgrade(alembic_config, "0019_provider_revisions")


@contextmanager
def _temporary_migration_database(prefix, *, target_revision="head"):
    admin_url = _admin_database_url()
    admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
    database_name = f"questionbank_{prefix}_{uuid.uuid4().hex}"
    database_url = admin_url.set(database=database_name)
    database_engine = None
    database_created = False
    try:
        _execute_database_ddl(admin_engine, "CREATE DATABASE {}", database_name)
        database_created = True
        alembic_config = Config()
        alembic_config.set_main_option("script_location", str(BACKEND_ROOT / "alembic"))
        alembic_config.set_main_option(
            "sqlalchemy.url", database_url.render_as_string(hide_password=False)
        )
        command.upgrade(alembic_config, target_revision)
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


def test_0018_foreign_keys_follow_the_deletion_matrix(migrated_database):
    """确认外键删除动作符合既定删除矩阵。"""
    expected_delete_actions = {
        ("embedding_rebuild_jobs", "new_binding_id"): "RESTRICT",
        ("embedding_rebuild_jobs", "old_binding_id"): "RESTRICT",
        ("embedding_refresh_failures", "binding_id"): "RESTRICT",
        ("embedding_refresh_failures", "candidate_id"): "CASCADE",
        ("embedding_refresh_failures", "provider_revision_id"): "RESTRICT",
        ("embedding_refresh_failures", "question_id"): "CASCADE",
        ("import_jobs", "batch_id"): "CASCADE",
        ("import_jobs", "paper_id"): "RESTRICT",
        ("model_bindings", "provider_id"): "RESTRICT",
        ("paper_questions", "candidate_id"): "SET NULL",
        ("paper_questions", "linked_by_job_id"): "SET NULL",
        ("paper_questions", "paper_id"): "CASCADE",
        ("paper_questions", "question_id"): "RESTRICT",
        ("papers", "created_by_job_id"): "SET NULL",
        ("papers", "current_result_job_id"): "SET NULL",
        ("papers", "standard_file_id"): "RESTRICT",
        ("processing_artifacts", "file_id"): "RESTRICT",
        ("processing_artifacts", "import_job_id"): "CASCADE",
        ("question_candidates", "import_job_id"): "CASCADE",
        ("question_embeddings", "candidate_id"): "CASCADE",
        ("question_embeddings", "question_id"): "CASCADE",
        ("questions", "created_by_job_id"): "SET NULL",
    }
    delete_actions = {
        (row.table_name, row.column_name): row.delete_action
        for row in migrated_database.execute(
            text(
                """
                SELECT source_table.relname AS table_name,
                       source_column.attname AS column_name,
                       CASE foreign_key.confdeltype
                           WHEN 'c' THEN 'CASCADE'
                           WHEN 'r' THEN 'RESTRICT'
                           WHEN 'n' THEN 'SET NULL'
                           WHEN 'd' THEN 'SET DEFAULT'
                           ELSE 'NO ACTION'
                       END AS delete_action
                FROM pg_constraint AS foreign_key
                JOIN pg_class AS source_table
                  ON source_table.oid = foreign_key.conrelid
                JOIN LATERAL unnest(foreign_key.conkey) WITH ORDINALITY
                  AS key_column(attnum, ordinality) ON true
                JOIN pg_attribute AS source_column
                  ON source_column.attrelid = source_table.oid
                 AND source_column.attnum = key_column.attnum
                WHERE foreign_key.contype = 'f'
                """
            )
        )
    }

    for foreign_key, delete_action in expected_delete_actions.items():
        assert delete_actions[foreign_key] == delete_action


def test_0018_creates_partial_uniqueness_and_hnsw_cosine_index(migrated_database):
    """确认迁移创建了部分唯一索引与 HNSW 余弦索引。"""
    index_definitions = {
        row.indexname: " ".join(row.indexdef.lower().split())
        for row in migrated_database.execute(
            text(
                """
                SELECT indexname, indexdef
                FROM pg_indexes
                WHERE schemaname = 'public'
                """
            )
        )
    }
    expected_partial_unique_indexes = {
        "uq_import_jobs_one_running_per_paper": "where",
        "uq_model_bindings_active_purpose": "where",
        "uq_papers_canonical_url": "where",
        "uq_papers_local_content_hash": "where",
        "uq_papers_source_external_id": "where",
        "uq_question_embeddings_candidate_version": "where",
        "uq_question_embeddings_question_version": "where",
        "uq_review_policies_current": "where",
    }

    for index_name, partial_marker in expected_partial_unique_indexes.items():
        index_definition = index_definitions[index_name]
        assert "create unique index" in index_definition
        assert partial_marker in index_definition

    hnsw_definition = index_definitions["idx_question_embeddings_question_hnsw"]
    assert "using hnsw" in hnsw_definition
    assert "vector_cosine_ops" in hnsw_definition
    assert "where (question_id is not null)" in hnsw_definition
