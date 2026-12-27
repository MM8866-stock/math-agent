"""按记录者隔离学情。档案行是读快照与写事务的共同锁点。"""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import TypeVar
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import ComposedPaper
from app.models.learning import LearningExam, LearningGrading, LearningStudent, LearningTask
from app.models.paper import Paper
from app.schemas.learning import (
    Exam, ExamInput, ExamUpdate, Student, StudentDetail, StudentInput, StudentUpdate,
    Task, TaskInput, TaskUpdate,
)
from app.utils.errors import BusinessError, ErrorCode

GRADING_MAX_AGE = timedelta(minutes=15)
_Child = TypeVar("_Child", LearningExam, LearningTask)


def _missing() -> BusinessError:
    return BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "学情记录不存在")


def _check_version(record: LearningStudent | LearningExam | LearningTask, version: int) -> None:
    if record.version != version:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "记录已变更，请刷新后重试")


async def _owned_student(
    db: AsyncSession, owner_id: UUID, student_id: UUID, *, read: bool = False,
) -> LearningStudent:
    # 所有子记录写入也先锁档案，随后再检查版本。详情持共享锁读完两组记录。
    student = await db.scalar(
        select(LearningStudent)
        .where(LearningStudent.owner_id == owner_id, LearningStudent.id == student_id)
        .with_for_update(read=read)
        .execution_options(populate_existing=True)
    )
    if student is None:
        raise _missing()
    return student


async def _child(
    db: AsyncSession, student: LearningStudent, model: type[_Child], record_id: UUID, version: int,
) -> _Child:
    record = await db.scalar(
        select(model).where(model.student_id == student.id, model.id == record_id)
        .execution_options(populate_existing=True)
    )
    if record is None:
        raise _missing()
    _check_version(record, version)
    return record


async def list_students(db: AsyncSession, owner_id: UUID) -> list[Student]:
    rows = await db.scalars(
        select(LearningStudent).where(LearningStudent.owner_id == owner_id)
        .order_by(LearningStudent.created_at.desc(), LearningStudent.id)
    )
    return [Student.model_validate(row) for row in rows]


def _exam_view(record: LearningExam, title: str | None, grading_id: UUID | None = None) -> Exam:
    result = Exam.model_validate(record)
    result.paper_title = title
    result.grading_id = grading_id
    return result


async def detail(db: AsyncSession, owner_id: UUID, student_id: UUID) -> StudentDetail:
    student = await _owned_student(db, owner_id, student_id, read=True)
    exams = await db.execute(
        select(LearningExam, Paper.paper_title, LearningGrading.id)
        .outerjoin(Paper, Paper.id == LearningExam.paper_id)
        .outerjoin(LearningGrading, LearningGrading.exam_id == LearningExam.id)
        .where(LearningExam.student_id == student.id)
        .order_by(LearningExam.exam_date.desc(), LearningExam.created_at.desc(), LearningExam.id)
    )
    tasks = await db.scalars(
        select(LearningTask).where(LearningTask.student_id == student.id)
        .order_by(LearningTask.due_date.asc().nulls_last(), LearningTask.created_at.desc(), LearningTask.id)
    )
    return StudentDetail(
        student=Student.model_validate(student),
        exams=[_exam_view(*row) for row in exams],
        tasks=[Task.model_validate(task) for task in tasks],
    )


def _replace(
    record: LearningStudent | LearningExam | LearningTask,
    body: StudentInput | ExamInput | TaskInput,
) -> None:
    for field, value in body.model_dump(exclude={"version"}).items():
        setattr(record, field, value)
    if isinstance(body, (StudentUpdate, ExamUpdate, TaskUpdate)):
        record.version += 1


async def save_student(
    db: AsyncSession, owner_id: UUID, body: StudentInput, student_id: UUID | None = None,
) -> Student:
    if isinstance(body, StudentUpdate):
        student = await _owned_student(db, owner_id, student_id)
        _check_version(student, body.version)
    else:
        student = LearningStudent(owner_id=owner_id)
        db.add(student)
    _replace(student, body)
    student.target_rate = Decimal(str(body.target_rate))
    await db.flush()
    return Student.model_validate(student)


