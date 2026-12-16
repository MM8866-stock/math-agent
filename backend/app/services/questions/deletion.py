"""正式题删除：解除试卷引用后删除题目本体。"""

import uuid

from sqlalchemy import delete, select

from app.api.dependencies import Identity, UserRole
from app.models import AuditEvent, PaperQuestion, Question, QuestionCandidate
from app.utils.errors import BusinessError, ErrorCode


async def delete_question(db, question_id: uuid.UUID, *, actor: Identity) -> dict:
    """删除题目并解除其试卷引用。

    题库中的题目由多份试卷共享；删除后题目会同时从引用它的试卷中移除，因此返回
    被解除的试卷数量，便于界面明确提示影响范围。此操作不可撤销。
    """

    if actor.role is not UserRole.admin:
        raise BusinessError(
            ErrorCode.PERMISSION_DENIED, "Administrator permission required"
        )
    question = await db.scalar(
        select(Question).where(Question.id == question_id).with_for_update()
    )
    if question is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Question not found")
    if await db.scalar(Question.has_merged_sources(question_id)):
        raise BusinessError(ErrorCode.RESOURCE_IN_USE, "题目仍被历史归并记录引用，不能删除")
    paper_ids = [
        str(paper_id)
        for paper_id in (
            await db.scalars(
                select(PaperQuestion.paper_id)
                .where(PaperQuestion.question_id == question.id)
                .order_by(PaperQuestion.paper_id)
            )
        ).all()
    ]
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
    # paper_questions.question_id 为 ondelete=RESTRICT，必须先解除引用再删除题目本体。
    await db.execute(
        delete(PaperQuestion).where(PaperQuestion.question_id == question.id)
    )
    db.add(
        AuditEvent(
            entity_type="question",
            entity_id=question.id,
            action="question.deleted",
            actor_user_id=actor.user_id,
            actor_role=actor.role.value,
            question_id=question.id,
            evidence={"detached_papers": len(paper_ids), "paper_ids": paper_ids},
        )
    )
    # 元数据 run／评估／决策随题目 CASCADE 删除（0038 迁移），指针外键为 SET NULL，
    # 因此这里不需要额外清理，也不会留下悬空引用。
    await db.delete(question)
    await db.commit()
    return {"detached_papers": len(paper_ids), "paper_ids": paper_ids}
