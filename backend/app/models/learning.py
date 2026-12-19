"""学生档案归记录者私有，考试和任务继承所属档案的访问范围。"""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint, DateTime, ForeignKey, Index, Numeric, String, UniqueConstraint, func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.database import Base


class _Record:
    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    version: Mapped[int] = mapped_column(server_default="1")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class LearningStudent(_Record, Base):
    __tablename__ = "learning_students"
    __table_args__ = (
        Index("idx_learning_students_owner", "owner_id", "created_at"),
        CheckConstraint("target_rate BETWEEN 0 AND 100", name="ck_learning_student_target"),
    )

    owner_id: Mapped[UUID]
    name: Mapped[str] = mapped_column(String(80))
    school: Mapped[str | None] = mapped_column(String(120))
    class_name: Mapped[str | None] = mapped_column(String(80))
    term: Mapped[str | None] = mapped_column(String(80))
    target_rate: Mapped[Decimal] = mapped_column(Numeric(5, 2))


class LearningExam(_Record, Base):
    __tablename__ = "learning_exams"
    __table_args__ = (
        UniqueConstraint("student_id", "exam_date", "name", name="uq_learning_exam_student_date_name"),
        Index("idx_learning_exams_paper", "paper_id"),
        CheckConstraint("jsonb_array_length(scores) BETWEEN 1 AND 30", name="ck_learning_exam_scores"),
    )

    student_id: Mapped[UUID] = mapped_column(ForeignKey("learning_students.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(120))
    exam_date: Mapped[date]
    category: Mapped[str] = mapped_column(String(40))
    class_rank: Mapped[int | None]
    class_size: Mapped[int | None]
    grade_rank: Mapped[int | None]
    grade_size: Mapped[int | None]
    scores: Mapped[list[dict]] = mapped_column(JSONB)
    paper_id: Mapped[UUID | None] = mapped_column(ForeignKey("papers.id", ondelete="SET NULL"))


class LearningTask(_Record, Base):
    __tablename__ = "learning_tasks"
    __table_args__ = (
        Index("idx_learning_tasks_student", "student_id", "due_date"),
        CheckConstraint(
            "(status IN ('pending', 'done') AND review_total IS NULL AND review_correct IS NULL) OR "
            "(status = 'verified' AND review_total IS NOT NULL AND review_correct IS NOT NULL "
            "AND review_total > 0 AND review_correct BETWEEN 0 AND review_total)",
            name="ck_learning_task_review",
        ),
    )

    student_id: Mapped[UUID] = mapped_column(ForeignKey("learning_students.id", ondelete="CASCADE"))
    title: Mapped[str] = mapped_column(String(300))
    subject: Mapped[str | None] = mapped_column(String(40))
    due_date: Mapped[date | None]
    status: Mapped[str] = mapped_column(String(12))
    review_correct: Mapped[int | None]
    review_total: Mapped[int | None]
