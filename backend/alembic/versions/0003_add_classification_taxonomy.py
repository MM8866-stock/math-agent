"""add classification taxonomy and difficulty fields

Revision ID: 0003_add_classification_taxonomy
Revises: 0002_add_llm_call_logs
Create Date: 2026-06-04

"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB, UUID


revision: str = "0003_add_classification_taxonomy"
down_revision: Union[str, None] = "0002_add_llm_call_logs"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


classification_status_enum = sa.Enum(
    "pending",
    "suggested",
    "confirmed",
    "skipped",
    "failed",
    name="classification_status_enum",
)


def upgrade() -> None:
    """给 parse_status_enum、task_stage_enum 增加 classifying 取值，新建 topics 与四张难度表，并给 question_drafts、questions 补充分类与难度列。"""
    op.execute("ALTER TYPE parse_status_enum ADD VALUE IF NOT EXISTS 'classifying'")
    op.execute("ALTER TYPE task_stage_enum ADD VALUE IF NOT EXISTS 'classifying'")

    op.create_table(
        "topics",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("subject", sa.String(64), nullable=False, server_default="math"),
        sa.Column("chapter", sa.String(128), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("sort_order", sa.Integer, nullable=False, server_default="0"),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.true()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("subject", "chapter", "name", name="uq_topics_subject_chapter_name"),
    )
    op.create_index("idx_topics_subject_sort", "topics", ["subject", "sort_order"])

    op.create_table(
        "difficulty_rubrics",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("subject", sa.String(64), nullable=False, server_default="math"),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("version", sa.String(64), nullable=False),
        sa.Column("description", sa.Text),
        sa.Column("total_score", sa.Integer, nullable=False, server_default="100"),
        sa.Column("is_active", sa.Boolean, nullable=False, server_default=sa.false()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("subject", "version", name="uq_difficulty_rubrics_subject_version"),
    )
    op.create_index("idx_difficulty_rubrics_active", "difficulty_rubrics", ["subject", "is_active"])

    op.create_table(
        "difficulty_dimensions",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("rubric_id", UUID(as_uuid=True), sa.ForeignKey("difficulty_rubrics.id", ondelete="CASCADE"), nullable=False),
        sa.Column("key", sa.String(64), nullable=False),
        sa.Column("name", sa.String(128), nullable=False),
        sa.Column("description", sa.Text),
        sa.Column("max_score", sa.Integer, nullable=False),
        sa.Column("weight", sa.Float),
        sa.Column("sort_order", sa.Integer, nullable=False, server_default="0"),
        sa.UniqueConstraint("rubric_id", "key", name="uq_difficulty_dimensions_rubric_key"),
    )
    op.create_index("idx_difficulty_dimensions_rubric", "difficulty_dimensions", ["rubric_id", "sort_order"])

    op.create_table(
        "difficulty_levels",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("dimension_id", UUID(as_uuid=True), sa.ForeignKey("difficulty_dimensions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("value", sa.String(64), nullable=False),
        sa.Column("label", sa.String(128), nullable=False),
        sa.Column("description", sa.Text),
        sa.Column("score", sa.Integer, nullable=False),
        sa.Column("sort_order", sa.Integer, nullable=False, server_default="0"),
        sa.UniqueConstraint("dimension_id", "value", name="uq_difficulty_levels_dimension_value"),
    )
    op.create_index("idx_difficulty_levels_dimension", "difficulty_levels", ["dimension_id", "sort_order"])

    op.create_table(
        "difficulty_grade_mapping",
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column("rubric_id", UUID(as_uuid=True), sa.ForeignKey("difficulty_rubrics.id", ondelete="CASCADE"), nullable=False),
        sa.Column("min_score", sa.Integer, nullable=False),
        sa.Column("max_score", sa.Integer, nullable=False),
        sa.Column("difficulty", sa.Integer, nullable=False),
        sa.Column("label", sa.String(64), nullable=False),
        sa.Column("fine_label", sa.String(64), nullable=False),
        sa.Column("sort_order", sa.Integer, nullable=False, server_default="0"),
    )
    op.create_index("idx_difficulty_grade_mapping_rubric", "difficulty_grade_mapping", ["rubric_id", "sort_order"])

    classification_status_enum.create(op.get_bind(), checkfirst=True)
    for table_name in ("question_drafts", "questions"):
        op.add_column(table_name, sa.Column("primary_topic_id", UUID(as_uuid=True), sa.ForeignKey("topics.id")))
        op.add_column(table_name, sa.Column("knowledge_points", JSONB))
        op.add_column(table_name, sa.Column("difficulty", sa.Integer))
        op.add_column(table_name, sa.Column("difficulty_score", sa.Integer))
        op.add_column(table_name, sa.Column("difficulty_label", sa.String(64)))
        op.add_column(table_name, sa.Column("difficulty_meta", JSONB))
        op.add_column(table_name, sa.Column("difficulty_rubric_id", UUID(as_uuid=True), sa.ForeignKey("difficulty_rubrics.id")))
        op.add_column(table_name, sa.Column("classification_confidence", sa.Float))

    op.add_column(
        "question_drafts",
        sa.Column(
            "classification_status",
            classification_status_enum,
            nullable=False,
            server_default="pending",
        ),
    )
    op.add_column("question_drafts", sa.Column("classification_error", sa.Text))
    op.add_column("questions", sa.Column("classification_status", sa.String(32)))


def downgrade() -> None:
    """删除新增的分类/难度列及其索引，并删除 topics 与难度四张表。"""
    for table_name in ("questions", "question_drafts"):
        op.drop_column(table_name, "classification_confidence")
        op.drop_column(table_name, "difficulty_rubric_id")
        op.drop_column(table_name, "difficulty_meta")
        op.drop_column(table_name, "difficulty_label")
        op.drop_column(table_name, "difficulty_score")
        op.drop_column(table_name, "difficulty")
        op.drop_column(table_name, "knowledge_points")
        op.drop_column(table_name, "primary_topic_id")
    op.drop_column("questions", "classification_status")
    op.drop_column("question_drafts", "classification_error")
    op.drop_column("question_drafts", "classification_status")
    classification_status_enum.drop(op.get_bind(), checkfirst=True)

    op.drop_index("idx_difficulty_grade_mapping_rubric", table_name="difficulty_grade_mapping")
    op.drop_table("difficulty_grade_mapping")
    op.drop_index("idx_difficulty_levels_dimension", table_name="difficulty_levels")
    op.drop_table("difficulty_levels")
    op.drop_index("idx_difficulty_dimensions_rubric", table_name="difficulty_dimensions")
    op.drop_table("difficulty_dimensions")
    op.drop_index("idx_difficulty_rubrics_active", table_name="difficulty_rubrics")
    op.drop_table("difficulty_rubrics")
    op.drop_index("idx_topics_subject_sort", table_name="topics")
    op.drop_table("topics")
