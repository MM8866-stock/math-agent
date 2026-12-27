"""当前记录者的学情档案、考试和任务。"""

from datetime import date
import json
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, Query, Request, Response, UploadFile
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity, get_current_identity
from app.database import get_async_session
from app.models.learning import LearningExam, LearningTask
from app.schemas.learning import (
    Exam, ExamInput, ExamUpdate, Student, StudentDetail, StudentInput, StudentUpdate,
    Task, TaskInput, TaskUpdate,
)
from app.schemas.learning_grading import (
    Completeness, Confirmation, GradingMetaUpdate, GradingRun, GradingSummary,
    PendingWorks, ReturnWork, Revision, VersionOnly,
)
from app.schemas.learning_handout import HandoutPlanRequest, HandoutPlanResponse
from app.schemas.learning_portal import AccessCode
from app.schemas.learning_insights import (
    ApplyRedoReviewInput, MasteryStatusUpdate, Mistake, RedoReviewSuggestions,
    ReviewPlanRow, ReviewPlanUpdate, SprintInsights, SprintNoteUpdate, SprintNoteView, Summary,
)
from app.services import (
    learning, learning_grading, learning_handout, learning_insights, learning_portal, learning_sheet_store,
)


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
async def remove_student(
    student_id: UUID, version: DeleteVersion, actor: Actor, db: Db, background: BackgroundTasks,
) -> None:
    await learning.delete_student(db, actor.user_id, student_id, version)
    # 事务提交后再删照片目录；失败留下的目录由对账清理。
    background.add_task(learning_sheet_store.remove_student, student_id)


@router.post("/students/{student_id}/access-code", status_code=201)
async def issue_access_code(student_id: UUID, actor: Actor, db: Db) -> AccessCode:
    """生成学生端登录码，只在本次响应中返回。旧登录码与已登录设备随即失效。"""
    return AccessCode(code=await learning_portal.issue_code(db, actor.user_id, student_id))


@router.delete("/students/{student_id}/access-code", status_code=204)
async def revoke_access_code(student_id: UUID, actor: Actor, db: Db) -> None:
    await learning_portal.revoke_code(db, actor.user_id, student_id)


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


@router.get("/students/{student_id}/gradings")
async def list_gradings(student_id: UUID, actor: Actor, db: Db) -> list[GradingSummary]:
    return await learning_grading.list_runs(db, actor.user_id, student_id)


def _sheet_body(*, required: bool) -> dict:
    return {"requestBody": {"required": required, "content": {
        mime: {"schema": {"type": "string", "format": "binary"}}
        for mime in sorted(set(learning_grading.SHEET_MEDIA.values()))
    }}}


@router.post("/students/{student_id}/gradings", status_code=202, openapi_extra=_sheet_body(required=False))
async def start_grading(
    student_id: UUID, request_id: UUID, actor: Actor, db: Db, request: Request, background: BackgroundTasks,
    paper_id: UUID | None = None, extension: str | None = Query(None, max_length=8),
) -> GradingRun:
    """可直接发送私有答卷原始字节。只传标准卷编号则创建手填草稿，不调用视觉模型。"""
    return await learning_grading.start(
        db, actor.user_id, student_id, request_id, paper_id, request, extension, background,
    )


@router.get("/students/{student_id}/gradings/{run_id}")
async def get_grading(student_id: UUID, run_id: UUID, actor: Actor, db: Db) -> GradingRun:
    return await learning_grading.get_run(db, actor.user_id, student_id, run_id)


@router.post("/students/{student_id}/gradings/{run_id}/preview", openapi_extra=_sheet_body(required=True))
async def preview_grading(
    student_id: UUID, run_id: UUID, actor: Actor, db: Db, request: Request,
    extension: str = Query(max_length=8),
) -> list[str]:
    """只临时渲染本次批改对应的原文件，不进入识别流程。"""
    return await learning_grading.preview(db, actor.user_id, student_id, run_id, request, extension)


@router.patch("/students/{student_id}/gradings/{run_id}")
async def revise_grading(student_id: UUID, run_id: UUID, body: Revision, actor: Actor, db: Db) -> GradingRun:
    return await learning_grading.revise(db, actor.user_id, student_id, run_id, body)


