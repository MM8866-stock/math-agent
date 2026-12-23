"""答卷草稿与成绩确认。文件仅在本次请求和进程内任务中使用，不进入共享题库。"""

import asyncio
from datetime import date, datetime, timezone
import hashlib
import json
import logging
from uuid import UUID

from fastapi import BackgroundTasks, Request
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.database import AsyncSessionLocal
from app.models.learning import GradingReceipt, LearningExam, LearningGrading, LearningStudent
from app.models.paper import Paper
from app.schemas.learning import ExamInput, Score
from app.schemas.learning_grading import Confirmation, GradeEdit, GradingRun, GradingSummary, Revision
from app.schemas.learning_grading_items import GradeItem
from app.services import learning, learning_vision
from app.services.learning_grading_rules import grade_items, paper_questions, regrade_item
from app.services.learning_vision_pages import MAX_SHEET_BYTES
from app.services.settings.usage_accounting import model_task
from app.utils.errors import BusinessError, ErrorCode

logger = logging.getLogger(__name__)
SHEET_MEDIA = {"pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg"}
# 尚未返回模型结果时进程意外退出，原图不可恢复。到期明确提示重新上传，不自动再次计费。
_INTERRUPTED = "识别已中断或超时。原件未保留，未自动重试，请核对调用记录后重新上传。"


def _invalid(message: str) -> BusinessError:
    return BusinessError(ErrorCode.VALIDATION_ERROR, message)


def _expired(run: LearningGrading) -> bool:
    return run.status == "processing" and run.created_at + learning.GRADING_MAX_AGE <= datetime.now(timezone.utc)


def _view(run: LearningGrading, exam_name: str | None = None, *, summary: bool = False):
    result = (GradingSummary if summary else GradingRun).model_validate(run)
    result.exam_name = exam_name
    if _expired(run):
        result.status, result.error = "failed", _INTERRUPTED
    return result


def _query(student_id: UUID):
    return (
        select(LearningGrading, LearningExam.name)
        .outerjoin(LearningExam, LearningExam.id == LearningGrading.exam_id)
        .where(LearningGrading.student_id == student_id)
        .execution_options(populate_existing=True)
    )


async def list_runs(db: AsyncSession, owner_id: UUID, student_id: UUID) -> list[GradingSummary]:
    await learning._owned_student(db, owner_id, student_id, read=True)
    rows = await db.execute(_query(student_id).options(defer(LearningGrading.items)).order_by(
        LearningGrading.created_at.desc(), LearningGrading.id,
    ))
    return [_view(run, name, summary=True) for run, name in rows]


async def get_run(db: AsyncSession, owner_id: UUID, student_id: UUID, run_id: UUID) -> GradingRun:
    await learning._owned_student(db, owner_id, student_id, read=True)
    row = (await db.execute(_query(student_id).where(LearningGrading.id == run_id))).one_or_none()
    if row is None:
        raise learning._missing()
    return _view(*row)


async def _read_file(request: Request, extension: str | None) -> tuple[bytes, str]:
    mime = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if extension is not None:
        if extension not in SHEET_MEDIA:
            raise BusinessError(ErrorCode.UNSUPPORTED_FORMAT, "请选择 PDF、PNG 或 JPEG 答卷")
        if mime != SHEET_MEDIA[extension]:
            raise BusinessError(ErrorCode.MIME_MISMATCH, "文件类型与扩展名不符，请检查答卷格式")
    data = bytearray()
    async for chunk in request.stream():
        if not chunk:
            continue
        if extension is None:
            raise _invalid("上传答卷时需提供文件类型")
        if len(data) + len(chunk) > MAX_SHEET_BYTES:
            raise BusinessError(ErrorCode.FILE_TOO_LARGE, "答卷不能超过 15 MiB")
        data.extend(chunk)
    if extension is not None and not data:
        raise _invalid("上传的答卷为空")
    return bytes(data), mime


