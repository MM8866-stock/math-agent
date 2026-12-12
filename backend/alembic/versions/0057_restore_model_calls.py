"""恢复调用事实表。三角色设置与历史调用使用独立的生命周期。"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0057_restore_model_calls"
down_revision = "0056_three_model_roles"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 尚未切换的数据库经修正后的 0056 已保留原表、行和触发器。
    # 已执行早期 0056 的实例先补齐空表，再从自己的备份按 attempt_id 恢复数据。
    if sa.inspect(op.get_bind()).has_table("model_call_attempts"):
        return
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
    op.add_column(
        "model_call_attempts", sa.Column("aggregated_at", sa.DateTime(timezone=True))
    )
    for name, columns in (
        ("created", ["created_at", "attempt_id"]),
        ("purpose_created", ["purpose", "created_at", "attempt_id"]),
        ("task_created", ["task_id", "created_at"]),
    ):
        op.create_index(
            f"ix_model_call_attempts_{name}", "model_call_attempts", columns
        )
    op.create_index(
        "ix_model_call_attempts_unaggregated",
        "model_call_attempts",
        ["created_at"],
        postgresql_where=sa.text("aggregated_at IS NULL"),
    )
    op.add_column("model_call_attempts", sa.Column("input_tokens", sa.BigInteger()))
    op.add_column("model_call_attempts", sa.Column("output_tokens", sa.BigInteger()))
    op.add_column("model_call_attempts", sa.Column("provider_id", postgresql.UUID(as_uuid=True)))
    op.add_column("model_call_attempts", sa.Column("cost_micros", sa.BigInteger()))
    for column in ("input_tokens", "output_tokens", "cost_micros"):
        op.create_check_constraint(
            f"ck_model_call_attempts_{column}",
            "model_call_attempts",
            f"{column} IS NULL OR {column} >= 0",
        )
    op.create_index(
        "ix_model_call_attempts_operation_created",
        "model_call_attempts",
        ["operation", "created_at"],
    )
    op.add_column("model_call_attempts", sa.Column("trace_id", sa.String(32)))
    op.execute(
        """
        CREATE FUNCTION model_call_attempts_guard_price_backfill()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            IF to_regrole('math_agent_audit_maintenance') IS NOT NULL
               AND current_user = 'math_agent_audit_maintenance' THEN
                IF TG_OP = 'DELETE' THEN
                    RETURN OLD;
                END IF;
                RETURN NEW;
            END IF;
            IF TG_OP = 'UPDATE'
               AND OLD.cost_micros IS NULL
               AND NEW.cost_micros IS NOT NULL
               AND (to_jsonb(NEW) - 'cost_micros') = (to_jsonb(OLD) - 'cost_micros') THEN
                RETURN NEW;
            END IF;
            RAISE EXCEPTION 'model audit records are append-only';
        END;
        $$;
        """
    )
    op.execute("""
        CREATE TRIGGER trg_model_call_attempts_append_only BEFORE UPDATE OR DELETE
        ON model_call_attempts FOR EACH ROW EXECUTE FUNCTION model_call_attempts_guard_price_backfill()
    """)


def downgrade() -> None:
    # 修正后的 0056 同样使用这张表。回退修订标记时保留调用事实。
    pass
