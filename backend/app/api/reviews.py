"""候选题审核接口。"""

import uuid

from typing import Literal
from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import Response
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity, UserRole, get_current_identity
from app.database import get_async_session
from app.models import (
    CandidateStatus,
    ImportBatch,
    ImportJob,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionQuality,
    QuestionType,
)
from app.schemas.candidates import (
    CandidatePatch,
    DuplicateLink,
    FigureSupplement,
    RejectCandidate,
    ReviewAction,
    ReviewBatch,
)
from app.schemas.candidates import PaperApproval, RegenerateCandidate, RejectionPatch
from app.services.questions.paper_review import approve_paper, list_papers, paper_candidates
from app.services.questions.regeneration import (
    queue_regeneration, regeneration_fields, saved_advice, store_rejection_advice,
)
from app.tasks.question_regeneration_tasks import dispatch_regeneration
from app.services.questions.figure_roles import figures_with_source_roles
from app.services.questions.review import (
    append_review_audit,
    approve_candidate,
    assert_version,
    candidate_for_mutation,
    link_duplicate,
    linked_question,
    reject_candidate,
    update_candidate,
)
from app.services.imports.review_evidence import read_candidate_figure
from app.services.questions.source_review import (
    build_source_comparison,
    is_mineru_region_candidate,
    load_current_bundle,
    read_source_material,
    reviewable_job_clause,
    mineru_review_visibility,
    supplement_candidate_figure,
)
from app.services.questions.review_text import present_review_content
from app.tasks.question_embedding_tasks import (
    dispatch_candidate_embedding_refresh,
    dispatch_question_embedding_refresh,
    try_dispatch_embedding_refresh,
)
from app.utils.errors import BusinessError, ErrorCode

router = APIRouter(tags=["reviews"])


@router.get("/reviews/papers")
async def review_papers(
    status: Literal["actionable", "all", "completed"] = "actionable",
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
    identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session),
):
    return await list_papers(db, identity, status, page, page_size)


@router.get("/reviews/papers/{paper_id}/candidates")
async def review_paper_candidates(
    paper_id: uuid.UUID,
    status: Literal["all", "pending", "approved", "rejected", "regenerating", "failed", "history"] = "all",
    page: int = Query(1, ge=1), page_size: int = Query(20, ge=1, le=100),
    identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session),
):
    return await paper_candidates(db, identity, paper_id, status, page, page_size, _review_item)


@router.post("/reviews/papers/{paper_id}/approve")
async def approve_review_paper(
    paper_id: uuid.UUID, body: PaperApproval,
    identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session),
):
    result, queued, refresh = await approve_paper(db, identity, paper_id, body)
    await db.commit()
    for candidate_id, generation_id in queued:
        dispatch_regeneration(candidate_id, generation_id)
    for question_id in refresh:
        try_dispatch_embedding_refresh(question_id, dispatcher=dispatch_question_embedding_refresh.delay)
    return result


@router.patch("/question-candidates/{candidate_id}/rejection")
async def patch_rejection(
    candidate_id: uuid.UUID, body: RejectionPatch,
    identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session),
):
    candidate = await candidate_for_mutation(db, candidate_id, identity)
    assert_version(candidate, body.version)
    store_rejection_advice(candidate, body.reason)
    await append_review_audit(db, candidate=candidate, identity=identity,
                              action="review.rejection_updated", reason=body.reason)
    await db.commit()
    return _candidate(candidate, detail=True)


@router.post("/question-candidates/{candidate_id}/regenerate")
async def regenerate_candidate(
    candidate_id: uuid.UUID, body: RegenerateCandidate,
    identity: Identity = Depends(get_current_identity), db: AsyncSession = Depends(get_async_session),
):
    candidate = await candidate_for_mutation(db, candidate_id, identity)
    assert_version(candidate, body.version)
    queued = await queue_regeneration(db, candidate, identity, bundle_hash=body.bundle_hash,
                                      content_hash=body.content_hash, reason=body.reason, retry_only=True)
    await db.commit()
    if queued:
        dispatch_regeneration(candidate.id, candidate.split_evidence["regeneration"]["id"])
    return _candidate(candidate, detail=True)


