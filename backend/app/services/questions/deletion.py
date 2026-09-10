"""正式题引用保护删除。"""

import uuid

from sqlalchemy import select

from app.api.dependencies import Identity, UserRole
from app.models import AuditEvent, PaperQuestion, Question, QuestionCandidate
from app.services.questions.publication import (
    bump_question_corpus_revision,
    lock_question_embedding_purpose,
)
from app.utils.errors import BusinessError, ErrorCode


async def delete_question(db, question_id: uuid.UUID, *, actor: Identity):
    if actor.role is not UserRole.admin:
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "Administrator permission required")
    await db.run_sync(lock_question_embedding_purpose)
    question = await db.scalar(
        select(Question).where(Question.id == question_id).with_for_update()
    )
    if question is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question not found")
    reference = await db.scalar(
        select(PaperQuestion.id)
        .where(PaperQuestion.question_id == question.id)
        .limit(1)
    )
    if reference is not None:
        raise BusinessError(ErrorCode.RESOURCE_IN_USE, "Question is referenced by a paper")
    candidates = (
        await db.scalars(
            select(QuestionCandidate).where(
                QuestionCandidate.duplicate_of_question_id == question.id
            )
        )
    ).all()
    for candidate in candidates:
        evidence = dict(candidate.duplicate_evidence or {})
        evidence["deleted_question_id"] = str(question.id)
        candidate.duplicate_evidence = evidence
        candidate.duplicate_of_question_id = None
    db.add(
        AuditEvent(
            entity_type="question",
            entity_id=question.id,
            action="question.deleted",
            actor_user_id=actor.user_id,
            actor_role=actor.role.value,
            question_id=question.id,
        )
    )
    await db.delete(question)
    await db.run_sync(bump_question_corpus_revision)
    await db.commit()