@router.post("/students/{student_id}/gradings/{run_id}/confirm")
async def confirm_grading(student_id: UUID, run_id: UUID, body: Confirmation, actor: Actor, db: Db) -> GradingRun:
    return await learning_grading.confirm(db, actor.user_id, student_id, run_id, body)


@router.delete("/students/{student_id}/gradings/{run_id}", status_code=204)
async def discard_grading(
    student_id: UUID, run_id: UUID, version: DeleteVersion, actor: Actor, db: Db, background: BackgroundTasks,
) -> None:
    await learning_grading.discard(db, actor.user_id, student_id, run_id, version, background)


@router.get("/students/{student_id}/summary")
async def student_summary(
    student_id: UUID, actor: Actor, db: Db, period: learning_insights.Range = Query("30d", alias="range"),
) -> Summary:
    """与学生端“我的分析”同一份统计，只计已发布给学生的上传。"""
    await learning._owned_student(db, actor.user_id, student_id, read=True)
    return await learning_insights.summary(db, student_id, period)


@router.get("/students/{student_id}/sprint-insights")
async def student_sprint_insights(
    student_id: UUID, actor: Actor, db: Db, period: learning_insights.Range = Query("30d", alias="range"),
) -> SprintInsights:
    """高三冲刺全口径洞察：融合已发布学生作业与已确认正式考试。"""
    await learning._owned_student(db, actor.user_id, student_id, read=True)
    return await learning_insights.sprint_insights(db, student_id, period)


@router.get("/students/{student_id}/mistakes")
async def student_mistakes(student_id: UUID, actor: Actor, db: Db) -> list[Mistake]:
    """教师端全口径错题本。"""
    await learning._owned_student(db, actor.user_id, student_id, read=True)
    return await learning_insights.teacher_mistakes(db, student_id)


@router.put("/students/{student_id}/mistakes/{work_id}/{index}", status_code=204)
async def update_student_mistake_status(
    student_id: UUID, work_id: UUID, index: int, body: MasteryStatusUpdate, actor: Actor, db: Db,
) -> None:
    """教师端更新错题三态消错状态：待重做 / 已订正待复验 / 已攻克。"""
    await learning._owned_student(db, actor.user_id, student_id)
    await learning_insights.set_teacher_mistake_status(db, student_id, work_id, index, body.status)


@router.patch("/students/{student_id}/sprint-note")
async def update_student_sprint_note(
    student_id: UUID, body: SprintNoteUpdate, actor: Actor, db: Db,
) -> SprintNoteView:
    """保存老师为该生定稿的考前时间与题位取舍备忘，以及是否同步到学生手机端。"""
    note, shared = await learning_insights.update_sprint_note(
        db, actor.user_id, student_id, body.sprint_note, body.sprint_note_shared,
    )
    return SprintNoteView(sprint_note=note, sprint_note_shared=shared)


@router.get("/students/{student_id}/gradings/{run_id}/redo-suggestions")
async def redo_suggestions(
    student_id: UUID, run_id: UUID, actor: Actor, db: Db,
) -> RedoReviewSuggestions:
    """当批改记录关联重做巩固卷任务时，匹配原错题并生成销账或二刷仍错建议。"""
    return await learning_insights.redo_review_suggestions(db, actor.user_id, student_id, run_id)


@router.post("/students/{student_id}/gradings/{run_id}/apply-redo-review", status_code=204)
async def apply_redo_review(
    student_id: UUID, run_id: UUID, body: ApplyRedoReviewInput, actor: Actor, db: Db,
) -> None:
    """老师一键确认重做卷复验结果：答对题销账为已攻克，二刷仍错题累加失败次数。"""
    await learning_insights.apply_redo_review(db, actor.user_id, student_id, run_id, body)


@router.get("/pending-works")
async def pending_works(actor: Actor, db: Db) -> list[PendingWorks]:
    """各学生已提交、等待老师批改的上传份数。"""
    return await learning_grading.pending_counts(db, actor.user_id)


@router.post("/students/{student_id}/gradings/{run_id}/grade", status_code=202)
async def grade_work(
    student_id: UUID, run_id: UUID, body: VersionOnly, actor: Actor, db: Db, background: BackgroundTasks,
) -> GradingRun:
    """学生上传进入排队批改，事务提交后才投递任务。可重复触发，每次调用一次模型。"""
    return await learning_grading.grade(db, actor.user_id, student_id, run_id, body.version, background)


