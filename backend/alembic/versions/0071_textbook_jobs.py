"""Add durable textbook classification batches and publication jobs."""

import sqlalchemy as sa
from alembic import op

revision = "0071_textbook_jobs"
down_revision = "0070_question_textbook"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "textbook_batches",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("idempotency_key", sa.String(128), nullable=False, unique=True),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("requested_count", sa.Integer(), nullable=False),
        sa.Column("queued_count", sa.Integer(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("state IN ('running', 'paused')", name="ck_textbook_batch_state"),
    )
    op.create_table(
        "textbook_jobs",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("batch_id", sa.Uuid(), sa.ForeignKey("textbook_batches.id", ondelete="RESTRICT")),
        sa.Column("question_id", sa.Uuid(), sa.ForeignKey("questions.id", ondelete="SET NULL")),
        sa.Column("question_version", sa.Integer(), nullable=False),
        sa.Column("content_fingerprint", sa.String(64), nullable=False),
        sa.Column("association_revision", sa.Integer(), nullable=False),
        sa.Column("catalog_version", sa.String(32), nullable=False),
        sa.Column("model_binding_id", sa.Uuid(), nullable=False),
        sa.Column("provider_revision_id", sa.Uuid(), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("result_code", sa.String(64)),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("send_reserved_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.UniqueConstraint("question_id", "question_version", "association_revision", "catalog_version",
                            name="uq_textbook_job_input"),
        sa.CheckConstraint("state IN ('queued','running','linked','unlinked','failed','unknown','superseded')",
                           name="ck_textbook_job_state"),
    )
    op.create_index("ix_textbook_job_pending", "textbook_jobs", ["state", "created_at"])
    op.create_index("ix_textbook_job_reserved", "textbook_jobs", ["send_reserved_at"])
    op.create_index("ix_textbook_job_batch", "textbook_jobs", ["batch_id", "state"])


def downgrade() -> None:
    op.drop_table("textbook_jobs")
    op.drop_table("textbook_batches")
