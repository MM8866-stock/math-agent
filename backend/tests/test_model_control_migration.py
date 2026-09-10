"""0025 用途控制迁移：历史证据不足必须整事务中止。"""

from __future__ import annotations

import json
import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from tests.model_hub_support import (
    ACTOR_ID,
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

    # The assertions above intentionally inspect the 0025 backfill.  Runtime
    # services use the current control-row model, so advance before exercising
    # them rather than querying a historical schema through current ORM code.
    upgrade_migration_database("0027_publication_and_outbox")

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


def test_outbox_backfills_recoverable_rebuilds():
    """0027 must make pre-outbox rebuild jobs deliverable after upgrade."""
    reset_to_0024()
    upgrade_migration_database("0026_binding_references")

    expected: dict[str, uuid.UUID] = {}
    engine = migration_engine()
    try:
        with engine.begin() as connection:
            provider_id = insert_provider(connection)
            revision_id = insert_revision(
                connection,
                provider_id=provider_id,
                created_at="2026-09-01T00:00:00+00:00",
            )
            old_binding_id = uuid.uuid4()
            parameters = json.dumps(
                {
                    "dimension": 1024,
                    "encoding_format": "float",
                    "vector_text_version": "question-v1",
                }
            )

            def insert_binding(*, binding_id, config_version, status):
                connection.execute(
                    text(
                        """
                        INSERT INTO model_bindings (
                            id, purpose, provider_id, provider_revision_id,
                            model_name, parameters, embedding_version,
                            embedding_namespace_state, config_version, is_enabled,
                            status, created_by, updated_by
                        ) VALUES (
                            :id, 'question_embedding', :provider_id, :revision_id,
                            'Qwen/Qwen3-Embedding-8B', CAST(:parameters AS jsonb),
                            :embedding_version, 'trusted', :config_version, TRUE,
                            :status, :actor, :actor
                        )
                        """
                    ),
                    {
                        "id": binding_id,
                        "provider_id": provider_id,
                        "revision_id": revision_id,
                        "parameters": parameters,
                        "embedding_version": f"question-v1:binding:{binding_id}",
                        "config_version": config_version,
                        "status": status,
                        "actor": ACTOR_ID,
                    },
                )

            insert_binding(
                binding_id=old_binding_id,
                config_version=1,
                status="active",
            )
            connection.execute(
                text(
                    """
                    UPDATE model_purpose_controls
                    SET mode = 'managed', active_binding_id = :binding_id,
                        generation = generation + 1
                    WHERE purpose = 'question_embedding'
                    """
                ),
                {"binding_id": old_binding_id},
            )
            for index, (status, cancel_requested) in enumerate(
                (
                    ("queued", False),
                    ("running", False),
                    ("ready_to_switch", False),
                    ("failed", True),
                ),
                start=2,
            ):
                new_binding_id = uuid.uuid4()
                rebuild_id = uuid.uuid4()
                insert_binding(
                    binding_id=new_binding_id,
                    config_version=index,
                    status="rebuilding",
                )
                connection.execute(
                    text(
                        """
                        INSERT INTO embedding_rebuild_jobs (
                            id, old_binding_id, new_binding_id, status,
                            cancel_requested, created_by
                        ) VALUES (
                            :id, :old_binding_id, :new_binding_id, :status,
                            :cancel_requested, :actor
                        )
                        """
                    ),
                    {
                        "id": rebuild_id,
                        "old_binding_id": old_binding_id,
                        "new_binding_id": new_binding_id,
                        "status": status,
                        "cancel_requested": cancel_requested,
                        "actor": ACTOR_ID,
                    },
                )
                expected[status] = rebuild_id
    finally:
        engine.dispose()

    upgrade_migration_database("0027_publication_and_outbox")

    engine = migration_engine()
    try:
        with engine.connect() as connection:
            rows = connection.execute(
                text(
                    """
                    SELECT rebuild_id, state, payload
                    FROM model_hub_outbox
                    ORDER BY rebuild_id
                    """
                )
            ).mappings().all()
    finally:
        engine.dispose()

    assert {row["rebuild_id"] for row in rows} == set(expected.values())
    assert all(row["state"] == "pending" for row in rows)
    assert {row["payload"]["rebuild_id"] for row in rows} == {
        str(rebuild_id) for rebuild_id in expected.values()
    }