def _sheet_digest(paper_id: UUID | None, raw: bytes) -> str:
    return hashlib.sha256(str(paper_id).encode() + b"\0" + raw).hexdigest()


async def preview(
    db: AsyncSession, owner_id: UUID, student_id: UUID, run_id: UUID, request: Request, extension: str,
) -> list[str]:
    # 不接受其他作答，即使学生、页数和标准卷均相同。原件与页图只存在于当前请求。
    sheet = (await db.execute(
        select(LearningGrading.paper_id, LearningGrading.paper_fingerprint, LearningGrading.request_hash,
               LearningGrading.page_count, LearningGrading.status)
        .join(LearningStudent, LearningGrading.student_id == LearningStudent.id)
        .where(LearningStudent.owner_id == owner_id, LearningStudent.id == student_id, LearningGrading.id == run_id)
    )).one_or_none()
    if sheet is None:
        raise learning._missing()
    if not sheet.page_count or sheet.status not in ("ready", "confirmed"):
        raise _invalid("此记录没有可核对的已批改答卷")
    if sheet.paper_fingerprint and sheet.paper_id is None:
        raise _invalid("关联标准卷已删除，无法验证原答卷")
    await db.commit()
    raw, mime = await _read_file(request, extension)
    if _sheet_digest(sheet.paper_id, raw) != sheet.request_hash:
        raise _invalid("文件和本次批改的原件不一致，请选择提交时的同一份答卷")
    pages = await asyncio.to_thread(learning_vision.render_pages, raw, mime)
    if len(pages) != sheet.page_count:
        raise _invalid("原卷页数与识别记录不符，无法预览")
    return pages


