"""Separate embedding text format from binding storage namespaces.

Revision ID: 0020_binding_versions
Revises: 0019_provider_revisions
"""

from alembic import op
import sqlalchemy as sa


revision = "0020_binding_versions"
down_revision = "0019_provider_revisions"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "model_bindings",
        sa.Column("embedding_version", sa.String(256), nullable=True),
    )
    connection = op.get_bind()
    connection.execute(
        sa.text(
            """
            UPDATE model_bindings
            SET embedding_version = CASE
                WHEN purpose = 'question_embedding' AND status = 'active'
                    THEN COALESCE(NULLIF(parameters->>'vector_text_version', ''),
                                  'question-v1')
                ELSE 'binding:' || id::text
            END
            """
        )
    )
    connection.execute(
        sa.text(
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
        sa.text(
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
    op.alter_column("model_bindings", "embedding_version", nullable=False)
    op.alter_column(
        "model_bindings",
        "embedding_version",
        server_default=sa.text("'binding:' || gen_random_uuid()::text"),
    )
    op.create_unique_constraint(
        "uq_model_bindings_embedding_version",
        "model_bindings",
        ["embedding_version"],
    )


def downgrade() -> None:
    op.drop_constraint(
        "uq_model_bindings_embedding_version",
        "model_bindings",
        type_="unique",
    )
    op.drop_column("model_bindings", "embedding_version")
