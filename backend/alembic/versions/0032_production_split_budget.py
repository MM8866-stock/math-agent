"""Persistent production split budgets; no cascading job-deletion reset.

Revision ID: 0032_production_split_budget
Revises: 0031_llm_binding_fallbacks
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

revision = "0032_production_split_budget"
down_revision = "0031_llm_binding_fallbacks"
branch_labels = None
depends_on = None


def upgrade():
    """新建 production_split_budget_counters、production_split_attempts、production_split_runtime_reservations 三张表及唯一/查询索引，持久化生产切分预算。"""
    op.create_table(
        "production_split_budget_counters",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("scope", sa.String(16), nullable=False),
        sa.Column("scope_id", UUID(as_uuid=True), nullable=False),
        sa.Column("budget_date", sa.Date()),
        sa.Column(
            "reserved_units", sa.BigInteger(), nullable=False, server_default="0"
        ),
        sa.Column("charged_units", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column("limit_units", sa.BigInteger(), nullable=False),
        sa.Column(
            "reserved_runtime_ms", sa.BigInteger(), nullable=False, server_default="0"
        ),
        sa.Column(
            "charged_runtime_ms", sa.BigInteger(), nullable=False, server_default="0"
        ),
        sa.Column(
            "runtime_limit_ms", sa.BigInteger(), nullable=False, server_default="0"
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.CheckConstraint(
            "scope IN ('global_day', 'actor_day', 'batch', 'job')",
            name="ck_split_counters_scope",
        ),
        sa.CheckConstraint(
            "(scope IN ('global_day', 'actor_day')) = (budget_date IS NOT NULL)",
            name="ck_split_counters_date",
        ),
        sa.CheckConstraint(
            "reserved_units >= 0 AND charged_units >= 0 AND limit_units > 0",
            name="ck_split_counters_units",
        ),
        sa.CheckConstraint(
            "reserved_runtime_ms >= 0 AND charged_runtime_ms >= 0 AND runtime_limit_ms >= 0",
            name="ck_split_counters_runtime",
        ),
    )
    op.create_index(
        "uq_split_counters_day",
        "production_split_budget_counters",
        ["scope", "scope_id", "budget_date"],
        unique=True,
        postgresql_where=sa.text("budget_date IS NOT NULL"),
    )
    op.create_index(
        "uq_split_counters_lifetime",
        "production_split_budget_counters",
        ["scope", "scope_id"],
        unique=True,
        postgresql_where=sa.text("budget_date IS NULL"),
    )
    op.create_table(
        "production_split_attempts",
        sa.Column("attempt_id", UUID(as_uuid=True), primary_key=True),
        *[
            sa.Column(name, UUID(as_uuid=True), nullable=False)
            for name in (
                "logical_call_id",
                "job_id",
                "batch_id",
                "actor_id",
                "owner_token",
            )
        ],
        sa.Column("window_hash", sa.String(64), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("budget_date", sa.Date(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="reserved"),
        sa.Column("reserved_units", sa.BigInteger(), nullable=False),
        sa.Column("charged_units", sa.BigInteger()),
        sa.Column("permit_lease_until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("receipt_hash", sa.String(64)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("dispatch_started_at", sa.DateTime(timezone=True)),
        sa.Column("settled_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "state IN ('reserved', 'dispatching', 'settled', 'unknown', 'released')",
            name="ck_split_attempts_state",
        ),
        sa.CheckConstraint(
            "reserved_units > 0 AND (charged_units IS NULL OR charged_units >= 0)",
            name="ck_split_attempts_units",
        ),
        sa.CheckConstraint(
            "char_length(request_hash) = 64 AND char_length(window_hash) = 64",
            name="ck_split_attempts_hashes",
        ),
        sa.CheckConstraint(
            "receipt_hash IS NULL OR char_length(receipt_hash) = 64",
            name="ck_split_attempts_receipt",
        ),
        sa.CheckConstraint(
            "(state IN ('settled', 'unknown')) = (charged_units IS NOT NULL)",
            name="ck_split_attempts_settlement",
        ),
        sa.CheckConstraint(
            "state NOT IN ('settled', 'unknown') OR receipt_hash IS NOT NULL",
            name="ck_split_attempts_terminal_receipt",
        ),
    )
    op.create_index(
        "ix_split_attempts_job_window",
        "production_split_attempts",
        ["job_id", "window_hash"],
    )
    op.create_index(
        "ix_split_attempts_state_lease",
        "production_split_attempts",
        ["state", "permit_lease_until"],
    )
    op.create_index(
        "ix_split_attempts_logical", "production_split_attempts", ["logical_call_id"]
    )
    op.create_table(
        "production_split_runtime_reservations",
        sa.Column("logical_call_id", UUID(as_uuid=True), primary_key=True),
        sa.Column("job_id", UUID(as_uuid=True), nullable=False),
        sa.Column("owner_token", UUID(as_uuid=True), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="running"),
        sa.Column("reserved_ms", sa.BigInteger(), nullable=False),
        sa.Column("charged_ms", sa.BigInteger()),
        *[
            sa.Column(name, sa.DateTime(timezone=True), nullable=False)
            for name in ("started_at", "deadline_at", "lease_until")
        ],
        sa.Column("settled_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(
            "state IN ('running', 'settled', 'unknown')", name="ck_split_runtime_state"
        ),
        sa.CheckConstraint(
            "reserved_ms > 0 AND reserved_ms <= 60000 AND (charged_ms IS NULL OR charged_ms >= 0)",
            name="ck_split_runtime_units",
        ),
        sa.CheckConstraint(
            "(state IN ('settled', 'unknown')) = (charged_ms IS NOT NULL)",
            name="ck_split_runtime_settlement",
        ),
    )
    op.create_index(
        "uq_split_runtime_job_running",
        "production_split_runtime_reservations",
        ["job_id"],
        unique=True,
        postgresql_where=sa.text("state = 'running'"),
    )
    op.create_index(
        "ix_split_runtime_state_lease",
        "production_split_runtime_reservations",
        ["state", "lease_until"],
    )


def downgrade():
    # Empty pre-release databases may roll back; never erase spend, unknown
    # requests or a live runtime. Lock before checking to fence new allocations.
    """加咨询锁与表锁后删除三张生产切分预算表。"""
    connection = op.get_bind()
    connection.execute(sa.text("SELECT pg_advisory_xact_lock(1296585552)"))
    connection.execute(
        sa.text(
            "LOCK TABLE production_split_budget_counters, production_split_attempts, "
            "production_split_runtime_reservations IN ACCESS EXCLUSIVE MODE"
        )
    )
    for table in (
        "production_split_budget_counters",
        "production_split_attempts",
        "production_split_runtime_reservations",
    ):
        if connection.execute(
            sa.text(f"SELECT EXISTS(SELECT 1 FROM {table})")
        ).scalar_one():
            raise RuntimeError(
                "Production split ledgers require a retention-aware maintenance migration"
            )
    op.drop_table("production_split_runtime_reservations")
    op.drop_table("production_split_attempts")
    op.drop_table("production_split_budget_counters")
