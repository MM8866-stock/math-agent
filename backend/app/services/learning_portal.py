"""学生端登录码、会话与本人作业。只经由独立的学生端进程对公网暴露。

登录码由教师生成并只展示一次，库内仅存摘要。会话令牌用独立派生密钥签名，
管理后端的令牌解析不会接受它；令牌携带 access_version，重新生成或停用登录码即失效。

学生上传分三步：创建草稿、逐张上传、提交。提交后不调用模型，由老师触发批改、
审核并发布；学生端只看到“等待老师批改”“已退回”和已发布的结果。
"""

import asyncio
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import json
import secrets
from uuid import UUID

from fastapi import BackgroundTasks
import jwt
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.config import settings
from app.models.learning import GradingReceipt, LearningGrading, LearningStudent, LearningTask
from app.schemas.learning_grading_items import GradeItem
from app.schemas.learning_portal import DraftInput, PortalTask, WorkDetail, WorkItem, WorkSummary
from app.services import learning, learning_sheet_store as sheet_store, learning_vision
from app.utils.errors import BusinessError, ErrorCode

# Crockford Base32：去掉易混的 I、L、O、U。10 位约 50 比特，在线猜测不可行。
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_CODE_LENGTH = 10
SESSION_COOKIE = "student_session"
SESSION_MAX_AGE = int(timedelta(days=30).total_seconds())
MAX_PAGE_BYTES = 4 * 1024 * 1024
# 同时未完成的上传草稿上限，防止反复创建草稿占用磁盘。
_MAX_DRAFTS = 5
_STUDENT_DELETABLE = ("uploading", "submitted", "returned")


def _unauthorized() -> BusinessError:
    return BusinessError(ErrorCode.INVALID_TOKEN, "登录已失效，请重新输入登录码")


def _invalid(message: str) -> BusinessError:
    return BusinessError(ErrorCode.VALIDATION_ERROR, message)


def _code_digest(code: str) -> str:
    return hashlib.sha256(code.encode("ascii")).hexdigest()


def _normalize(raw: str) -> str | None:
    value = raw.strip().upper().translate(str.maketrans("OIL", "011", "- "))
    if len(value) != _CODE_LENGTH or any(char not in _ALPHABET for char in value):
        return None
    return value


def _session_key() -> bytes:
    # 与教师端令牌分开签名，避免两类令牌互相冒用。
    return hmac.new(settings.JWT_SECRET.encode(), b"student-portal-session-v1", hashlib.sha256).digest()


async def issue_code(db: AsyncSession, owner_id: UUID, student_id: UUID) -> str:
    student = await learning._owned_student(db, owner_id, student_id)
    code = "".join(secrets.choice(_ALPHABET) for _ in range(_CODE_LENGTH))
    student.access_code_hash = _code_digest(code)
    student.access_version += 1
    await db.flush()
    return f"{code[:4]}-{code[4:8]}-{code[8:]}"


async def revoke_code(db: AsyncSession, owner_id: UUID, student_id: UUID) -> None:
    student = await learning._owned_student(db, owner_id, student_id)
    student.access_code_hash = None
    student.access_version += 1
    await db.flush()


async def login(db: AsyncSession, raw_code: str) -> tuple[LearningStudent, str]:
    code = _normalize(raw_code)
    student = code and await db.scalar(
        select(LearningStudent).where(LearningStudent.access_code_hash == _code_digest(code))
    )
    if not student:
        raise BusinessError(ErrorCode.INVALID_TOKEN, "登录码不正确，请向老师确认")
    token = jwt.encode({
        "sid": str(student.id), "ver": student.access_version,
        "exp": datetime.now(timezone.utc) + timedelta(seconds=SESSION_MAX_AGE),
    }, _session_key(), algorithm="HS256")
    return student, token


