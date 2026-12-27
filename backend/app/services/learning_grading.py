"""答卷草稿与成绩确认，不进入共享题库。

教师上传的文件只在本次请求和进程内任务中使用。学生端照片留存在磁盘，由老师触发
Celery 批改任务，审核后发布给学生或退回。
"""

import asyncio
import base64
from datetime import date, datetime, timezone
import hashlib
import json
import logging
from uuid import UUID, uuid4

from fastapi import BackgroundTasks, Request
import pymupdf
from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.database import AsyncSessionLocal
from app.models.learning import GradingReceipt, LearningExam, LearningGrading, LearningStudent, LearningTask
from app.models.paper import Paper
from app.schemas.learning import ExamInput, Score
from app.schemas.learning_grading import (
    Completeness, Confirmation, GradeEdit, GradingMetaUpdate, GradingRun, GradingSummary,
    PageRole, PendingWorks, ReturnWork, Revision,
)
from app.schemas.learning_grading_items import CAUSE_STATUSES, GradeItem
from app.services import learning, learning_catalog, learning_insights, learning_sheet_store as sheet_store, learning_vision
from app.services.learning_catalog import Catalog
from app.services.learning_grading_rules import grade_items, paper_questions, regrade_item
from app.services.learning_vision_pages import MAX_SHEET_BYTES
from app.services.settings.usage_accounting import model_task
from app.tasks.celery_app import celery_app
from app.utils.errors import BusinessError, ErrorCode

logger = logging.getLogger(__name__)
GRADE_TASK = "app.tasks.grade_learning_run"
SHEET_MEDIA = {"pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg"}
# 尚未返回模型结果时进程意外退出，原图不可恢复。到期明确提示重新上传，不自动再次计费。
_INTERRUPTED = "识别已中断或超时。原件未保留，未自动重试，请核对调用记录后重新上传。"
# 学生端照片留存在磁盘，超时后由老师决定是否再次批改。
_INTERRUPTED_STORED = "识别已中断或超时，未自动重试。照片已保留，可核对调用记录后再次开始批改。"


def interrupted_message(run: LearningGrading) -> str:
    return _INTERRUPTED_STORED if run.work_kind else _INTERRUPTED


def _invalid(message: str) -> BusinessError:
    return BusinessError(ErrorCode.VALIDATION_ERROR, message)


def _expired(run: LearningGrading) -> bool:
    return run.status == "processing" and run.started_at + learning.GRADING_MAX_AGE <= datetime.now(timezone.utc)


def _view(run: LearningGrading, exam_name: str | None = None, *, summary: bool = False):
    result = (GradingSummary if summary else GradingRun).model_validate(run)
    result.exam_name = exam_name
    if _expired(run):
        result.status, result.error = "failed", interrupted_message(run)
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
    digest: str, pages: list[str], background: BackgroundTasks,
) -> GradingRun:
    """教师上传：锁档案后做幂等、单学生单任务和计费回执判断，提交后在本进程内识别一次。"""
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
        active.status, active.error = "failed", interrupted_message(active)
        active.version += 1
        await db.flush()

    title, questions = await _paper(db, paper_id) if paper_id else (None, [])
    # 识别前确认目录可用，缺目录时不调用模型。
    catalog = await learning_catalog.load(db) if pages else None
    items = [] if pages else [item.model_dump() for item in grade_items(questions, [], 0)]
    run = LearningGrading(
        student_id=student_id, request_id=request_id, request_hash=digest, paper_id=paper_id,
        paper_title=title, paper_fingerprint=_fingerprint(questions) if paper_id else None,
        status="processing" if pages else "ready", page_count=len(pages), items=items,
        started_at=datetime.now(timezone.utc) if pages else None,
    )
    student.version += 1
    if pages:
        db.add(GradingReceipt(student_id=student_id, request_id=request_id))
    db.add(run)
    await db.flush()
    if pages:
        # 路由使用 scope=function，只有事务提交且响应发出后才执行一次识别。
        background.add_task(_analyze, run.id, student_id, owner_id, pages, questions, catalog)
    return _view(run)


