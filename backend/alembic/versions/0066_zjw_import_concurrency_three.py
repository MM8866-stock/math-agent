"""Drop uq_import_batch_items_one_running to allow up to 3 concurrent ZJW items."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0066_zjw_import_concurrency_3"
down_revision = "0065_zjw_solution_backfill"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.drop_index("uq_import_batch_items_one_running", table_name="import_batch_items")


def downgrade() -> None:
    op.create_index(
        "uq_import_batch_items_one_running",
        "import_batch_items",
        ["batch_id"],
        unique=True,
        postgresql_where=sa.text("status = 'running'"),
    )
