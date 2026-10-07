"""Add non-recursive LLM binding fallbacks and virtual namespaces.

Revision ID: 0031_llm_binding_fallbacks
Revises: 0030_diagnostic_reserved_lease
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0031_llm_binding_fallbacks"
down_revision = "0030_diagnostic_reserved_lease"
branch_labels = None
depends_on = None


_NON_VECTOR_PURPOSES = ("llm_analyzer", "llm_auditor", "mineru_ocr")


def upgrade() -> None:
    """回填绑定命名空间并加非向量命名空间校验约束，新建 model_binding_fallbacks 表记录降级绑定。"""
    connection = op.get_bind()

    # Old rows use a vector-like namespace because the column predates managed
    # LLM bindings.  Rewrite only recognized non-vector purposes before adding
    # the invariant; custom purposes remain untouched for compatibility.
    connection.execute(
        sa.text(
            """
            UPDATE model_bindings
            SET embedding_version = 'none:' || purpose || ':' || id::text
            WHERE purpose IN :purposes
              AND embedding_version IS DISTINCT FROM
                  ('none:' || purpose || ':' || id::text)
            """
        ).bindparams(sa.bindparam("purposes", expanding=True)),
        {"purposes": _NON_VECTOR_PURPOSES},
    )
    # The binding table has deferred consistency triggers.  Drain their events
    # before altering the same table, otherwise PostgreSQL rejects the DDL.
    connection.execute(sa.text("SET CONSTRAINTS ALL IMMEDIATE"))
    op.create_check_constraint(
        "ck_model_bindings_non_vector_namespace",
        "model_bindings",
        "purpose NOT IN ('llm_analyzer', 'llm_auditor', 'mineru_ocr') "
        "OR embedding_version = 'none:' || purpose || ':' || id::text",
    )
    op.create_table(
        "model_binding_fallbacks",
        sa.Column("id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("binding_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "provider_revision_id", postgresql.UUID(as_uuid=True), nullable=False
        ),
        sa.Column("model_name", sa.String(256), nullable=False),
        sa.Column("parameters", postgresql.JSONB(), nullable=False),
        sa.Column("prompt_version", sa.String(128), nullable=False),
        sa.Column("output_schema_version", sa.String(128), nullable=False),
        sa.Column("approved_by", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.ForeignKeyConstraint(
            ["binding_id"],
            ["model_bindings.id"],
            name="fk_model_binding_fallbacks_binding",
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["provider_revision_id"],
            ["model_provider_revisions.id"],
            name="fk_model_binding_fallbacks_revision",
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint("binding_id", name="uq_model_binding_fallbacks_binding"),
        sa.CheckConstraint(
            "jsonb_typeof(parameters) = 'object'",
            name="ck_model_binding_fallbacks_parameters_object",
        ),
    )


def downgrade() -> None:
    """删除 model_binding_fallbacks 表与非向量命名空间校验约束。"""
    op.drop_table("model_binding_fallbacks")
    op.drop_constraint(
        "ck_model_bindings_non_vector_namespace",
        "model_bindings",
        type_="check",
    )
