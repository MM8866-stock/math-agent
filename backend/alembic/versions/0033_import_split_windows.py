"""Immutable source-bound split checkpoints.

Revision ID: 0033_import_split_windows
Revises: 0032_production_split_budget
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID

revision = "0033_import_split_windows"
down_revision = "0032_production_split_budget"
branch_labels = None
depends_on = None


def upgrade():
    """新建 import_split_windows 表及其运行中唯一索引，记录不可变的来源绑定切分检查点。"""
    op.create_table(
        "import_split_windows",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "job_id",
            UUID(as_uuid=True),
            sa.ForeignKey("import_jobs.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("plan_version", sa.String(32), nullable=False),
        *[
            sa.Column(name, sa.String(64), nullable=False)
            for name in ("window_hash", "source_hash", "config_hash")
        ],
        sa.Column("core", JSONB, nullable=False),
        sa.Column("visible", JSONB, nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("execution_token", UUID(as_uuid=True)),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("attempts_used", sa.Integer(), nullable=False, server_default="0"),
        sa.Column(
            "consumed_units", sa.BigInteger(), nullable=False, server_default="0"
        ),
        sa.Column("runtime_ms", sa.BigInteger(), nullable=False, server_default="0"),
        sa.Column(
            "result_artifact_id",
            UUID(as_uuid=True),
            sa.ForeignKey("processing_artifacts.id", ondelete="RESTRICT"),
        ),
        sa.Column(
            "superseded_by",
            UUID(as_uuid=True),
            sa.ForeignKey("import_split_windows.id", ondelete="SET NULL"),
        ),
        sa.Column("last_error_code", sa.String(64)),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint("job_id", "window_hash", name="uq_import_split_job_window"),
        sa.CheckConstraint(
            "state IN ('pending', 'running', 'validated', 'failed', 'superseded', 'cancelled')",
            name="ck_import_split_state",
        ),
        sa.CheckConstraint(
            "attempts_used >= 0 AND attempts_used <= 3 AND consumed_units >= 0 AND runtime_ms >= 0",
            name="ck_import_split_counters",
        ),
        sa.CheckConstraint(
            "char_length(window_hash) = 64 AND char_length(source_hash) = 64 AND char_length(config_hash) = 64",
            name="ck_import_split_hashes",
        ),
        sa.CheckConstraint(
            "state <> 'validated' OR result_artifact_id IS NOT NULL",
            name="ck_import_split_result",
        ),
    )
    op.create_index(
        "uq_import_split_running",
        "import_split_windows",
        ["job_id"],
        unique=True,
        postgresql_where=sa.text("state = 'running'"),
    )


def downgrade():
    """加表锁后删除 import_split_windows 表。"""
    db = op.get_bind()
    db.execute(sa.text("LOCK TABLE import_split_windows IN ACCESS EXCLUSIVE MODE"))
    if db.execute(
        sa.text("SELECT EXISTS(SELECT 1 FROM import_split_windows)")
    ).scalar_one():
        raise RuntimeError(
            "Split checkpoints require retention-aware maintenance before downgrade"
        )
    op.drop_table("import_split_windows")
