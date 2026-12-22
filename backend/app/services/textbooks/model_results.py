"""Persist a structured classifier result without a second human-approval step."""

import re
import unicodedata

from sqlalchemy import select

from app.models import Question, QuestionQuality
from app.schemas.textbook import LinkInput, TextbookDecision, TextbookModelResult
from app.services.textbooks.decisions import apply_decision
from app.utils.errors import BusinessError, ErrorCode


def _normal(value: str) -> str:
    return re.sub(r"\s+", " ", unicodedata.normalize("NFC", value)).strip()


def _texts(value):
    if isinstance(value, str):
        yield _normal(value)
    elif isinstance(value, dict):
        for item in value.values():
            yield from _texts(item)
    elif isinstance(value, list):
        for item in value:
            yield from _texts(item)


async def apply_model_result(db, question_id, result: TextbookModelResult):
    question = await db.scalar(select(Question).where(Question.id == question_id).with_for_update())
    if question is None or question.subject != "math" or question.quality_status != QuestionQuality.active:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "未找到可关联教材的正式数学题")
    if question.version != result.version:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "题面已变化，迟到结果不会替换已有教材关联")
    if result.outcome != "linked":
        return {"outcome": result.outcome, "applied": False}
    fields = {field: tuple(_texts(getattr(question, field))) for field in
              ("stem_text", "options_json", "answer_text", "solution_text")}
    for link in result.links:
        if not any(_normal(link.evidence) in text for text in fields[link.evidence_field]):
            raise BusinessError(ErrorCode.TEXTBOOK_ASSOCIATION_INVALID, "模型的证据必须引用指定题目字段的原文")
    view = await apply_decision(
        db, question_id, TextbookDecision(
            version=result.version, revision=result.revision, catalog_version=result.catalog_version,
            action="replace", links=[
                LinkInput(**link.model_dump(exclude={"evidence_field"})) for link in result.links
            ],
        ), None, trusted_ai=True, locked_question=question,
    )
    return {"outcome": "linked", "applied": True, "textbook": view}
