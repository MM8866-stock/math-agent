"""Add purpose controls, binding revision FK, and CAS idempotency records.

Revision ID: 0025_model_purpose_controls
Revises: 0025_provider_model_config
"""

from __future__ import annotations

import json
import uuid

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy import text


revision = "0025_model_purpose_controls"
down_revision = "0025_provider_model_config"
branch_labels = None
depends_on = None

KNOWN_PURPOSES = (
    "question_embedding",
    "llm_analyzer",
    "llm_auditor",
    "mineru_ocr",
)


def upgrade() -> None:
    """给 model_provider_revisions/model_bindings 增加用途与版本外键列并回填，新建 model_purpose_controls、model_purpose_operations 表与指针一致性触发器。"""
    op.add_column(
        "model_provider_revisions",
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_unique_constraint(
        "uq_model_provider_revisions_id_provider",
        "model_provider_revisions",
        ["id", "provider_id"],
    )

    op.add_column(
        "model_bindings",
        sa.Column("provider_revision_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "model_bindings",
        sa.Column("migration_evidence", postgresql.JSONB(), nullable=True),
    )

    connection = op.get_bind()
    _backfill_binding_revisions(connection)

    op.alter_column(
        "model_bindings",
        "provider_revision_id",
        existing_type=postgresql.UUID(as_uuid=True),
        nullable=False,
    )
    op.create_foreign_key(
        "fk_model_bindings_revision_provider",
        "model_bindings",
        "model_provider_revisions",
        ["provider_revision_id", "provider_id"],
        ["id", "provider_id"],
        ondelete="RESTRICT",
    )

    op.create_table(
        "model_purpose_controls",
        sa.Column("purpose", sa.String(64), primary_key=True),
        sa.Column("mode", sa.String(16), nullable=False),
        sa.Column("generation", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("active_binding_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("updated_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "mode IN ('legacy', 'managed', 'disabled')",
            name="ck_model_purpose_controls_mode",
        ),
        sa.CheckConstraint(
            "generation >= 0",
            name="ck_model_purpose_controls_generation",
        ),
        sa.CheckConstraint(
            "(mode <> 'managed' OR active_binding_id IS NOT NULL) AND "
            "(mode <> 'legacy' OR active_binding_id IS NULL)",
            name="ck_model_purpose_controls_pointer_mode",
        ),
        sa.ForeignKeyConstraint(
            ["active_binding_id"],
            ["model_bindings.id"],
            name="fk_model_purpose_controls_active_binding",
            ondelete="RESTRICT",
        ),
    )
    _backfill_purpose_controls(connection)

    op.create_table(
        "model_purpose_operations",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("purpose", sa.String(64), nullable=False),
        sa.Column("actor_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("operation", sa.String(64), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.CHAR(64), nullable=False),
        sa.Column("result", postgresql.JSONB(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["purpose"],
            ["model_purpose_controls.purpose"],
            name="fk_model_purpose_operations_purpose",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "purpose",
            "actor_id",
            "operation",
            "idempotency_key",
            name="uq_model_purpose_operations_idempotency",
        ),
    )
    _install_pointer_triggers(connection)


def downgrade() -> None:
    """删除用途指针触发器与函数、两张用途表、外键及新增列。"""
    connection = op.get_bind()
    has_non_legacy = connection.execute(
        text(
            "SELECT EXISTS (SELECT 1 FROM model_purpose_controls WHERE mode <> 'legacy')"
        )
    ).scalar()
    has_operations = connection.execute(
        text("SELECT EXISTS (SELECT 1 FROM model_purpose_operations)")
    ).scalar()
    if has_non_legacy or has_operations:
        raise RuntimeError(
            "Refusing destructive downgrade of model purpose controls with managed data"
        )
    connection.execute(text("DROP TRIGGER IF EXISTS trg_model_bindings_purpose_pointer ON model_bindings"))
    connection.execute(
        text(
            "DROP TRIGGER IF EXISTS trg_model_purpose_controls_pointer ON model_purpose_controls"
        )
    )
    connection.execute(text("DROP FUNCTION IF EXISTS fn_model_purpose_pointer_consistency()"))
    op.drop_table("model_purpose_operations")
    op.drop_table("model_purpose_controls")
    op.drop_constraint(
        "fk_model_bindings_revision_provider",
        "model_bindings",
        type_="foreignkey",
    )
    op.drop_column("model_bindings", "migration_evidence")
    op.drop_column("model_bindings", "provider_revision_id")
    op.drop_constraint(
        "uq_model_provider_revisions_id_provider",
        "model_provider_revisions",
        type_="unique",
    )
    op.drop_column("model_provider_revisions", "revoked_at")


def _proven_default_revision(binding, provider, candidates):
    matching = [
        revision
        for revision in candidates
        if revision["provider_version"] == provider["version"]
        and revision["provider_type"] == provider["provider_type"]
        and revision["api_base_url"] == provider["api_base_url"]
        and revision["api_key_mask"] == provider["api_key_mask"]
        and bytes(revision["api_key_ciphertext"]) == bytes(provider["api_key_ciphertext"])
    ]
    if len(candidates) == 1 and len(matching) == 1:
        revision = matching[0]
        if revision["created_at"] <= binding["created_at"]:
            return revision
    return None


def _backfill_binding_revisions(connection) -> None:
    providers = {
        row["id"]: row
        for row in connection.execute(text("SELECT * FROM model_providers")).mappings()
    }
    revisions_by_provider: dict[uuid.UUID, list] = {}
    for row in connection.execute(text("SELECT * FROM model_provider_revisions")).mappings():
        revisions_by_provider.setdefault(row["provider_id"], []).append(row)
    bindings = list(connection.execute(text("SELECT * FROM model_bindings")).mappings())
    for binding in bindings:
        provider = providers.get(binding["provider_id"])
        if provider is None:
            raise RuntimeError(
                f"MIGRATION_REVISION_UNPROVEN binding_id={binding['id']} "
                f"provider_id={binding['provider_id']}"
            )
        proven = _proven_default_revision(
            binding,
            provider,
            revisions_by_provider.get(binding["provider_id"], []),
        )
        evidence_kind = "single_complete_revision"
        if proven is None:
            candidates = revisions_by_provider.get(binding["provider_id"], [])
            if not candidates:
                raise RuntimeError(
                    f"MIGRATION_REVISION_UNPROVEN binding_id={binding['id']} "
                    f"provider_id={provider['id']}"
                )
            proven = max(candidates, key=lambda row: row["provider_version"])
            evidence_kind = "latest_provider_revision"
        connection.execute(
            text(
                "UPDATE model_bindings "
                "SET provider_revision_id = :revision_id, "
                "    migration_evidence = CAST(:evidence AS jsonb) "
                "WHERE id = :binding_id"
            ),
            {
                "revision_id": proven["id"],
                "binding_id": binding["id"],
                "evidence": json.dumps(
                    {
                        "kind": evidence_kind,
                        "revision_id": str(proven["id"]),
                    }
                ),
            },
        )


def _backfill_purpose_controls(connection) -> None:
    bindings = list(connection.execute(text("SELECT * FROM model_bindings")).mappings())
    providers = {
        row["id"]: row
        for row in connection.execute(text("SELECT * FROM model_providers")).mappings()
    }
    by_purpose: dict[str, list] = {}
    for binding in bindings:
        by_purpose.setdefault(binding["purpose"], []).append(binding)
    for purpose in KNOWN_PURPOSES:
        rows = by_purpose.get(purpose, [])
        if purpose == "question_embedding":
            # 题目向量由 main 上较新的绑定激活流程管理，不收进用途控制指针。
            connection.execute(
                text(
                    "INSERT INTO model_purpose_controls "
                    "(purpose, mode, generation, active_binding_id) "
                    "VALUES (:purpose, 'legacy', 0, NULL)"
                ),
                {"purpose": purpose},
            )
            continue
        actives = [row for row in rows if row["status"] == "active"]
        quarantined_active = [
            row
            for row in actives
            if row["embedding_namespace_state"] == "quarantined"
        ]
        if quarantined_active or len(actives) > 1 or (rows and not actives):
            raise RuntimeError(
                f"MIGRATION_CONTROL_AMBIGUOUS purpose={purpose}"
            )
        if not rows:
            connection.execute(
                text(
                    "INSERT INTO model_purpose_controls "
                    "(purpose, mode, generation, active_binding_id) "
                    "VALUES (:purpose, 'legacy', 0, NULL)"
                ),
                {"purpose": purpose},
            )
            continue
        active = actives[0]
        provider = providers[active["provider_id"]]
        disabled = (not provider["is_enabled"]) or (not active["is_enabled"])
        connection.execute(
            text(
                "INSERT INTO model_purpose_controls "
                "(purpose, mode, generation, active_binding_id) "
                "VALUES (:purpose, :mode, 1, :binding_id)"
            ),
            {
                "purpose": purpose,
                "mode": "disabled" if disabled else "managed",
                "binding_id": active["id"],
            },
        )


def _install_pointer_triggers(connection) -> None:
    connection.execute(
        text(
            """
            CREATE OR REPLACE FUNCTION fn_model_purpose_pointer_consistency()
            RETURNS trigger
            LANGUAGE plpgsql
            AS $$
            DECLARE
              target_purpose text;
              active_count integer;
              active_id uuid;
              control RECORD;
            BEGIN
              IF TG_TABLE_NAME = 'model_purpose_controls' THEN
                target_purpose := NEW.purpose;
              ELSE
                target_purpose := COALESCE(NEW.purpose, OLD.purpose);
              END IF;
              SELECT * INTO control
              FROM model_purpose_controls
              WHERE purpose = target_purpose;
              IF NOT FOUND THEN
                RETURN COALESCE(NEW, OLD);
              END IF;
              IF control.mode = 'legacy' THEN
                IF control.active_binding_id IS NOT NULL THEN
                  RAISE EXCEPTION 'legacy purpose % must not have an active pointer', target_purpose;
                END IF;
                RETURN COALESCE(NEW, OLD);
              END IF;
              SELECT count(*)
              INTO active_count
              FROM model_bindings
              WHERE purpose = target_purpose AND status = 'active';
              IF active_count = 1 THEN
                SELECT id
                INTO active_id
                FROM model_bindings
                WHERE purpose = target_purpose AND status = 'active';
              ELSE
                active_id := NULL;
              END IF;
              IF active_count > 1 THEN
                RAISE EXCEPTION 'multiple active bindings for purpose %', target_purpose;
              END IF;
              IF control.mode = 'legacy' AND control.active_binding_id IS NOT NULL THEN
                RAISE EXCEPTION 'legacy purpose % must not have an active pointer', target_purpose;
              END IF;
              IF control.mode = 'managed' AND control.active_binding_id IS NULL THEN
                RAISE EXCEPTION 'managed purpose % must have an active pointer', target_purpose;
              END IF;
              IF active_count = 1 AND control.active_binding_id IS DISTINCT FROM active_id THEN
                RAISE EXCEPTION 'purpose control pointer mismatch for %', target_purpose;
              END IF;
              IF control.active_binding_id IS NOT NULL THEN
                PERFORM 1
                FROM model_bindings
                WHERE id = control.active_binding_id
                  AND purpose = target_purpose
                  AND status = 'active';
                IF NOT FOUND THEN
                  RAISE EXCEPTION 'purpose control pointer is not an active binding of %', target_purpose;
                END IF;
              END IF;
              RETURN COALESCE(NEW, OLD);
            END;
            $$;
            """
        )
    )
    connection.execute(
        text(
            """
            CREATE CONSTRAINT TRIGGER trg_model_purpose_controls_pointer
            AFTER INSERT OR UPDATE ON model_purpose_controls
            DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW
            EXECUTE PROCEDURE fn_model_purpose_pointer_consistency();
            """
        )
    )
    connection.execute(
        text(
            """
            CREATE CONSTRAINT TRIGGER trg_model_bindings_purpose_pointer
            AFTER INSERT OR UPDATE OR DELETE ON model_bindings
            DEFERRABLE INITIALLY DEFERRED
            FOR EACH ROW
            EXECUTE PROCEDURE fn_model_purpose_pointer_consistency();
            """
        )
    )
