"""persist custom provider transport and model configurations

Revision ID: 0025_provider_model_config
Revises: 0024_candidate_stale_idx
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0025_provider_model_config"
down_revision = "0024_candidate_stale_idx"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """给 model_providers/model_provider_revisions 增加自定义传输配置列，并新建 model_provider_models 表记录可用模型。"""
    op.add_column(
        "model_providers",
        sa.Column(
            "api_style",
            sa.String(64),
            nullable=False,
            server_default="chat_completions",
        ),
    )
    op.add_column(
        "model_providers",
        sa.Column(
            "headers_ciphertext",
            sa.LargeBinary(),
            nullable=False,
            server_default=sa.text("''::bytea"),
        ),
    )
    op.add_column(
        "model_provider_revisions",
        sa.Column(
            "api_style",
            sa.String(64),
            nullable=False,
            server_default="chat_completions",
        ),
    )
    op.add_column(
        "model_provider_revisions",
        sa.Column(
            "headers_ciphertext",
            sa.LargeBinary(),
            nullable=False,
            server_default=sa.text("''::bytea"),
        ),
    )
    op.add_column(
        "model_provider_revisions",
        sa.Column(
            "model_configs",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
    )
    op.create_table(
        "model_provider_models",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "provider_id",
            postgresql.UUID(as_uuid=True),
            sa.ForeignKey("model_providers.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("model_id", sa.String(256), nullable=False),
        sa.Column("display_name", sa.String(256), nullable=False),
        sa.Column("alias", sa.String(128), nullable=True),
        sa.Column("context_window", sa.Integer(), nullable=False, server_default="8192"),
        sa.Column("max_output_tokens", sa.Integer(), nullable=False, server_default="4096"),
        sa.Column(
            "thinking_levels",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'[]'::jsonb"),
        ),
        sa.Column("default_thinking_level", sa.String(32), nullable=True),
        sa.Column("supports_reasoning", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("supports_chat", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("supports_embeddings", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("supports_images", sa.Boolean(), nullable=True),
        sa.Column("supports_documents", sa.Boolean(), nullable=True),
        sa.Column("supports_tools", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column(
            "supports_structured_output",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column("supports_temperature", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column(
            "available_for_subagents",
            sa.Boolean(),
            nullable=False,
            server_default=sa.false(),
        ),
        sa.Column(
            "capabilities",
            postgresql.JSONB(),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
        sa.Column("source", sa.String(32), nullable=False, server_default="legacy"),
        sa.Column("is_configured", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("provider_id", "model_id", name="uq_model_provider_models_provider_model"),
    )
    op.create_index(
        "idx_model_provider_models_provider_configured",
        "model_provider_models",
        ["provider_id", "is_configured"],
    )

    # Existing bindings are the only reliable model source in the old schema.
    # Preserve them as editable provider models without inventing a vendor catalog.
    op.execute(
        sa.text(
            """
            INSERT INTO model_provider_models (
                id, provider_id, model_id, display_name, context_window,
                max_output_tokens, thinking_levels, default_thinking_level,
                supports_reasoning, supports_chat, supports_embeddings,
                supports_structured_output, supports_temperature, capabilities,
                source, is_configured
            )
            SELECT
                gen_random_uuid(),
                b.provider_id,
                b.model_name,
                b.model_name,
                COALESCE(NULLIF((b.parameters->>'context_window')::integer, 0), 8192),
                COALESCE(NULLIF((b.parameters->>'max_output_tokens')::integer, 0), 4096),
                CASE
                    WHEN b.parameters ? 'thinking_levels' THEN b.parameters->'thinking_levels'
                    ELSE '["off"]'::jsonb
                END,
                NULLIF(b.parameters->>'default_thinking_level', ''),
                b.purpose = 'question_split' AND COALESCE((b.parameters->>'supports_reasoning')::boolean, false),
                b.purpose = 'question_split',
                b.purpose = 'question_embedding',
                b.purpose = 'question_split' AND COALESCE((b.parameters->>'response_format')::text, '"json_object"') = '"json_object"',
                b.purpose = 'question_split',
                '{}'::jsonb,
                'legacy',
                true
            FROM model_bindings b
            ON CONFLICT (provider_id, model_id) DO UPDATE SET
                supports_chat = model_provider_models.supports_chat OR EXCLUDED.supports_chat,
                supports_embeddings = model_provider_models.supports_embeddings OR EXCLUDED.supports_embeddings
            """
        )
    )


def downgrade() -> None:
    """删除 model_provider_models 表、索引与两表新增的配置列。"""
    op.drop_index(
        "idx_model_provider_models_provider_configured",
        table_name="model_provider_models",
    )
    op.drop_table("model_provider_models")
    op.drop_column("model_provider_revisions", "model_configs")
    op.drop_column("model_provider_revisions", "headers_ciphertext")
    op.drop_column("model_provider_revisions", "api_style")
    op.drop_column("model_providers", "headers_ciphertext")
    op.drop_column("model_providers", "api_style")