@router.get("/reviews")
async def list_reviews(
    route: str | None = None,
    paper_id: uuid.UUID | None = None,
    question_type: QuestionType | None = None,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    statement = _review_rows_statement(route, paper_id, question_type, identity)
    total = await db.scalar(select(func.count()).select_from(statement.subquery()))
    rows = (
        await db.execute(
            statement.order_by(QuestionCandidate.created_at, QuestionCandidate.id)
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    return {
        "items": [
            _review_item(candidate, paper, relation, question)
            for candidate, paper, relation, question in rows
        ],
        "total": total or 0,
        "page": page,
        "page_size": page_size,
    }


@router.post("/reviews/batch")
async def batch_reviews(
    body: ReviewBatch,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    if len({item.id for item in body.items}) != len(body.items):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "Duplicate candidate IDs")
    if body.action == "delete" and identity.role is not UserRole.admin:
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "Administrator permission required")
    # 拒绝建议由请求模型强制非空；通过与删除不编造理由。
    reason = (body.reason or "").strip()

    # Lock every selected row before mutating any of them. A stale selection rolls
    # back the whole batch, so the UI never reports a partial success.
    candidates = []
    for item in sorted(body.items, key=lambda value: str(value.id)):
        candidate = await candidate_for_mutation(db, item.id, identity)
        assert_version(candidate, item.version)
        question = await linked_question(db, item.id, for_update=True)
        required = candidate.status is CandidateStatus.review_required and question is None
        provisional = (
            candidate.status is CandidateStatus.approved
            and question is not None
            and question.quality_status is QuestionQuality.provisional
        )
        if not (required or provisional):
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "Candidate is no longer awaiting review")
        if provisional and item.question_version != question.version:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "Formal question version conflict")
        if body.action == "delete" and not required:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "Only unpublished candidates can be deleted")
        candidates.append((candidate, item))

    refresh_ids = []
    for candidate, item in candidates:
        if body.action == "approve":
            if batch_repairs_unchecked_content(candidate):
                presented = _presentation(candidate)
                if not presented["stem_text"].strip():
                    raise BusinessError(ErrorCode.VALIDATION_ERROR, "Candidate stem is empty")
                repaired_values = {
                    "question_type": presented["question_type"],
                    "stem_text": presented["stem_text"],
                    "options_json": presented["options"] or None,
                }
                if (
                    candidate.question_type.value != repaired_values["question_type"]
                    or candidate.stem_text != repaired_values["stem_text"]
                    or candidate.options_json != repaired_values["options_json"]
                ):
                    await update_candidate(
                        db,
                        candidate=candidate,
                        values=repaired_values,
                        identity=identity,
                    )
            question, needs_refresh = await approve_candidate(
                db,
                candidate=candidate,
                identity=identity,
                question_version=item.question_version,
                bundle_hash=item.bundle_hash,
                content_hash=item.content_hash,
            )
            if needs_refresh:
                refresh_ids.append(question.id)
        elif body.action == "reject":
            await reject_candidate(
                db,
                candidate=candidate,
                reason=reason,
                identity=identity,
                bundle_hash=item.bundle_hash,
                content_hash=item.content_hash,
            )
        else:
            await append_review_audit(
                db,
                candidate=candidate,
                identity=identity,
                action="review.deleted",
                evidence={"route": "required"},
            )
            await db.delete(candidate)

    await db.commit()
    for question_id in refresh_ids:
        try_dispatch_embedding_refresh(
            question_id,
            dispatcher=dispatch_question_embedding_refresh.delay,
        )
    return {"action": body.action, "processed": len(candidates)}


