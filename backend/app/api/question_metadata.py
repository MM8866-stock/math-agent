"""题目元数据接口：目录浏览、发起分析、批量、状态、决策与取消。

读取与人工决策沿用共享题库登录身份；目录发布只由受控初始化命令完成，这里不提供发布
接口。功能开关关闭时创建任务返回 METADATA_CONFIG_DISABLED（409）。
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity, get_current_identity
from app.config import settings
from app.database import get_async_session
from app.models import Question
from app.models.question_metadata import (
    MetadataTaxonomyEntry,
    MetadataTaxonomyVersion,
    QuestionMetadataAssessment,
)
from app.schemas.question_metadata import (
    MetadataBatchCreate,
    MetadataDecisionCreate,
    MetadataRunCancelRequest,
    MetadataRunCreate,
)
from app.services.metadata import budget, jobs, queries
from app.services.metadata.application import apply_decisions
from app.services.questions.queries import question_or_404
from app.tasks.question_metadata_tasks import dispatch_metadata_run
from app.utils.errors import BusinessError, ErrorCode
from app.utils.tracing import normalize_trace_id, trace_context

router = APIRouter(tags=["question-metadata"])


def _try_dispatch(run_id: uuid.UUID, *, trace_id: str) -> bool:
    """尽力即时派发；失败不影响 202，由 beat 对账补派。"""

    with trace_context(trace_id, stage="metadata.dispatch"):
        try:
            dispatch_metadata_run.delay(str(run_id))
            return True
        except Exception as exc:  # noqa: BLE001 - 派发失败交给对账
            import logging

            logging.getLogger(__name__).warning(
                "metadata run dispatch failed; reconciliation will retry",
                extra={"run_id": str(run_id), "error_type": type(exc).__name__},
            )
            return False


@router.get("/metadata/taxonomies/current")
async def get_current_taxonomy(
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    del identity
    version = await db.scalar(
        select(MetadataTaxonomyVersion)
        .where(MetadataTaxonomyVersion.status == "published")
        .order_by(
            MetadataTaxonomyVersion.published_at.desc().nullslast(),
            MetadataTaxonomyVersion.created_at.desc(),
        )
        .limit(1)
    )
    if version is None:
        raise BusinessError(ErrorCode.METADATA_CATALOG_UNAVAILABLE, "目录尚未发布")
    entry_count = await db.scalar(
        select(func.count(MetadataTaxonomyEntry.id)).where(
            MetadataTaxonomyEntry.taxonomy_version_id == version.id
        )
    )
    return {
        "version_id": version.id,
        "version_key": version.version_key,
        "title": version.title,
        "content_hash": version.content_hash,
        "course_scopes": version.course_scopes,
        "entry_count": int(entry_count or 0),
        "status": version.status,
        "published_at": version.published_at,
    }


@router.get("/metadata/taxonomies/{version_id}/entries")
async def list_taxonomy_entries(
    version_id: uuid.UUID,
    keyword: str | None = Query(default=None, max_length=128),
    parent: str | None = Query(default=None, max_length=128),
    category: str | None = Query(default=None, max_length=32),
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=200),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    del identity
    version = await db.get(MetadataTaxonomyVersion, version_id)
    if version is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "目录版本不存在")
    conditions = [MetadataTaxonomyEntry.taxonomy_version_id == version.id]
    if keyword:
        pattern = f"%{keyword.strip()}%"
        alias = func.jsonb_array_elements_text(MetadataTaxonomyEntry.aliases).table_valued(
            "value"
        )
        conditions.append(
            or_(
                MetadataTaxonomyEntry.name.ilike(pattern),
                MetadataTaxonomyEntry.stable_id.ilike(pattern),
                select(1).select_from(alias).where(alias.c.value.ilike(pattern)).exists(),
            )
        )
    if parent:
        conditions.append(MetadataTaxonomyEntry.parent_stable_id == parent)
    if category:
        conditions.append(MetadataTaxonomyEntry.category == category)
    total = await db.scalar(
        select(func.count(MetadataTaxonomyEntry.id)).where(*conditions)
    )
    rows = (
        await db.scalars(
            select(MetadataTaxonomyEntry)
            .where(*conditions)
            .order_by(MetadataTaxonomyEntry.sort_order, MetadataTaxonomyEntry.stable_id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    return {
        "version_id": version.id,
        "version_key": version.version_key,
        "page": page,
        "page_size": page_size,
        "total": int(total or 0),
        "items": [
            {
                "stable_id": row.stable_id,
                "name": row.name,
                "category": row.category,
                "parent_stable_id": row.parent_stable_id,
                "course_scope": row.course_scope,
                "aliases": row.aliases,
                "description": row.description,
            }
            for row in rows
        ],
    }


@router.post(
    "/questions/{question_id}/metadata-runs", status_code=status.HTTP_202_ACCEPTED
)
async def create_metadata_run(
    question_id: uuid.UUID,
    body: MetadataRunCreate,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    question = await question_or_404(db, question_id)
    run, reused = await jobs.create_run(
        db,
        question=question,
        question_version=body.question_version,
        course_scope=body.course_scope,
        idempotency_key=body.idempotency_key,
        requested_by=identity.user_id,
    )
    await db.commit()
    dispatched = _try_dispatch(run.id, trace_id=run.trace_id)
    return {
        "question_id": question.id,
        "run_id": run.id,
        "trace_id": normalize_trace_id(run.trace_id),
        "status": run.status,
        "reused": reused,
        "dispatched": dispatched,
    }


@router.post("/question-metadata/batches", status_code=status.HTTP_202_ACCEPTED)
async def create_metadata_batch(
    body: MetadataBatchCreate,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    limit = settings.METADATA_BATCH_LIMIT
    if len(body.items) > limit:
        raise BusinessError(
            ErrorCode.PAGE_LIMIT_EXCEEDED,
            f"批量发起最多 {limit} 题",
            details={"limit": limit, "count": len(body.items)},
        )
    accepted: list[dict] = []
    for index, item in enumerate(body.items):
        try:
            question_id = uuid.UUID(item.question_id)
        except ValueError:
            accepted.append(
                {
                    "question_id": item.question_id,
                    "index": index,
                    "result": "rejected",
                    "reason": "invalid_question_id",
                }
            )
            continue
        question = await db.get(Question, question_id)
        if question is None:
            accepted.append(
                {
                    "question_id": str(question_id),
                    "index": index,
                    "result": "rejected",
                    "reason": "question_not_found",
                }
            )
            continue
        try:
            run, reused = await jobs.create_run(
                db,
                question=question,
                question_version=item.version,
                course_scope=item.course_scope,
                idempotency_key=f"{body.idempotency_key}:{question_id}",
                requested_by=identity.user_id,
            )
        except BusinessError as exc:
            accepted.append(
                {
                    "question_id": str(question_id),
                    "index": index,
                    "result": "rejected",
                    "reason": exc.code.value,
                    "message": exc.message,
                }
            )
            continue
        accepted.append(
            {
                "question_id": str(question_id),
                "index": index,
                "result": "reused" if reused else "accepted",
                "run_id": run.id,
                "trace_id": normalize_trace_id(run.trace_id),
                "status": run.status,
            }
        )
    await db.commit()
    for item in accepted:
        if item["result"] in {"accepted", "reused"}:
            _try_dispatch(item["run_id"], trace_id=item["trace_id"])
    return {
        "limit": limit,
        "items": accepted,
        "accepted_count": sum(1 for item in accepted if item["result"] == "accepted"),
        "reused_count": sum(1 for item in accepted if item["result"] == "reused"),
        "rejected_count": sum(1 for item in accepted if item["result"] == "rejected"),
    }


@router.get("/questions/{question_id}/metadata")
async def get_question_metadata(
    question_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    del identity
    question_id = (await question_or_404(db, question_id, follow_merge=True)).id
    view = await queries.question_metadata_view(db, question_id)
    if view is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question not found")
    view["assessment_history"] = await queries.assessment_history(db, question_id)
    view["decision_history"] = await queries.decision_history(db, question_id)
    return view


@router.get("/questions/{question_id}/metadata-runs/{run_id}")
async def get_metadata_run(
    question_id: uuid.UUID,
    run_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    del identity
    question_id = (await question_or_404(db, question_id, follow_merge=True)).id
    run = await jobs.run_for_question(db, question_id=question_id, run_id=run_id)
    if run is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Metadata run not found")
    state = await budget.budget_state(db, run.id)
    assessment = await db.scalar(
        select(QuestionMetadataAssessment)
        .where(QuestionMetadataAssessment.run_id == run.id)
        .order_by(QuestionMetadataAssessment.created_at.desc())
        .limit(1)
    )
    entries, methods = await queries.assessment_topics(db, assessment)
    evidence = assessment.evidence if assessment is not None else None
    if methods is not None:
        evidence = {**evidence, "methods": methods}
    return {
        "run_id": run.id,
        "trace_id": normalize_trace_id(run.trace_id),
        "question_id": run.question_id,
        "status": run.status,
        "course_scope": run.course_scope,
        "question_version": run.question_version,
        "generation": run.generation,
        "created_at": run.created_at,
        "enqueued_at": run.enqueued_at,
        "first_claimed_at": run.first_claimed_at,
        "deadline_at": run.deadline_at,
        "finished_at": run.finished_at,
        "error_code": run.error_code,
        "error_message": run.error_message,
        "stop_reason": run.stop_reason,
        "budget": {
            "max_calls": state.max_calls,
            "used_calls": state.used_calls,
            "remaining_calls": state.remaining_calls,
        },
        "assessment": (
            {
                "assessment_id": assessment.id,
                "taxonomy_version_id": assessment.taxonomy_version_id,
                "rubric_id": assessment.rubric_version_id,
                "source": assessment.source,
                "calibration_status": assessment.calibration_status,
                "difficulty_total_score": assessment.difficulty_total_score,
                "difficulty_final_score": assessment.difficulty_final_score,
                "difficulty_scheme": queries.difficulty_scheme(assessment),
                "difficulty_label": assessment.difficulty_label,
                "issues": assessment.issues,
                "review_result": assessment.review_result,
                "evidence": evidence,
                "model_snapshot": assessment.model_snapshot,
                "knowledge_entries": entries,
                "difficulty_dimensions": queries.list_field(assessment.difficulty_result, "dimensions"),
            }
            if assessment is not None
            else None
        ),
    }


@router.post("/questions/{question_id}/metadata-decisions")
async def post_metadata_decisions(
    question_id: uuid.UUID,
    body: MetadataDecisionCreate,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    question = await question_or_404(db, question_id)
    decisions = []
    for item in body.decisions:
        assessment_id = None
        if item.assessment_id is not None:
            try:
                assessment_id = uuid.UUID(item.assessment_id)
            except ValueError as exc:
                raise BusinessError(
                    ErrorCode.VALIDATION_ERROR, "评估 ID 不合法"
                ) from exc
        decisions.append({
            "dimension": item.dimension,
            "action": item.action,
            "assessment_id": assessment_id,
            "reason": item.reason,
            "knowledge_entries": item.knowledge_entries,
            "difficulty_levels": item.difficulty_levels,
        })
    await apply_decisions(
        db, question=question, identity=identity,
        question_version=body.question_version, decisions=decisions,
    )
    await db.commit()
    view = await queries.question_metadata_view(db, question_id)
    assert view is not None
    return view


@router.post("/questions/{question_id}/metadata-runs/{run_id}/cancel")
async def cancel_metadata_run(
    question_id: uuid.UUID,
    run_id: uuid.UUID,
    body: MetadataRunCancelRequest | None = None,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    del body
    await question_or_404(db, question_id)
    run = await jobs.run_for_question(db, question_id=question_id, run_id=run_id)
    if run is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Metadata run not found")
    cancelled = await jobs.cancel_run(db, run_id=run.id, actor=identity)
    await db.commit()
    return {
        "run_id": cancelled.id,
        "trace_id": normalize_trace_id(cancelled.trace_id),
        "question_id": cancelled.question_id,
        "status": cancelled.status,
        "cancelled": True,
    }
