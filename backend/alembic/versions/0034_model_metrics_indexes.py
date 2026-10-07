"""Bounded metric queries, explicit logical outcomes and incremental retention.

Revision ID: 0034_model_metrics_indexes
Revises: 0033_import_split_windows
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "0034_model_metrics_indexes"
down_revision = "0033_import_split_windows"
branch_labels = None
depends_on = None


def upgrade():
    """给 model_call_attempts 增加逻辑结果列与索引，新建 model_call_outcomes、model_metric_daily 表及追加保护与维护触发器。"""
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
    op.create_index("ix_audit_events_created", "audit_events", ["created_at", "id"])
    op.create_table(
        "model_call_outcomes",
        sa.Column("logical_call_id", UUID(as_uuid=True), primary_key=True),
        sa.Column("purpose", sa.String(64), nullable=False),
        sa.Column("binding_id", UUID(as_uuid=True)),
        sa.Column("revision_id", UUID(as_uuid=True)),
        sa.Column("model", sa.String(256), nullable=False),
        sa.Column("operation", sa.String(64), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("error_code", sa.String(64)),
        sa.Column("duration_ms", sa.BigInteger(), nullable=False),
        sa.Column("fallback_reason", sa.String(64)),
        sa.Column("task_id", UUID(as_uuid=True)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.clock_timestamp(),
        ),
        sa.Column("aggregated_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "status IN ('succeeded', 'failed', 'cancelled', 'rejected')",
            name="ck_model_call_outcomes_status",
        ),
        sa.CheckConstraint("duration_ms >= 0", name="ck_model_call_outcomes_duration"),
    )
    op.create_index(
        "ix_model_call_outcomes_created",
        "model_call_outcomes",
        ["created_at", "logical_call_id"],
    )
    op.create_index(
        "ix_model_call_outcomes_purpose_created",
        "model_call_outcomes",
        ["purpose", "created_at", "logical_call_id"],
    )
    op.create_index(
        "ix_model_call_outcomes_unaggregated",
        "model_call_outcomes",
        ["created_at"],
        postgresql_where=sa.text("aggregated_at IS NULL"),
    )
    op.execute(
        "CREATE TRIGGER trg_model_call_outcomes_append_only BEFORE UPDATE OR DELETE ON model_call_outcomes FOR EACH ROW EXECUTE FUNCTION model_hub_guard_audit_mutation()"
    )
    op.create_table(
        "model_metric_daily",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("purpose", sa.String(64), nullable=False),
        sa.Column("revision_id", UUID(as_uuid=True)),
        sa.Column("model", sa.String(256), nullable=False),
        sa.Column("operation", sa.String(64), nullable=False),
        *[
            sa.Column(name, sa.BigInteger(), nullable=False, server_default="0")
            for name in (
                "attempts",
                "duration_sum_ms",
                "total_tokens",
                "known_usage_count",
                "unknown_usage_count",
                "estimated_usage_count",
                "succeeded_calls",
                "failed_calls",
                "cancelled_calls",
                "rejected_calls",
            )
        ],
        sa.Column("aggregated_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "attempts >= 0 AND duration_sum_ms >= 0 AND total_tokens >= 0 AND known_usage_count >= 0 AND unknown_usage_count >= 0 AND estimated_usage_count >= 0 AND succeeded_calls >= 0 AND failed_calls >= 0 AND cancelled_calls >= 0 AND rejected_calls >= 0",
            name="ck_model_metric_daily_counts",
        ),
    )
    op.create_index(
        "uq_model_metric_daily_group",
        "model_metric_daily",
        ["day", "purpose", "revision_id", "model", "operation"],
        unique=True,
        postgresql_nulls_not_distinct=True,
    )
    # No role, password, membership or DELETE grant is created by a migration.
    op.execute("""
        CREATE FUNCTION model_metrics_guard_maintenance() RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            IF current_user <> 'math_agent_audit_maintenance' THEN
                RAISE EXCEPTION 'model metrics require maintenance role';
            END IF;
            IF TG_OP = 'DELETE' THEN RETURN OLD; END IF;
            RETURN NEW;
        END;
        $$;
        CREATE TRIGGER trg_model_metric_daily_maintenance BEFORE INSERT OR UPDATE OR DELETE
        ON model_metric_daily FOR EACH ROW EXECUTE FUNCTION model_metrics_guard_maintenance();
    """)


def downgrade():
    """锁表后删除 model_metric_daily、model_call_outcomes 表与维护函数/触发器，并撤销新增列与索引。"""
    db = op.get_bind()
    db.execute(
        sa.text(
            "LOCK TABLE model_call_outcomes, model_metric_daily IN ACCESS EXCLUSIVE MODE"
        )
    )
    if db.scalar(
        sa.text(
            "SELECT EXISTS(SELECT 1 FROM model_call_outcomes) OR EXISTS(SELECT 1 FROM model_metric_daily)"
        )
    ):
        raise RuntimeError(
            "Model metrics require retention-aware maintenance before downgrade"
        )
    op.drop_table("model_metric_daily")
    op.drop_table("model_call_outcomes")
    op.execute("DROP FUNCTION model_metrics_guard_maintenance()")
    for name in ("created", "purpose_created", "task_created", "unaggregated"):
        op.drop_index(
            f"ix_model_call_attempts_{name}", table_name="model_call_attempts"
        )
    op.drop_index("ix_audit_events_created", table_name="audit_events")
    op.drop_column("model_call_attempts", "aggregated_at")
