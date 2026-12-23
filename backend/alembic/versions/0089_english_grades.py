"""英语词条分级缓存及独立模型用途。"""
from alembic import op
import sqlalchemy as sa

revision = "0089_english_grades"
down_revision = "0088_english_categories"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "english_collocation_grades",
        sa.Column("collocation_key", sa.Text(), primary_key=True),
        sa.Column("verdict", sa.String(16), nullable=False),
        sa.Column("model", sa.Text(), nullable=False),
        sa.Column("prompt_version", sa.String(64), nullable=False),
        sa.Column("graded_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("verdict IN ('gaokao', 'rare')", name="ck_english_grade_verdict"),
    )
    op.execute(sa.text("""
        INSERT INTO process_policies (id, purpose, version, parameters, initialization_source)
        VALUES ('2553a76a-6e44-4e6c-9d9e-d06ca9466041', 'english_collocation_grading', 1,
                '{"thinking_level":"inherit"}', 'purpose-default:0089_english_grades')
        ON CONFLICT (purpose) DO NOTHING
    """))


def downgrade() -> None:
    op.execute("DELETE FROM process_policies WHERE purpose='english_collocation_grading' "
               "AND id='2553a76a-6e44-4e6c-9d9e-d06ca9466041'")
    op.drop_table("english_collocation_grades")