async def current_student(db: AsyncSession, token: str | None) -> LearningStudent:
    if not token:
        raise _unauthorized()
    try:
        payload = jwt.decode(token, _session_key(), algorithms=["HS256"], options={"require": ["exp"]})
        student_id, version = UUID(payload["sid"]), payload["ver"]
    except (jwt.PyJWTError, KeyError, TypeError, ValueError):
        raise _unauthorized() from None
    student = await db.get(LearningStudent, student_id, populate_existing=True)
    if student is None or student.access_code_hash is None or student.access_version != version:
        raise _unauthorized()
    return student


def _student_status(run: LearningGrading) -> str:
    """老师端的排队、批改中、待核对与失败对学生都是“等待老师批改”，发布后才显示结果。"""
    if run.status in ("uploading", "returned"):
        return run.status
    return "done" if run.published_at is not None else "waiting"


def _summary(run: LearningGrading) -> dict:
    return {"id": run.id, "status": _student_status(run), "kind": run.work_kind, "work_date": run.work_date,
            "title": run.work_title, "created_at": run.created_at, "page_count": run.page_count,
            "return_note": run.return_note, "confirmed": run.status == "confirmed", "task_id": run.task_id}


def _works(student_id: UUID):
    return select(LearningGrading).where(
        LearningGrading.student_id == student_id, LearningGrading.work_kind.is_not(None),
    ).execution_options(populate_existing=True)


async def _work(db: AsyncSession, student: LearningStudent, work_id: UUID, *, lock: bool = False) -> LearningGrading:
    query = _works(student.id).where(LearningGrading.id == work_id)
    run = await db.scalar(query.with_for_update() if lock else query)
    if run is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "作业记录不存在")
    return run


async def list_works(db: AsyncSession, student: LearningStudent) -> list[WorkSummary]:
    rows = await db.scalars(_works(student.id).options(defer(LearningGrading.items)).order_by(
        LearningGrading.work_date.desc(), LearningGrading.created_at.desc(), LearningGrading.id,
    ))
    return [WorkSummary(**_summary(run)) for run in rows]


def _item(row: dict) -> WorkItem:
    item = GradeItem.model_validate(row)
    return WorkItem(**item.model_dump(include=set(WorkItem.model_fields) - {"teacher_edited"}),
                    teacher_edited=item.source == "manual")


async def get_work(db: AsyncSession, student: LearningStudent, work_id: UUID) -> WorkDetail:
    run = await _work(db, student, work_id)
    summary = _summary(run)
    items = [_item(row) for row in run.items] if summary["status"] == "done" else []
    missing = await asyncio.to_thread(sheet_store.missing_pages, student.id, work_id, run.page_count)
    return WorkDetail(**summary, items=items, photos=not missing)


