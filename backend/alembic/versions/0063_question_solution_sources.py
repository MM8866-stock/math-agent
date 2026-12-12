"""保留组卷网正式题每次出现对应的完整解析图引用。"""

from alembic import op
import sqlalchemy as sa

revision = "0063_question_solution_sources"
down_revision = "0062_detached_batch_creator"
branch_labels = None
depends_on = None

_TABLE = "question_solution_sources"


def upgrade() -> None:
    op.create_table(
        _TABLE,
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("question_id", sa.Uuid(), nullable=False),
        sa.Column("candidate_id", sa.Uuid(), nullable=False),
        sa.Column("artifact_id", sa.Uuid(), nullable=False),
        sa.Column("question_key", sa.String(64), nullable=False),
        sa.Column("bundle_hash", sa.String(64), nullable=False),
        sa.Column("image_sha256", sa.String(64), nullable=False),
        sa.ForeignKeyConstraint(["question_id"], ["questions.id"], ondelete="CASCADE",
                                name="fk_question_solution_sources_question"),
        sa.ForeignKeyConstraint(["candidate_id"], ["question_candidates.id"], ondelete="RESTRICT",
                                name="fk_question_solution_sources_candidate"),
        sa.ForeignKeyConstraint(["artifact_id"], ["processing_artifacts.id"], ondelete="RESTRICT",
                                name="fk_question_solution_sources_artifact"),
        sa.UniqueConstraint("candidate_id", name="uq_question_solution_sources_candidate"),
        sa.CheckConstraint(
            "bundle_hash ~ '^[0-9a-f]{64}$' AND image_sha256 ~ '^[0-9a-f]{64}$'",
            name="ck_question_solution_sources_hashes",
        ),
    )
    op.create_index("idx_question_solution_sources_question", _TABLE, ["question_id"])
    op.create_index("idx_question_solution_sources_artifact", _TABLE, ["artifact_id"])


def downgrade() -> None:
    if op.get_bind().scalar(sa.text("SELECT EXISTS (SELECT 1 FROM question_solution_sources)")):
        raise RuntimeError("Cannot drop retained solution sources")
    op.drop_table(_TABLE)
