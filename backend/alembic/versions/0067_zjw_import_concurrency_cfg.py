"""Add zjw_import_concurrency_config singleton table (default concurrency 2)."""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "0067_zjw_import_concurrency_cfg"
down_revision = "0066_zjw_import_concurrency_3"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "zjw_import_concurrency_config",
        sa.Column("id", sa.SmallInteger(), server_default=sa.text("1"), nullable=False),
        sa.Column("max_concurrency", sa.SmallInteger(), server_default=sa.text("2"), nullable=False),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("id = 1", name="ck_zjw_import_concurrency_singleton"),
        sa.CheckConstraint(
            "max_concurrency >= 1 AND max_concurrency <= 4",
            name="ck_zjw_import_concurrency_range",
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.execute(
        sa.text(
            "INSERT INTO zjw_import_concurrency_config (id, max_concurrency) VALUES (1, 2)"
        )
    )


def downgrade() -> None:
    op.drop_table("zjw_import_concurrency_config")