async def _analyze(
    run_id: UUID, student_id: UUID, owner_id: UUID, pages: list[str], questions: list[dict], catalog: Catalog,
) -> None:
    items, error = await recognize(run_id, pages, questions, catalog, stored=False)
    await finish(AsyncSessionLocal, run_id, student_id, owner_id, items, error, catalog.version_id)


async def recognize(
    run_id: UUID, pages: list[str], questions: list[dict], catalog: Catalog, *, stored: bool,
) -> tuple[list[dict], str | None]:
    """调用一次主视觉模型，返回逐题结果或可展示的失败原因，不重试。"""
    try:
        with model_task(run_id):
            async with asyncio.timeout(learning.GRADING_MAX_AGE.total_seconds()):
                recognized = await learning_vision.analyze_sheet(pages, questions, catalog)
        return [item.model_dump() for item in grade_items(questions, recognized, len(pages), catalog)], None
    except BusinessError as exc:
        # 不转发供应商报文、模型输出或凭据。
        return [], _failure_message(exc, stored=stored)
    except TimeoutError:
        return [], _INTERRUPTED_STORED if stored else _INTERRUPTED
    except Exception as exc:
        logger.warning("Answer sheet failed run=%s error_type=%s", run_id, type(exc).__name__)
        return [], "识别未完成。没有写入成绩，请检查模型服务和答卷格式。"


async def finish(
    session_factory, run_id: UUID, student_id: UUID, owner_id: UUID, items: list[dict], error: str | None,
    taxonomy_version_id: UUID | None,
) -> bool:
    """只覆盖仍在批改且未超时的记录；记录已被删除、超时判失败或重新排队时丢弃本次结果。"""
    async with session_factory.begin() as db:
        student = await db.scalar(select(LearningStudent).where(
            LearningStudent.id == student_id, LearningStudent.owner_id == owner_id,
        ).with_for_update())
        if student is None:
            return False
        changed = await db.scalar(update(LearningGrading).where(
            LearningGrading.id == run_id, LearningGrading.student_id == student_id,
            LearningGrading.status == "processing",
            LearningGrading.started_at > datetime.now(timezone.utc) - learning.GRADING_MAX_AGE,
        ).values(status="failed" if error else "ready", items=items, error=error,
                 taxonomy_version_id=None if error else taxonomy_version_id,
                 version=LearningGrading.version + 1).returning(LearningGrading.id))
        if changed:
            student.version += 1
        return changed is not None


def _failure_message(exc: BusinessError, *, stored: bool) -> str:
    if exc.code in (ErrorCode.UPSTREAM_TIMEOUT, ErrorCode.PARSE_TIMEOUT):
        return _INTERRUPTED_STORED if stored else _INTERRUPTED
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


def _cause_fields(status: str, cause: str | None) -> dict:
    """错因由老师在编辑时给出；判对或空白时连同易错点一起清除。"""
    if status in CAUSE_STATUSES:
        return {"error_cause": cause}
    return {"error_cause": None, "pitfall_ids": [], "pitfalls": []}


def _apply_edit(item: GradeItem, edit: GradeEdit) -> GradeItem:
    result = regrade_item(item, edit.answer, edit.full_score)
    score = edit.manual_score
    if score is None:
        if edit.note and not (item.source == "manual" and edit.note == item.diagnosis):
            result.diagnosis = edit.note
        return GradeItem.model_validate({
            **result.model_dump(), **_cause_fields(result.status, edit.error_cause),
        })
    if not result.answer and score > 0:
        raise _invalid("判为得分前请先补录学生作答")
    status = ("correct" if score == edit.full_score else "partial" if score else
              "incorrect" if result.answer else "blank")
    if status in ("incorrect", "partial") and edit.error_cause is None:
        raise _invalid(f"请为第 {item.number} 题选择错因")
    return GradeItem.model_validate({
        **result.model_dump(), "source": "manual", "score": score, "status": status,
        "diagnosis": edit.note or f"教师核对后给分 {score:g} / {edit.full_score:g}。",
        "advice": "已核对通过。" if status == "correct" else "请对照本题评分依据订正，再独立完成一次。",
        **_cause_fields(status, edit.error_cause),
    })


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


