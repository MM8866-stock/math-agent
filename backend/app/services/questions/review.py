"""候选题人工审核事务。"""

import uuid
from datetime import datetime, timezone

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity
from app.models import (
    AuditEvent,
    CandidateStatus,
    ImportJob,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionEmbedding,
    QuestionQuality,
    QuestionType,
)
from app.services.questions.fingerprint import question_fingerprint
from app.services.questions.figure_references import (
    replace_question_figure_references,
    validate_question_figures,
)
from app.services.questions.publication import (
    bump_question_corpus_revision,
    commit_publication,
    lock_question_embedding_purpose,
    prepare_publication,
    read_publication_inputs,
)
from app.utils.errors import BusinessError, ErrorCode, coerce_enum


async def candidate_or_404(
    db: AsyncSession,
    candidate_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> QuestionCandidate:
    statement = select(QuestionCandidate).where(QuestionCandidate.id == candidate_id)
    if for_update:
        statement = statement.with_for_update().execution_options(
            populate_existing=True
        )
    candidate = await db.scalar(statement)
    if candidate is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question candidate not found")
    return candidate


async def candidate_for_mutation(
    db: AsyncSession,
    candidate_id: uuid.UUID,
) -> QuestionCandidate:
    await db.run_sync(lock_question_embedding_purpose)
    candidate = await candidate_or_404(db, candidate_id)
    job = await db.scalar(
        select(ImportJob)
        .where(ImportJob.id == candidate.import_job_id)
        .with_for_update()
    )
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    paper = await db.scalar(
        select(Paper).where(Paper.id == job.paper_id).with_for_update()
    )
    if paper is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Paper not found")
    if paper.current_result_job_id != job.id:
        raise BusinessError(
            ErrorCode.DRAFT_NOT_PUBLISHABLE,
            "Candidate belongs to a historical import result",
        )
    return await candidate_or_404(db, candidate_id, for_update=True)


def assert_version(candidate: QuestionCandidate, version: int) -> None:
    if candidate.version != version:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Question candidate version conflict",
        )


async def update_candidate(
    db: AsyncSession,
    *,
    candidate: QuestionCandidate,
    values: dict,
    identity: Identity,
) -> tuple[QuestionCandidate, bool]:
    changes: dict[str, dict[str, object]] = {}
    if "figures" in values:
        values["figures"] = await validate_question_figures(
            db,
            values["figures"],
            import_job_id=candidate.import_job_id,
        )
    if "question_type" in values and values["question_type"] is not None:
        values["question_type"] = coerce_enum(
            QuestionType,
            values["question_type"],
            "question_type",
        )
    for field, value in values.items():
        old_value = getattr(candidate, field)
        if old_value != value:
            changes[field] = {
                "old": _audit_value(old_value),
                "new": _audit_value(value),
            }
            setattr(candidate, field, value)
    if candidate.question_type is QuestionType.choice and not candidate.options_json:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Choice questions require options",
        )
    vector_content_changed = bool(
        changes.keys() & {"question_type", "stem_text", "options_json", "formulas"}
    )
    if vector_content_changed:
        candidate.content_fingerprint = question_fingerprint(
            {
                "question_type": candidate.question_type,
                "stem_text": candidate.stem_text,
                "options_json": candidate.options_json,
                "formulas": candidate.formulas,
            }
        )
        candidate.embedding_status = "stale"
        await db.execute(
            delete(QuestionEmbedding).where(
                QuestionEmbedding.candidate_id == candidate.id
            )
        )
    await append_review_audit(
        db,
        candidate=candidate,
        identity=identity,
        action="review.edited",
        changes=changes or None,
    )
    await db.flush()
    return candidate, vector_content_changed


async def approve_candidate(
    db: AsyncSession,
    *,
    candidate: QuestionCandidate,
    identity: Identity,
    question_version: int | None = None,
) -> tuple[Question, bool]:
    candidate_id = candidate.id
    job = await db.get(ImportJob, candidate.import_job_id)
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    existing = await linked_question(db, candidate.id, for_update=True)
    if existing is not None:
        if question_version is None or existing.version != question_version:
            raise BusinessError(
                ErrorCode.VERSION_CONFLICT,
                "Formal question version conflict",
            )
        content_changed = existing.content_fingerprint != candidate.content_fingerprint
        if content_changed:
            await db.execute(
                delete(QuestionEmbedding).where(
                    QuestionEmbedding.question_id == existing.id
                )
            )
        figures = await validate_question_figures(
            db,
            candidate.figures,
            import_job_id=candidate.import_job_id,
        )
        _copy_candidate_content(candidate, existing, figures=figures)
        await replace_question_figure_references(
            db,
            question_id=existing.id,
            figures=figures,
        )
        if existing.quality_status is QuestionQuality.provisional:
            existing.quality_status = QuestionQuality.active
        if content_changed:
            await db.run_sync(bump_question_corpus_revision)
        existing.reviewed_by = identity.user_id
        existing.reviewed_at = datetime.now(timezone.utc)
        existing.updated_by = identity.user_id
        candidate.reviewed_by = identity.user_id
        candidate.reviewed_at = datetime.now(timezone.utc)
        await append_review_audit(
            db,
            candidate=candidate,
            identity=identity,
            action="review.approved",
            question_id=existing.id,
            paper_id=job.paper_id,
            evidence={"route": "provisional"},
        )
        await db.flush()
        return existing, content_changed
    if candidate.status is not CandidateStatus.review_required:
        raise BusinessError(
            ErrorCode.DRAFT_NOT_PUBLISHABLE,
            "Candidate is not awaiting review",
        )
    def approve_in_transaction(sync_db):
        # Human approval may explicitly leave a vector pending; no HTTP is
        # needed, so keep the API's version/authorization check and audit atomic.
        inputs = read_publication_inputs(sync_db, candidate_id, allow_missing_policy=True)
        snapshot = prepare_publication(
            inputs.candidate, inputs.selection, inputs.policy, inputs.corpus_revision,
            vectorizer=None, embedding_version=inputs.embedding_version,
            existing_vector=inputs.existing_vector,
            existing_vector_hash=inputs.existing_vector_hash, human_approved=True,
        )
        return commit_publication(sync_db, snapshot, identity)

    publication = await db.run_sync(approve_in_transaction)
    if publication.question_id is None:
        raise BusinessError(ErrorCode.INTERNAL_ERROR, "Published question not found")
    question = await db.get(Question, publication.question_id)
    if question is None:
        raise BusinessError(ErrorCode.INTERNAL_ERROR, "Published question not found")
    now = datetime.now(timezone.utc)
    question.created_by = identity.user_id
    question.reviewed_by = identity.user_id
    question.reviewed_at = now
    question.updated_by = identity.user_id
    candidate = await candidate_or_404(db, candidate_id, for_update=True)
    candidate.reviewed_by = identity.user_id
    candidate.reviewed_at = now
    await append_review_audit(
        db,
        candidate=candidate,
        identity=identity,
        action="review.approved",
        question_id=question.id,
        paper_id=job.paper_id,
        evidence={
            "route": "required",
            "embedding_pending": await db.scalar(
                select(QuestionEmbedding.id).where(
                    QuestionEmbedding.question_id == question.id
                )
            )
            is None,
        },
    )
    await db.flush()
    needs_embedding_refresh = await db.scalar(
        select(QuestionEmbedding.id).where(
            QuestionEmbedding.question_id == question.id
        )
    ) is None
    return question, needs_embedding_refresh


