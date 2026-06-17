"""add archived parse status

Revision ID: 0008_add_archived_parse_status
Revises: 0007_add_dedup_hashes
Create Date: 2026-06-18
"""

from alembic import op


revision = "0008_add_archived_parse_status"
down_revision = "0007_add_dedup_hashes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TYPE parse_status_enum ADD VALUE IF NOT EXISTS 'archived'")


def downgrade() -> None:
    # PostgreSQL cannot safely remove enum values without rebuilding the type.
    # Keep downgrade as a no-op to avoid corrupting existing rows.
    pass