def _fingerprint(questions: list[dict]) -> str:
    return hashlib.sha256(json.dumps(questions, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


async def _paper(db: AsyncSession, paper_id: UUID) -> tuple[str, list[dict]]:
    questions = await paper_questions(db, paper_id)
    title = await db.scalar(select(Paper.paper_title).where(
        Paper.id == paper_id, Paper.current_result_job_id.is_not(None),
    ).with_for_update(read=True))
    if title is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "试卷尚未入库或已删除")
    return title, questions


async def start(
    db: AsyncSession, owner_id: UUID, student_id: UUID, request_id: UUID, paper_id: UUID | None,
    request: Request, extension: str | None, background: BackgroundTasks,
) -> GradingRun:
    if paper_id is None and extension is None:
        raise _invalid("请选择标准卷或上传答卷")
    # 在读取文件前鉴权，上传和渲染期间不持有连接或学生行锁。
    if not await db.scalar(select(LearningStudent.id).where(
        LearningStudent.id == student_id, LearningStudent.owner_id == owner_id,
    )):
        raise learning._missing()
    await db.commit()
    raw, mime = await _read_file(request, extension)
    pages = await asyncio.to_thread(learning_vision.render_pages, raw, mime) if raw else []
    return await create_run(db, owner_id, student_id, request_id, paper_id, _sheet_digest(paper_id, raw), pages,
                            background)


async def create_run(
    db: AsyncSession, owner_id: UUID, student_id: UUID, request_id: UUID, paper_id: UUID | None,
    digest: str, pages: list[str], background: BackgroundTasks, *,
    work_kind: str | None = None, work_date: date | None = None, work_title: str | None = None,
) -> GradingRun:
    """教师上传与学生端共用：锁档案后做幂等、单学生单任务和计费回执判断，提交后再识别。

    作业种类、日期和标题只由学生端填写，学生端不关联标准卷，数据库约束保证两者互斥。
    """
    student = await learning._owned_student(db, owner_id, student_id)
    existing = (await db.execute(_query(student_id).where(LearningGrading.request_id == request_id))).one_or_none()
    if existing:
        if existing[0].request_hash != digest:
            raise BusinessError(ErrorCode.IDEMPOTENCY_CONFLICT, "同一提交编号不能更换答卷或标准卷")
        return _view(*existing)
    if await db.get(GradingReceipt, (student_id, request_id)):
        raise BusinessError(ErrorCode.IDEMPOTENCY_CONFLICT, "本次批改记录已删除，未重复提交识别")
    active = await db.scalar(select(LearningGrading).where(
        LearningGrading.student_id == student_id, LearningGrading.status == "processing",
    ).with_for_update().execution_options(populate_existing=True))
    if active:
        if not _expired(active):
            raise BusinessError(ErrorCode.RESOURCE_IN_USE, "该学生已有答卷正在识别，请稍后查看")
        active.status, active.error = "failed", _INTERRUPTED
        active.version += 1
        await db.flush()

    title, questions = await _paper(db, paper_id) if paper_id else (None, [])
    items = [] if pages else [item.model_dump() for item in grade_items(questions, [], 0)]
    run = LearningGrading(
        student_id=student_id, request_id=request_id, request_hash=digest, paper_id=paper_id,
        paper_title=title, paper_fingerprint=_fingerprint(questions) if paper_id else None,
        status="processing" if pages else "ready", page_count=len(pages), items=items,
        work_kind=work_kind, work_date=work_date, work_title=work_title,
    )
    student.version += 1
    if pages:
        db.add(GradingReceipt(student_id=student_id, request_id=request_id))
    db.add(run)
    await db.flush()
    if pages:
        # 路由使用 scope=function，只有事务提交且响应发出后才执行一次识别。
        background.add_task(_analyze, run.id, student_id, owner_id, pages, questions)
    return _view(run)


async def _analyze(run_id: UUID, student_id: UUID, owner_id: UUID, pages: list[str], questions: list[dict]) -> None:
    error = None
    items = []
    try:
        with model_task(run_id):
            async with asyncio.timeout(learning.GRADING_MAX_AGE.total_seconds()):
                recognized = await learning_vision.analyze_sheet(pages, questions)
        items = [item.model_dump() for item in grade_items(questions, recognized, len(pages))]
    except BusinessError as exc:
        # 不转发供应商报文、模型输出或凭据。
        error = _failure_message(exc)
    except TimeoutError:
        error = _INTERRUPTED
    except Exception as exc:
        logger.warning("Answer sheet failed run=%s error_type=%s", run_id, type(exc).__name__)
        error = "识别未完成。没有写入成绩，请检查模型服务和答卷格式。"
    async with AsyncSessionLocal.begin() as db:
        student = await db.scalar(select(LearningStudent).where(
            LearningStudent.id == student_id, LearningStudent.owner_id == owner_id,
        ).with_for_update())
        if student is None:
            return
        changed = await db.scalar(update(LearningGrading).where(
            LearningGrading.id == run_id, LearningGrading.student_id == student_id,
            LearningGrading.status == "processing",
            LearningGrading.created_at > datetime.now(timezone.utc) - learning.GRADING_MAX_AGE,
        ).values(status="failed" if error else "ready", items=items, error=error,
                 version=LearningGrading.version + 1).returning(LearningGrading.id))
        if changed:
            student.version += 1


def _failure_message(exc: BusinessError) -> str:
    if exc.code in (ErrorCode.UPSTREAM_TIMEOUT, ErrorCode.PARSE_TIMEOUT):
        return _INTERRUPTED
    if exc.code in (ErrorCode.RECOGNITION_MODEL_UNAVAILABLE, ErrorCode.MODEL_NOT_CONFIGURED,
                     ErrorCode.CONFIG_DISABLED, ErrorCode.CONFIG_UNAVAILABLE, ErrorCode.VERSION_CONFLICT):
        return "主视觉模型不可用或配置已变更，请在模型服务中心检查后再上传。"
    if exc.code == ErrorCode.VALIDATION_ERROR:
        return "题目内容超限或题号与标准卷不符，请检查试卷后分卷上传。"
    return "答卷识别失败或返回内容不完整，请检查图片清晰度、标准卷和视觉模型服务。未自动重试。"


async def _locked(db, owner_id, student_id, run_id, version):
    student = await learning._owned_student(db, owner_id, student_id)
    run = await db.scalar(select(LearningGrading).where(
        LearningGrading.id == run_id, LearningGrading.student_id == student_id,
    ).execution_options(populate_existing=True))
    if run is None:
        raise learning._missing()
    if run.version != version:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "批改已更新，请重新打开")
    return student, run


