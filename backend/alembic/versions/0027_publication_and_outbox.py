"""Add corpus revision and rebuild outbox for publication consistency.

Revision ID: 0027_publication_and_outbox
Revises: 0026_binding_references
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0027_publication_and_outbox"
down_revision = "0026_binding_references"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """给 model_purpose_controls 增加语料版本列与约束，并新建 model_hub_outbox 表承载发布/重建事件。"""
    op.add_column(
        "model_purpose_controls",
        sa.Column(
            "corpus_revision",
            sa.BigInteger(),
            nullable=False,
            server_default="0",
        ),
    )
    op.create_check_constraint(
        "ck_model_purpose_controls_corpus_revision",
        "model_purpose_controls",
        "corpus_revision >= 0",
    )
    op.create_table(
        "model_hub_outbox",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("rebuild_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("event_type", sa.String(64), nullable=False),
        sa.Column("payload", postgresql.JSONB(), nullable=False),
        sa.Column(
            "state",
            sa.String(16),
            nullable=False,
            server_default="pending",
        ),
        sa.Column("claim_token", postgresql.UUID(as_uuid=True)),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column(
            "attempt_count",
            sa.Integer(),
            nullable=False,
            server_default="0",
        ),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True)),
        sa.Column("sent_at", sa.DateTime(timezone=True)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["rebuild_id"],
            ["embedding_rebuild_jobs.id"],
            name="fk_model_hub_outbox_rebuild",
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "state IN ('pending', 'claimed', 'sent')",
            name="ck_model_hub_outbox_state",
        ),
        sa.CheckConstraint(
            "attempt_count >= 0",
            name="ck_model_hub_outbox_attempt_count",
        ),
        sa.UniqueConstraint(
            "rebuild_id",
            "event_type",
            name="uq_model_hub_outbox_rebuild_event",
        ),
    )
    _backfill_rebuild_outbox()


def downgrade() -> None:
    """删除 model_hub_outbox 表、语料版本约束与列。"""
    op.drop_table("model_hub_outbox")
    op.drop_constraint(
        "ck_model_purpose_controls_corpus_revision",
        "model_purpose_controls",
        type_="check",
    )
    op.drop_column("model_purpose_controls", "corpus_revision")


def _backfill_rebuild_outbox() -> None:
    """Give pre-outbox rebuilds the same committed delivery guarantee.

    These are the states that the existing reconciler may resume.  The unique
    key keeps this safe when an upgrade is retried after a transaction failure.
    """
    op.get_bind().execute(
        sa.text(
            """
            INSERT INTO model_hub_outbox (
                id, rebuild_id, event_type, payload, state, attempt_count
            )
            SELECT
                gen_random_uuid(),
                rebuild.id,
                'dispatch',
                jsonb_build_object('rebuild_id', rebuild.id::text),
                'pending',
                0
            FROM embedding_rebuild_jobs AS rebuild
            WHERE rebuild.status::text IN ('queued', 'running', 'ready_to_switch')
               OR (
                    rebuild.status::text = 'failed'
                    AND rebuild.cancel_requested = TRUE
               )
            ON CONFLICT (rebuild_id, event_type) DO NOTHING
            """
        )
    )
