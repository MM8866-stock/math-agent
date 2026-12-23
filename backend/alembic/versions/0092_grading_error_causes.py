"""Record the knowledge catalog version used for grading, and backfill item fields for error causes."""

import sqlalchemy as sa
from alembic import op

revision = "0092_grading_error_causes"
down_revision = "0091_student_work_review"
branch_labels = None
depends_on = None

_NEW_KEYS = """'{"knowledge_ids": [], "error_cause": null, "pitfall_ids": [], "pitfalls": []}'::jsonb"""


def _rewrite(expression: str) -> None:
    # 逐题改写 JSONB，保持原有题序。
    op.execute(f"""
        UPDATE learning_gradings SET items = (
            SELECT jsonb_agg({expression} ORDER BY position)
            FROM jsonb_array_elements(items) WITH ORDINALITY AS rows(item, position)
        ) WHERE jsonb_array_length(items) > 0
    """)


def upgrade() -> None:
    op.add_column("learning_gradings", sa.Column(
        "taxonomy_version_id", sa.Uuid(),
        sa.ForeignKey("metadata_taxonomy_versions.id", name="fk_learning_gradings_taxonomy_version"),
    ))
    # 历史结果没有错因与目录编号，显式置空而不是按规则补猜。
    _rewrite(f"{_NEW_KEYS} || item")


def downgrade() -> None:
    _rewrite("item - 'knowledge_ids' - 'error_cause' - 'pitfall_ids' - 'pitfalls'")
    op.drop_column("learning_gradings", "taxonomy_version_id")