def _apply_edit(item: GradeItem, edit: GradeEdit) -> GradeItem:
    result = regrade_item(item, edit.answer, edit.full_score)
    score = edit.manual_score
    if score is None:
        if edit.note and not (item.source == "manual" and edit.note == item.diagnosis):
            result.diagnosis = edit.note
        return result
    if not result.answer and score > 0:
        raise _invalid("判为得分前请先补录学生作答")
    status = ("correct" if score == edit.full_score else "partial" if score else
              "incorrect" if result.answer else "blank")
    result = GradeItem.model_validate({
        **result.model_dump(), "source": "manual", "score": score, "status": status,
        "diagnosis": edit.note or f"教师核对后给分 {score:g} / {edit.full_score:g}。",
        "advice": "已核对通过。" if status == "correct" else "请对照本题评分依据订正，再独立完成一次。",
    })
    return result


async def revise(db, owner_id, student_id, run_id, body: Revision) -> GradingRun:
    student, run = await _locked(db, owner_id, student_id, run_id, body.version)
    if run.status != "ready":
        raise _invalid("只能修改待核对的批改草稿")
    items = [GradeItem.model_validate(row) for row in run.items]
    if len({e.index for e in body.edits}) != len(body.edits) or any(e.index >= len(items) for e in body.edits):
        raise _invalid("复核题目重复或不存在")
    for edit in body.edits:
        items[edit.index] = _apply_edit(items[edit.index], edit)
    run.items = [item.model_dump() for item in items]
    run.version += 1
    student.version += 1
    await db.flush()
    return _view(run)


async def confirm(db, owner_id, student_id, run_id, body: Confirmation) -> GradingRun:
    _, run = await _locked(db, owner_id, student_id, run_id, body.version)
    if run.status != "ready":
        raise _invalid("只有待核对的草稿可以写入成绩")
    items = [GradeItem.model_validate(row) for row in run.items]
    if not items or any(item.source == "review" or item.status == "uncertain"
                        or item.full_score is None or item.score is None for item in items):
        raise _invalid("请先核对所有待定题目并补齐每题满分和得分")
    if run.paper_fingerprint:
        if run.paper_id is None:
            raise _invalid("关联试卷已删除，无法确认本次批改")
        _, questions = await _paper(db, run.paper_id)
        if _fingerprint(questions) != run.paper_fingerprint:
            raise BusinessError(ErrorCode.SNAPSHOT_EXPIRED, "标准卷内容已更新，请重新核对新卷后批改")
    points = sum(round(item.score * 100) for item in items)
    full = sum(round(item.full_score * 100) for item in items)
    if full > 10_000_000:
        raise _invalid("整卷满分不能超过 100000 分")
    score = Score(subject=body.subject, score=points / 100, full_score=full / 100)
    exam = await learning.save_exam(db, owner_id, student_id, ExamInput(
        name=body.name, exam_date=body.exam_date, category=body.category, paper_id=run.paper_id, scores=[score],
    ))
    run.exam_id, run.status = exam.id, "confirmed"
    run.version += 1
    await db.flush()
    return _view(run, exam.name)


async def discard(db, owner_id, student_id, run_id, version) -> None:
    student, run = await _locked(db, owner_id, student_id, run_id, version)
    if run.status not in ("ready", "failed") and not _expired(run):
        raise _invalid("只能删除未确认的草稿或失败记录")
    await db.delete(run)
    student.version += 1
    await db.flush()
