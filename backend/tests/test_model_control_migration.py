"""0025 用途控制迁移：历史证据不足必须整事务中止。"""

from __future__ import annotations

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.model_hub_support import (
    A1_REVISION,
    HEAD_BEFORE_A1,
    current_revision,
    insert_binding,
    insert_import_job_with_snapshot,
    insert_provider,
    insert_revision,
    migration_engine,
    migration_sync_url,
    reset_to_0024,
    upgrade_migration_database,
)


def _upgrade_a1_or_raise() -> None:
    upgrade_migration_database(A1_REVISION)


def test_revision_backfill_rejects_unproven_history():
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

    with pytest.raises(Exception, match="MIGRATION_REVISION_UNPROVEN"):
        _upgrade_a1_or_raise()

    assert current_revision(migration_sync_url()) == HEAD_BEFORE_A1
    engine = migration_engine()
    try:
        with engine.connect() as connection:
            remaining = connection.execute(
                text("SELECT COUNT(*) FROM model_bindings WHERE id = :id"),
                {"id": binding_id},
            ).scalar()
            assert remaining == 1
            assert (
                connection.execute(text("SELECT to_regclass('model_purpose_controls')")).scalar()
                is None
            )
    finally:
        engine.dispose()


def test_job_revision_is_not_binding_default_evidence():
    reset_to_0024()
    engine = migration_engine()
    try:
        with engine.begin() as connection:
            provider_id = insert_provider(connection)
            first = insert_revision(
                connection,
                provider_id=provider_id,
                created_at="2025-01-01T00:00:00+00:00",
                provider_version=1,
            )
            second = insert_revision(
                connection,
                provider_id=provider_id,
                created_at="2025-06-01T00:00:00+00:00",
                provider_version=2,
            )
            binding_id = insert_binding(
                connection,
                provider_id=provider_id,
                created_at="2026-01-01T00:00:00+00:00",
                embedding_version="question-v1:shared",
            )
            insert_import_job_with_snapshot(
                connection,
                binding_id=binding_id,
                provider_revision_id=first,
                embedding_version="question-v1:shared",
            )
            insert_import_job_with_snapshot(
                connection,
                binding_id=binding_id,
                provider_revision_id=second,
                embedding_version="question-v1:shared",
            )
            snapshot_before = list(
                connection.execute(
                    text(
                        "SELECT id, stage_inputs->'embedding_binding_snapshot'->>'provider_revision_id' "
                        "FROM import_jobs ORDER BY id"
                    )
                )
            )
    finally:
        engine.dispose()

    with pytest.raises(Exception, match="MIGRATION_REVISION_UNPROVEN"):
        _upgrade_a1_or_raise()

    assert current_revision(migration_sync_url()) == HEAD_BEFORE_A1
    engine = migration_engine()
    try:
        with engine.connect() as connection:
            snapshot_after = list(
                connection.execute(
                    text(
                        "SELECT id, stage_inputs->'embedding_binding_snapshot'->>'provider_revision_id' "
                        "FROM import_jobs ORDER BY id"
                    )
                )
            )
            assert snapshot_after == snapshot_before
            assert (
                connection.execute(text("SELECT to_regclass('model_purpose_controls')")).scalar()
                is None
            )
    finally:
        engine.dispose()


def test_control_backfill_preserves_disabled():
    reset_to_0024()
    engine = migration_engine()
    try:
        with engine.begin() as connection:
            provider_id = insert_provider(connection, enabled=False)
            binding_id = insert_binding(
                connection,
                provider_id=provider_id,
                created_at="2026-09-01T00:00:00+00:00",
            )
            insert_revision(
                connection,
                provider_id=provider_id,
                created_at="2026-08-01T00:00:00+00:00",
            )
    finally:
        engine.dispose()

    _upgrade_a1_or_raise()
    assert current_revision(migration_sync_url()) == A1_REVISION

    engine = migration_engine()
    try:
        with engine.connect() as connection:
            row = (
                connection.execute(
                    text(
                        "SELECT mode, generation, active_binding_id "
                        "FROM model_purpose_controls WHERE purpose = 'question_embedding'"
                    )
                )
                .mappings()
                .one()
            )
            assert row["mode"] == "disabled"
            assert row["generation"] == 1
            assert row["active_binding_id"] == binding_id
    finally:
        engine.dispose()

    from app.services.settings.purpose_controls import check_admission, resolve_purpose
    from app.utils.errors import BusinessError, ErrorCode

    engine = migration_engine()
    try:
        with engine.connect() as connection:
            session = Session(bind=connection)
            try:
                with pytest.raises(BusinessError) as exc:
                    selection = resolve_purpose(session, "question_embedding")
                    check_admission(session, selection)
                assert exc.value.code in {ErrorCode.CONFIG_DISABLED, ErrorCode.ACCESS_DENIED}
                assert "env" not in exc.value.message.lower()
            finally:
                session.close()
    finally:
        engine.dispose()
