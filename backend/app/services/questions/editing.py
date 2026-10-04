"""共享正式题编辑事务。"""

from app.api.dependencies import Identity
from sqlalchemy import delete

from app.models import Question, QuestionEmbedding, QuestionType
from app.services.audit import append_audit_event
from app.services.metadata.application import (
    apply_legacy_metadata_write,
    assert_legacy_write_allowed,
    mark_metadata_stale,
)
from app.services.questions.figure_references import (
    replace_question_figure_references,
    validate_question_figures,
)
from app.services.questions.fingerprint import question_fingerprint
from app.utils.errors import BusinessError, ErrorCode, coerce_enum

# 会改变分析输入（快照 hash）的字段；stage/grade 不是分析输入，课程范围由用户显式选择。
STALE_TRIGGER_FIELDS = frozenset(
    {
        "question_type",
        "stem_text",
        "options_json",
        "answer_text",
        "solution_text",
        "formulas",
        "subject",
    }
)
# 旧元数据字段：PATCH 仍接受，但统一转成 legacy 记录，不再直接写兼容投影。
LEGACY_METADATA_FIELDS = ("knowledge_points", "difficulty_score", "difficulty_label")


def assert_version(question: Question, version: int) -> None:
    if question.version != version:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Question version conflict")


async def update_question(
    db,
    *,
    question: Question,
    values: dict,
    identity: Identity,
) -> tuple[Question, bool]:
    legacy_old = {
        field: getattr(question, field)
        for field in LEGACY_METADATA_FIELDS
        if field in values
    }
    assert_legacy_write_allowed(
        question,
        knowledge="knowledge_points" in values,
        difficulty=("difficulty_score" in values or "difficulty_label" in values),
    )
    legacy_values = {
        field: values.pop(field) for field in LEGACY_METADATA_FIELDS if field in values
    }
    figures_provided = "figures" in values
    if figures_provided:
        values["figures"] = await validate_question_figures(db, values["figures"])
    if "question_type" in values and values["question_type"] is not None:
        values["question_type"] = coerce_enum(
            QuestionType,
            values["question_type"],
            "question_type",
        )
    changes = {}
    for field, value in values.items():
        old_value = getattr(question, field)
        if old_value != value:
            changes[field] = {
                "old": _audit_value(old_value),
                "new": _audit_value(value),
            }
            setattr(question, field, value)
    if question.question_type is QuestionType.choice and not question.options_json:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Choice questions require options",
        )
    vector_content_changed = bool(
        changes.keys() & {"question_type", "stem_text", "options_json", "formulas"}
    )
    if vector_content_changed:
        question.content_fingerprint = question_fingerprint(
            {
                "question_type": question.question_type,
                "stem_text": question.stem_text,
                "options_json": question.options_json,
                "formulas": question.formulas,
            }
        )
        await db.execute(
            delete(QuestionEmbedding).where(
                QuestionEmbedding.question_id == question.id
            )
        )
    question.updated_by = identity.user_id
    if figures_provided:
        await replace_question_figure_references(
            db,
            question_id=question.id,
            figures=values["figures"],
        )
    if figures_provided or changes.keys() & STALE_TRIGGER_FIELDS:
        # 分析输入变化：先失效旧投影（保存 legacy 历史），再写本次的兼容字段。
        await mark_metadata_stale(
            db,
            question=question,
            reason="question_content_changed",
            actor=identity,
        )
    if legacy_values:
        legacy_changes = await apply_legacy_metadata_write(
            db,
            question=question,
            actor=identity,
            **legacy_values,
        )
        changes.update(
            {
                field: {
                    "old": _audit_value(legacy_old.get(field)),
                    "new": _audit_value(value),
                    "legacy_write": True,
                }
                for field, value in legacy_changes.items()
            }
        )
    await append_audit_event(
        db,
        entity_type="question",
        entity_id=question.id,
        action="question.updated",
        actor=identity,
        changes=changes or None,
        context={"question_id": question.id},
    )
    await db.flush()
    return question, vector_content_changed


def _audit_value(value):
    return value.value if hasattr(value, "value") else value
