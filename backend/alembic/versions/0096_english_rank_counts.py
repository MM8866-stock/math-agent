"""按题维护英语词族和固定搭配排行投影，升级后执行 rebuild-english-rankings。"""

from alembic import op
import sqlalchemy as sa

revision = "0096_english_rank_counts"
down_revision = "0095_paper_source_raw"
branch_labels = None
depends_on = None


def question():
    return sa.Column(
        "question_id",
        sa.Uuid(),
        sa.ForeignKey("questions.id", ondelete="CASCADE"),
        primary_key=True,
    )


def upgrade():
    op.create_table(
        "english_rank_snapshot",
        *(
            sa.Column(key, sa.Text(), primary_key=True)
            for key in ("kind", "term", "category")
        ),
        sa.Column("detail", sa.Text(), nullable=False),
        *(
            sa.Column(key, sa.Integer(), nullable=False)
            for key in ("paper_count", "question_count", "total_count", "tested_count")
        ),
    )
    op.create_table(
        "english_family_counts",
        question(),
        sa.Column("headword", sa.Text(collation="C"), primary_key=True),
        sa.Column("total", sa.Integer(), nullable=False),
        sa.Column("tested", sa.Integer(), nullable=False),
        *(
            sa.Column(name, sa.ARRAY(sa.Text()), nullable=name.startswith("tested_"))
            for name in ("members", "tested_members", "positions", "tested_positions")
        ),
    )
    op.create_table(
        "english_collocation_counts",
        question(),
        sa.Column("collocation_key", sa.Text(), primary_key=True),
        sa.Column("category", sa.Text(), primary_key=True),
        sa.Column("displays", sa.ARRAY(sa.Text()), nullable=False),
        sa.Column("tested_displays", sa.ARRAY(sa.Text())),
    )


def downgrade():
    op.drop_table("english_rank_snapshot")
    op.drop_table("english_collocation_counts")
    op.drop_table("english_family_counts")
