"""共享题库题目查询投影。"""

import asyncio
import uuid
from datetime import timedelta

from sqlalchemy import exists, func, or_, select

from app.models import (
    AuditEvent,
    ImportJob,
    ModelBinding,
    Paper,
    PaperQuestion,
    Question,
    QuestionCandidate,
    QuestionEmbedding,
)
from app.services.papers.queries import source_citation
from app.services.questions.embeddings import (
    QUESTION_EMBEDDING_PURPOSE,
    TRUSTED_EMBEDDING_NAMESPACE,
)
from app.services.questions.figure_references import question_figure_values
from app.services.settings.binding_references import (
    acquire_reference,
    check_reference,
    release_reference,
    utcnow,
)
from app.services.settings.purpose_controls import check_admission, resolve_purpose
from app.utils.errors import BusinessError, ErrorCode


async def question_or_404(db, question_id: uuid.UUID, *, for_update=False) -> Question:
    statement = select(Question).where(Question.id == question_id)
    if for_update:
        statement = statement.with_for_update()
    question = await db.scalar(statement)
    if question is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question not found")
    return question


async def list_questions(
    db,
    *,
    q=None,
    subject=None,
    question_type=None,
    grade=None,
    exam_year=None,
    region=None,
    exam_type=None,
    quality_status=None,
    page=1,
    page_size=20,
):
    paper_count = (
        select(func.count(PaperQuestion.id))
        .where(PaperQuestion.question_id == Question.id)
        .correlate(Question)
        .scalar_subquery()
    )
    statement = select(Question, paper_count.label("paper_count"))
    if q:
        escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        predicates = [
            Question.stem_text.ilike(pattern, escape="\\"),
            Question.answer_text.ilike(pattern, escape="\\"),
        ]
        if q.isdigit():
            predicates.append(Question.question_number == int(q))
        statement = statement.where(or_(*predicates))
    if subject is not None:
        statement = statement.where(Question.subject == subject)
    if question_type is not None:
        statement = statement.where(Question.question_type == question_type)
    if grade is not None:
        statement = statement.where(Question.grade == grade)
    if quality_status is not None:
        statement = statement.where(Question.quality_status == quality_status)
    source_values = {
        Paper.exam_year: exam_year,
        Paper.region: region,
        Paper.exam_type: exam_type,
    }
    source_predicates = [
        column == value for column, value in source_values.items() if value is not None
    ]
    if source_predicates:
        statement = statement.where(
            exists(
                select(PaperQuestion.id)
                .join(Paper, Paper.id == PaperQuestion.paper_id)
                .where(
                    PaperQuestion.question_id == Question.id,
                    *source_predicates,
                )
            )
        )
    total = await db.scalar(select(func.count()).select_from(statement.subquery()))
    rows = (
        await db.execute(
            statement.order_by(Question.created_at.desc(), Question.id.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    return {
        "items": [
            serialize_question(question, paper_count=count, summary=True)
            for question, count in rows
        ],
        "total": total or 0,
    }


async def question_detail(db, question_id: uuid.UUID):
    # Keep the question row stable while the projection reads its related
    # paper count and normalized figure references.
    question = await question_or_404(db, question_id, for_update=True)
    paper_count = await db.scalar(
        select(func.count(PaperQuestion.id)).where(
            PaperQuestion.question_id == question.id
        )
    )
    figures = await question_figure_values(db, question.id)
    return serialize_question(
        question,
        paper_count=paper_count or 0,
        figures=figures,
    )


async def question_papers(db, question_id: uuid.UUID):
    await question_or_404(db, question_id)
    rows = (
        await db.execute(
            select(PaperQuestion, Paper)
            .join(Paper, Paper.id == PaperQuestion.paper_id)
            .where(PaperQuestion.question_id == question_id)
            .order_by(Paper.exam_year.desc().nullslast(), Paper.created_at.desc())
        )
    ).all()
    return {
        "items": [
            {
                "paper_id": paper.id,
                "paper_title": paper.paper_title,
                "source_order": relation.source_order,
                "question_no": relation.question_no,
                "source_citation": source_citation(paper),
                "exam_year": paper.exam_year,
                "region": paper.region,
                "exam_type": paper.exam_type,
            }
            for relation, paper in rows
        ]
    }


async def duplicate_candidates(db, question_id: uuid.UUID):
    await question_or_404(db, question_id)
    rows = (
        await db.execute(
            select(QuestionCandidate, Paper)
            .join(ImportJob, ImportJob.id == QuestionCandidate.import_job_id)
            .join(Paper, Paper.id == ImportJob.paper_id)
            .where(QuestionCandidate.duplicate_of_question_id == question_id)
            .order_by(QuestionCandidate.created_at.desc(), QuestionCandidate.id.desc())
        )
    ).all()
    return {
        "items": [
            {
                "id": candidate.id,
                "paper_id": paper.id,
                "paper_title": paper.paper_title,
                "question_no": candidate.question_no,
                "question_type": candidate.question_type.value,
                "stem_text": candidate.stem_text,
                "status": candidate.status.value,
                "duplicate_similarity": (
                    float(candidate.duplicate_similarity)
                    if candidate.duplicate_similarity is not None
                    else None
                ),
                "duplicate_evidence": candidate.duplicate_evidence,
                "created_at": candidate.created_at,
            }
            for candidate, paper in rows
        ]
    }


SEARCH_DEADLINE_SECONDS = 45


async def similar_questions(db, question_id: uuid.UUID, *, limit=10):
    try:
        async with asyncio.timeout(SEARCH_DEADLINE_SECONDS):
            return await _similar_questions(db, question_id, limit=limit)
    except TimeoutError:
        await db.rollback()
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Search deadline expired; retry the request", details={"retryable": True}) from None


async def _similar_questions(db, question_id: uuid.UUID, *, limit=10):
    source_question = await question_or_404(db, question_id)
    source_type, source_has_options = source_question.question_type, bool(source_question.options_json)
    selection = await db.run_sync(lambda session: resolve_purpose(session, QUESTION_EMBEDDING_PURPOSE))
    await db.run_sync(lambda session: check_admission(session, selection))
    namespace_owner = await db.get(ModelBinding, selection.binding_id) if selection.binding_id else None
    if namespace_owner is None:
        raise BusinessError(
            ErrorCode.MODEL_NOT_CONFIGURED,
            "Active embedding binding is unavailable",
        )
    if namespace_owner.embedding_namespace_state != TRUSTED_EMBEDDING_NAMESPACE:
        raise BusinessError(
            ErrorCode.EMBEDDING_NAMESPACE_QUARANTINED,
            "Embedding namespace is quarantined; retry after repair completes",
            details={"retryable": False, "reprocess_required": True},
        )
    token = uuid.uuid4()
    owner_id = uuid.uuid4()
    binding_id = namespace_owner.id
    revision_id = namespace_owner.provider_revision_id
    namespace = namespace_owner.embedding_version
    expires_at = utcnow() + timedelta(seconds=60)

    def _acquire(session):
        return acquire_reference(
            session,
            binding_id=binding_id,
            provider_revision_id=revision_id,
            owner_type="search",
            owner_id=owner_id,
            execution_token=token,
            expires_at=expires_at,
        )

    handle = await db.run_sync(_acquire)
    try:
        await db.commit()
        await db.run_sync(lambda session: check_reference(session, handle.id, handle.execution_token))
        source_embedding = await db.scalar(
            select(QuestionEmbedding).where(
                QuestionEmbedding.question_id == question_id,
                QuestionEmbedding.embedding_version
                == namespace,
            )
        )
        if source_embedding is None:
            return {"items": [], "embedding_version": None}
        distance = QuestionEmbedding.embedding.cosine_distance(
            source_embedding.embedding
        ).label("distance")
        rows = (
            await db.execute(
                select(Question, distance)
                .join(QuestionEmbedding, QuestionEmbedding.question_id == Question.id)
                .where(
                    Question.id != question_id,
                    QuestionEmbedding.embedding_version
                    == source_embedding.embedding_version,
                )
                .order_by(distance, Question.id)
                .limit(limit)
            )
        ).all()

        def _check(session) -> None:
            check_reference(session, handle.id, handle.execution_token)

        await db.run_sync(_check)
        return {
            "items": [
                {
                    **serialize_question(question, summary=True),
                    "similarity": max(0.0, min(1.0, 1.0 - float(row_distance))),
                    "structural_match": (
                        question.question_type is source_type
                    ),
                    "differences": {
                        "question_type": (
                            None
                            if question.question_type is source_type
                            else {
                                "source": source_type.value,
                                "target": question.question_type.value,
                            }
                        ),
                        "has_options": bool(question.options_json)
                        != source_has_options,
                    },
                }
                for question, row_distance in rows
            ],
            "embedding_version": source_embedding.embedding_version,
        }
    except BaseException:
        await db.rollback()
        raise
    finally:

        def _release(session) -> None:
            try:
                release_reference(
                    session,
                    handle.id,
                    handle.execution_token,
                    "search_complete",
                )
            except BusinessError:
                return

        await db.run_sync(_release)
        await db.commit()


async def question_audit_events(db, question_id: uuid.UUID):
    await question_or_404(db, question_id)
    events = (
        await db.scalars(
            select(AuditEvent)
            .where(
                or_(
                    AuditEvent.question_id == question_id,
                    (AuditEvent.entity_type == "question")
                    & (AuditEvent.entity_id == question_id),
                )
            )
            .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        )
    ).all()
    return {
        "items": [
            {
                "id": event.id,
                "action": event.action,
                "actor_user_id": event.actor_user_id,
                "actor_role": event.actor_role,
                "changes": event.changes,
                "reason": event.reason,
                "evidence": event.evidence,
                "created_at": event.created_at,
            }
            for event in events
        ]
    }


_FIGURES_FROM_MODEL = object()


def serialize_question(
    question: Question,
    *,
    paper_count=0,
    summary=False,
    figures=_FIGURES_FROM_MODEL,
):
    result = {
        "id": question.id,
        "question_number": question.question_number,
        "question_type": question.question_type.value,
        "stem_text": question.stem_text,
        "quality_status": question.quality_status.value,
        "subject": question.subject,
        "stage": question.stage,
        "grade": question.grade,
        "difficulty_score": question.difficulty_score,
        "difficulty_label": question.difficulty_label,
        "paper_count": paper_count,
        "version": question.version,
        "created_at": question.created_at,
        "updated_at": question.updated_at,
    }
    if not summary:
        result.update(
            {
                "options_json": question.options_json,
                "answer_text": question.answer_text,
                "solution_text": question.solution_text,
                "formulas": question.formulas,
                "figures": (
                    question.figures
                    if figures is _FIGURES_FROM_MODEL
                    else figures or None
                ),
                "content_fingerprint": question.content_fingerprint,
                "knowledge_points": question.knowledge_points,
            }
        )
    return result
