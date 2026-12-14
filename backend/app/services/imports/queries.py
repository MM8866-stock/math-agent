"""导入中心的安全查询投影。"""

from datetime import datetime
import uuid
from typing import Literal

from sqlalchemy import and_, func, not_, or_, select, tuple_

from app.models import (
    File,
    ImportBatch,
    ImportBatchExecutionStatus,
    ImportBatchItem,
    ImportBatchItemStatus,
    ImportJob,
    ImportJobStatus,
    Paper,
    ProcessingArtifact,
)
from app.services.imports.ai_review_recovery import ai_review_retryable_counts
from app.services.imports.control import retry_projections_for_jobs
from app.services.questions.source_review import (
    assert_mineru_actor,
    is_mineru_region_job,
    mineru_review_visibility,
)
from app.utils.errors import BusinessError, ErrorCode


def _review_pending_clause():
    return func.coalesce(
        and_(
            ImportJob.stage_inputs["pipeline_version"].astext.in_(
                ("mineru-region-v1", "zjw-question-llm-v1")
            ),
            ImportJob.stage_states["question_review"]["status"].astext == "pending",
        ),
        False,
    )


def _visible_import_jobs_statement(identity, *, source=None, title=None):
    current = ImportJob.__table__.alias("current_import_result")
    superseded_pending = and_(
        ImportJob.status == ImportJobStatus.succeeded,
        _review_pending_clause(),
        select(current.c.id)
        .where(
            current.c.id == Paper.current_result_job_id,
            tuple_(current.c.created_at, current.c.id) > tuple_(ImportJob.created_at, ImportJob.id),
        )
        .correlate(Paper, ImportJob)
        .exists(),
    )
    statement = (
        select(ImportJob, Paper)
        .join(Paper, Paper.id == ImportJob.paper_id)
        .outerjoin(ImportBatch, ImportBatch.id == ImportJob.batch_id)
        .where(
            or_(
                Paper.current_result_job_id == ImportJob.id,
                mineru_review_visibility(identity),
            ),
            not_(superseded_pending),
        )
    )
    if source:
        statement = statement.where(Paper.source_provider == source)
    if title:
        statement = statement.where(Paper.paper_title.ilike(f"%{title}%"))
    return statement


def _queued_batch_retry_clause():
    """原失败任务对应的批次条目已重新入队且批次运行中；EXISTS 保证严格布尔值。"""
    return and_(
        ImportJob.status == ImportJobStatus.failed,
        select(ImportBatchItem.id)
        .join(ImportBatch, ImportBatch.id == ImportBatchItem.batch_id)
        .where(
            ImportBatchItem.batch_id == ImportJob.batch_id,
            ImportBatch.execution_status == ImportBatchExecutionStatus.running,
            ImportBatchItem.status == ImportBatchItemStatus.queued,
            or_(
                ImportBatchItem.job_id == ImportJob.id,
                and_(
                    ImportBatchItem.job_id.is_(None),
                    ImportBatchItem.paper_id == ImportJob.paper_id,
                ),
            ),
        )
        .correlate(ImportJob)
        .exists(),
    )


async def _queued_batch_retry_job_ids(db, rows) -> set[uuid.UUID]:
    """返回所属批次运行中且条目已重新入队的原失败任务 ID 集合，无候选时不查库。"""
    candidates = [
        job for job, _paper in rows
        if job.status == ImportJobStatus.failed and job.batch_id is not None
    ]
    if not candidates:
        return set()
    batch_ids = {job.batch_id for job in candidates}
    queued_items = (
        await db.execute(
            select(ImportBatchItem.batch_id, ImportBatchItem.job_id, ImportBatchItem.paper_id)
            .join(ImportBatch, ImportBatch.id == ImportBatchItem.batch_id)
            .where(
                ImportBatchItem.batch_id.in_(batch_ids),
                ImportBatch.execution_status == ImportBatchExecutionStatus.running,
                ImportBatchItem.status == ImportBatchItemStatus.queued,
            )
        )
    ).all()
    if not queued_items:
        return set()
    queued_by_job_id = {
        (batch_id, item_job_id)
        for batch_id, item_job_id, _paper_id in queued_items
        if item_job_id is not None
    }
    queued_unlinked_by_paper = {
        (batch_id, paper_id)
        for batch_id, item_job_id, paper_id in queued_items
        if item_job_id is None and paper_id is not None
    }
    return {
        job.id
        for job in candidates
        if (job.batch_id, job.id) in queued_by_job_id
        or (job.batch_id, job.paper_id) in queued_unlinked_by_paper
    }


