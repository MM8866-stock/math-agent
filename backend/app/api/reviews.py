"""候选题审核接口。"""

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import Response
from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity, get_current_identity
from app.database import get_async_session
from app.models import (
    CandidateStatus,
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
    RejectCandidate,
    ReviewAction,
)
from app.services.questions.review import (
    approve_candidate,
    assert_version,
    candidate_or_404,
    candidate_for_mutation,
    link_duplicate,
    reject_candidate,
    update_candidate,
)
from app.services.questions.publication import lock_question_embedding_purpose
from app.tasks.question_embedding_tasks import (
    dispatch_candidate_embedding_refresh,
    dispatch_question_embedding_refresh,
    try_dispatch_embedding_refresh,
)
from app.utils.errors import BusinessError, ErrorCode

router = APIRouter(tags=["reviews"])


@router.get("/question-candidates/{candidate_id}/split-evidence")
async def split_source_evidence(
    candidate_id: uuid.UUID,
    kind: Literal["excluded", "unmatched"] = "excluded",
    page: int = Query(1, ge=1, le=10000),
    page_size: int = Query(20, ge=1, le=50),
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    from app.services.imports.review_evidence import read_split_evidence
    del identity
    return await read_split_evidence(db, candidate_id, kind=kind, page=page, page_size=page_size)


@router.get("/question-candidates/{candidate_id}/figures/{artifact_id}")
async def candidate_figure(
    candidate_id: uuid.UUID,
    artifact_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    from app.services.imports.review_evidence import read_candidate_figure
    del identity
    content, mime = await read_candidate_figure(db, candidate_id, artifact_id)
    return Response(content, media_type=mime, headers={"X-Content-Type-Options": "nosniff", "Cache-Control": "private, no-store"})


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
    del identity
    statement = _review_rows_statement(route, paper_id, question_type)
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


@router.get("/question-candidates/{candidate_id}/review-context")
async def review_context(
    candidate_id: uuid.UUID,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    del identity
    row = (
        await db.execute(
            _candidate_context_statement().where(
                QuestionCandidate.id == candidate_id,
                ImportJob.id == Paper.current_result_job_id,
            )
        )
    ).one_or_none()
    if row is None:
        await candidate_for_mutation(db, candidate_id)
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Candidate review context not found")
    candidate, paper, relation, question = row
    return {
        "candidate": _candidate(candidate, detail=True),
        "paper": {
            "id": paper.id,
            "paper_title": paper.paper_title,
            "standard_file_id": paper.standard_file_id,
        },
        "formal_question": _question(question) if question is not None else None,
        "source": {
            "page_range": candidate.page_range,
            "markdown_span": candidate.markdown_span,
            "block_ids": candidate.block_ids,
        },
        "relation_id": relation.id if relation is not None else None,
    }


@router.patch("/question-candidates/{candidate_id}")
async def patch_candidate(
    candidate_id: uuid.UUID,
    body: CandidatePatch,
    identity: Identity = Depends(get_current_identity),
    db: AsyncSession = Depends(get_async_session),
):
    candidate = await candidate_for_mutation(db, candidate_id)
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
    await db.run_sync(lock_question_embedding_purpose)
    candidate = await candidate_for_mutation(db, candidate_id)
    assert_version(candidate, body.version)
    question, needs_embedding_refresh = await approve_candidate(
        db,
        candidate=candidate,
        identity=identity,
        question_version=body.question_version,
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
    del identity
    await candidate_or_404(db, candidate_id)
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
    await db.run_sync(lock_question_embedding_purpose)
    candidate = await candidate_for_mutation(db, candidate_id)
    assert_version(candidate, body.version)
    await link_duplicate(
        db,
        candidate=candidate,
        question_id=body.question_id,
        identity=identity,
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
    candidate = await candidate_for_mutation(db, candidate_id)
    assert_version(candidate, body.version)
    await reject_candidate(
        db,
        candidate=candidate,
        reason=body.reason,
        identity=identity,
    )
    await db.commit()
    return _candidate(candidate, detail=True)


def _review_rows_statement(route, paper_id, question_type):
    statement = _candidate_context_statement().where(
        ImportJob.id == Paper.current_result_job_id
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
    return {
        "id": candidate.id,
        "review_route": "provisional" if provisional else "required",
        "status": candidate.status.value,
        "question_type": candidate.question_type.value,
        "stem_text": candidate.stem_text,
        "question_no": candidate.question_no,
        "paper_id": paper.id,
        "paper_title": paper.paper_title,
        "question_id": question.id if question is not None else None,
        "quality_status": question.quality_status.value if question is not None else None,
        "version": candidate.version,
    }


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
        "figures": candidate.figures,
        "content_fingerprint": candidate.content_fingerprint,
        "embedding_status": candidate.embedding_status,
        "version": candidate.version,
        "hard_gate_failed": candidate.hard_gate_failed,
        "duplicate_of_question_id": candidate.duplicate_of_question_id,
    }
    if detail:
        data.update(
            {
                "question_no": candidate.question_no,
                "page_range": candidate.page_range,
                "markdown_span": candidate.markdown_span,
                "block_ids": candidate.block_ids,
                "split_evidence": candidate.split_evidence,
                "duplicate_evidence": candidate.duplicate_evidence,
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
