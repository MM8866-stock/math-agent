"""题目元数据读取视图（供 API 批次直接复用）。

只读：返回当前知识与难度的决策状态、适用性、校准状态、当前评估来源、最新任务
状态、legacy 提示与评估历史摘要。stale 时不再把旧投影当有效结果返回。
"""

from __future__ import annotations

import uuid

from sqlalchemy import select

from app.config import settings
from app.models import Question
from app.models.question_metadata import (
    DECISION_DIMENSIONS,
    MetadataTaxonomyEntry,
    QuestionMetadataAssessment,
    QuestionMetadataDecision,
    QuestionMetadataRun,
)
from app.services.metadata.application import (
    _APPLICABILITY_FIELD,
    _CURRENT_FIELD,
    _STATUS_FIELD,
)
from app.services.metadata.catalog import TAXONOMY_COURSE_SCOPES
from app.services.metadata.jobs import latest_run
from app.services.metadata.snapshot import current_snapshot_hash
from app.utils.tracing import normalize_trace_id

RUN_SUMMARY_FIELDS = (
    "id",
    "status",
    "course_scope",
    "generation",
    "created_at",
    "enqueued_at",
    "first_claimed_at",
    "deadline_at",
    "finished_at",
    "error_code",
    "stop_reason",
)


def _run_summary(run: QuestionMetadataRun | None) -> dict | None:
    if run is None:
        return None
    return {
        **{field: getattr(run, field) for field in RUN_SUMMARY_FIELDS},
        "trace_id": normalize_trace_id(run.trace_id),
    }


def difficulty_scheme(assessment: QuestionMetadataAssessment) -> str | None:
    result = assessment.difficulty_result
    return result.get("scheme") if isinstance(result, dict) else None


def _assessment_summary(assessment: QuestionMetadataAssessment | None) -> dict | None:
    if assessment is None:
        return None
    return {
        "id": assessment.id,
        "source": assessment.source,
        "created_at": assessment.created_at,
        "question_version": assessment.question_version,
        "input_hash": assessment.input_hash,
        "calibration_status": assessment.calibration_status,
        "legacy": assessment.source == "legacy",
        "run_id": assessment.run_id,
        "parent_assessment_id": assessment.parent_assessment_id,
        "difficulty_total_score": assessment.difficulty_total_score,
        "difficulty_final_score": assessment.difficulty_final_score,
        "difficulty_label": assessment.difficulty_label,
        "difficulty_scheme": difficulty_scheme(assessment),
        "issues": assessment.issues,
    }


def list_field(result: object, key: str):
    """legacy 结果可能是自由 JSON（数组或字符串），只在结构匹配时取字段。"""

    if not isinstance(result, dict):
        return None
    value = result.get(key)
    return value if isinstance(value, list) else None


async def assessment_topics(db, assessment: QuestionMetadataAssessment | None) -> tuple[list | None, list | None]:
    """只用该评估绑定的目录补齐展示名，不修改持久化的模型证据。"""

    if assessment is None:
        return None, None
    entries = list_field(assessment.knowledge_result, "entries")
    methods = list_field(assessment.evidence, "methods")
    if assessment.taxonomy_version_id is None:
        return entries, methods
    ids = {
        item["stable_id"]
        for group in (entries, methods)
        for item in group or []
        if isinstance(item, dict) and isinstance(item.get("stable_id"), str) and not item.get("name")
    }
    if not ids:
        return entries, methods
    rows = await db.execute(
        select(MetadataTaxonomyEntry.stable_id, MetadataTaxonomyEntry.name).where(
            MetadataTaxonomyEntry.taxonomy_version_id == assessment.taxonomy_version_id,
            MetadataTaxonomyEntry.stable_id.in_(ids),
        )
    )
    names = dict(rows.all())

    def named(items: list | None) -> list | None:
        if items is None:
            return None
        result = []
        for item in items:
            if isinstance(item, dict) and not item.get("name"):
                key = item.get("stable_id")
                if isinstance(key, str) and key in names:
                    item = {**item, "name": names[key]}
            result.append(item)
        return result

    return named(entries), named(methods)


