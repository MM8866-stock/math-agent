"""Normalized image-artifact references owned by formal questions."""

import uuid

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, Text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class QuestionFigureReference(Base):
    """正式题目的图片引用：以 (question_id, position) 为主键按顺序指向处理产物。"""
    __tablename__ = "question_figure_references"
    __table_args__ = (
        CheckConstraint(
            "position >= 0",
            name="ck_question_figure_references_position_nonnegative",
        ),
        CheckConstraint(
            "role IS NULL OR role IN ('stem', 'solution')",
            name="ck_question_figure_references_role",
        ),
        CheckConstraint(
            "option_label IS NULL OR option_label IN ('A','B','C','D','E','F','G','H')",
            name="ck_question_figure_references_option_label",
        ),
        CheckConstraint(
            "option_label IS NULL OR (role IS NOT NULL AND role = 'stem')",
            name="ck_question_figure_references_option_label_stem",
        ),
        Index(
            "idx_question_figure_references_artifact",
            "artifact_id",
        ),
    )

    question_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(
            "questions.id",
            name="fk_question_figure_references_question",
            ondelete="CASCADE",
        ),
        primary_key=True,
    )
    position: Mapped[int] = mapped_column(Integer, primary_key=True)
    artifact_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True),
        ForeignKey(
            "processing_artifacts.id",
            name="fk_question_figure_references_artifact",
            ondelete="RESTRICT",
        ),
        nullable=False,
    )
    path: Mapped[str] = mapped_column(Text, nullable=False)
    role: Mapped[str | None] = mapped_column(Text, nullable=True)
    option_label: Mapped[str | None] = mapped_column(Text, nullable=True)
