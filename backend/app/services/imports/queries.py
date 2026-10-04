"""导入中心的安全查询投影。"""

from sqlalchemy import func, or_, select

from app.models import ImportBatch, ImportJob, Paper
from app.services.questions.source_review import (
    assert_mineru_actor,
    is_mineru_region_job,
    mineru_review_visibility,
)
from app.utils.errors import BusinessError, ErrorCode


async def list_import_jobs(db, *, identity, status=None, source=None, title=None, page=1, page_size=20):
    """分页查询导入任务列表（可按状态、来源、标题过滤），返回条目与总数。"""
    statement = (
        select(ImportJob, Paper)
        .join(Paper, Paper.id == ImportJob.paper_id)
        .outerjoin(ImportBatch, ImportBatch.id == ImportJob.batch_id)
        .where(or_(Paper.current_result_job_id == ImportJob.id, mineru_review_visibility(identity)))
    )
    if status:
        statement = statement.where(ImportJob.status == status)
    if source:
        statement = statement.where(Paper.source_provider == source)
    if title:
        statement = statement.where(Paper.paper_title.ilike(f"%{title}%"))
    total = await db.scalar(select(func.count()).select_from(statement.subquery()))
    rows = (await db.execute(statement.order_by(ImportJob.created_at.desc(), ImportJob.id).offset((page - 1) * page_size).limit(page_size))).all()
    return {"items": [_serialize(job, paper) for job, paper in rows], "total": total or 0}


async def get_import_job(db, job_id, *, identity):
    """按 ID 取导入任务，不存在抛 404；MinerU 区域任务额外校验访问权限。"""
    row = (await db.execute(select(ImportJob, Paper).join(Paper, Paper.id == ImportJob.paper_id).where(ImportJob.id == job_id))).one_or_none()
    if row is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    job, paper = row
    if is_mineru_region_job(job.stage_inputs) and paper.current_result_job_id != job.id:
        await db.run_sync(lambda sync: assert_mineru_actor(sync, job, identity))
    return _serialize(job, paper)


def _serialize(job, paper):
    inputs = job.stage_inputs or {}
    return {"id": job.id, "batch_id": job.batch_id, "paper_id": paper.id, "paper_title": paper.paper_title, "source": paper.source_provider, "status": job.status.value, "stage": job.current_stage.value if job.current_stage else None, "progress": float(job.progress), "error_code": job.error_code, "created_at": job.created_at, "started_at": job.started_at, "finished_at": job.finished_at, "retry_count": job.retry_count, "cancel_requested": job.cancel_requested, "stage_states": job.stage_states, "recognition_mode": inputs.get("recognition_mode"), "pipeline_version": inputs.get("pipeline_version") or "legacy_markdown", "review_mode": inputs.get("review_mode") or "manual", "source_edition": inputs.get("source_edition"), "recognition_evaluation": inputs.get("recognition_evaluation") is True}
