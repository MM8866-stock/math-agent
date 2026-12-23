"""Let students mark mistakes from published results as corrected."""

import sqlalchemy as sa
from alembic import op

revision = "0093_learning_mistake_marks"
down_revision = "0092_grading_error_causes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "learning_mistake_marks",
        sa.Column("grading_id", sa.Uuid(), sa.ForeignKey("learning_gradings.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("item_index", sa.Integer(), primary_key=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("item_index >= 0", name="ck_learning_mistake_mark_index"),
    )


def downgrade() -> None:
    op.drop_table("learning_mistake_marks")
