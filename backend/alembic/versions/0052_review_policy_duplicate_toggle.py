"""为审核策略增加独立的重复判定开关 duplicate_detection_enabled。

Revision ID: 0052_review_dup_toggle
Revises: 0051_merge_auth_and_reference

历史策略默认保持开启（true），不改动既有相似候选阈值与自动重复阈值。
"""

from alembic import op
import sqlalchemy as sa

revision = "0052_review_dup_toggle"
down_revision = "0051_merge_auth_and_reference"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "review_policies",
        sa.Column(
            "duplicate_detection_enabled",
            sa.Boolean(),
            nullable=False,
            server_default=sa.text("true"),
        ),
    )


def downgrade() -> None:
    op.drop_column("review_policies", "duplicate_detection_enabled")
