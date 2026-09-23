"""导入中心的安全查询投影。"""

from sqlalchemy import func, select

from app.models import ImportJob, Paper
from app.utils.errors import BusinessError, ErrorCode


async def list_import_jobs(db, *, status=None, source=None, title=None, page=1, page_size=20):
    statement = select(ImportJob, Paper).join(Paper, Paper.id == ImportJob.paper_id)
    if status:
        statement = statement.where(ImportJob.status == status)
    if source:
        statement = statement.where(Paper.source_provider == source)
    if title:
        statement = statement.where(Paper.paper_title.ilike(f"%{title}%"))
    total = await db.scalar(select(func.count()).select_from(statement.subquery()))
    rows = (await db.execute(statement.order_by(ImportJob.created_at.desc(), ImportJob.id).offset((page - 1) * page_size).limit(page_size))).all()
    return {"items": [_serialize(job, paper) for job, paper in rows], "total": total or 0}


async def get_import_job(db, job_id):
    row = (await db.execute(select(ImportJob, Paper).join(Paper, Paper.id == ImportJob.paper_id).where(ImportJob.id == job_id))).one_or_none()
    if row is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    return _serialize(*row)


def _serialize(job, paper):
    inputs = job.stage_inputs or {}
    return {"id": job.id, "batch_id": job.batch_id, "paper_id": paper.id, "paper_title": paper.paper_title, "source": paper.source_provider, "status": job.status.value, "stage": job.current_stage.value if job.current_stage else None, "progress": float(job.progress), "error_code": job.error_code, "created_at": job.created_at, "started_at": job.started_at, "finished_at": job.finished_at, "retry_count": job.retry_count, "cancel_requested": job.cancel_requested, "stage_states": job.stage_states, "recognition_mode": inputs.get("recognition_mode"), "pipeline_version": inputs.get("pipeline_version") or "legacy_markdown"}
