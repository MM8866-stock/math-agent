"""将图数差异核图凭证绑定到两道历史题。"""

from alembic import op
import sqlalchemy as sa

revision = "0083_reviewed_figure_pair_proofs"
down_revision = "0082_import_semantic_bucket"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "reviewed_figure_pair_proofs",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("digest", sa.CHAR(64), nullable=False, unique=True),
        sa.Column("short_question_id", sa.UUID(), sa.ForeignKey("questions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("long_question_id", sa.UUID(), sa.ForeignKey("questions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("short_figure_count", sa.Integer(), nullable=False),
        sa.Column("long_figure_count", sa.Integer(), nullable=False),
        sa.Column("identity_version", sa.Text(), nullable=False),
        sa.Column("figure_version", sa.Text(), nullable=False),
        sa.Column("source", sa.Text(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.CheckConstraint("digest ~ '^[0-9a-f]{64}$'", name="ck_reviewed_pair_digest"),
        sa.CheckConstraint("short_question_id <> long_question_id", name="ck_reviewed_pair_questions"),
        sa.CheckConstraint("0 <= short_figure_count AND short_figure_count < long_figure_count",
                           name="ck_reviewed_pair_counts"),
    )


def downgrade() -> None:
    op.drop_table("reviewed_figure_pair_proofs")