@router.get("/question-candidates/{candidate_id}/review-context")
async def review_context(
    candidate_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    row = (
        await db.execute(
            _candidate_context_statement().where(
                QuestionCandidate.id == candidate_id,
                reviewable_job_clause(),
                mineru_review_visibility(identity),
            )
        )
    ).one_or_none()
    if row is None:
        await candidate_for_mutation(db, candidate_id, identity)
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Candidate review context not found")
    candidate, paper, relation, question = row
    data = _candidate(candidate, detail=True)
    data["rejection_reason"] = await saved_advice(db, candidate)
    return {
        "candidate": data,
        "paper": {
            "id": paper.id,
            "paper_title": paper.paper_title,
            "standard_file_id": paper.standard_file_id,
            "source_url": paper.source_url,
        },
        "formal_question": _question(question) if question is not None else None,
        "source": {
            "page_range": candidate.page_range,
            "markdown_span": candidate.markdown_span,
            "block_ids": candidate.block_ids,
        },
        "presentation": _presentation(candidate),
        "relation_id": relation.id if relation is not None else None,
    }


@router.patch("/question-candidates/{candidate_id}")
async def patch_candidate(
    candidate_id: uuid.UUID,
    body: CandidatePatch,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    candidate = await candidate_for_mutation(db, candidate_id, identity)
    assert_version(candidate, body.version)
    candidate, vector_content_changed = await update_candidate(
        db,
        candidate=candidate,
        values=body.model_dump(exclude={"version"}, exclude_unset=True),
        identity=identity,
    )
    await db.commit()
    if vector_content_changed:
        try_dispatch_embedding_refresh(
            candidate.id,
            dispatcher=dispatch_candidate_embedding_refresh.delay,
        )
    return _candidate(candidate, detail=True)


@router.post("/question-candidates/{candidate_id}/approve")
async def approve(
    candidate_id: uuid.UUID,
    body: ReviewAction,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    candidate = await candidate_for_mutation(db, candidate_id, identity)
    assert_version(candidate, body.version)
    question, needs_embedding_refresh = await approve_candidate(
        db,
        candidate=candidate,
        identity=identity,
        question_version=body.question_version,
        bundle_hash=body.bundle_hash,
        content_hash=body.content_hash,
    )
    await db.commit()
    if needs_embedding_refresh:
        try_dispatch_embedding_refresh(
            question.id,
            dispatcher=dispatch_question_embedding_refresh.delay,
        )
    return _question(question)


@router.post(
    "/question-candidates/{candidate_id}/embedding/refresh",
    status_code=status.HTTP_202_ACCEPTED,
)
async def refresh_candidate_vector(
    candidate_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    await candidate_for_mutation(db, candidate_id, identity)
    queued = try_dispatch_embedding_refresh(
        candidate_id,
        dispatcher=dispatch_candidate_embedding_refresh.delay,
    )
    return {
        "candidate_id": candidate_id,
        "queued": queued,
        "dispatch_pending": not queued,
    }


@router.post("/question-candidates/{candidate_id}/link-duplicate")
async def duplicate(
    candidate_id: uuid.UUID,
    body: DuplicateLink,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    candidate = await candidate_for_mutation(db, candidate_id, identity)
    assert_version(candidate, body.version)
    await link_duplicate(
        db,
        candidate=candidate,
        question_id=body.question_id,
        identity=identity,
        bundle_hash=body.bundle_hash,
        content_hash=body.content_hash,
    )
    await db.commit()
    return _candidate(candidate, detail=True)


@router.post("/question-candidates/{candidate_id}/reject")
async def reject(
    candidate_id: uuid.UUID,
    body: RejectCandidate,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    candidate = await candidate_for_mutation(db, candidate_id, identity)
    assert_version(candidate, body.version)
    await reject_candidate(
        db,
        candidate=candidate,
        reason=body.reason,
        identity=identity,
        bundle_hash=body.bundle_hash,
        content_hash=body.content_hash,
    )
    await db.commit()
    return _candidate(candidate, detail=True)


@router.get("/question-candidates/{candidate_id}/source-comparison")
async def source_comparison(
    candidate_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    candidate = await candidate_for_mutation(db, candidate_id, identity)


    def _compare(sync):
        current = sync.get(QuestionCandidate, candidate.id)
        job = sync.get(ImportJob, candidate.import_job_id) if current is not None else None
        if current is None or job is None:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Candidate source evidence not found")
        evidence = current.split_evidence if isinstance(current.split_evidence, dict) else {}
        bundle = load_current_bundle(sync, job, current, expected_hash=evidence.get("bundle_hash"))
        return build_source_comparison(current, job.id, bundle)

    return await db.run_sync(_compare)


@router.get("/question-candidates/{candidate_id}/source-materials/pdf")
async def source_pdf(
    candidate_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    return await _source_material_response(db, candidate_id, identity, kind="pdf")



@router.get("/question-candidates/{candidate_id}/source-materials/parts/{part_id}")
async def source_part(
    candidate_id: uuid.UUID,
    part_id: str,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    return await _source_material_response(db, candidate_id, identity, kind="part", part_id=part_id)


@router.get("/question-candidates/{candidate_id}/source-materials/figures/{figure_id}")
async def source_figure(
    candidate_id: uuid.UUID,
    figure_id: str,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    return await _source_material_response(db, candidate_id, identity, kind="figure", part_id=figure_id)



@router.get("/question-candidates/{candidate_id}/figures/{artifact_id}")
async def candidate_figure(
    candidate_id: uuid.UUID,
    artifact_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    content, mime = await read_candidate_figure(db, candidate_id, artifact_id, identity=identity)
    return Response(content=content, media_type=mime)


@router.post("/question-candidates/{candidate_id}/figures")
async def add_candidate_figure(
    candidate_id: uuid.UUID,
    body: FigureSupplement,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    candidate = await candidate_for_mutation(db, candidate_id, identity)

    assert_version(candidate, body.version)

    def _add(sync):
        current = sync.get(QuestionCandidate, candidate.id)
        if current is None:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question candidate not found")
        return supplement_candidate_figure(
            sync,
            current,
            source_part_id=body.source_part_id,
            rect=list(body.rect),
            reason=body.reason,
            bundle_hash=body.bundle_hash,
            identity=identity,
        )

    result = await db.run_sync(_add)
    await db.commit()
    return result


async def _source_material_response(db, candidate_id, identity, *, kind, part_id=None):
    candidate = await candidate_for_mutation(db, candidate_id, identity)

    def _read(sync):
        current = sync.get(QuestionCandidate, candidate.id)
        job = sync.get(ImportJob, candidate.import_job_id) if current is not None else None
        if current is None or job is None:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Candidate source evidence not found")
        return read_source_material(sync, job, current, kind=kind, part_id=part_id)

    content, mime = await db.run_sync(_read)
    return Response(content=content, media_type=mime)


def batch_repairs_unchecked_content(candidate: QuestionCandidate) -> bool:
    return not is_mineru_region_candidate(candidate)


def _review_rows_statement(route, paper_id, question_type, identity):
    statement = _candidate_context_statement().where(
        reviewable_job_clause(),
        mineru_review_visibility(identity),
    )
    required = QuestionCandidate.status == CandidateStatus.review_required
    provisional = and_(
        QuestionCandidate.status == CandidateStatus.approved,
        Question.quality_status == QuestionQuality.provisional,
    )
    if route == "required":
        statement = statement.where(required)
    elif route == "provisional":
        statement = statement.where(provisional)
    else:
        statement = statement.where(or_(required, provisional))
    if paper_id is not None:
        statement = statement.where(Paper.id == paper_id)
    if question_type is not None:
        statement = statement.where(QuestionCandidate.question_type == question_type)
    return statement


def _candidate_context_statement():
    return (
        select(QuestionCandidate, Paper, PaperQuestion, Question)
        .join(ImportJob, ImportJob.id == QuestionCandidate.import_job_id)
        .join(ImportBatch, ImportBatch.id == ImportJob.batch_id)
        .join(Paper, Paper.id == ImportJob.paper_id)
        .outerjoin(
            PaperQuestion,
            PaperQuestion.candidate_id == QuestionCandidate.id,
        )
        .outerjoin(Question, Question.id == PaperQuestion.question_id)
    )


def _review_item(candidate, paper, relation, question):
    provisional = (
        question is not None
        and question.quality_status is QuestionQuality.provisional
        and candidate.status is CandidateStatus.approved
    )
    presented = _presentation(candidate)
    return {
        "id": candidate.id,
        "review_route": "provisional" if provisional else "required",
        "status": candidate.status.value,
        "question_type": candidate.question_type.value,
        "stem_text": presented["stem_text"] or "题干未能从原文恢复",
        "question_no": candidate.question_no,
        "paper_id": paper.id,
        "paper_title": paper.paper_title,
        "question_id": question.id if question is not None else None,
        "quality_status": question.quality_status.value if question is not None else None,
        "question_version": question.version if question is not None else None,
        "version": candidate.version,
    }


def _presentation(candidate: QuestionCandidate) -> dict:
    evidence = candidate.split_evidence if isinstance(candidate.split_evidence, dict) else {}
    markdown = evidence.get("content_markdown")
    return present_review_content(
        markdown if isinstance(markdown, str) else None,
        stem_text=candidate.stem_text,
        options_json=candidate.options_json,
        question_type=candidate.question_type.value,
        question_no=candidate.question_no,
    )


def _candidate(candidate, *, detail=False):
    data = {
        "id": candidate.id,
        "status": candidate.status.value,
        "question_type": candidate.question_type.value,
        "stem_text": candidate.stem_text,
        "options_json": candidate.options_json,
        "answer_text": candidate.answer_text,
        "solution_text": candidate.solution_text,
        "formulas": candidate.formulas,
        "figures": figures_with_source_roles(candidate.figures, candidate.split_evidence),
        "content_fingerprint": candidate.content_fingerprint,
        "embedding_status": candidate.embedding_status,
        "version": candidate.version,
        "hard_gate_failed": candidate.hard_gate_failed,
        "duplicate_of_question_id": candidate.duplicate_of_question_id,
    }
    data.update(regeneration_fields(candidate))
    if detail:
        evidence = candidate.split_evidence if isinstance(candidate.split_evidence, dict) else {}
        data.update(
            {
                "question_no": candidate.question_no,
                "page_range": candidate.page_range,
                "markdown_span": candidate.markdown_span,
                "block_ids": candidate.block_ids,
                "split_evidence": candidate.split_evidence,
                "duplicate_evidence": candidate.duplicate_evidence,
                "bundle_hash": evidence.get("bundle_hash"),
                "content_hash": evidence.get("content_hash"),
            }
        )
    return data


def _question(question):
    return {
        "id": question.id,
        "question_number": question.question_number,
        "question_type": question.question_type.value,
        "stem_text": question.stem_text,
        "options_json": question.options_json,
        "answer_text": question.answer_text,
        "solution_text": question.solution_text,
        "quality_status": question.quality_status.value,
        "version": question.version,
    }
