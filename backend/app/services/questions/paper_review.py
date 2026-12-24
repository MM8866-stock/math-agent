"""卷级分页、当前候选快照与整卷审核事务。"""

from __future__ import annotations

import hashlib
import json
import uuid

from sqlalchemy import and_, func, or_, select, true

from app.models import (
    CandidateStatus,
    ImportBatch,
    ImportJob,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionQuality,
)
from app.services.questions.regeneration import (
    queue_regeneration,
    regeneration_fields,
    saved_advice,
)
from app.services.questions.review import (
    approve_candidate,
    assert_version,
    authorize_review_candidate,
)
from app.services.imports.crop_recovery_authority import manual_review_clause
from app.services.imports.query_contracts import active_candidate_clause
from app.services.questions.source_review import (
    assert_review_tokens,
    finalize_reviewed_import,
    mineru_review_visibility,
    review_job_order,
    reviewable_job_clause,
    reviewable_pending_clause,
)
from app.utils.errors import BusinessError, ErrorCode


def _filter_paper_ids(statement, paper_ids):
    if paper_ids is None:
        return statement
    return statement.where(
        ImportJob.paper_id == paper_ids
        if isinstance(paper_ids, (uuid.UUID, str))
        else ImportJob.paper_id.in_(paper_ids)
    )


def current_jobs(identity, *, paper_ids=None):
    # The new pending result takes precedence over the prior published result.
    role = getattr(getattr(identity, "role", None), "value", getattr(identity, "role", None))
    if role == "admin":
        statement = (
            select(
                ImportJob.id.label("job_id"),
                ImportJob.paper_id,
                func.row_number()
                .over(
                    partition_by=ImportJob.paper_id,
                    order_by=review_job_order(),
                )
                .label("rank"),
            )
            .join(Paper, Paper.id == ImportJob.paper_id)
            .where(
                or_(
                    ImportJob.id == Paper.current_result_job_id,
                    reviewable_pending_clause(),
                    manual_review_clause(),
                )
            )
        )
        return _filter_paper_ids(statement, paper_ids).subquery()

    statement = (
        select(
            ImportJob.id.label("job_id"),
            ImportJob.paper_id,
            func.row_number()
            .over(
                partition_by=ImportJob.paper_id,
                order_by=review_job_order(),
            )
            .label("rank"),
        )
        .join(Paper, Paper.id == ImportJob.paper_id)
        .outerjoin(ImportBatch, ImportBatch.id == ImportJob.batch_id)
        .where(
            reviewable_job_clause(paper_ids=paper_ids),
            mineru_review_visibility(identity),
        )
    )
    return _filter_paper_ids(statement, paper_ids).subquery()


def pending_clause():
    return or_(
        QuestionCandidate.status == CandidateStatus.review_required,
        and_(
            QuestionCandidate.status == CandidateStatus.approved,
            func.coalesce(
                Question.quality_status == QuestionQuality.provisional, False
            ),
        ),
    )


def approved_clause(*, manual: bool = False):
    approved = and_(
        QuestionCandidate.status.in_(
            (CandidateStatus.approved, CandidateStatus.duplicate)
        ),
        ~pending_clause(),
    )
    return and_(approved, QuestionCandidate.reviewed_by.is_not(None)) if manual else approved


def candidates_statement(identity, paper_id, *, history=False):
    jobs = current_jobs(identity, paper_ids=paper_id)
    statement = (
        select(QuestionCandidate, Paper, PaperQuestion, Question)
        .join(ImportJob, ImportJob.id == QuestionCandidate.import_job_id)
        .join(Paper, Paper.id == ImportJob.paper_id)
        .join(jobs, and_(jobs.c.job_id == ImportJob.id, jobs.c.rank == 1))
        .outerjoin(PaperQuestion, PaperQuestion.candidate_id == QuestionCandidate.id)
        .outerjoin(Question, Question.id == PaperQuestion.question_id)
        .where(Paper.id == paper_id)
    )
    return statement.where(~active_candidate_clause() if history else active_candidate_clause())