async def _auto_verify_linked_task(db: AsyncSession, run: LearningGrading) -> None:
    """关联待办任务或重做卷的批改发布/确认时，自动回填复查题数（不覆盖已人工复查的任务）。"""
    if run.task_id is None:
        return
    task = await db.scalar(
        select(LearningTask).where(LearningTask.id == run.task_id, LearningTask.student_id == run.student_id)
        .with_for_update()
    )
    if task is None or task.status == "verified":
        return
    judged = 0
    correct = 0
    for row in run.items:
        item = GradeItem.model_validate(row)
        if item.status in ("correct", "partial", "incorrect", "blank"):
            judged += 1
            if item.status == "correct":
                correct += 1
    if judged > 0:
        task.status = "verified"
        task.review_correct = correct
        task.review_total = judged
        task.version += 1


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
    if body.paper_mode is not None:
        run.paper_mode = body.paper_mode
    await _auto_verify_linked_task(db, run)
    run.version += 1
    await db.flush()
    return _view(run, exam.name)


# 老师可删除的状态。批改中的记录要等结束或超时，已确认的随考试成绩一起删除。
_DISCARDABLE = ("uploading", "submitted", "queued", "ready", "failed", "returned")


async def discard(db, owner_id, student_id, run_id, version, background: BackgroundTasks) -> None:
    student, run = await _locked(db, owner_id, student_id, run_id, version)
    if run.status not in _DISCARDABLE and not _expired(run):
        raise _invalid("批改中或已确认入档的记录不能删除")
    await db.delete(run)
    student.version += 1
    await db.flush()
    if run.work_kind:
        # 事务提交后再删照片；删除失败留下的目录由对账清理。
        background.add_task(sheet_store.remove_run, student_id, run_id)


def _student_work(run: LearningGrading) -> None:
    if run.work_kind is None:
        raise _invalid("只有学生端上传的记录支持此操作")


def dispatch(run_id: UUID) -> None:
    """尽力投递批改任务。投递失败时记录保持排队，由每分钟对账补派。"""
    try:
        celery_app.send_task(GRADE_TASK, args=[str(run_id)])
    except Exception:
        logger.warning("Learning grading dispatch pending run=%s", run_id)


async def grade(db, owner_id, student_id, run_id, version, background: BackgroundTasks) -> GradingRun:
    """老师开始批改或重新批改学生上传，次数不限；已发布的需先撤回，避免学生看到未审核结果。"""
    student, run = await _locked(db, owner_id, student_id, run_id, version)
    _student_work(run)
    if run.status not in ("submitted", "failed", "ready") or run.published_at is not None:
        raise _invalid("只能批改已提交、失败或未发布的记录，已发布的请先撤回发布")
    if missing := await asyncio.to_thread(sheet_store.missing_pages, student_id, run_id, run.page_count):
        raise _invalid(f"照片缺失（第 {'、'.join(map(str, missing))} 张），请退回让学生重新上传")
    run.status, run.items, run.error, run.started_at = "queued", [], None, None
    # 重新批改后题目序号可能变化，旧的订正标记不再对应。
    await learning_insights.clear_marks(db, run.id)
    run.version += 1
    student.version += 1
    await db.flush()
    background.add_task(dispatch, run.id)
    return _view(run)


async def publish(db, owner_id, student_id, run_id, version) -> GradingRun:
    _, run = await _locked(db, owner_id, student_id, run_id, version)
    _student_work(run)
    if run.status not in ("ready", "confirmed"):
        raise _invalid("批改完成后才能发布给学生")
    if run.status == "ready" and any(GradeItem.model_validate(row).source == "review" for row in run.items):
        raise _invalid("还有需要人工复核的题，请先核对后再发布")
    run.published_at = run.published_at or datetime.now(timezone.utc)
    await _auto_verify_linked_task(db, run)
    run.version += 1
    await db.flush()
    return _view(run)


