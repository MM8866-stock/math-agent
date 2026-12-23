"""保留组卷网详情页原始分类及采集时间。降级会删除已采集的原始分类。"""

from alembic import op
import sqlalchemy as sa

revision = "0095_paper_source_raw"
down_revision = "0094_english_lookup_indexes"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("papers", sa.Column("source_raw_grade", sa.String(length=64), nullable=True))
    op.add_column("papers", sa.Column("source_raw_exam_type", sa.String(length=128), nullable=True))
    op.add_column("papers", sa.Column("source_raw_province", sa.String(length=128), nullable=True))
    op.add_column("papers", sa.Column("source_info_date", sa.String(length=32), nullable=True))
    op.add_column("papers", sa.Column("source_raw_captured_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("papers", "source_raw_captured_at")
    op.drop_column("papers", "source_info_date")
    op.drop_column("papers", "source_raw_province")
    op.drop_column("papers", "source_raw_exam_type")
    op.drop_column("papers", "source_raw_grade")
