"""Add append-only model call metadata and audit mutation guards.

Revision ID: 0029_model_call_attempts
Revises: 0028_diagnostic_budgets
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0029_model_call_attempts"
down_revision = "0028_diagnostic_budgets"
branch_labels = None
depends_on = None


_AUDIT_GUARD_FUNCTION = "model_hub_guard_audit_mutation"
_MAINTENANCE_ROLE = "math_agent_audit_maintenance"


def _create_audit_guard() -> None:
    """只允许部署受控维护角色清理 append-only 审计数据。"""

    op.execute(
        f"""
        CREATE FUNCTION {_AUDIT_GUARD_FUNCTION}()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF to_regrole('{_MAINTENANCE_ROLE}') IS NOT NULL
               AND current_user = '{_MAINTENANCE_ROLE}' THEN
                IF TG_OP = 'DELETE' THEN
                    RETURN OLD;
                END IF;
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'model audit records are append-only';
        END;
        $$;
        """
    )
    for table_name, trigger_name in (
        ("audit_events", "trg_audit_events_append_only"),
        ("model_call_attempts", "trg_model_call_attempts_append_only"),
    ):
        op.execute(
            f"""
            CREATE TRIGGER {trigger_name}
            BEFORE UPDATE OR DELETE ON {table_name}
            FOR EACH ROW EXECUTE FUNCTION {_AUDIT_GUARD_FUNCTION}();
            """
        )


def upgrade() -> None:
    """新建 model_call_attempts 表及索引，并给 model_call_attempts、audit_events 加只允许追加的触发器。"""
    op.create_table(
        "model_call_attempts",
        sa.Column("attempt_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("logical_call_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("purpose", sa.String(64), nullable=False),
        sa.Column("binding_id", postgresql.UUID(as_uuid=True)),
        sa.Column("revision_id", postgresql.UUID(as_uuid=True)),
        sa.Column("model", sa.String(256), nullable=False),
        sa.Column("operation", sa.String(64), nullable=False),
        sa.Column("status", sa.String(64), nullable=False),
        sa.Column("duration_ms", sa.BigInteger(), nullable=False),
        sa.Column("token_usage", sa.BigInteger()),
        sa.Column(
            "usage_estimated",
            sa.Boolean(),
            nullable=False,
            server_default=sa.true(),
        ),
        sa.Column("fallback_reason", sa.String(64)),
        sa.Column("task_id", postgresql.UUID(as_uuid=True)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "char_length(purpose) BETWEEN 1 AND 64",
            name="ck_model_call_attempts_purpose",
        ),
        sa.CheckConstraint(
            "char_length(model) BETWEEN 1 AND 256",
            name="ck_model_call_attempts_model",
        ),
        sa.CheckConstraint(
            "char_length(operation) BETWEEN 1 AND 64",
            name="ck_model_call_attempts_operation",
        ),
        sa.CheckConstraint(
            "char_length(status) BETWEEN 1 AND 64",
            name="ck_model_call_attempts_status",
        ),
        sa.CheckConstraint(
            "duration_ms >= 0",
            name="ck_model_call_attempts_duration",
        ),
        sa.CheckConstraint(
            "token_usage IS NULL OR token_usage >= 0",
            name="ck_model_call_attempts_usage",
        ),
        sa.CheckConstraint(
            "token_usage IS NOT NULL OR usage_estimated",
            name="ck_model_call_attempts_usage_estimated",
        ),
    )
    op.create_index(
        "ix_model_call_attempts_logical_created",
        "model_call_attempts",
        ["logical_call_id", "created_at"],
    )
    op.create_index(
        "ix_model_call_attempts_purpose_status_created",
        "model_call_attempts",
        ["purpose", "status", "created_at"],
    )
    op.create_index(
        "ix_model_call_attempts_binding_created",
        "model_call_attempts",
        ["binding_id", "created_at"],
    )
    _create_audit_guard()


def downgrade() -> None:
    """删除两张表的追加保护触发器与守卫函数、索引及 model_call_attempts 表。"""
    op.execute("DROP TRIGGER trg_model_call_attempts_append_only ON model_call_attempts")
    op.execute("DROP TRIGGER trg_audit_events_append_only ON audit_events")
    op.execute(f"DROP FUNCTION {_AUDIT_GUARD_FUNCTION}()")
    op.drop_index(
        "ix_model_call_attempts_binding_created",
        table_name="model_call_attempts",
    )
    op.drop_index(
        "ix_model_call_attempts_purpose_status_created",
        table_name="model_call_attempts",
    )
    op.drop_index(
        "ix_model_call_attempts_logical_created",
        table_name="model_call_attempts",
    )
    op.drop_table("model_call_attempts")
