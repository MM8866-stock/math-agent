"""共享正式题编辑事务。"""

from app.api.dependencies import Identity
from sqlalchemy import delete, select

from app.models import PaperQuestion, Question, QuestionCandidate, QuestionEmbedding, QuestionType
from app.models.question import ENGLISH_WRITTEN_KINDS
from app.services.audit import append_audit_event
from app.services.subjects import (
    HIGH_SCHOOL_STAGE,
    SHANGHAI_HIGH_SCHOOL_GRADES,
    is_english_subject,
    is_shanghai_rollout_subject,
    normalize_subject_code,
    same_subject,
    shanghai_rollout_label,
    shanghai_rollout_subject_code,
)
from app.services.metadata.application import (
    apply_legacy_metadata_write,
    assert_legacy_write_allowed,
    mark_metadata_stale,
)
from app.services.questions.content_provenance import mark_human_content_provenance
from app.services.questions.figure_references import (
    replace_question_figure_references,
    validate_question_figures,
)
from app.services.questions.fingerprint import question_fingerprint
from app.utils.errors import BusinessError, ErrorCode, coerce_enum
from app.utils.tracing import get_trace_id, new_trace_id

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
ENGLISH_VOCABULARY_TRIGGER_FIELDS = frozenset(
    {
        "stem_text",
        "options_json",
        "subject",
        "english_question_kind",
    }
)


def assert_version(question: Question, version: int) -> None:
    """校验正式题版本号，不一致时抛版本冲突。"""
    if question.version != version:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Question version conflict")


async def update_question(
    db,
    *,
    question: Question,
    values: dict,
    identity: Identity,
) -> tuple[Question, bool]:
    """更新正式题字段（含配图校验）并记录审计，同时返回向量是否需要刷新。"""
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
    if "subject" in values:
        if values["subject"] is None or not str(values["subject"]).strip():
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "subject must not be blank")
        normalized_subject = normalize_subject_code(values["subject"])
        rollout_code = shanghai_rollout_subject_code(normalized_subject)
        if rollout_code is not None:
            values["subject"] = rollout_code
        if not same_subject(question.subject, values["subject"]):
            has_paper_link = (
                await db.scalar(
                    select(PaperQuestion.id)
                    .where(PaperQuestion.question_id == question.id)
                    .limit(1)
                )
                is not None
            )
            has_merged_aliases = (
                await db.scalar(Question.has_merged_sources(question.id)) is not None
            )
            has_duplicate_candidates = (
                await db.scalar(
                    select(QuestionCandidate.id)
                    .where(QuestionCandidate.duplicate_of_question_id == question.id)
                    .limit(1)
                )
                is not None
            )
            if has_paper_link or has_merged_aliases or has_duplicate_candidates:
                raise BusinessError(
                    ErrorCode.VERSION_CONFLICT,
                    "已关联来源试卷或共享引用的题目不能单边修改学科",
                )
    effective_subject = values.get("subject", question.subject)
    if "english_question_kind" in values and values["english_question_kind"] is not None:
        if not is_english_subject(effective_subject):
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR,
                "非英语题目不能设置英语笔试题型",
            )
        if values["english_question_kind"] not in ENGLISH_WRITTEN_KINDS:
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR,
                "不支持的英语笔试题型",
            )
    elif not is_english_subject(effective_subject) and question.english_question_kind is not None:
        values.setdefault("english_question_kind", None)
    if is_shanghai_rollout_subject(effective_subject):
        label = shanghai_rollout_label(effective_subject)
        if "grade" in values and values["grade"] is not None:
            cleaned_grade = str(values["grade"]).strip()
            if cleaned_grade not in SHANGHAI_HIGH_SCHOOL_GRADES:
                raise BusinessError(
                    ErrorCode.VALIDATION_ERROR,
                    f"{label}题目年级必须为高一、高二或高三",
                )
            values["grade"] = cleaned_grade
        if "stage" in values and values["stage"] is not None:
            cleaned_stage = str(values["stage"]).strip()
            if cleaned_stage not in {"high_school", "高中"} and cleaned_stage.casefold() != "high_school":
                raise BusinessError(
                    ErrorCode.VALIDATION_ERROR,
                    f"{label}题目学段必须为 high_school",
                )
            values["stage"] = HIGH_SCHOOL_STAGE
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
    if figures_provided or "options_json" in values:
        # 图像选项身份：配图标签必须指向实际存在的选项；空文本选项缺绑定时
        # 保持 fail-closed，普通纯文字/旧数据编辑不受影响。
        from app.services.questions.option_figures import (
            assert_option_labels_referenced,
            require_option_figure_binding,
        )

        assert_option_labels_referenced(question.options_json, question.figures)
        require_option_figure_binding(question.options_json, question.figures)
    # 先写 updated_by，再触发失效旧向量的 DELETE：SQLAlchemy 的 autoflush 会把当时的
    # 全部脏列放进同一条 UPDATE，一次编辑只让 version_id_col 递增一次；若把
    # updated_by 留到 DELETE 之后，第二次 flush 会再递增一个版本。
    question.updated_by = identity.user_id
    mark_human_content_provenance(question, changes)
    vector_content_changed = bool(
        changes.keys() & {"question_type", "stem_text", "options_json", "formulas"}
    )
    if vector_content_changed:
        # 与内容和向量失效一起提交；放在 DELETE 的 autoflush 前，避免额外递增版本。
        question.embedding_trace_id = get_trace_id() or new_trace_id()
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
    if figures_provided:
        await replace_question_figure_references(
            db,
            question_id=question.id,
            figures=values["figures"],
        )
    if figures_provided or changes.keys() & STALE_TRIGGER_FIELDS:
        from app.services.question_processing.jobs import invalidate
        await invalidate(db, question.id)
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
    if changes.keys() & ENGLISH_VOCABULARY_TRIGGER_FIELDS and (
        is_english_subject(question.subject)
        or is_english_subject((changes.get("subject") or {}).get("old"))
    ):
        from app.services.questions.english_vocabulary_store import (
            queue_english_vocabulary_refresh_on_commit,
        )

        queue_english_vocabulary_refresh_on_commit(
            db,
            question.id,
            trace_id=question.embedding_trace_id,
        )
    return question, vector_content_changed


def _audit_value(value):
    return value.value if hasattr(value, "value") else value