def _draft_digest(body: DraftInput) -> str:
    fields = body.model_dump(mode="json", exclude={"request_id"})
    return hashlib.sha256(json.dumps(fields, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


async def create_draft(db: AsyncSession, student: LearningStudent, body: DraftInput) -> WorkSummary:
    """同一提交编号重放返回原草稿，便于断网后继续上传；换内容则冲突。"""
    locked = await learning._owned_student(db, student.owner_id, student.id)
    digest = _draft_digest(body)
    existing = await db.scalar(select(LearningGrading).where(
        LearningGrading.student_id == student.id, LearningGrading.request_id == body.request_id,
    ))
    if existing is not None:
        if existing.request_hash != digest or existing.work_kind is None:
            raise BusinessError(ErrorCode.IDEMPOTENCY_CONFLICT, "提交编号冲突，请重新上传")
        return WorkSummary(**_summary(existing))
    if await db.get(GradingReceipt, (student.id, body.request_id)):
        raise BusinessError(ErrorCode.IDEMPOTENCY_CONFLICT, "这次上传已被删除，请重新选择照片上传")
    drafts = await db.scalar(select(func.count()).where(
        LearningGrading.student_id == student.id, LearningGrading.status == "uploading",
    ))
    if drafts >= _MAX_DRAFTS:
        raise BusinessError(ErrorCode.RESOURCE_IN_USE, "未完成的上传太多，请先删除列表里“上传未完成”的记录")
    if body.task_id is not None:
        task = await db.scalar(select(LearningTask.id).where(
            LearningTask.id == body.task_id, LearningTask.student_id == student.id,
        ))
        if task is None:
            raise _invalid("关联的待办任务不存在")
    run = LearningGrading(
        student_id=student.id, request_id=body.request_id, request_hash=digest, status="uploading",
        page_count=body.page_count, items=[], work_kind=body.kind, work_date=body.work_date,
        work_title=body.title, task_id=body.task_id,
    )
    db.add(run)
    db.add(GradingReceipt(student_id=student.id, request_id=body.request_id))
    locked.version += 1
    await db.flush()
    return WorkSummary(**_summary(run))


def _check_photo(data: bytes) -> None:
    if not data.startswith(b"\xff\xd8\xff"):
        raise BusinessError(ErrorCode.UNSUPPORTED_FORMAT, "仅支持 JPEG 照片，请刷新页面后重试")
    # 完整解码一次，拒绝截断或损坏的图片，结果不保留。
    learning_vision.render_pages(data, "image/jpeg")


async def put_page(db: AsyncSession, student: LearningStudent, work_id: UUID, page: int, data: bytes) -> None:
    """调用方须先读完请求体；校验和写盘期间不持有数据库连接。"""
    run = await _work(db, student, work_id)
    if run.status != "uploading":
        raise _invalid("这次上传已经提交，不能再修改照片")
    if not 1 <= page <= run.page_count:
        raise _invalid("照片序号超出范围")
    await db.commit()
    await asyncio.to_thread(_check_photo, data)
    await asyncio.to_thread(sheet_store.write_page, student.id, work_id, page, data)


async def submit(db: AsyncSession, student: LearningStudent, work_id: UUID) -> WorkSummary:
    locked = await learning._owned_student(db, student.owner_id, student.id)
    run = await _work(db, student, work_id, lock=True)
    if run.status == "uploading":
        missing = await asyncio.to_thread(sheet_store.missing_pages, student.id, work_id, run.page_count)
        if missing:
            raise _invalid(f"第 {'、'.join(map(str, missing))} 张照片还没上传成功，请重试")
        run.status = "submitted"
        run.version += 1
        locked.version += 1
        await db.flush()
    # 已提交过的重复请求直接返回当前状态，便于网络中断后重试。
    return WorkSummary(**_summary(run))


async def delete_work(db: AsyncSession, student: LearningStudent, work_id: UUID, background: BackgroundTasks) -> None:
    locked = await learning._owned_student(db, student.owner_id, student.id)
    run = await _work(db, student, work_id, lock=True)
    if run.status not in _STUDENT_DELETABLE:
        raise _invalid("老师已经开始处理这份作业，不能删除，如有问题请联系老师")
    await db.delete(run)
    locked.version += 1
    await db.flush()
    background.add_task(sheet_store.remove_run, student.id, work_id)


async def read_page(db: AsyncSession, student: LearningStudent, work_id: UUID, page: int) -> bytes:
    run = await _work(db, student, work_id)
    if not 1 <= page <= run.page_count:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "照片不存在")
    await db.commit()
    try:
        return await asyncio.to_thread(sheet_store.read_page, student.id, work_id, page)
    except FileNotFoundError:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "照片不存在") from None


async def list_tasks(db: AsyncSession, student: LearningStudent) -> list[PortalTask]:
    recent_cutoff = datetime.now(timezone.utc) - timedelta(days=14)
    rows = (await db.scalars(
        select(LearningTask)
        .where(
            LearningTask.student_id == student.id,
            (LearningTask.status.in_(("pending", "done"))) | (LearningTask.created_at >= recent_cutoff),
        )
        .order_by(LearningTask.due_date.asc().nulls_last(), LearningTask.created_at.desc(), LearningTask.id)
    )).all()
    order = {"pending": 0, "done": 1, "verified": 2}
    rows.sort(key=lambda task: order.get(task.status, 3))
    return [
        PortalTask(
            id=task.id,
            title=task.title,
            subject=task.subject,
            due_date=task.due_date,
            status=task.status,
            review_correct=task.review_correct,
            review_total=task.review_total,
            is_redo=bool(task.source_mistakes),
        )
        for task in rows
    ]
