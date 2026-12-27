"""学生档案归记录者私有，考试和任务继承所属档案的访问范围。"""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID, uuid4

from sqlalchemy import (
    CheckConstraint, DateTime, ForeignKey, Index, Numeric, String, UniqueConstraint, func, text,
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
        UniqueConstraint("access_code_hash", name="uq_learning_student_access_code"),
    )

    owner_id: Mapped[UUID]
    name: Mapped[str] = mapped_column(String(80))
    school: Mapped[str | None] = mapped_column(String(120))
    class_name: Mapped[str | None] = mapped_column(String(80))
    term: Mapped[str | None] = mapped_column(String(80))
    target_rate: Mapped[Decimal] = mapped_column(Numeric(5, 2))
    # 学生端登录码只存摘要。重新生成或停用时递增版本，使已签发的学生会话失效。
    access_code_hash: Mapped[str | None] = mapped_column(String(64))
    access_version: Mapped[int] = mapped_column(server_default="0")
    # 老师为该生定稿的考前时间分配与题位取舍备忘，以及是否同步到学生手机端。
    sprint_note: Mapped[str | None] = mapped_column(String(1000))
    sprint_note_shared: Mapped[bool] = mapped_column(nullable=False, server_default="false")
    # 两周复测过关标准表（period / tasks / target）。
    review_plan: Mapped[list[dict] | None] = mapped_column(JSONB)

    @property
    def access_enabled(self) -> bool:
        return self.access_code_hash is not None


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
    # 重做巩固卷绑定的原错题清单（work_id / index / number）。
    source_mistakes: Mapped[list[dict] | None] = mapped_column(JSONB)
    # 若该任务由智能组卷生成，记录对应已保存试卷编号，用于后续排除已做旧题。
    composed_paper_id: Mapped[UUID | None] = mapped_column(ForeignKey("composed_papers.id", ondelete="SET NULL"))


GRADING_STATUSES = ("uploading", "submitted", "queued", "processing", "ready", "failed", "returned", "confirmed")
# 只用于学生端上传：上传中、待老师处理、排队、被退回。
STUDENT_ONLY_STATUSES = ("uploading", "submitted", "queued", "returned")


def _in(values: tuple[str, ...]) -> str:
    return "(" + ",".join(f"'{value}'" for value in values) + ")"