async def _import_jobs_summary(db, *, identity, source=None, title=None) -> dict[str, int]:
    """统计当前可见范围（按来源/标题）的全局任务状态数，不受分页与状态快筛限制。"""
    review_pending = _review_pending_clause()
    queued_batch_retry = _queued_batch_retry_clause()
    completed = and_(ImportJob.status == ImportJobStatus.succeeded, not_(review_pending))
    row = (
        await db.execute(
            _visible_import_jobs_statement(identity, source=source, title=title).with_only_columns(
                func.count(ImportJob.id)
                .filter(
                    or_(
                        ImportJob.status.in_((ImportJobStatus.queued, ImportJobStatus.running)),
                        queued_batch_retry,
                    )
                )
                .label("active_count"),
                func.count(ImportJob.id)
                .filter(ImportJob.status == ImportJobStatus.awaiting_region_review)
                .label("awaiting_crop_count"),
                func.count(ImportJob.id)
                .filter(and_(ImportJob.status == ImportJobStatus.succeeded, review_pending))
                .label("review_pending_count"),
                func.count(ImportJob.id)
                .filter(and_(ImportJob.status == ImportJobStatus.failed, not_(queued_batch_retry)))
                .label("failed_count"),
                func.count(ImportJob.id)
                .filter(completed)
                .label("completed_count"),
            )
        )
    ).mappings().one()
    return {
        "active_count": int(row["active_count"] or 0),
        "awaiting_crop_count": int(row["awaiting_crop_count"] or 0),
        "review_pending_count": int(row["review_pending_count"] or 0),
        "failed_count": int(row["failed_count"] or 0),
        "completed_count": int(row["completed_count"] or 0),
    }


async def list_import_jobs(
    db, *, identity, status=None, source=None, title=None,
    completion: Literal["other", "completed"] | None = None,
    page=1, page_size=20,
):
    """按来源、完成分组、状态和标题过滤后分页，保留原有可见范围并返回全局汇总计数。"""
    statement = _visible_import_jobs_statement(identity, source=source, title=title)
    queued_batch_retry = _queued_batch_retry_clause()
    if status == "active":
        statement = statement.where(
            or_(
                ImportJob.status.in_((ImportJobStatus.queued, ImportJobStatus.running)),
                queued_batch_retry,
            )
        )
    elif status == "failed":
        statement = statement.where(and_(ImportJob.status == ImportJobStatus.failed, not_(queued_batch_retry)))
    elif status:
        statement = statement.where(ImportJob.status == status)
    if completion is not None:
        review_pending = _review_pending_clause()
        completed = and_(ImportJob.status == ImportJobStatus.succeeded, not_(review_pending))
        statement = statement.where(completed if completion == "completed" else not_(completed))
    total = await db.scalar(select(func.count()).select_from(statement.subquery()))
    summary = await _import_jobs_summary(db, identity=identity, source=source, title=title)
    order_by = (
        (func.coalesce(ImportJob.finished_at, ImportJob.created_at).desc(), ImportJob.id)
        if completion == "completed"
        else (ImportJob.created_at.desc(), ImportJob.id)
    )
    rows = (await db.execute(statement.order_by(*order_by).offset((page - 1) * page_size).limit(page_size))).all()
    retryable = await ai_review_retryable_counts(db, rows, identity=identity)
    recovery = await _recovery_projections(db, rows, identity)
    retry_projections = await retry_projections_for_jobs(db, rows, identity=identity)
    queued_batch_retry_ids = await _queued_batch_retry_job_ids(db, rows)
    return {
        "items": [
            _serialize(
                job,
                paper,
                ai_review_retryable_count=retryable.get(job.id, 0),
                recovery=recovery[job.id],
                retry_action=retry_projections.get(job.id, ("none", None))[0],
                retry_target=retry_projections.get(job.id, ("none", None))[1],
                batch_retry_queued=job.id in queued_batch_retry_ids,
            )
            for job, paper in rows
        ],
        "total": total or 0,
        "summary": summary,
    }


