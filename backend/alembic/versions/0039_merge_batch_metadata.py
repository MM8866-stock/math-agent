"""合并串行导入批次与题目元数据迁移分支。

Revision ID: 0039_merge_batch_metadata
Revises: 0038_import_batch_items, 0038_question_metadata

两个 0038 的表结构彼此独立；保留已部署批次分支及元数据分支的 revision 和
迁移语义，让任一已有 head 都能安全 upgrade head。此节点不增删业务数据。
"""

revision = "0039_merge_batch_metadata"
down_revision = ("0038_import_batch_items", "0038_question_metadata")
branch_labels = None
depends_on = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