def _decision_summary(decision: QuestionMetadataDecision | None) -> dict | None:
    if decision is None:
        return None
    return {
        "id": decision.id,
        "dimension": decision.dimension,
        "action": decision.action,
        "assessment_id": decision.assessment_id,
        "operator_id": decision.operator_id,
        "reason": decision.reason,
        "question_version": decision.question_version,
        "created_at": decision.created_at,
    }


async def latest_assessment(db, question_id: uuid.UUID, dimension: str | None = None):
    statement = select(QuestionMetadataAssessment).where(
        QuestionMetadataAssessment.question_id == question_id
    )
    if dimension == "knowledge":
        statement = statement.where(
            QuestionMetadataAssessment.knowledge_result.is_not(None)
        )
    elif dimension == "difficulty":
        statement = statement.where(
            QuestionMetadataAssessment.difficulty_result.is_not(None)
        )
    return await db.scalar(
        statement.order_by(QuestionMetadataAssessment.created_at.desc()).limit(1)
    )


async def latest_decision(db, question_id: uuid.UUID, dimension: str):
    return await db.scalar(
        select(QuestionMetadataDecision)
        .where(
            QuestionMetadataDecision.question_id == question_id,
            QuestionMetadataDecision.dimension == dimension,
        )
        .order_by(
            QuestionMetadataDecision.created_at.desc(),
            QuestionMetadataDecision.id.desc(),
        )
        .limit(1)
    )