async def get_workbench_counts(db, *, identity) -> dict[str, int]:
    """返回当前用户可见的全局工作台待办角标计数，供侧边栏轻量展示。"""
    from app.services.questions.paper_review import count_actionable_review_papers

    summary = await _import_jobs_summary(db, identity=identity)
    review_actionable_papers = await count_actionable_review_papers(db, identity)
    return {
        "import_attention_count": summary["awaiting_crop_count"] + summary["failed_count"],
        "awaiting_crop_jobs": summary["awaiting_crop_count"],
        "failed_jobs": summary["failed_count"],
        "active_jobs": summary["active_count"],
        "review_actionable_papers": review_actionable_papers,
    }


async def get_import_job(db, job_id, *, identity):
    """按 ID 取导入任务，不存在抛 404；MinerU 区域任务额外校验访问权限。"""
    row = (await db.execute(select(ImportJob, Paper).join(Paper, Paper.id == ImportJob.paper_id).where(ImportJob.id == job_id))).one_or_none()
    if row is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    job, paper = row
    if is_mineru_region_job(job.stage_inputs) and paper.current_result_job_id != job.id:
        await db.run_sync(lambda sync: assert_mineru_actor(sync, job, identity))
    retryable = await ai_review_retryable_counts(db, [(job, paper)], identity=identity)
    recovery = await _recovery_projections(db, [(job, paper)], identity)
    retry_projections = await retry_projections_for_jobs(db, [(job, paper)], identity=identity)
    retry_action, retry_target = retry_projections.get(job.id, ("none", None))
    queued_batch_retry_ids = await _queued_batch_retry_job_ids(db, [(job, paper)])
    return _serialize(
        job,
        paper,
        ai_review_retryable_count=retryable.get(job.id, 0),
        recovery=recovery[job.id],
        retry_action=retry_action,
        retry_target=retry_target,
        batch_retry_queued=job.id in queued_batch_retry_ids,
    )


async def _recovery_projections(db, rows, identity):
    """Cheap capability screening only; POST independently verifies every source byte."""
    from app.services.imports.crop_recovery import policy_supported
    from app.services.imports.region_review import _assert_job_actor
    batch_ids = {job.batch_id for job, _paper in rows if job.batch_id is not None}
    batches = {batch.id: batch for batch in (await db.scalars(select(ImportBatch).where(ImportBatch.id.in_(batch_ids)))).all()} if batch_ids else {}
    sources = {}
    candidates = []
    result = {}
    for job, _paper in rows:
        result[job.id] = {"available": False, "reason_code": None, "expected_source_sha256": None, "expected_revision": None, "expected_evidence_hash": None}
        try:
            _assert_job_actor(None, job, identity, batch=batches.get(job.batch_id))
        except BusinessError as exc:
            if exc.code != ErrorCode.PERMISSION_DENIED:
                raise
            continue
        inputs = job.stage_inputs or {}
        regions = (job.stage_outputs or {}).get("regions") or {}
        if (inputs.get("pipeline_version") != "mineru-region-v1" or not policy_supported(job)
                or job.status is not ImportJobStatus.failed or job.cancel_requested or regions):
            continue
        candidates.append(job)
    if candidates:
        assets = (await db.execute(select(ProcessingArtifact, File).join(File, File.id == ProcessingArtifact.file_id).where(
            ProcessingArtifact.import_job_id.in_([job.id for job in candidates]), ProcessingArtifact.artifact_type == "standard_pdf"))).all()
        for artifact, file_rec in assets:
            if (file_rec.file_type != "standard_pdf" or file_rec.mime_type != "application/pdf" or artifact.checksum != file_rec.sha256):
                continue
            sources.setdefault(artifact.import_job_id, []).append((artifact, file_rec))
    for job in candidates:
        prepared = (job.stage_outputs or {}).get("preparing_pdf") or {}
        found = [(artifact, file_rec) for artifact, file_rec in sources.get(job.id, [])
            if str(artifact.id) == str(prepared["artifact_id"])] if prepared.get("artifact_id") is not None else [
                (artifact, file_rec) for artifact, file_rec in sources.get(job.id, [])
                if str(file_rec.id) == str((job.stage_inputs or {}).get("standard_file_id"))]
        if len(found) != 1:
            continue
        _artifact, file_rec = found[0]
        if prepared.get("checksum") not in (None, file_rec.sha256):
            continue
        result[job.id] = {"available": True, "reason_code": job.error_code, "expected_source_sha256": file_rec.sha256,
            "expected_revision": None, "expected_evidence_hash": None}
    return result


