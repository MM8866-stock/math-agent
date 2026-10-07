"""add import batches

Revision ID: 0011_import_batches
Revises: 0010_target_step
Create Date: 2026-06-20
"""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql


revision = "0011_import_batches"
down_revision = "0010_target_step"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """新建 import_batches 表，并给 files 增加 import_batch_id 外键与索引。"""
    op.create_table(
        "import_batches",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tenant_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("name", sa.String(length=256), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "idx_import_batches_tenant_updated",
        "import_batches",
        ["tenant_id", "updated_at"],
        unique=False,
    )
    op.create_index(
        "idx_import_batches_user_updated",
        "import_batches",
        ["user_id", "updated_at"],
        unique=False,
    )
    op.add_column(
        "files",
        sa.Column("import_batch_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_files_import_batch_id",
        "files",
        "import_batches",
        ["import_batch_id"],
        ["id"],
    )
    op.create_index(
        "idx_files_import_batch",
        "files",
        ["import_batch_id", "updated_at"],
        unique=False,
    )


def downgrade() -> None:
    """删除 files 的批次索引、外键与列，再删除 import_batches 表。"""
    op.drop_index("idx_files_import_batch", table_name="files")
    op.drop_constraint("fk_files_import_batch_id", "files", type_="foreignkey")
    op.drop_column("files", "import_batch_id")
    op.drop_index("idx_import_batches_user_updated", table_name="import_batches")
    op.drop_index("idx_import_batches_tenant_updated", table_name="import_batches")
    op.drop_table("import_batches")