def _review_list_jobs(identity, status):
    # 先确定每卷当前可见任务，再按候选题状态筛选，避免旧任务重新出现在列表中。
    candidates = select(QuestionCandidate.import_job_id).where(active_candidate_clause())
    if status == "actionable":
        # 先定位含待处理题的任务及所属试卷，再仅对这些试卷计算最新可见任务竞争。
        direct = candidates.where(
            QuestionCandidate.status.in_((CandidateStatus.review_required, CandidateStatus.rejected))
        )
        provisional = (
            candidates.join(PaperQuestion, PaperQuestion.candidate_id == QuestionCandidate.id)
            .join(Question, Question.id == PaperQuestion.question_id)
            .where(
                QuestionCandidate.status == CandidateStatus.approved,
                Question.quality_status == QuestionQuality.provisional,
            )
        )
        actionable_jobs = direct.union_all(provisional).cte("actionable_jobs")
        actionable_papers = (
            select(ImportJob.paper_id)
            .where(ImportJob.id.in_(select(actionable_jobs.c.import_job_id)))
            .distinct()
        )
        jobs = current_jobs(identity, paper_ids=actionable_papers)
        return (
            select(jobs.c.job_id, jobs.c.paper_id, ImportJob.created_at)
            .join(ImportJob, ImportJob.id == jobs.c.job_id)
            .where(
                jobs.c.rank == 1,
                jobs.c.job_id.in_(select(actionable_jobs.c.import_job_id)),
            )
        )

    jobs = current_jobs(identity)
    eligible = (
        select(jobs.c.job_id, jobs.c.paper_id, ImportJob.created_at)
        .join(ImportJob, ImportJob.id == jobs.c.job_id)
        .where(jobs.c.rank == 1)
        .where(jobs.c.job_id.in_(candidates))
    )
    if status == "completed":
        # 普通待审和拒绝题无需关联正式库。仅从临时正式题反查已批准的候选题。
        direct = candidates.where(
            QuestionCandidate.status.in_((CandidateStatus.review_required, CandidateStatus.rejected))
        )
        provisional = (
            candidates.join(PaperQuestion, PaperQuestion.candidate_id == QuestionCandidate.id)
            .join(Question, Question.id == PaperQuestion.question_id)
            .where(
                QuestionCandidate.status == CandidateStatus.approved,
                Question.quality_status == QuestionQuality.provisional,
            )
        )
        eligible = eligible.where(~jobs.c.job_id.in_(direct.union_all(provisional)))
    return eligible