def _parse_iso_datetime(value: object) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        return None


def _published_at(job) -> datetime | None:
    """仅已正式入库的任务返回入库时间：优先读取审核定稿时间，旧流程回退完成时间。"""
    if (getattr(job, "stage_inputs", None) or {}).get("recognition_evaluation") is True:
        return None
    if job.status is not ImportJobStatus.succeeded:
        return None
    review_out = (getattr(job, "stage_outputs", None) or {}).get("question_review")
    review_state = (getattr(job, "stage_states", None) or {}).get("question_review")
    if isinstance(review_out, dict) and review_out.get("status"):
        if review_out.get("status") != "finalized":
            return None
        if isinstance(review_state, dict):
            if parsed := _parse_iso_datetime(review_state.get("finished_at")):
                return parsed
        return job.finished_at
    if isinstance(review_state, dict) and review_state.get("status") in {"pending", "rejected"}:
        return None
    if isinstance(review_state, dict) and review_state.get("status") in {"finalized", "succeeded"}:
        if parsed := _parse_iso_datetime(review_state.get("finished_at")):
            return parsed
    return job.finished_at


def _serialize(job, paper, *, ai_review_retryable_count=0, recovery=None, retry_action="none", retry_target=None, batch_retry_queued: bool = False):
    inputs = job.stage_inputs or {}
    strategy = inputs.get("recognition_strategy")
    review_policy = inputs.get("review_policy")
    from app.services.imports.crop_recovery import workflow
    extra = {"crop_recovery": recovery} if recovery is not None else {}
    phase = workflow(job)
    if phase is not None:
        extra["workflow"] = phase
    return {**extra, "id": job.id, "trace_id": job.trace_id, "batch_id": job.batch_id, "paper_id": paper.id, "paper_title": paper.paper_title, "source": paper.source_provider, "status": job.status.value, "stage": job.current_stage.value if job.current_stage else None, "progress": float(job.progress), "error_code": job.error_code, "created_at": job.created_at, "started_at": job.started_at, "finished_at": job.finished_at, "published_at": _published_at(job), "retry_count": job.retry_count, "cancel_requested": job.cancel_requested, "stage_states": job.stage_states, "recognition_mode": inputs.get("recognition_mode"), "recognition_strategy": strategy if isinstance(strategy, str) else None, "review_policy": review_policy if isinstance(review_policy, str) else None, "pipeline_version": inputs.get("pipeline_version") or "legacy_markdown", "review_mode": inputs.get("review_mode") or "manual", "source_edition": inputs.get("source_edition"), "recognition_evaluation": inputs.get("recognition_evaluation") is True, "ai_review_retryable_count": ai_review_retryable_count, "retry_action": retry_action, "retry_target": retry_target, "batch_retry_queued": bool(batch_retry_queued)}
