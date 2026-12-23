"""学生上传的后台批改与对账。

老师触发后记录进入 queued。任务先锁学生档案再领取记录，同一学生同时只有一份 processing
（另有部分唯一索引兜底），抢不到就保持排队，等前一份结束或对账时再派发。每次领取只调用
一次模型，不自动重试；超时从 started_at 起算。
"""

import asyncio
from datetime import datetime, timedelta, timezone
import logging
import uuid

from sqlalchemy import delete, exists, select
from sqlalchemy.orm import aliased

from app.models.learning import LearningGrading, LearningStudent
from app.services import learning, learning_catalog, learning_grading, learning_sheet_store as sheet_store, learning_vision
from app.tasks.celery_app import celery_app
from app.tasks.question_metadata_tasks import _session_factory
from app.utils.errors import BusinessError

logger = logging.getLogger(__name__)
# 学生开始上传后一直未提交的草稿保留时长。
DRAFT_MAX_AGE = timedelta(hours=24)
_MISSING_PHOTOS = "照片缺失或已损坏，无法批改。请退回让学生重新上传。"


async def _claim(factory, run_id: uuid.UUID) -> LearningGrading | None:
    async with factory.begin() as db:
        student_id = await db.scalar(select(LearningGrading.student_id).where(LearningGrading.id == run_id))
        if student_id is None:
            return None
        # 与老师端写操作一致：先锁档案，再锁记录。
        await db.scalar(select(LearningStudent.id).where(LearningStudent.id == student_id).with_for_update())
        run = await db.scalar(select(LearningGrading).where(
            LearningGrading.id == run_id, LearningGrading.status == "queued",
        ).with_for_update())
        if run is None or await db.scalar(select(LearningGrading.id).where(
            LearningGrading.student_id == student_id, LearningGrading.status == "processing",
        )):
            return None
        run.status, run.started_at = "processing", datetime.now(timezone.utc)
        run.version += 1
        return run


def _load_pages(student_id: uuid.UUID, run_id: uuid.UUID, page_count: int) -> list[str]:
    pages = []
    for page in range(1, page_count + 1):
        pages.extend(learning_vision.render_pages(sheet_store.read_page(student_id, run_id, page), "image/jpeg"))
    return pages


async def _next_queued(factory, student_id: uuid.UUID) -> uuid.UUID | None:
    async with factory() as db:
        return await db.scalar(select(LearningGrading.id).where(
            LearningGrading.student_id == student_id, LearningGrading.status == "queued",
        ).order_by(LearningGrading.created_at, LearningGrading.id).limit(1))


async def _grade(run_id: uuid.UUID) -> str:
    engine, factory = _session_factory()
    try:
        run = await _claim(factory, run_id)
        if run is None:
            return "skipped"
        async with factory() as db:
            owner_id = await db.scalar(select(LearningStudent.owner_id).where(LearningStudent.id == run.student_id))
            try:
                catalog = await learning_catalog.load(db)
            except BusinessError as exc:
                catalog, error = None, exc.message
        items = []
        if catalog is not None:
            try:
                pages = await asyncio.to_thread(_load_pages, run.student_id, run.id, run.page_count)
            except (FileNotFoundError, BusinessError):
                error = _MISSING_PHOTOS
            else:
                items, error = await learning_grading.recognize(run.id, pages, [], catalog, stored=True)
        await learning_grading.finish(factory, run.id, run.student_id, owner_id, items, error,
                                      catalog.version_id if catalog else None)
        if (following := await _next_queued(factory, run.student_id)) is not None:
            learning_grading.dispatch(following)
        return "failed" if error else "ready"
    finally:
        await engine.dispose()


@celery_app.task(name=learning_grading.GRADE_TASK, acks_late=False)
def grade_learning_run(run_id: str) -> str:
    # 不在 worker 丢失时重投：模型调用可能已计费，超时后交老师决定是否再批改。
    return asyncio.run(_grade(uuid.UUID(run_id)))


async def _reconcile() -> dict[str, int]:
    engine, factory = _session_factory()
    now = datetime.now(timezone.utc)
    try:
        async with factory.begin() as db:
            expired = (await db.execute(select(LearningGrading.id, LearningGrading.student_id).where(
                LearningGrading.status == "processing",
                LearningGrading.started_at <= now - learning.GRADING_MAX_AGE,
            ))).all()
            for run_id, student_id in expired:
                student = await db.scalar(
                    select(LearningStudent).where(LearningStudent.id == student_id).with_for_update())
                run = await db.scalar(select(LearningGrading).where(
                    LearningGrading.id == run_id, LearningGrading.status == "processing",
                ).with_for_update())
                if run is not None:
                    run.status, run.items, run.error = "failed", [], learning_grading.interrupted_message(run)
                    run.version += 1
                    student.version += 1
            stale = (await db.execute(delete(LearningGrading).where(
                LearningGrading.status == "uploading", LearningGrading.created_at <= now - DRAFT_MAX_AGE,
            ).returning(LearningGrading.student_id, LearningGrading.id))).all()
        for student_id, run_id in stale:
            sheet_store.remove_run(student_id, run_id)

        active = aliased(LearningGrading)
        async with factory() as db:
            waiting = (await db.scalars(
                select(LearningGrading.id).where(
                    LearningGrading.status == "queued",
                    ~exists().where(active.student_id == LearningGrading.student_id, active.status == "processing"),
                ).distinct(LearningGrading.student_id)
                .order_by(LearningGrading.student_id, LearningGrading.created_at, LearningGrading.id)
            )).all()
            stored = await asyncio.to_thread(sheet_store.stored_runs)
            known = set((await db.execute(select(LearningGrading.student_id, LearningGrading.id).where(
                LearningGrading.id.in_([run_id for _, run_id, _ in stored]),
            ))).all()) if stored else set()
        for run_id in waiting:
            learning_grading.dispatch(run_id)
        orphans = [(student_id, run_id) for student_id, run_id, _ in stored if (student_id, run_id) not in known]
        for student_id, run_id in orphans:
            sheet_store.remove_run(student_id, run_id)
        return {"expired": len(expired), "drafts": len(stale), "dispatched": len(waiting), "orphans": len(orphans)}
    finally:
        await engine.dispose()


@celery_app.task(name="app.tasks.reconcile_learning_runs")
def reconcile_learning_runs() -> dict[str, int]:
    return asyncio.run(_reconcile())
