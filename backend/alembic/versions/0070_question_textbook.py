"""Add versioned Shanghai textbook associations for formal questions."""

import sqlalchemy as sa
from alembic import op

revision = "0070_question_textbook"
down_revision = "0069_add_paper_school"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "question_textbook_revisions",
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("question_id", sa.Uuid(), sa.ForeignKey("questions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("textbook_key", sa.String(32), nullable=False),
        sa.Column("catalog_version", sa.String(32), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("question_version", sa.Integer(), nullable=False),
        sa.Column("content_fingerprint", sa.String(64), nullable=False),
        sa.Column("is_current", sa.Boolean(), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("source", sa.String(12), nullable=False),
        sa.Column("actor_id", sa.Uuid()),
        sa.Column("reason", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("question_id", "textbook_key", "revision", name="uq_question_textbook_revision"),
        sa.CheckConstraint("revision > 0 AND question_version > 0", name="ck_question_textbook_version"),
        sa.CheckConstraint("state IN ('linked', 'skipped')", name="ck_question_textbook_state"),
        sa.CheckConstraint("source IN ('manual', 'ai')", name="ck_question_textbook_source"),
    )
    op.create_index(
        "uq_question_textbook_current", "question_textbook_revisions", ["question_id", "textbook_key"],
        unique=True, postgresql_where=sa.text("is_current"),
    )
    op.create_table(
        "question_textbook_links",
        sa.Column("revision_id", sa.Uuid(), sa.ForeignKey("question_textbook_revisions.id", ondelete="CASCADE"),
                  primary_key=True),
        sa.Column("scope_key", sa.String(12), primary_key=True),
        sa.Column("node_id", sa.String(80), primary_key=True),
        sa.Column("role", sa.String(12), nullable=False),
        sa.Column("evidence", sa.Text(), nullable=False),
        sa.CheckConstraint("length(scope_key) > 0", name="ck_question_textbook_scope"),
        sa.CheckConstraint("role IN ('primary', 'supporting', 'prerequisite')", name="ck_question_textbook_role"),
    )
    op.create_index("uq_question_textbook_primary", "question_textbook_links", ["revision_id", "scope_key"],
                    unique=True, postgresql_where=sa.text("role = 'primary'"))
    op.create_index("ix_question_textbook_node_role", "question_textbook_links", ["node_id", "role", "revision_id"])


def downgrade() -> None:
    op.drop_table("question_textbook_links")
    op.drop_table("question_textbook_revisions")
