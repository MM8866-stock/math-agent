"""Create manual override tables for English curriculum levels and word families."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0101_english_lexicon_overrides"
down_revision = "0100_english_manual_grade"
branch_labels = None
depends_on = None

_CURRICULUM_LEVELS_SQL = (
    "('primary', 'junior', 'senior_required', 'senior_elective', 'unlisted')"
)


def upgrade() -> None:
    op.create_table(
        "english_curriculum_overrides",
        sa.Column("lemma", sa.Text(), nullable=False),
        sa.Column("curriculum_level", sa.String(32), nullable=False),
        sa.Column("updated_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("lemma", name="pk_english_curriculum_overrides"),
        sa.CheckConstraint(
            "length(lemma) > 0 AND lemma = lower(lemma)",
            name="ck_english_curriculum_overrides_lemma_lower",
        ),
        sa.CheckConstraint(
            f"curriculum_level IN {_CURRICULUM_LEVELS_SQL}",
            name="ck_english_curriculum_overrides_level",
        ),
    )
    op.create_table(
        "english_family_overrides",
        sa.Column("lemma", sa.Text(), nullable=False),
        sa.Column("headword", sa.Text(), nullable=False),
        sa.Column("updated_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.PrimaryKeyConstraint("lemma", name="pk_english_family_overrides"),
        sa.CheckConstraint(
            "length(lemma) > 0 AND lemma = lower(lemma)",
            name="ck_english_family_overrides_lemma_lower",
        ),
        sa.CheckConstraint(
            "length(headword) > 0 AND headword = lower(headword)",
            name="ck_english_family_overrides_headword_lower",
        ),
    )


def downgrade() -> None:
    op.drop_table("english_family_overrides")
    op.drop_table("english_curriculum_overrides")
