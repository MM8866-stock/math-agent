"""Difficulty rubric tables migrated from math-tutor."""

import uuid
from datetime import datetime
from decimal import Decimal

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base
from app.models.question_metadata import CALIBRATION_STATUSES, in_values_clause


class DifficultyRubric(Base):
    """某学科的一套难度评分规则。

    字段说明:
        subject/version/is_active: 选择当前可用规则。
        total_score: 后端按维度 level 汇总后的满分。
        version_key/calibration_status: 种子规则版本 key 与校准状态；旧数据为
            NULL，不能默认当作新版已校准规则。
        content_hash/source_manifest: 规则正文摘要与来源登记。
        is_published/published_at: 规则是否已发布；未发布规则不产生正式难度标签。
    """

    # 一套 rubric 定义某学科难度总分和维度，active 版本供分类服务默认使用。
    __tablename__ = "difficulty_rubrics"
    __table_args__ = (
        UniqueConstraint("subject", "version", name="uq_difficulty_rubrics_subject_version"),
        UniqueConstraint("version_key", name="uq_difficulty_rubrics_version_key"),
        CheckConstraint(
            "calibration_status IS NULL OR "
            + in_values_clause("calibration_status", CALIBRATION_STATUSES),
            name="ck_difficulty_rubrics_calibration_status",
        ),
        CheckConstraint(
            "grade_mapping_status IS NULL OR "
            + in_values_clause("grade_mapping_status", CALIBRATION_STATUSES),
            name="ck_difficulty_rubrics_grade_mapping_status",
        ),
        CheckConstraint(
            "(NOT is_published) OR (published_at IS NOT NULL)",
            name="ck_difficulty_rubrics_published_at",
        ),
        Index("idx_difficulty_rubrics_active", "subject", "is_active"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    subject: Mapped[str] = mapped_column(String(64), nullable=False, default="math")
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    total_score: Mapped[int] = mapped_column(Integer, nullable=False, default=100)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    version_key: Mapped[str | None] = mapped_column(String(64))
    source_manifest: Mapped[dict | None] = mapped_column(JSONB)
    content_hash: Mapped[str | None] = mapped_column(String(64))
    calibration_status: Mapped[str | None] = mapped_column(String(24))
    grade_mapping_status: Mapped[str | None] = mapped_column(String(24))
    is_published: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default=text("false")
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now(), onupdate=func.now()
    )


class DifficultyDimension(Base):
    """难度评分维度。

    字段说明:
        rubric_id: 所属评分规则。
        key/name/max_score: LLM 输出和后端计分使用的维度标识与上限。
    """

    # 维度描述难度评分的组成项，例如步骤深度、方法入口、计算量等。
    __tablename__ = "difficulty_dimensions"
    __table_args__ = (
        UniqueConstraint("rubric_id", "key", name="uq_difficulty_dimensions_rubric_key"),
        Index("idx_difficulty_dimensions_rubric", "rubric_id", "sort_order"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    rubric_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("difficulty_rubrics.id", ondelete="CASCADE"), nullable=False
    )
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    max_score: Mapped[int] = mapped_column(Integer, nullable=False)
    weight: Mapped[float | None] = mapped_column(Float)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class DifficultyLevel(Base):
    """单个难度维度下可选择的 level。

    字段说明:
        dimension_id: 所属维度。
        value/label/score: LLM 结构化输出值、用户标签和后端计分值。
    """

    # 每个维度的 level 是 LLM 需要选择的结构化特征，后端按 score 汇总总分。
    __tablename__ = "difficulty_levels"
    __table_args__ = (
        UniqueConstraint("dimension_id", "value", name="uq_difficulty_levels_dimension_value"),
        Index("idx_difficulty_levels_dimension", "dimension_id", "sort_order"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    dimension_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("difficulty_dimensions.id", ondelete="CASCADE"), nullable=False
    )
    value: Mapped[str] = mapped_column(String(64), nullable=False)
    label: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    score: Mapped[Decimal] = mapped_column(Numeric(8, 4), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)


class DifficultyGradeMapping(Base):
    """难度总分到业务等级的映射。

    字段说明:
        min_score/max_score: 分数区间。
        difficulty/label/fine_label: 面向题库筛选和展示的难度等级。
    """

    # 总分区间映射为用户可理解的难度等级和标签。
    __tablename__ = "difficulty_grade_mapping"
    __table_args__ = (
        Index("idx_difficulty_grade_mapping_rubric", "rubric_id", "sort_order"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    rubric_id: Mapped[uuid.UUID] = mapped_column(
        PG_UUID(as_uuid=True), ForeignKey("difficulty_rubrics.id", ondelete="CASCADE"), nullable=False
    )
    min_score: Mapped[int] = mapped_column(Integer, nullable=False)
    max_score: Mapped[int] = mapped_column(Integer, nullable=False)
    difficulty: Mapped[int] = mapped_column(Integer, nullable=False)
    label: Mapped[str] = mapped_column(String(64), nullable=False)
    fine_label: Mapped[str] = mapped_column(String(64), nullable=False)
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
