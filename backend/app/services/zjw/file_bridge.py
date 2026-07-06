"""Bridge rendered ZJW papers into the existing file import pipeline."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.file import File, FileType, LicenseType, ParseStatus
from app.models.processing_task import ProcessingTask, TaskStatus, TaskType
from app.models.zjw_paper_render import ZjwPaperRender
from app.models.zjw_source_paper import ZjwSourcePaper
from app.services.files.stage_state import build_retry_stages, stage_template


class DispatcherTask(Protocol):
    """Minimal Celery task boundary for the existing import dispatcher."""

    def delay(self, file_id: str, task_id: str):
        """Queue an import dispatcher task."""


@dataclass(frozen=True)
class FileBridgeResult:
    """Result of bridging one rendered paper into File/ProcessingTask."""

    file: File
    task: ProcessingTask
    file_created: bool
    task_created: bool
    dispatched: bool


@dataclass(frozen=True)
class MinerUCallBudget:
    """MinerU call budget summary for one ZJW batch."""

    mode: str
    planned_calls_known: bool
    planned_calls: int
    reused_calls: int
    actual_calls: int


async def bridge_render_to_file_and_task(
    db: AsyncSession,
    *,
    paper: ZjwSourcePaper,
    render: ZjwPaperRender,
    dispatcher_task: DispatcherTask | None = None,
) -> FileBridgeResult:
    """Create or reuse one PDF File and one main ProcessingTask for a ZJW render."""

    if not render.pdf_path or not render.pdf_hash:
        raise ValueError("render must have pdf_path and pdf_hash before File Bridge")

    file_rec, file_created = await _get_or_create_file(db, paper=paper, render=render)
    render.file_id = file_rec.id
    task, task_created = await _get_or_create_task(db, file_rec=file_rec, render=render)
    render.processing_task_id = task.id
    await db.flush()

    dispatched = False
    if dispatcher_task is not None and not task.celery_task_id:
        result = dispatcher_task.delay(str(file_rec.id), str(task.id))
        task.celery_task_id = getattr(result, "id", None)
        dispatched = True
        await db.flush()

    return FileBridgeResult(
        file=file_rec,
        task=task,
        file_created=file_created,
        task_created=task_created,
        dispatched=dispatched,
    )


async def bridge_render_with_existing_dispatcher(
    db: AsyncSession,
    *,
    paper: ZjwSourcePaper,
    render: ZjwPaperRender,
) -> FileBridgeResult:
    """Bridge a render and call the existing Celery import dispatcher."""

    from app.tasks.parse_tasks import dispatch_import_pipeline

    return await bridge_render_to_file_and_task(
        db,
        paper=paper,
        render=render,
        dispatcher_task=dispatch_import_pipeline,
    )


async def compute_batch_mineru_call_budget(
    db: AsyncSession,
    *,
    tenant_id,
    import_batch_id,
) -> MinerUCallBudget:
    """Compute planned and observed MinerU calls for a ZJW import batch."""

    render_result = await db.execute(
        select(ZjwPaperRender).where(
            ZjwPaperRender.tenant_id == tenant_id,
            ZjwPaperRender.import_batch_id == import_batch_id,
            ZjwPaperRender.status == "rendered",
        )
    )
    renders = list(render_result.scalars())
    file_ids = {render.file_id for render in renders if render.file_id}
    file_by_id: dict = {}
    tasks: list[ProcessingTask] = []
    if file_ids:
        file_result = await db.execute(
            select(File).where(
                File.tenant_id == tenant_id,
                File.id.in_(file_ids),
            )
        )
        file_by_id = {file.id: file for file in file_result.scalars()}
        task_result = await db.execute(
            select(ProcessingTask).where(
                ProcessingTask.tenant_id == tenant_id,
                ProcessingTask.file_id.in_(file_ids),
                ProcessingTask.task_type.in_([TaskType.parse_file, TaskType.retry_file]),
            )
        )
        tasks = list(task_result.scalars())
    task_by_id = {task.id: task for task in tasks}

    planned_papers = set()
    reused_papers = set()
    actual_papers = set()
    for render in renders:
        file_rec = file_by_id.get(render.file_id)
        task = task_by_id.get(render.processing_task_id)
        if file_rec is not None and file_rec.import_batch_id != import_batch_id:
            reused_papers.add(render.paper_id)
            continue
        planned_papers.add(render.paper_id)
        if task is not None and _mineru_stage_has_started(task):
            actual_papers.add(render.paper_id)

    return MinerUCallBudget(
        mode="once_per_paper",
        planned_calls_known=True,
        planned_calls=len(planned_papers),
        reused_calls=len(reused_papers),
        actual_calls=len(actual_papers),
    )


async def _get_or_create_file(
    db: AsyncSession,
    *,
    paper: ZjwSourcePaper,
    render: ZjwPaperRender,
) -> tuple[File, bool]:
    if render.file_id:
        existing = await db.get(File, render.file_id)
        if existing:
            return existing, False

    existing_result = await db.execute(
        select(File)
        .where(
            File.tenant_id == render.tenant_id,
            File.file_type == FileType.pdf,
            File.content_hash == render.pdf_hash,
        )
        .order_by(File.updated_at.desc())
    )
    existing_file = existing_result.scalars().first()
    if existing_file:
        return existing_file, False

    file_rec = File(
        tenant_id=render.tenant_id,
        user_id=paper.user_id,
        import_batch_id=render.import_batch_id,
        filename=f"{paper.title or 'zjw-paper'}-{render.id}.pdf",
        file_type=FileType.pdf,
        storage_path=str(render.pdf_path),
        content_hash=render.pdf_hash,
        subject=paper.subject,
        stage=paper.stage,
        grade=paper.grade,
        total_pages=render.page_count,
        parse_status=ParseStatus.uploaded,
        source_name=paper.title,
        license_type=LicenseType.reference,
    )
    db.add(file_rec)
    await db.flush()
    return file_rec, True


async def _get_or_create_task(
    db: AsyncSession,
    *,
    file_rec: File,
    render: ZjwPaperRender,
) -> tuple[ProcessingTask, bool]:
    if render.processing_task_id:
        existing = await db.get(ProcessingTask, render.processing_task_id)
        if existing is not None and existing.tenant_id == file_rec.tenant_id:
            return existing, False

    reusable_mineru = await _has_successful_mineru_task(db, file_rec=file_rec)
    retry_from = "split" if reusable_mineru else "mineru"
    stages = build_retry_stages(retry_from) if reusable_mineru else stage_template()

    task = ProcessingTask(
        tenant_id=file_rec.tenant_id,
        user_id=file_rec.user_id,
        file_id=file_rec.id,
        task_type=TaskType.parse_file,
        status=TaskStatus.queued,
        retry_from=retry_from,
        target_step=None,
        stages=stages,
    )
    db.add(task)
    await db.flush()
    return task, True


async def _has_successful_mineru_task(
    db: AsyncSession,
    *,
    file_rec: File,
) -> bool:
    result = await db.execute(
        select(ProcessingTask)
        .where(
            ProcessingTask.tenant_id == file_rec.tenant_id,
            ProcessingTask.file_id == file_rec.id,
            ProcessingTask.task_type == TaskType.parse_file,
            ProcessingTask.status.in_([TaskStatus.running, TaskStatus.succeeded]),
        )
        .order_by(ProcessingTask.created_at.desc())
    )
    return any(_mineru_stage_succeeded(task) for task in result.scalars())


def _mineru_stage_has_started(task: ProcessingTask) -> bool:
    stages = task.stages or {}
    mineru = stages.get("mineru") if isinstance(stages, dict) else None
    if not isinstance(mineru, dict):
        return False
    return str(mineru.get("status") or "") in {
        TaskStatus.running.value,
        TaskStatus.succeeded.value,
        TaskStatus.failed.value,
    }


def _mineru_stage_succeeded(task: ProcessingTask) -> bool:
    stages = task.stages or {}
    mineru = stages.get("mineru") if isinstance(stages, dict) else None
    if not isinstance(mineru, dict):
        return False
    return str(mineru.get("status") or "") == TaskStatus.succeeded.value
