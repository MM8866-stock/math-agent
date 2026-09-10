"""模型服务中心测试夹具。不可达依赖必须失败，禁止 skip 冒充通过。"""

from __future__ import annotations

import json
import hashlib
import uuid
from datetime import datetime, timezone
from pathlib import Path

from alembic import command
from alembic.config import Config
from psycopg2 import errors
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url
from sqlalchemy.exc import OperationalError, ProgrammingError
from sqlalchemy.pool import NullPool

from app.config import settings

MIGRATION_DATABASE_NAME = "questionbank_model_hub_migration_test"
HEAD_BEFORE_A1 = "0024_candidate_stale_idx"
A1_REVISION = "0025_model_purpose_controls"
A5_REVISION = "0028_diagnostic_budgets"
A6_REVISION = "0029_model_call_attempts"
ACTOR_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
KNOWN_PURPOSES = (
    "question_embedding",
    "llm_analyzer",
    "llm_auditor",
    "mineru_ocr",
)
_BINDING_PARAMETERS = {
    "dimension": 1024,
    "encoding_format": "float",
    "batch_size": 16,
    "max_concurrency": 1,
    "timeout_seconds": 60,
    "max_attempts": 3,
    "max_input_tokens": 8192,
    "batch_token_budget": 32768,
    "vector_text_version": "question-v1",
    "api_path": "/embeddings",
}


def record_binding_test(session, binding) -> None:
    """为直接构造 ready 的数据库夹具补齐有效探针证据。"""
    from app.models import AuditEvent

    payload = {
        "binding_id": str(binding.id), "purpose": binding.purpose,
        "config_version": binding.config_version,
        "provider_revision_id": str(binding.provider_revision_id),
        "model_name": binding.model_name, "parameters": binding.parameters,
        "embedding_version": binding.embedding_version,
    }
    digest = hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
    session.add(AuditEvent(
        entity_type="model_binding", entity_id=binding.id,
        action="model_binding.test_succeeded", actor_user_id=binding.created_by,
        actor_role="admin", evidence={"config_hash": digest, "provider_revision_id": str(binding.provider_revision_id)},
        created_at=datetime.now(timezone.utc),
    ))
    session.flush()


def migration_sync_url() -> str:
    url = make_url(settings.DATABASE_URL_SYNC)
    if url.database in {None, MIGRATION_DATABASE_NAME, "postgres"}:
        raise RuntimeError("model hub migration tests require a distinct application database")
    return url.set(database=MIGRATION_DATABASE_NAME).render_as_string(hide_password=False)


def admin_sync_url() -> str:
    url = make_url(settings.DATABASE_URL_SYNC)
    return url.set(database="postgres").render_as_string(hide_password=False)


def require_postgres() -> None:
    engine = create_engine(admin_sync_url(), poolclass=NullPool)
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except OperationalError as error:
        raise RuntimeError(
            f"model hub tests require reachable PostgreSQL, got: {error}"
        ) from error
    finally:
        engine.dispose()


def _alembic_config(database_url: str) -> Config:
    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", database_url)
    return config


def current_revision(database_url: str) -> str | None:
    engine = create_engine(database_url, poolclass=NullPool)
    try:
        with engine.connect() as connection:
            exists = connection.execute(
                text("SELECT to_regclass('alembic_version')")
            ).scalar()
            if exists is None:
                return None
            return connection.execute(text("SELECT version_num FROM alembic_version")).scalar()
    finally:
        engine.dispose()


def upgrade_migration_database(revision: str) -> None:
    command.upgrade(_alembic_config(migration_sync_url()), revision)


def ensure_migration_database() -> None:
    require_postgres()
    admin_engine = create_engine(
        admin_sync_url(),
        isolation_level="AUTOCOMMIT",
        poolclass=NullPool,
    )
    try:
        with admin_engine.connect() as connection:
            try:
                connection.execute(text(f'CREATE DATABASE "{MIGRATION_DATABASE_NAME}"'))
            except ProgrammingError as error:
                if not isinstance(error.orig, errors.DuplicateDatabase):
                    raise
    finally:
        admin_engine.dispose()

    engine = create_engine(migration_sync_url(), poolclass=NullPool)
    try:
        with engine.begin() as connection:
            database_name = connection.execute(text("SELECT current_database()")).scalar()
            if database_name != MIGRATION_DATABASE_NAME:
                raise RuntimeError(
                    f"refusing to reset unexpected database {database_name!r}"
                )
            connection.execute(text("DROP SCHEMA public CASCADE"))
            connection.execute(text("CREATE SCHEMA public"))
    finally:
        engine.dispose()