async def withdraw(db, owner_id, student_id, run_id, version) -> GradingRun:
    _, run = await _locked(db, owner_id, student_id, run_id, version)
    _student_work(run)
    if run.status != "ready" or run.published_at is None:
        raise _invalid("只有已发布且未入档的记录可以撤回")
    run.published_at = None
    run.version += 1
    await db.flush()
    return _view(run)


async def return_work(db, owner_id, student_id, run_id, body: ReturnWork) -> GradingRun:
    student, run = await _locked(db, owner_id, student_id, run_id, body.version)
    _student_work(run)
    if run.status not in ("submitted", "failed", "ready") or run.published_at is not None:
        raise _invalid("只能退回已提交、失败或未发布的记录")
    run.status, run.items, run.error, run.return_note = "returned", [], None, body.note
    await learning_insights.clear_marks(db, run.id)
    run.version += 1
    student.version += 1
    await db.flush()
    return _view(run)


def _data_urls(student_id: UUID, run_id: UUID, page_count: int) -> list[str]:
    try:
        return ["data:image/jpeg;base64," + base64.b64encode(sheet_store.read_page(student_id, run_id, page)).decode()
                for page in range(1, page_count + 1)]
    except FileNotFoundError:
        raise _invalid("照片缺失，请退回让学生重新上传") from None


async def stored_pages(db, owner_id, student_id, run_id) -> list[str]:
    await learning._owned_student(db, owner_id, student_id, read=True)
    run = await db.scalar(select(LearningGrading).where(
        LearningGrading.id == run_id, LearningGrading.student_id == student_id,
    ))
    if run is None:
        raise learning._missing()
    _student_work(run)
    if run.status == "uploading":
        raise _invalid("学生尚未上传完成")
    page_count = run.page_count
    await db.commit()
    return await asyncio.to_thread(_data_urls, student_id, run_id, page_count)


async def pending_counts(db: AsyncSession, owner_id: UUID) -> list[PendingWorks]:
    rows = await db.execute(
        select(LearningGrading.student_id, func.count())
        .join(LearningStudent, LearningStudent.id == LearningGrading.student_id)
        .where(LearningStudent.owner_id == owner_id, LearningGrading.status == "submitted")
        .group_by(LearningGrading.student_id)
    )
    return [PendingWorks(student_id=student_id, count=count) for student_id, count in rows]


_ARCHIVE_MAX_PAGES = 24
_ARCHIVE_MAX_IMAGE_BYTES = 8 * 1024 * 1024
_ARCHIVE_MAX_SIDE = 2200
_VALID_PAGE_ROLES = {"question", "answer", "extra"}


def _normalize_archive_image(raw: bytes) -> bytes:
    if not raw or len(raw) > _ARCHIVE_MAX_IMAGE_BYTES:
        raise _invalid("单张图片须非空且不超过 8 MiB")
    try:
        pix = pymupdf.Pixmap(raw)
        if pix.alpha or pix.colorspace is None or pix.colorspace.n != 3:
            pix = pymupdf.Pixmap(pymupdf.csRGB, pix)
        longest = max(pix.width, pix.height)
        if longest > _ARCHIVE_MAX_SIDE:
            scale = _ARCHIVE_MAX_SIDE / longest
            target_w = max(1, round(pix.width * scale))
            target_h = max(1, round(pix.height * scale))
            doc = pymupdf.open()
            page = doc.new_page(width=target_w, height=target_h)
            page.insert_image(page.rect, pixmap=pix)
            pix = page.get_pixmap(alpha=False)
            doc.close()
        return pix.tobytes("jpeg", jpg_quality=85)
    except Exception:
        raise BusinessError(ErrorCode.UNSUPPORTED_FORMAT, "存在无法解析的图片文件，仅支持清晰的 JPEG 或 PNG 图片") from None


def _normalize_roles(roles: list[str], count: int) -> list[PageRole]:
    normalized: list[PageRole] = []
    for idx in range(count):
        val = roles[idx] if idx < len(roles) else "extra"
        normalized.append(val if val in _VALID_PAGE_ROLES else "extra")  # type: ignore[arg-type]
    return normalized


