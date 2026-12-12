"""为绑定测试保留正在执行的标识，允许切换前显式重建派生索引。"""

from alembic import op
import sqlalchemy as sa

revision = "0055_binding_probe_token"
down_revision = "0054_review_split_thinking"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("model_bindings", sa.Column("test_run_id", sa.Uuid(), nullable=True))


def downgrade() -> None:
    op.drop_column("model_bindings", "test_run_id")
