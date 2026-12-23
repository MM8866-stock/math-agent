"""学生端登录码、会话与本人作业。只经由独立的学生端进程对公网暴露。

登录码由教师生成并只展示一次，库内仅存摘要。会话令牌用独立派生密钥签名，
管理后端的令牌解析不会接受它；令牌携带 access_version，重新生成或停用登录码即失效。
"""

import asyncio
import base64
import binascii
from datetime import datetime, timedelta, timezone
import hashlib
import hmac
import secrets
from uuid import UUID

from fastapi import BackgroundTasks
import jwt
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import defer

from app.config import settings
from app.models.learning import LearningGrading, LearningStudent
from app.schemas.learning_grading_items import GradeItem
from app.schemas.learning_portal import WorkDetail, WorkInput, WorkItem, WorkSummary
from app.services import learning, learning_grading, learning_vision
from app.services.learning_vision_pages import MAX_SHEET_BYTES
from app.utils.errors import BusinessError, ErrorCode

# Crockford Base32：去掉易混的 I、L、O、U。10 位约 50 比特，在线猜测不可行。
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_CODE_LENGTH = 10
SESSION_COOKIE = "student_session"
SESSION_MAX_AGE = int(timedelta(days=30).total_seconds())
_MEDIA = {b"\xff\xd8\xff": "image/jpeg", b"\x89PNG\r\n\x1a\n": "image/png"}


def _unauthorized() -> BusinessError:
    return BusinessError(ErrorCode.INVALID_TOKEN, "登录已失效，请重新输入登录码")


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


def _summary(run: LearningGrading) -> dict:
    view = learning_grading._view(run, summary=True)
    return {"id": run.id, "status": view.status, "kind": run.work_kind, "work_date": run.work_date,
            "title": run.work_title, "created_at": run.created_at, "page_count": run.page_count, "error": view.error}


def _works(student_id: UUID):
    return select(LearningGrading).where(
        LearningGrading.student_id == student_id, LearningGrading.work_kind.is_not(None),
    ).execution_options(populate_existing=True)


async def list_works(db: AsyncSession, student: LearningStudent) -> list[WorkSummary]:
    rows = await db.scalars(_works(student.id).options(defer(LearningGrading.items)).order_by(
        LearningGrading.work_date.desc(), LearningGrading.created_at.desc(), LearningGrading.id,
    ))
    return [WorkSummary(**_summary(run)) for run in rows]


async def get_work(db: AsyncSession, student: LearningStudent, work_id: UUID) -> WorkDetail:
    run = await db.scalar(_works(student.id).where(LearningGrading.id == work_id))
    if run is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "作业记录不存在")
    items = [WorkItem.model_validate(GradeItem.model_validate(row)) for row in run.items]
    return WorkDetail(**_summary(run), items=items)


def _decode_images(images: list[str]) -> list[tuple[bytes, str]]:
    decoded, total = [], 0
    for text in images:
        try:
            data = base64.b64decode(text, validate=True)
        except (binascii.Error, ValueError):
            raise BusinessError(ErrorCode.INVALID_FILE, "图片数据损坏，请重新选择照片") from None
        total += len(data)
        if total > MAX_SHEET_BYTES:
            raise BusinessError(ErrorCode.FILE_TOO_LARGE, "照片总大小不能超过 15 MiB，请减少张数")
        mime = next((media for magic, media in _MEDIA.items() if data.startswith(magic)), None)
        if mime is None:
            raise BusinessError(ErrorCode.UNSUPPORTED_FORMAT, "仅支持 JPEG 或 PNG 照片")
        decoded.append((data, mime))
    return decoded


def _render(images: list[tuple[bytes, str]]) -> list[str]:
    pages = []
    for data, mime in images:
        pages.extend(learning_vision.render_pages(data, mime))
    return pages


async def upload_work(
    db: AsyncSession, student: LearningStudent, body: WorkInput, background: BackgroundTasks,
) -> WorkSummary:
    """调用方须已提交鉴权事务。解码和渲染期间不持有数据库连接。"""
    images = _decode_images(body.images)
    pages = await asyncio.to_thread(_render, images)
    # 幂等摘要覆盖每张照片及其顺序，同一提交编号不能换图。
    digest = learning_grading._sheet_digest(None, b"".join(hashlib.sha256(data).digest() for data, _ in images))
    run = await learning_grading.create_run(
        db, student.owner_id, student.id, body.request_id, None, digest, pages, background,
        work_kind=body.kind, work_date=body.work_date, work_title=body.title,
    )
    return WorkSummary(id=run.id, status=run.status, kind=run.work_kind, work_date=run.work_date,
                       title=run.work_title, created_at=run.created_at, page_count=run.page_count, error=run.error)
