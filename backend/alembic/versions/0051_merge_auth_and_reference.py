"""合并浏览器认证与难度参考集迁移分支。

Revision ID: 0051_merge_auth_and_reference
Revises: 0050_difficulty_reference_sets, 0048_browser_auth

保留两支既有 revision 及其表结构语义，让任一已有 head 都能 upgrade head。
此合并节点不增删表结构或业务数据；两支迁移仍各自负责 upgrade/downgrade。
"""

revision = "0051_merge_auth_and_reference"
down_revision = ("0050_difficulty_reference_sets", "0048_browser_auth")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