async def question_metadata_view(db, question_id: uuid.UUID) -> dict | None:
    """题目元数据视图；题目不存在时返回 None。"""

    question = await db.get(Question, question_id)
    if question is None:
        return None
    run = await latest_run(db, question_id)
    # 存量人工结论可能过期，最新生成的建议仍可单独复核。
    generated = bool(run and run.config_snapshot.get("processing_run_id"))
    has_stale = any(getattr(question, field) == "stale" for field in _APPLICABILITY_FIELD.values())
    snapshot_hash = None
    if has_stale and run and run.status == "succeeded":
        snapshot_hash = await current_snapshot_hash(db, question, course_scope=run.course_scope)
    dimensions: dict[str, dict] = {}
    scope_fields = {}
    for dimension in DECISION_DIMENSIONS:
        pointer = getattr(question, _CURRENT_FIELD[dimension])
        current = (
            await db.get(QuestionMetadataAssessment, pointer)
            if pointer is not None
            else None
        )
        latest = await latest_assessment(db, question_id, dimension)
        decision = await latest_decision(db, question_id, dimension)
        applicability = getattr(question, _APPLICABILITY_FIELD[dimension])
        # 存量投影没有可比哈希；独立建议仍需按自身输入判断是否过期。
        suggestion_stale = False
        if (
            run and latest and latest.source == "model" and latest.input_hash
            and (current is None or not current.input_hash)
        ):
            if snapshot_hash is None:
                snapshot_hash = await current_snapshot_hash(db, question, course_scope=run.course_scope)
            suggestion_stale = latest.input_hash != snapshot_hash
        entry = {
            "review_status": getattr(question, _STATUS_FIELD[dimension]),
            "applicability": applicability,
            "current_assessment": _assessment_summary(current),
            "current_source": current.source if current is not None else None,
            "legacy": bool(current is not None and current.source == "legacy"),
            "calibration_status": (
                current.calibration_status if current is not None else None
            ),
            "stale": applicability == "stale" or suggestion_stale,
            "fresh_suggestion": bool(
                run and run.status == "succeeded" and latest and latest.run_id == run.id
                and latest.input_hash == run.input_hash == snapshot_hash
            ),
            "auto_filled": bool(
                run and current and current.source == "model"
                and current.run_id == run.id
                and getattr(question, _STATUS_FIELD[dimension]) in ("suggested", "needs_review")
                and applicability == "current"
                and (question.knowledge_points if dimension == "knowledge" else question.difficulty_score is not None or question.difficulty_label is not None)
            ),
            "latest_suggestion": _assessment_summary(latest),
            "latest_decision": _decision_summary(decision),
        }
        if (run and run.status == "succeeded" and latest and latest.run_id == run.id
                and (not entry["stale"] or entry["fresh_suggestion"]) and isinstance(latest.evidence, dict)):
            courses = latest.evidence.get("courses")
            if isinstance(courses, dict) and "assessment_scope" in courses:
                scope = courses["assessment_scope"]
                scope_fields["generated_course_scope"] = scope if scope in TAXONOMY_COURSE_SCOPES else None
        if dimension == "knowledge":
            # 最新运行可能已变更；当前方法始终与当前知识点评估来自同一条记录。
            entry["entries"], entry["methods"] = await assessment_topics(db, current)
        else:
            computed = current.computed_result if current is not None else None
            computed_difficulty = (
                computed.get("difficulty") if isinstance(computed, dict) else None
            )
            entry["difficulty"] = (
                {
                    "scheme": difficulty_scheme(current),
                    "dimensions": list_field(current.difficulty_result, "dimensions"),
                    "total_score": current.difficulty_total_score,
                    "final_score": current.difficulty_final_score,
                    "label": current.difficulty_label,
                    "uncertain_dimensions": (
                        computed_difficulty.get("uncertain_dimensions")
                        if isinstance(computed_difficulty, dict)
                        else None
                    ),
                }
                if current is not None
                else None
            )
        dimensions[dimension] = entry

    projection: dict = {}
    if dimensions["knowledge"]["applicability"] != "stale":
        projection["knowledge_points"] = question.knowledge_points
    if dimensions["difficulty"]["applicability"] != "stale":
        projection["difficulty_score"] = question.difficulty_score
        projection["difficulty_label"] = question.difficulty_label
        projection["difficulty_rubric_id"] = question.difficulty_rubric_id
    return {
        "question_id": question.id,
        "version": question.version,
        "analysis_enabled": settings.METADATA_ANALYSIS_ENABLED,
        "subject": question.subject,
        "stage": question.stage,
        "grade": question.grade,
        "has_metadata": bool(
            question.knowledge_points
            or question.difficulty_score is not None
            or question.difficulty_label is not None
            or dimensions["knowledge"]["current_assessment"] is not None
            or dimensions["difficulty"]["current_assessment"] is not None
        ),
        "legacy": dimensions["knowledge"]["legacy"]
        or dimensions["difficulty"]["legacy"],
        "dimensions": dimensions,
        "projection": projection,
        "latest_run": _run_summary(run),
        "generated_with_solution": generated,
        **scope_fields,
    }


async def assessment_history(
    db, question_id: uuid.UUID, *, dimension: str | None = None, limit: int = 20
) -> list[dict]:
    """评估历史摘要（按时间倒序，含 legacy 记录）。"""

    statement = select(QuestionMetadataAssessment).where(
        QuestionMetadataAssessment.question_id == question_id
    )
    if dimension == "knowledge":
        statement = statement.where(
            QuestionMetadataAssessment.knowledge_result.is_not(None)
        )
    elif dimension == "difficulty":
        statement = statement.where(
            QuestionMetadataAssessment.difficulty_result.is_not(None)
        )
    assessments = (
        await db.scalars(
            statement.order_by(QuestionMetadataAssessment.created_at.desc()).limit(limit)
        )
    ).all()
    return [_assessment_summary(assessment) for assessment in assessments]


async def decision_history(
    db, question_id: uuid.UUID, *, limit: int = 20
) -> list[dict]:
    decisions = (
        await db.scalars(
            select(QuestionMetadataDecision)
            .where(QuestionMetadataDecision.question_id == question_id)
            .order_by(
                QuestionMetadataDecision.created_at.desc(),
                QuestionMetadataDecision.id.desc(),
            )
            .limit(limit)
        )
    ).all()
    return [_decision_summary(decision) for decision in decisions]
