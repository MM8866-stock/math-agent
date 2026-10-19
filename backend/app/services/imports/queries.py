"""导入中心的安全查询投影。"""

from typing import Literal

from sqlalchemy import and_, func, not_, or_, select

from app.models import ImportBatch, ImportJob, ImportJobStatus, Paper
from app.services.imports.ai_review_recovery import ai_review_retryable_counts
from app.services.questions.source_review import (
    assert_mineru_actor,
    is_mineru_region_job,
    mineru_review_visibility,
)
from app.utils.errors import BusinessError, ErrorCode


async def list_import_jobs(
    db, *, identity, status=None, source=None, title=None,
    completion: Literal["other", "completed"] | None = None,
    page=1, page_size=20,
):
    """按来源、完成分组、状态和标题过滤后分页，保留原有可见范围。"""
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
    if completion is not None:
        review_pending = func.coalesce(and_(
            ImportJob.stage_inputs["pipeline_version"].astext.in_(
                ("mineru-region-v1", "zjw-question-llm-v1")
            ),
            ImportJob.stage_states["question_review"]["status"].astext == "pending",
        ), False)
        completed = and_(ImportJob.status == ImportJobStatus.succeeded, not_(review_pending))
        statement = statement.where(completed if completion == "completed" else not_(completed))
    total = await db.scalar(select(func.count()).select_from(statement.subquery()))
    rows = (await db.execute(statement.order_by(ImportJob.created_at.desc(), ImportJob.id).offset((page - 1) * page_size).limit(page_size))).all()
    retryable = await ai_review_retryable_counts(db, rows, identity=identity)
    return {"items": [_serialize(job, paper, ai_review_retryable_count=retryable.get(job.id, 0)) for job, paper in rows], "total": total or 0}


async def get_import_job(db, job_id, *, identity):
    """按 ID 取导入任务，不存在抛 404；MinerU 区域任务额外校验访问权限。"""
    row = (await db.execute(select(ImportJob, Paper).join(Paper, Paper.id == ImportJob.paper_id).where(ImportJob.id == job_id))).one_or_none()
    if row is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    job, paper = row
    if is_mineru_region_job(job.stage_inputs) and paper.current_result_job_id != job.id:
        await db.run_sync(lambda sync: assert_mineru_actor(sync, job, identity))
    retryable = await ai_review_retryable_counts(db, [(job, paper)], identity=identity)
    return _serialize(job, paper, ai_review_retryable_count=retryable.get(job.id, 0))


def _serialize(job, paper, *, ai_review_retryable_count=0):
    inputs = job.stage_inputs or {}
    strategy = inputs.get("recognition_strategy")
    review_policy = inputs.get("review_policy")
    return {"id": job.id, "trace_id": job.trace_id, "batch_id": job.batch_id, "paper_id": paper.id, "paper_title": paper.paper_title, "source": paper.source_provider, "status": job.status.value, "stage": job.current_stage.value if job.current_stage else None, "progress": float(job.progress), "error_code": job.error_code, "created_at": job.created_at, "started_at": job.started_at, "finished_at": job.finished_at, "retry_count": job.retry_count, "cancel_requested": job.cancel_requested, "stage_states": job.stage_states, "recognition_mode": inputs.get("recognition_mode"), "recognition_strategy": strategy if isinstance(strategy, str) else None, "review_policy": review_policy if isinstance(review_policy, str) else None, "pipeline_version": inputs.get("pipeline_version") or "legacy_markdown", "review_mode": inputs.get("review_mode") or "manual", "source_edition": inputs.get("source_edition"), "recognition_evaluation": inputs.get("recognition_evaluation") is True, "ai_review_retryable_count": ai_review_retryable_count}
