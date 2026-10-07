"""Add binding references, storage state, and cleanup timestamps.

Revision ID: 0026_binding_references
Revises: 0025_model_purpose_controls
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from sqlalchemy import text


revision = "0026_binding_references"
down_revision = "0025_model_purpose_controls"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """给 model_bindings 增加引用、向量存储状态与退役时间列及校验约束，并新建 model_binding_references 表。"""
    op.add_column(
        "model_bindings",
        sa.Column(
            "vector_storage_state",
            sa.String(16),
            nullable=False,
            server_default="available",
        ),
    )
    op.add_column("model_bindings", sa.Column("retired_at", sa.DateTime(timezone=True)))
    op.add_column(
        "model_bindings",
        sa.Column("rollback_protected_until", sa.DateTime(timezone=True)),
    )
    op.add_column(
        "model_bindings",
        sa.Column("cleanup_started_at", sa.DateTime(timezone=True)),
    )
    op.add_column("model_bindings", sa.Column("cleaned_at", sa.DateTime(timezone=True)))
    op.create_check_constraint(
        "ck_model_bindings_vector_storage_state",
        "model_bindings",
        "vector_storage_state IN ('available', 'cleaning', 'cleaned')",
    )
    op.execute(
        text(
            "UPDATE model_bindings SET retired_at = updated_at "
            "WHERE status = 'retired' AND retired_at IS NULL"
        )
    )
    op.create_table(
        "model_binding_references",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("binding_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("provider_revision_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("owner_type", sa.String(32), nullable=False),
        sa.Column("owner_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("execution_token", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.Column("released_at", sa.DateTime(timezone=True)),
        sa.Column("release_reason", sa.String(64)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["binding_id"],
            ["model_bindings.id"],
            name="fk_model_binding_references_binding",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["provider_revision_id"],
            ["model_provider_revisions.id"],
            name="fk_model_binding_references_revision",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "owner_type IN ('import_job', 'import_batch', 'rebuild', 'search')",
            name="ck_model_binding_references_owner_type",
        ),
        sa.CheckConstraint(
            "(owner_type = 'search') = (expires_at IS NOT NULL)",
            name="ck_model_binding_references_search_ttl",
        ),
        sa.UniqueConstraint(
            "binding_id",
            "owner_type",
            "owner_id",
            name="uq_model_binding_references_owner",
        ),
    )
    _backfill_import_references()
    _backfill_rebuild_references()


def downgrade() -> None:
    """删除 model_binding_references 表、校验约束与新增列。"""
    op.drop_table("model_binding_references")
    op.drop_constraint(
        "ck_model_bindings_vector_storage_state",
        "model_bindings",
        type_="check",
    )
    op.drop_column("model_bindings", "cleaned_at")
    op.drop_column("model_bindings", "cleanup_started_at")
    op.drop_column("model_bindings", "rollback_protected_until")
    op.drop_column("model_bindings", "retired_at")
    op.drop_column("model_bindings", "vector_storage_state")


def _backfill_import_references() -> None:
    connection = op.get_bind()
    rows = connection.execute(
        text(
            """
            SELECT id, stage_inputs
            FROM import_jobs
            WHERE status IN ('queued', 'running', 'failed')
              AND stage_inputs ? 'embedding_binding_snapshot'
            """
        )
    ).mappings()
    for row in rows:
        snapshot = (row["stage_inputs"] or {}).get("embedding_binding_snapshot") or {}
        binding_id = snapshot.get("binding_id")
        revision_id = snapshot.get("provider_revision_id")
        if not binding_id or not revision_id:
            continue
        connection.execute(
            text(
                """
                INSERT INTO model_binding_references (
                    id, binding_id, provider_revision_id, owner_type, owner_id,
                    execution_token
                )
                VALUES (
                    gen_random_uuid(), CAST(:binding_id AS uuid),
                    CAST(:revision_id AS uuid), 'import_job', :job_id,
                    gen_random_uuid()
                )
                ON CONFLICT (binding_id, owner_type, owner_id) DO NOTHING
                """
            ),
            {
                "binding_id": binding_id,
                "revision_id": revision_id,
                "job_id": row["id"],
            },
        )


def _backfill_rebuild_references() -> None:
    connection = op.get_bind()
    rows = connection.execute(
        text(
            """
            SELECT id, new_binding_id
            FROM embedding_rebuild_jobs
            WHERE status IN ('queued', 'running', 'ready_to_switch')
            """
        )
    ).mappings()
    for row in rows:
        revision_id = connection.execute(
            text(
                "SELECT provider_revision_id FROM model_bindings WHERE id = :id"
            ),
            {"id": row["new_binding_id"]},
        ).scalar()
        if revision_id is None:
            continue
        connection.execute(
            text(
                """
                INSERT INTO model_binding_references (
                    id, binding_id, provider_revision_id, owner_type, owner_id,
                    execution_token
                )
                VALUES (
                    gen_random_uuid(), :binding_id, :revision_id, 'rebuild',
                    :rebuild_id, gen_random_uuid()
                )
                ON CONFLICT (binding_id, owner_type, owner_id) DO NOTHING
                """
            ),
            {
                "binding_id": row["new_binding_id"],
                "revision_id": revision_id,
                "rebuild_id": row["id"],
            },
        )