async def link_duplicate(
    db: AsyncSession,
    *,
    candidate: QuestionCandidate,
    question_id: uuid.UUID,
    identity: Identity,
) -> QuestionCandidate:
    question = await db.get(Question, question_id)
    if question is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question not found")
    job = await db.get(ImportJob, candidate.import_job_id)
    if job is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Import job not found")
    relation = await db.scalar(
        select(PaperQuestion)
        .where(PaperQuestion.candidate_id == candidate.id)
        .with_for_update()
    )
    if relation is None:
        relation = await db.scalar(
            select(PaperQuestion)
            .where(
                PaperQuestion.paper_id == job.paper_id,
                PaperQuestion.source_order == candidate.source_order,
            )
            .with_for_update()
        )
        if relation is not None and relation.candidate_id != candidate.id:
            raise BusinessError(
                ErrorCode.DUPLICATE_PUBLISH,
                "Paper question source order is already linked",
            )
    if relation is None:
        relation = PaperQuestion(
            paper_id=job.paper_id,
            question_id=question.id,
            candidate_id=candidate.id,
            source_order=candidate.source_order,
            question_no=candidate.question_no,
            page_range=candidate.page_range,
            markdown_span=candidate.markdown_span,
            block_ids=candidate.block_ids,
            source_evidence={"review_link": True},
            linked_by_job_id=job.id,
        )
        db.add(relation)
    else:
        relation.question_id = question.id
        relation.source_evidence = {"review_link": True}
    candidate.status = CandidateStatus.duplicate
    candidate.duplicate_of_question_id = question.id
    candidate.duplicate_evidence = {"review_link": True}
    candidate.reviewed_by = identity.user_id
    candidate.reviewed_at = datetime.now(timezone.utc)
    await append_review_audit(
        db,
        candidate=candidate,
        identity=identity,
        action="review.duplicate_linked",
        question_id=question.id,
        paper_id=job.paper_id,
        evidence={"question_id": str(question.id)},
    )
    await db.flush()
    return candidate


async def reject_candidate(
    db: AsyncSession,
    *,
    candidate: QuestionCandidate,
    reason: str,
    identity: Identity,
) -> QuestionCandidate:
    candidate.status = CandidateStatus.rejected
    candidate.reviewed_by = identity.user_id
    candidate.reviewed_at = datetime.now(timezone.utc)
    await append_review_audit(
        db,
        candidate=candidate,
        identity=identity,
        action="review.rejected",
        reason=reason,
    )
    await db.flush()
    return candidate


async def linked_question(
    db: AsyncSession,
    candidate_id: uuid.UUID,
    *,
    for_update: bool = False,
) -> Question | None:
    statement = (
        select(Question)
        .join(PaperQuestion, PaperQuestion.question_id == Question.id)
        .where(PaperQuestion.candidate_id == candidate_id)
    )
    if for_update:
        statement = statement.with_for_update(of=Question)
    return await db.scalar(statement)


async def append_review_audit(
    db: AsyncSession,
    *,
    candidate: QuestionCandidate,
    identity: Identity,
    action: str,
    changes: dict | None = None,
    evidence: dict | None = None,
    reason: str | None = None,
    question_id: uuid.UUID | None = None,
    paper_id: uuid.UUID | None = None,
) -> None:
    db.add(
        AuditEvent(
            entity_type="question_candidate",
            entity_id=candidate.id,
            action=action,
            actor_user_id=identity.user_id,
            actor_role=identity.role.value,
            changes=changes,
            evidence=evidence,
            reason=reason,
            candidate_id=candidate.id,
            import_job_id=candidate.import_job_id,
            question_id=question_id,
            paper_id=paper_id,
        )
    )


def _audit_value(value):
    return value.value if hasattr(value, "value") else value


def _copy_candidate_content(candidate, question, *, figures):
    for field in (
        "question_type",
        "stem_text",
        "options_json",
        "answer_text",
        "solution_text",
        "formulas",
        "content_fingerprint",
    ):
        setattr(question, field, getattr(candidate, field))
    question.figures = figures