async def list_papers(db, identity, status, page, page_size):
    # 总数和分页共用一次筛选。只对当前页读取体积较大的 split_evidence。
    eligible = _review_list_jobs(identity, status).cte("eligible")
    page_jobs = (
        select(eligible.c.job_id)
        .order_by(eligible.c.created_at.desc(), eligible.c.paper_id)
        .offset((page - 1) * page_size)
        .limit(page_size)
        .subquery()
    )
    regen = QuestionCandidate.split_evidence["regeneration"]["status"].astext
    pending = pending_clause()

    def count(condition):
        return func.count(QuestionCandidate.id).filter(condition)

    aggregated = (
        select(
            Paper.id.label("paper_id"),
            Paper.paper_title,
            ImportJob.id.label("import_job_id"),
            ImportJob.created_at.label("imported_at"),
            Paper.source_provider.label("source_type"),
            func.count(QuestionCandidate.id).label("total_count"),
            count(pending).label("pending_count"),
            count(approved_clause()).label("approved_count"),
            count(approved_clause(manual=True)).label("manual_approved_count"),
            count(QuestionCandidate.status == CandidateStatus.rejected).label(
                "rejected_count"
            ),
            count(regen.in_(("queued", "running"))).label("regenerating_count"),
            count(regen == "failed").label("regeneration_failed_count"),
            count(
                and_(
                    pending,
                    QuestionCandidate.split_evidence[
                        "regenerated_from_id"
                    ].astext.is_not(None),
                )
            ).label("regenerated_pending_count"),
            func.max(QuestionCandidate.updated_at).label("updated_at"),
        )
        .select_from(Paper)
        .join(ImportJob, ImportJob.paper_id == Paper.id)
        .join(page_jobs, page_jobs.c.job_id == ImportJob.id)
        .join(QuestionCandidate, QuestionCandidate.import_job_id == ImportJob.id)
        .outerjoin(PaperQuestion, PaperQuestion.candidate_id == QuestionCandidate.id)
        .outerjoin(Question, Question.id == PaperQuestion.question_id)
        .where(active_candidate_clause())
        .group_by(Paper.id, ImportJob.id)
        .subquery()
    )
    # 空列表或越界页也要返回正确总数。
    totals = select(func.count().label("total")).select_from(eligible).subquery()
    statement = (
        select(totals.c.total, aggregated)
        .select_from(totals.outerjoin(aggregated, true()))
        .order_by(aggregated.c.imported_at.desc(), aggregated.c.paper_id)
    )
    rows = (await db.execute(statement)).mappings().all()
    total = rows[0]["total"]
    items = []
    for row in rows:
        if row["paper_id"] is None:
            continue
        item = dict(row)
        item.pop("total")
        item.pop("imported_at")
        repairs = item["rejected_count"] or item["regenerated_pending_count"]
        item["status"] = (
            "approved_with_repairs"
            if repairs and item["approved_count"]
            else "pending"
            if item["pending_count"]
            else "rejected"
            if repairs
            else "approved"
        )
        items.append(item)
    return {"items": items, "total": total or 0, "page": page, "page_size": page_size}


async def _paper_summary(db, identity, paper_id):
    """查询单份可见试卷的标题与各审核状态计数；不可见或不存在时返回 None。"""
    jobs = current_jobs(identity, paper_ids=paper_id)
    regen = QuestionCandidate.split_evidence["regeneration"]["status"].astext
    pending = pending_clause()

    def count(condition):
        return func.count(QuestionCandidate.id).filter(condition)

    row = (
        await db.execute(
            select(
                Paper.id.label("paper_id"),
                Paper.paper_title,
                func.count(QuestionCandidate.id).label("total_count"),
                count(pending).label("pending_count"),
                count(approved_clause()).label("approved_count"),
                count(approved_clause(manual=True)).label("manual_approved_count"),
                count(QuestionCandidate.status == CandidateStatus.rejected).label(
                    "rejected_count"
                ),
                count(regen.in_(("queued", "running"))).label("regenerating_count"),
                count(regen == "failed").label("regeneration_failed_count"),
            )
            .select_from(Paper)
            .join(ImportJob, ImportJob.paper_id == Paper.id)
            .join(jobs, and_(jobs.c.job_id == ImportJob.id, jobs.c.rank == 1))
            .outerjoin(
                QuestionCandidate,
                and_(
                    QuestionCandidate.import_job_id == ImportJob.id,
                    active_candidate_clause(),
                ),
            )
            .outerjoin(PaperQuestion, PaperQuestion.candidate_id == QuestionCandidate.id)
            .outerjoin(Question, Question.id == PaperQuestion.question_id)
            .where(Paper.id == paper_id)
            .group_by(Paper.id, ImportJob.id)
        )
    ).mappings().one_or_none()
    if row is None:
        return None
    return {
        "paper_id": row["paper_id"],
        "paper_title": row["paper_title"],
        "total_count": int(row["total_count"] or 0),
        "pending_count": int(row["pending_count"] or 0),
        "approved_count": int(row["approved_count"] or 0),
        "manual_approved_count": int(row["manual_approved_count"] or 0),
        "rejected_count": int(row["rejected_count"] or 0),
        "regenerating_count": int(row["regenerating_count"] or 0),
        "regeneration_failed_count": int(row["regeneration_failed_count"] or 0),
    }