@router.post("/students/{student_id}/gradings/{run_id}/publish")
async def publish_work(student_id: UUID, run_id: UUID, body: VersionOnly, actor: Actor, db: Db) -> GradingRun:
    return await learning_grading.publish(db, actor.user_id, student_id, run_id, body.version)


@router.delete("/students/{student_id}/gradings/{run_id}/publish")
async def withdraw_work(student_id: UUID, run_id: UUID, version: DeleteVersion, actor: Actor, db: Db) -> GradingRun:
    return await learning_grading.withdraw(db, actor.user_id, student_id, run_id, version)


@router.post("/students/{student_id}/gradings/{run_id}/return")
async def return_work(student_id: UUID, run_id: UUID, body: ReturnWork, actor: Actor, db: Db) -> GradingRun:
    return await learning_grading.return_work(db, actor.user_id, student_id, run_id, body)


@router.get("/students/{student_id}/gradings/{run_id}/pages")
async def work_pages(student_id: UUID, run_id: UUID, actor: Actor, db: Db) -> list[str]:
    """学生端留存的照片，按页序返回 JPEG data URL。"""
    return await learning_grading.stored_pages(db, actor.user_id, student_id, run_id)


@router.post("/students/{student_id}/gradings/archive", status_code=201)
async def create_archive_grading(
    student_id: UUID,
    actor: Actor,
    db: Db,
    files: Annotated[list[UploadFile], File()],
    kind: Annotated[str, Form()] = "test",
    work_date: Annotated[date, Form()] = ...,
    title: Annotated[str | None, Form()] = None,
    completeness: Annotated[Completeness, Form()] = "complete",
    date_estimated: Annotated[bool, Form()] = False,
    page_roles_json: Annotated[str, Form()] = "[]",
) -> GradingRun:
    """教师端微信多图批量归档，支持标注试题/答题卡/补充页并永久留存原图。"""
    try:
        roles = json.loads(page_roles_json)
        if not isinstance(roles, list):
            roles = []
    except Exception:
        roles = []
    pages_data = [await upload.read() for upload in files]
    return await learning_grading.create_teacher_archive(
        db, actor.user_id, student_id,
        kind=kind, work_date=work_date, title=title,
        completeness=completeness, date_estimated=date_estimated,
        pages_data=pages_data, page_roles=[str(r) for r in roles],
    )


@router.post("/students/{student_id}/gradings/{run_id}/pages")
async def append_archive_pages(
    student_id: UUID,
    run_id: UUID,
    actor: Actor,
    db: Db,
    version: Annotated[int, Form(ge=1)],
    files: Annotated[list[UploadFile], File()],
    page_roles_json: Annotated[str, Form()] = "[]",
) -> GradingRun:
    """往同一场次事后补传照片（例如先存试题，出分后再补答题卡）。"""
    try:
        roles = json.loads(page_roles_json)
        if not isinstance(roles, list):
            roles = []
    except Exception:
        roles = []
    pages_data = [await upload.read() for upload in files]
    return await learning_grading.append_archive_pages(
        db, actor.user_id, student_id, run_id, version,
        pages_data=pages_data, page_roles=[str(r) for r in roles],
    )


@router.patch("/students/{student_id}/gradings/{run_id}/meta")
async def update_grading_meta(
    student_id: UUID, run_id: UUID, body: GradingMetaUpdate, actor: Actor, db: Db,
) -> GradingRun:
    """修改归档卷名、卷面日期、日期推定、完整度或页面角色。"""
    return await learning_grading.update_grading_meta(db, actor.user_id, student_id, run_id, body)


@router.patch("/students/{student_id}/review-plan")
async def save_student_review_plan(
    student_id: UUID, body: ReviewPlanUpdate, actor: Actor, db: Db,
) -> list[ReviewPlanRow]:
    """保存该生的两周复测过关标准表。"""
    return await learning_insights.update_review_plan(db, actor.user_id, student_id, body.items)


@router.post("/students/{student_id}/handout-plan")
async def generate_handout_plan(
    student_id: UUID, body: HandoutPlanRequest, actor: Actor, db: Db,
) -> HandoutPlanResponse:
    """按上海高三题位从正式题库编排多日专项提分讲义（支持截选前两问与排除旧题）。"""
    return await learning_handout.build_handout_plan(db, actor.user_id, student_id, body)