def reset_to_0024() -> None:
    ensure_migration_database()
    upgrade_migration_database(HEAD_BEFORE_A1)
    if current_revision(migration_sync_url()) != HEAD_BEFORE_A1:
        raise RuntimeError("failed to pin model hub migration database at 0024")


def migration_engine():
    return create_engine(migration_sync_url(), poolclass=NullPool)


def insert_provider(connection, *, enabled: bool = True) -> uuid.UUID:
    provider_id = uuid.uuid4()
    connection.execute(
        text(
            """
            INSERT INTO model_providers (
                id, display_name, provider_type, api_base_url, api_key_ciphertext,
                api_key_mask, is_enabled, version, created_by, updated_by
            ) VALUES (
                :id, :name, 'siliconflow', 'https://api.siliconflow.cn/v1',
                :ciphertext, '****test', :enabled, 1, :actor, :actor
            )
            """
        ),
        {
            "id": provider_id,
            "name": f"hub-provider-{provider_id}",
            "ciphertext": b"test-ciphertext",
            "enabled": enabled,
            "actor": ACTOR_ID,
        },
    )
    return provider_id


def insert_revision(
    connection,
    *,
    provider_id: uuid.UUID,
    created_at: str,
    provider_version: int = 1,
) -> uuid.UUID:
    revision_id = uuid.uuid4()
    connection.execute(
        text(
            """
            INSERT INTO model_provider_revisions (
                id, provider_id, provider_version, provider_type, api_base_url,
                api_key_ciphertext, api_key_mask, created_by, created_at
            ) VALUES (
                :id, :provider_id, :version, 'siliconflow',
                'https://api.siliconflow.cn/v1', :ciphertext, '****test',
                :actor, CAST(:created_at AS timestamptz)
            )
            """
        ),
        {
            "id": revision_id,
            "provider_id": provider_id,
            "version": provider_version,
            "ciphertext": b"test-ciphertext",
            "actor": ACTOR_ID,
            "created_at": created_at,
        },
    )
    return revision_id


def insert_binding(
    connection,
    *,
    provider_id: uuid.UUID,
    created_at: str,
    status: str = "active",
    purpose: str = "question_embedding",
    embedding_version: str | None = None,
) -> uuid.UUID:
    binding_id = uuid.uuid4()
    connection.execute(
        text(
            """
            INSERT INTO model_bindings (
                id, purpose, provider_id, model_name, parameters, embedding_version,
                embedding_namespace_state, config_version, is_enabled, status,
                created_by, updated_by, created_at, updated_at
            ) VALUES (
                :id, :purpose, :provider_id, 'Qwen/Qwen3-Embedding-8B',
                CAST(:parameters AS jsonb), :embedding_version, 'trusted', 1, true,
                :status, :actor, :actor, CAST(:created_at AS timestamptz),
                CAST(:created_at AS timestamptz)
            )
            """
        ),
        {
            "id": binding_id,
            "purpose": purpose,
            "provider_id": provider_id,
            "parameters": json.dumps(_BINDING_PARAMETERS),
            "embedding_version": embedding_version or f"question-v1:binding:{binding_id}",
            "status": status,
            "actor": ACTOR_ID,
            "created_at": created_at,
        },
    )
    return binding_id


def insert_import_job_with_snapshot(
    connection,
    *,
    binding_id: uuid.UUID,
    provider_revision_id: uuid.UUID,
    model_name: str = "Qwen/Qwen3-Embedding-8B",
    embedding_version: str,
) -> uuid.UUID:
    batch_id = uuid.uuid4()
    paper_id = uuid.uuid4()
    job_id = uuid.uuid4()
    connection.execute(
        text(
            """
            INSERT INTO import_batches (id, created_by, source, input_payload)
            VALUES (:id, :actor, 'local_upload', '{}'::jsonb)
            """
        ),
        {"id": batch_id, "actor": ACTOR_ID},
    )
    connection.execute(
        text(
            """
            INSERT INTO papers (id, paper_title, source_provider)
            VALUES (:id, :title, 'local_upload')
            """
        ),
        {"id": paper_id, "title": f"hub-paper-{paper_id}"},
    )
    snapshot = {
        "binding_id": str(binding_id),
        "binding_config_version": 1,
        "provider_revision_id": str(provider_revision_id),
        "provider_revision_version": 1,
        "model_name": model_name,
        "embedding_version": embedding_version,
        "api_path": "/embeddings",
        "max_input_tokens": 8192,
        "batch_token_budget": 32768,
        "batch_size": 16,
        "max_concurrency": 1,
        "timeout_seconds": 60,
        "max_attempts": 3,
    }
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
            "id": job_id,
            "batch_id": batch_id,
            "paper_id": paper_id,
            "stage_inputs": json.dumps({"embedding_binding_snapshot": snapshot}),
        },
    )
    return job_id
