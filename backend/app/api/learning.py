"""当前记录者的学情档案、考试和任务。"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity, get_current_identity
from app.database import get_async_session
from app.models.learning import LearningExam, LearningTask
from app.schemas.learning import (
    Exam, ExamInput, ExamUpdate, Student, StudentDetail, StudentInput, StudentUpdate,
    Task, TaskInput, TaskUpdate,
)
from app.services import learning


def _private(response: Response) -> None:
    response.headers["Cache-Control"] = "private, no-store"


router = APIRouter(prefix="/learning", tags=["learning"], dependencies=[Depends(_private)])
Actor = Annotated[Identity, Depends(get_current_identity)]
# 复用应用的提交/回滚依赖，并确保提交失败时不会先返回成功。
Db = Annotated[AsyncSession, Depends(get_async_session, scope="function")]
DeleteVersion = Annotated[int, Query(ge=1)]


@router.get("/students")
async def students(actor: Actor, db: Db) -> list[Student]:
    return await learning.list_students(db, actor.user_id)


@router.post("/students", status_code=201)
async def create_student(body: StudentInput, actor: Actor, db: Db) -> Student:
    return await learning.save_student(db, actor.user_id, body)


@router.get("/students/{student_id}")
async def student_detail(student_id: UUID, actor: Actor, db: Db) -> StudentDetail:
    return await learning.detail(db, actor.user_id, student_id)


@router.put("/students/{student_id}")
async def replace_student(student_id: UUID, body: StudentUpdate, actor: Actor, db: Db) -> Student:
    return await learning.save_student(db, actor.user_id, body, student_id)


@router.delete("/students/{student_id}", status_code=204)
async def remove_student(student_id: UUID, version: DeleteVersion, actor: Actor, db: Db) -> None:
    await learning.delete_student(db, actor.user_id, student_id, version)


@router.post("/students/{student_id}/exams", status_code=201)
async def create_exam(student_id: UUID, body: ExamInput, actor: Actor, db: Db) -> Exam:
    return await learning.save_exam(db, actor.user_id, student_id, body)


@router.put("/students/{student_id}/exams/{exam_id}")
async def replace_exam(
    student_id: UUID, exam_id: UUID, body: ExamUpdate, actor: Actor, db: Db,
) -> Exam:
    return await learning.save_exam(db, actor.user_id, student_id, body, exam_id)


@router.delete("/students/{student_id}/exams/{exam_id}", status_code=204)
async def remove_exam(
    student_id: UUID, exam_id: UUID, version: DeleteVersion, actor: Actor, db: Db,
) -> None:
    await learning.delete_child(db, actor.user_id, student_id, LearningExam, exam_id, version)


@router.post("/students/{student_id}/tasks", status_code=201)
async def create_task(student_id: UUID, body: TaskInput, actor: Actor, db: Db) -> Task:
    return await learning.save_task(db, actor.user_id, student_id, body)


@router.put("/students/{student_id}/tasks/{task_id}")
async def replace_task(
    student_id: UUID, task_id: UUID, body: TaskUpdate, actor: Actor, db: Db,
) -> Task:
    return await learning.save_task(db, actor.user_id, student_id, body, task_id)


@router.delete("/students/{student_id}/tasks/{task_id}", status_code=204)
async def remove_task(
    student_id: UUID, task_id: UUID, version: DeleteVersion, actor: Actor, db: Db,
) -> None:
    await learning.delete_child(db, actor.user_id, student_id, LearningTask, task_id, version)