class LearningGrading(_Record, Base):
    """私有批改快照。教师上传不保存原件；学生端照片存放在磁盘照片目录，数据库只存结构化结果。"""

    __tablename__ = "learning_gradings"
    __table_args__ = (
        UniqueConstraint("student_id", "request_id", name="uq_learning_grading_request"),
        UniqueConstraint("exam_id", name="uq_learning_grading_exam"),
        CheckConstraint(f"status IN {_in(GRADING_STATUSES)}", name="ck_learning_grading_status"),
        CheckConstraint(f"status NOT IN {_in(STUDENT_ONLY_STATUSES)} OR work_kind IS NOT NULL",
                        name="ck_learning_grading_student_state"),
        CheckConstraint("status <> 'processing' OR started_at IS NOT NULL", name="ck_learning_grading_started"),
        CheckConstraint("published_at IS NULL OR (work_kind IS NOT NULL AND status IN ('ready','confirmed'))",
                        name="ck_learning_grading_published"),
        CheckConstraint("(status = 'returned') = (return_note IS NOT NULL)", name="ck_learning_grading_returned"),
        CheckConstraint("(status = 'confirmed') = (exam_id IS NOT NULL)", name="ck_learning_grading_exam"),
        CheckConstraint("(status = 'failed') = (error IS NOT NULL)", name="ck_learning_grading_error"),
        CheckConstraint("jsonb_typeof(items) = 'array' AND (jsonb_array_length(items) > 0) = "
                        "(status IN ('ready', 'confirmed'))", name="ck_learning_grading_items"),
        Index("idx_learning_grading_student", "student_id", "created_at"),
        Index("uq_learning_grading_active", "student_id", unique=True, postgresql_where=text("status = 'processing'")),
        Index("idx_learning_grading_paper", "paper_id"),
        Index("idx_learning_grading_queue", "student_id", "created_at", postgresql_where=text("status = 'queued'")),
        CheckConstraint("(work_kind IS NULL AND work_date IS NULL AND work_title IS NULL) OR "
                        "(work_kind IN ('homework', 'test') AND work_date IS NOT NULL AND paper_id IS NULL)",
                        name="ck_learning_grading_work"),
        CheckConstraint("paper_mode IS NULL OR paper_mode IN ('full_shanghai', 'obj_drill', 'subj_drill', 'custom')",
                        name="ck_learning_grading_paper_mode"),
        CheckConstraint("completeness IN ('complete', 'partial_reference')",
                        name="ck_learning_grading_completeness"),
    )

    student_id: Mapped[UUID] = mapped_column(ForeignKey("learning_students.id", ondelete="CASCADE"))
    exam_id: Mapped[UUID | None] = mapped_column(ForeignKey("learning_exams.id", ondelete="CASCADE"))
    paper_id: Mapped[UUID | None] = mapped_column(ForeignKey("papers.id", ondelete="SET NULL"))
    paper_title: Mapped[str | None] = mapped_column(String(512))
    paper_fingerprint: Mapped[str | None] = mapped_column(String(64))
    request_id: Mapped[UUID]
    request_hash: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(12))
    page_count: Mapped[int]
    error: Mapped[str | None] = mapped_column(String(512))
    items: Mapped[list[dict]] = mapped_column(JSONB)
    # 仅学生端上传填写：作业或阶段测试、日期与可选标题。
    work_kind: Mapped[str | None] = mapped_column(String(12))
    work_date: Mapped[date | None]
    work_title: Mapped[str | None] = mapped_column(String(120))
    # 开始调用模型的时间，超时从此起算；排队等待不计入。
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # 老师审核后发布给学生端的时间，未发布时学生看不到逐题结果。
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    return_note: Mapped[str | None] = mapped_column(String(300))
    # 识别时附给模型的知识目录版本，统计与历史展示按此解释知识点编号。
    taxonomy_version_id: Mapped[UUID | None] = mapped_column(ForeignKey("metadata_taxonomy_versions.id"))
    # 若本次上传/批改关联了某条待办任务或重做卷，记录任务编号用于自动回填复查与销账建议。
    task_id: Mapped[UUID | None] = mapped_column(ForeignKey("learning_tasks.id", ondelete="SET NULL"))
    # 题位统计卷型分类：上海标准整卷 / 选填专项 / 解答专项 / 非常规不计题位。
    paper_mode: Mapped[str | None] = mapped_column(String(24))
    # 每页原图角色（question / answer / extra），供跨日合场与原图索引使用。
    page_roles: Mapped[list[str] | None] = mapped_column(JSONB)
    # 完整核分卷计入成长曲线与题段矩阵；局部批注/无总分参考卷单列参考。
    completeness: Mapped[str] = mapped_column(String(20), nullable=False, server_default="complete")
    # 卷面日期是否为推定（例如仅按微信图片时间记录，实际考试先后无法确认）。
    date_estimated: Mapped[bool] = mapped_column(nullable=False, server_default="false")


class GradingReceipt(Base):
    """删除答卷或考试后，仅保留已使用的提交编号，随学生档案一起清理。"""

    __tablename__ = "learning_grading_receipts"

    student_id: Mapped[UUID] = mapped_column(ForeignKey("learning_students.id", ondelete="CASCADE"), primary_key=True)
    request_id: Mapped[UUID] = mapped_column(primary_key=True)


class MistakeMark(Base):
    """错题消错状态：学生可标已订正，老师复验后可标已攻克；重新批改时清除。"""

    __tablename__ = "learning_mistake_marks"
    __table_args__ = (
        CheckConstraint("item_index >= 0", name="ck_learning_mistake_mark_index"),
        CheckConstraint("status IN ('corrected', 'mastered')", name="ck_learning_mistake_mark_status"),
        CheckConstraint("fail_count >= 0", name="ck_learning_mistake_mark_fail_count"),
    )

    grading_id: Mapped[UUID] = mapped_column(ForeignKey("learning_gradings.id", ondelete="CASCADE"), primary_key=True)
    item_index: Mapped[int] = mapped_column(primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="corrected")
    fail_count: Mapped[int] = mapped_column(nullable=False, server_default="0")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