async def count_actionable_review_papers(db, identity) -> int:
    """统计当前可见的待处理（含待审或已拒绝题）试卷份数，供侧边栏角标使用。"""
    eligible = _review_list_jobs(identity, "actionable").subquery()
    total = await db.scalar(select(func.count()).select_from(eligible))
    return int(total or 0)


async def paper_candidates(db, identity, paper_id, status, page, page_size, presenter):
    statement = candidates_statement(identity, paper_id, history=status == "history")
    if status == "pending":
        statement = statement.where(pending_clause())
    elif status in {"approved", "manual_approved"}:
        statement = statement.where(approved_clause(manual=status == "manual_approved"))
    elif status == "rejected":
        statement = statement.where(
            QuestionCandidate.status == CandidateStatus.rejected
        )
    elif status in {"regenerating", "failed"}:
        regen = QuestionCandidate.split_evidence["regeneration"]["status"].astext
        statement = statement.where(
            regen.in_(("queued", "running"))
            if status == "regenerating"
            else regen == "failed"
        )
    total = await db.scalar(select(func.count()).select_from(statement.subquery()))
    paper_summary = await _paper_summary(db, identity, paper_id)
    history_order = QuestionCandidate.split_evidence[
        "history_source_order"
    ].astext.cast(QuestionCandidate.source_order.type)
    rows = (
        await db.execute(
            statement.order_by(
                func.coalesce(history_order, QuestionCandidate.source_order),
                QuestionCandidate.created_at,
                QuestionCandidate.id,
            )
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    items = []
    for candidate, paper, relation, question in rows:
        item = presenter(candidate, paper, relation, question)
        item.update(regeneration_fields(candidate))
        item["rejection_reason"] = await saved_advice(db, candidate)
        item["source_order"] = (candidate.split_evidence or {}).get(
            "history_source_order", candidate.source_order
        )
        item["review_route"] = (
            "rejected"
            if candidate.status is CandidateStatus.rejected
            else "required"
            if candidate.status is CandidateStatus.review_required
            else "provisional"
            if question is not None
            and question.quality_status is QuestionQuality.provisional
            else "approved"
        )
        items.append(item)
    return {
        "items": items,
        "total": total or 0,
        "page": page,
        "page_size": page_size,
        "paper": paper_summary,
    }


async def approve_paper(db, identity, paper_id, body):
    jobs = current_jobs(identity, paper_ids=paper_id)
    job_id = await db.scalar(
        select(jobs.c.job_id).where(jobs.c.paper_id == paper_id, jobs.c.rank == 1)
    )
    if job_id is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Review paper not found")
    job = await db.scalar(
        select(ImportJob)
        .where(ImportJob.id == job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    paper = await db.scalar(
        select(Paper)
        .where(Paper.id == paper_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    snapshot = body.model_dump(mode="json")
    snapshot = {
        key: sorted(items, key=lambda item: item["id"])
        for key, items in snapshot.items()
    }
    snapshot_key = hashlib.sha256(
        json.dumps(snapshot, sort_keys=True).encode()
    ).hexdigest()
    receipts = dict((job.stage_outputs or {}).get("paper_review_receipts") or {})
    rows = (
        await db.execute(
            candidates_statement(identity, paper_id)
            .where(QuestionCandidate.import_job_id == job.id)
            .order_by(QuestionCandidate.id)
            .with_for_update(of=QuestionCandidate)
            .execution_options(populate_existing=True)
        )
    ).all()
    if not rows or any(
        candidate.import_job_id != job.id for candidate, _, _, _ in rows
    ):
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Review paper result changed")
    await authorize_review_candidate(db, rows[0][0], identity)
    if snapshot_key in receipts and any(snapshot.values()):
        return {**receipts[snapshot_key], "paper_registered": _paper_registered(paper, job)}, [], []
    by_id = {candidate.id: (candidate, question) for candidate, _, _, question in rows}
    pending_ids = {
        candidate.id
        for candidate, _, _, question in rows
        if candidate.status is CandidateStatus.review_required
        or (
            candidate.status is CandidateStatus.approved
            and question is not None
            and question.quality_status is QuestionQuality.provisional
        )
    }
    if pending_ids != {item.id for item in body.items}:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "请刷新并提交整卷完整待审快照")
    rejected_ids = {
        candidate.id
        for candidate, _, _, _ in rows
        if candidate.status is CandidateStatus.rejected
        and ((candidate.split_evidence or {}).get("regeneration") or {}).get("status")
        not in {"queued", "running", "completed"}
    }
    if rejected_ids != {item.id for item in body.rejected_items}:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "请刷新并提交整卷完整拒绝修复快照")
    for item in [*body.items, *body.rejected_items]:
        if item.id not in by_id:
            raise BusinessError(
                ErrorCode.VERSION_CONFLICT,
                "Candidate does not belong to the current paper result",
            )
        candidate, question = by_id[item.id]
        assert_version(candidate, item.version)
        assert_review_tokens(candidate, item.bundle_hash, item.content_hash)
        if question is not None and item.question_version != question.version:
            raise BusinessError(
                ErrorCode.VERSION_CONFLICT, "Formal question version conflict"
            )
    refresh = []
    for item in body.items:
        candidate, _ = by_id[item.id]
        question, needs_refresh = await approve_candidate(
            db,
            candidate=candidate,
            identity=identity,
            question_version=item.question_version,
            bundle_hash=item.bundle_hash,
            content_hash=item.content_hash,
        )
        if needs_refresh:
            refresh.append(question.id)
    await db.run_sync(lambda sync: finalize_reviewed_import(sync, job.id))
    # Snapshot the result identity after initial publication, not before it.
    await db.refresh(paper)
    # 定稿会改写审核摘要（组卷网卷在这里登记正式关系），读回最新状态再合并回执。
    await db.refresh(job)
    registered = _paper_registered(paper, job)
    queued = []
    for item in body.rejected_items:
        candidate, _ = by_id[item.id]
        if await queue_regeneration(
            db,
            candidate,
            identity,
            bundle_hash=item.bundle_hash,
            content_hash=item.content_hash,
        ):
            queued.append(
                (candidate.id, candidate.split_evidence["regeneration"]["id"])
            )
    result = {
        "approved": len(body.items),
        "regeneration_queued": len(queued),
        "paper_registered": registered,
    }
    # 空快照只校验并登记当前结果，不缓存成可绕过后续复审的新回执。
    if any(snapshot.values()):
        receipts[snapshot_key] = result
        # Bound durable receipts; evicted stale snapshots still fail version validation.
        receipts = dict(list(receipts.items())[-128:])
        job.stage_outputs = {**(job.stage_outputs or {}), "paper_review_receipts": receipts}
    await db.flush()
    return result, queued, refresh


def _paper_registered(paper, job):
    review = (job.stage_outputs or {}).get("question_review") or {}
    return paper.current_result_job_id == job.id and bool(
        review.get("current_result_replaced", True)
    )


async def finalize_paper_partial(db, identity, paper_id) -> dict:
    """审核员显式要求：只登记已通过的题，其余题保持待审，之后通过的题自动按原题序补入。"""
    jobs = current_jobs(identity, paper_ids=paper_id)
    job_id = await db.scalar(
        select(jobs.c.job_id).where(jobs.c.paper_id == paper_id, jobs.c.rank == 1)
    )
    if job_id is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Review paper not found")
    job = await db.scalar(
        select(ImportJob)
        .where(ImportJob.id == job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    rows = (
        await db.execute(
            candidates_statement(identity, paper_id)
            .where(QuestionCandidate.import_job_id == job.id)
            .limit(1)
        )
    ).all()
    if not rows:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Review paper result changed")
    await authorize_review_candidate(db, rows[0][0], identity)
    result = await db.run_sync(lambda sync: finalize_reviewed_import(sync, job.id, partial=True))
    await db.flush()
    return result
