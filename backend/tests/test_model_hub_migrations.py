"""端到端覆盖模型服务中心的 0024 → 0029 Alembic 迁移链。"""

from __future__ import annotations

import asyncio

from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from tests.model_hub_support import (
    A6_REVISION,
    insert_binding,
    insert_import_job_with_snapshot,
    insert_provider,
    insert_revision,
    migration_engine,
    migration_sync_url,
    reset_to_0024,
    upgrade_migration_database,
    current_revision,
)


async def _run_preflight_on_migration_database() -> dict[str, object]:
    from app.services.settings.hub_preflight import run_model_hub_preflight

    async_url = make_url(migration_sync_url()).set(drivername="postgresql+asyncpg")
    async_engine = create_async_engine(async_url, poolclass=None)
    session_factory = async_sessionmaker(async_engine, expire_on_commit=False)
    try:
        async with session_factory() as session:
            return await run_model_hub_preflight(session)
    finally:
        await async_engine.dispose()


def test_0024_to_0029_preserves_proven_binding_history_and_import_references():
    """真实升级应保留可证明的历史，并把可恢复导入锁定到该快照。"""
    reset_to_0024()
    engine = migration_engine()
    try:
        with engine.begin() as connection:
            provider_id = insert_provider(connection)
            revision_id = insert_revision(
                connection,
                provider_id=provider_id,
                created_at="2026-08-01T00:00:00+00:00",
            )
            binding_id = insert_binding(
                connection,
                provider_id=provider_id,
                created_at="2026-09-01T00:00:00+00:00",
            )
            job_id = insert_import_job_with_snapshot(
                connection,
                binding_id=binding_id,
                provider_revision_id=revision_id,
                embedding_version=f"question-v1:binding:{binding_id}",
            )
    finally:
        engine.dispose()

    preflight = asyncio.run(_run_preflight_on_migration_database())
    assert preflight["status"] == "attention_required"
    assert preflight["controls_status"] == "pre_migration_scan"
    assert {item["code"] for item in preflight["anomalies"]} == {
        "MIGRATION_UPGRADE_REQUIRED"
    }

    upgrade_migration_database(A6_REVISION)
    assert current_revision(migration_sync_url()) == A6_REVISION

    engine = migration_engine()
    try:
        with engine.connect() as connection:
            binding = (
                connection.execute(
                    text(
                        """
                    SELECT provider_revision_id, migration_evidence,
                           vector_storage_state
                    FROM model_bindings WHERE id = :binding_id
                    """
                    ),
                    {"binding_id": binding_id},
                )
                .mappings()
                .one()
            )
            reference = (
                connection.execute(
                    text(
                        """
                    SELECT binding_id, provider_revision_id, owner_type, owner_id
                    FROM model_binding_references
                    WHERE owner_type = 'import_job' AND owner_id = :job_id
                    """
                    ),
                    {"job_id": job_id},
                )
                .mappings()
                .one()
            )
            tables = {
                row[0]
                for row in connection.execute(
                    text(
                        """
                        SELECT tablename FROM pg_tables
                        WHERE schemaname = 'public'
                          AND tablename IN (
                              'model_binding_references', 'model_hub_outbox',
                              'diagnostic_budget_counters',
                              'diagnostic_budget_attempts', 'model_call_attempts'
                          )
                        """
                    )
                )
            }
            constraints = {
                row["conname"]: row["confdeltype"]
                for row in connection.execute(
                    text(
                        """
                        SELECT conname, confdeltype
                        FROM pg_constraint
                        WHERE conname IN (
                            'fk_model_binding_references_binding',
                            'fk_model_binding_references_revision'
                        )
                        """
                    )
                ).mappings()
            }
    finally:
        engine.dispose()

    assert binding["provider_revision_id"] == revision_id
    assert binding["migration_evidence"] == {
        "kind": "single_complete_revision",
        "revision_id": str(revision_id),
    }
    assert binding["vector_storage_state"] == "available"
    assert dict(reference) == {
        "binding_id": binding_id,
        "provider_revision_id": revision_id,
        "owner_type": "import_job",
        "owner_id": job_id,
    }
    assert tables == {
        "model_binding_references",
        "model_hub_outbox",
        "diagnostic_budget_counters",
        "diagnostic_budget_attempts",
        "model_call_attempts",
    }
    # PostgreSQL uses ``r`` for RESTRICT.  This protects both historic binding
    # and revision records once 0026 has materialized their references.
    assert constraints == {
        "fk_model_binding_references_binding": "r",
        "fk_model_binding_references_revision": "r",
    }


def test_preflight_lists_unproven_0024_bindings_before_running_the_migration():
    """A9 预检必须复用 0025 的严格证据规则，不能把问题拖到切流时。"""
    reset_to_0024()
    engine = migration_engine()
    try:
        with engine.begin() as connection:
            provider_id = insert_provider(connection)
            binding_id = insert_binding(
                connection,
                provider_id=provider_id,
                created_at="2026-01-01T00:00:00+00:00",
            )
            insert_revision(
                connection,
                provider_id=provider_id,
                created_at="2026-09-01T00:00:00+00:00",
            )
    finally:
        engine.dispose()

    report = asyncio.run(_run_preflight_on_migration_database())
    unproven = next(
        item
        for item in report["anomalies"]
        if item["code"] == "MIGRATION_REVISION_UNPROVEN"
    )

    assert report["status"] == "attention_required"
    assert unproven["binding_ids"] == [str(binding_id)]
    assert "https://api.siliconflow.cn/v1" not in str(report)
    assert "test-ciphertext" not in str(report)