async def create_teacher_archive(
    db: AsyncSession,
    owner_id: UUID,
    student_id: UUID,
    *,
    kind: str,
    work_date: date,
    title: str | None,
    completeness: Completeness,
    date_estimated: bool,
    pages_data: list[bytes],
    page_roles: list[str],
) -> GradingRun:
    """教师端微信多图批量归档：原图永久留存磁盘，支持先存试题后补答题卡。"""
    if kind not in ("homework", "test"):
        raise _invalid("归档类型须为作业或阶段测试")
    if not 1 <= len(pages_data) <= _ARCHIVE_MAX_PAGES:
        raise _invalid(f"每次归档需包含 1～{_ARCHIVE_MAX_PAGES} 张图片")
    student = await learning._owned_student(db, owner_id, student_id)
    cleaned_roles = _normalize_roles(page_roles, len(pages_data))
    jpegs = [await asyncio.to_thread(_normalize_archive_image, raw) for raw in pages_data]
    request_id = uuid4()
    digest = hashlib.sha256(f"archive:{student_id}:{request_id}".encode()).hexdigest()
    run = LearningGrading(
        student_id=student.id,
        request_id=request_id,
        request_hash=digest,
        status="submitted",
        page_count=len(jpegs),
        items=[],
        work_kind=kind,
        work_date=work_date,
        work_title=(title.strip()[:120] if title and title.strip() else None),
        page_roles=cleaned_roles,
        completeness=completeness,
        date_estimated=date_estimated,
    )
    db.add(run)
    db.add(GradingReceipt(student_id=student.id, request_id=request_id))
    student.version += 1
    await db.flush()
    run_id = run.id
    for idx, data in enumerate(jpegs, start=1):
        await asyncio.to_thread(sheet_store.write_page, student.id, run_id, idx, data)
    return _view(run)


async def append_archive_pages(
    db: AsyncSession,
    owner_id: UUID,
    student_id: UUID,
    run_id: UUID,
    version: int,
    *,
    pages_data: list[bytes],
    page_roles: list[str],
) -> GradingRun:
    """往同一场次追加补传页面（例如先存试题页，出分后再补传答题卡页）。"""
    student, run = await _locked(db, owner_id, student_id, run_id, version)
    _student_work(run)
    if run.status in ("processing", "confirmed") or run.published_at is not None:
        raise _invalid("批改中、已发布或已确认入档的记录不能再补传照片，请先撤回发布")
    if not pages_data:
        raise _invalid("请选择要补传的图片")
    if run.page_count + len(pages_data) > _ARCHIVE_MAX_PAGES:
        raise _invalid(f"同一份档案最多保存 {_ARCHIVE_MAX_PAGES} 张照片")
    cleaned_new_roles = _normalize_roles(page_roles, len(pages_data))
    jpegs = [await asyncio.to_thread(_normalize_archive_image, raw) for raw in pages_data]
    old_count = run.page_count
    old_roles = list(run.page_roles) if run.page_roles else ["extra"] * old_count
    for offset, data in enumerate(jpegs, start=1):
        await asyncio.to_thread(sheet_store.write_page, student.id, run.id, old_count + offset, data)
    run.page_count = old_count + len(jpegs)
    run.page_roles = old_roles + cleaned_new_roles
    run.version += 1
    student.version += 1
    await db.flush()
    return _view(run)


async def update_grading_meta(
    db: AsyncSession,
    owner_id: UUID,
    student_id: UUID,
    run_id: UUID,
    body: GradingMetaUpdate,
) -> GradingRun:
    """更新归档元数据：卷名、卷面日期、日期推定标记、完整度及每页角色。"""
    student, run = await _locked(db, owner_id, student_id, run_id, body.version)
    _student_work(run)
    if body.work_title is not None:
        run.work_title = body.work_title
    if body.work_date is not None:
        run.work_date = body.work_date
    if body.completeness is not None:
        run.completeness = body.completeness
    if body.date_estimated is not None:
        run.date_estimated = body.date_estimated
    if body.page_roles is not None:
        if len(body.page_roles) != run.page_count:
            raise _invalid("页面角色数量须与当前总页数一致")
        run.page_roles = list(body.page_roles)
    run.version += 1
    student.version += 1
    await db.flush()
    return _view(run)
