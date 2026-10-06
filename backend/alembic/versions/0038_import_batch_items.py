"""Two-stage serial import manifests.

Revision ID: 0038_import_batch_items
Revises: 0037_model_usage_cost
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql as pg

revision = "0038_import_batch_items"
down_revision = "0037_model_usage_cost"
branch_labels = None
depends_on = None

execution = pg.ENUM(
    "idle",
    "running",
    "paused",
    "completed",
    "cancelled",
    name="import_batch_execution_status_enum",
    create_type=False,
)
item_status = pg.ENUM(
    "discovered",
    "duplicate",
    "restricted",
    "queued",
    "running",
    "awaiting_review",
    "failed",
    "skipped",
    "cancelled",
    name="import_batch_item_status_enum",
    create_type=False,
)


def upgrade() -> None:
    with op.get_context().autocommit_block():
        execution.create(op.get_bind(), checkfirst=True)
        item_status.create(op.get_bind(), checkfirst=True)
    op.add_column(
        "import_batches",
        sa.Column("execution_status", execution, nullable=False, server_default="idle"),
    )
    op.add_column("import_batches", sa.Column("execution_error", pg.JSONB()))
    for name in ("started_at", "paused_at", "completed_at"):
        op.add_column("import_batches", sa.Column(name, sa.DateTime(timezone=True)))
    op.create_index(
        "idx_import_batches_execution_status",
        "import_batches",
        ["execution_status", "updated_at"],
    )
    op.create_table(
        "import_batch_items",
        sa.Column("id", pg.UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "batch_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("import_batches.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("source_order", sa.Integer(), nullable=False),
        sa.Column("source_url", sa.String(1024), nullable=False),
        sa.Column("canonical_url", sa.String(1024)),
        sa.Column("source_external_id", sa.String(255)),
        sa.Column("paper_title", sa.String(512)),
        sa.Column(
            "paper_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("papers.id", ondelete="SET NULL"),
        ),
        sa.Column(
            "job_id",
            pg.UUID(as_uuid=True),
            sa.ForeignKey("import_jobs.id", ondelete="SET NULL"),
        ),
        sa.Column("status", item_status, nullable=False, server_default="discovered"),
        sa.Column("error_code", sa.String(64)),
        sa.Column("error_detail", pg.JSONB()),
        sa.Column("version", sa.Integer(), nullable=False, server_default="1"),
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
        sa.UniqueConstraint(
            "batch_id", "source_order", name="uq_import_batch_items_batch_order"
        ),
    )
    op.create_index(
        "uq_import_batch_items_one_running",
        "import_batch_items",
        ["batch_id"],
        unique=True,
        postgresql_where=sa.text("status = 'running'"),
    )
    op.create_index(
        "idx_import_batch_items_batch_status_order",
        "import_batch_items",
        ["batch_id", "status", "source_order"],
    )


def downgrade() -> None:
    op.drop_index(
        "idx_import_batch_items_batch_status_order", table_name="import_batch_items"
    )
    op.drop_index("uq_import_batch_items_one_running", table_name="import_batch_items")
    op.drop_table("import_batch_items")
    op.drop_index("idx_import_batches_execution_status", table_name="import_batches")
    for name in (
        "completed_at",
        "paused_at",
        "started_at",
        "execution_error",
        "execution_status",
    ):
        op.drop_column("import_batches", name)
    item_status.drop(op.get_bind())
    execution.drop(op.get_bind())
