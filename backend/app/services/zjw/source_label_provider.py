"""Source-label context for ZJW draft classification."""

from __future__ import annotations

from dataclasses import dataclass
import uuid

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.zjw_question_draft_link import ZjwQuestionDraftLink
from app.models.zjw_source_question import ZjwSourceQuestion


@dataclass(frozen=True)
class ZjwSourceLabelContext:
    """Safe source labels derived from ZJW metadata."""

    source_question_id: uuid.UUID
    knowledge_points: list[str]
    difficulty_hint: str | None

    @property
    def markdown(self) -> str:
        """Return safe Markdown labels consumable by source-label classification."""

        lines: list[str] = []
        if self.knowledge_points:
            lines.append(f"【知识点】{'、'.join(self.knowledge_points)}")
        if self.difficulty_hint:
            lines.append(f"【难度】{self.difficulty_hint}")
        return "\n".join(lines)


async def source_label_context_for_draft(
    db: AsyncSession,
    *,
    tenant_id: uuid.UUID,
    draft_id: uuid.UUID,
) -> ZjwSourceLabelContext | None:
    """Load safe ZJW source-label context for one draft."""

    result = await db.execute(
        select(ZjwSourceQuestion)
        .join(
            ZjwQuestionDraftLink,
            ZjwQuestionDraftLink.source_question_id == ZjwSourceQuestion.id,
        )
        .where(
            ZjwQuestionDraftLink.tenant_id == tenant_id,
            ZjwQuestionDraftLink.draft_id == draft_id,
            ZjwQuestionDraftLink.status.in_(("active", "published")),
        )
        .limit(1)
    )
    question = result.scalar_one_or_none()
    if question is None:
        return None
    return source_label_context_from_question(question)


def source_label_context_from_question(
    question: ZjwSourceQuestion,
) -> ZjwSourceLabelContext:
    """Build safe source-label context from a parsed source question."""

    return ZjwSourceLabelContext(
        source_question_id=question.id,
        knowledge_points=_string_list(question.knowledge_points_json),
        difficulty_hint=question.difficulty_hint,
    )


def safe_source_label_markdown(question: ZjwSourceQuestion) -> str:
    """Return source labels without exposing raw difficulty coefficient."""

    return source_label_context_from_question(question).markdown


def _string_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in value:
        text = str(item or "").strip()
        if not text or text in seen:
            continue
        seen.add(text)
        result.append(text)
    return result