async def delete_student(db: AsyncSession, owner_id: UUID, student_id: UUID, version: int) -> None:
    student = await _owned_student(db, owner_id, student_id)
    _check_version(student, version)
    if await db.scalar(select(LearningGrading.id).where(
        LearningGrading.student_id == student_id, LearningGrading.status == "processing",
        LearningGrading.started_at > datetime.now(timezone.utc) - GRADING_MAX_AGE,
    )):
        raise BusinessError(ErrorCode.RESOURCE_IN_USE, "答卷正在识别，请在识别结束后再删除学生")
    await db.delete(student)
    await db.flush()


async def save_exam(
    db: AsyncSession, owner_id: UUID, student_id: UUID, body: ExamInput, exam_id: UUID | None = None,
) -> Exam:
    student = await _owned_student(db, owner_id, student_id)
    grading_id = None
    if isinstance(body, ExamUpdate):
        exam = await _child(db, student, LearningExam, exam_id, body.version)
        grading_id = await db.scalar(select(LearningGrading.id).where(LearningGrading.exam_id == exam.id))
        if grading_id:
            scores = [{key: item[key] for key in ("subject", "score", "full_score")} for item in exam.scores]
            incoming = [item.model_dump(include={"subject", "score", "full_score"}) for item in body.scores]
            if incoming != scores or body.paper_id != exam.paper_id:
                raise BusinessError(ErrorCode.RESOURCE_IN_USE, "本次成绩来自逐题批改，不能直接修改分数、学科或标准卷")
    else:
        exam = LearningExam(student_id=student.id)

    # 档案锁串行化同一学生的写入，数据库唯一约束防止重复落库。
    duplicate = await db.scalar(select(LearningExam.id).where(
        LearningExam.student_id == student.id, LearningExam.exam_date == body.exam_date,
        LearningExam.name == body.name, LearningExam.id != exam_id,
    ))
    if duplicate is not None:
        raise BusinessError(ErrorCode.RESOURCE_ALREADY_EXISTS, "当天已有同名考试，请编辑原成绩")

    title = None
    if body.paper_id is not None:
        paper = select(Paper.paper_title).where(Paper.id == body.paper_id)
        # 撤销当前导入会让试卷退出试卷库，但不应阻塞已有成绩的修改。
        if body.paper_id != exam.paper_id:
            paper = paper.where(Paper.current_result_job_id.is_not(None))
        title = await db.scalar(paper.with_for_update(read=True))
        if title is None:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "关联的试卷未入库或已删除")
    _replace(exam, body)
    db.add(exam)
    # 旧页面删除档案前必须看到这次子记录变更。
    student.version += 1
    await db.flush()
    return _exam_view(exam, title, grading_id)


async def save_task(
    db: AsyncSession, owner_id: UUID, student_id: UUID, body: TaskInput, task_id: UUID | None = None,
) -> Task:
    student = await _owned_student(db, owner_id, student_id)
    if body.composed_paper_id is not None:
        owned_paper = await db.scalar(select(ComposedPaper.id).where(
            ComposedPaper.id == body.composed_paper_id, ComposedPaper.owner_id == owner_id,
        ))
        if owned_paper is None:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "关联的智能组卷不存在")
    if isinstance(body, TaskUpdate):
        task = await _child(db, student, LearningTask, task_id, body.version)
    else:
        task = LearningTask(student_id=student.id)
        db.add(task)
    payload = body.model_dump(mode="json", exclude={"version"})
    for field, value in payload.items():
        if field == "due_date":
            setattr(task, field, body.due_date)
        elif field == "composed_paper_id":
            setattr(task, field, body.composed_paper_id)
        else:
            setattr(task, field, value)
    if isinstance(body, TaskUpdate):
        task.version += 1
    student.version += 1
    await db.flush()
    return Task.model_validate(task)


async def delete_child(
    db: AsyncSession, owner_id: UUID, student_id: UUID,
    model: type[_Child], record_id: UUID, version: int,
) -> None:
    student = await _owned_student(db, owner_id, student_id)
    record = await _child(db, student, model, record_id, version)
    await db.delete(record)
    student.version += 1
    await db.flush()
