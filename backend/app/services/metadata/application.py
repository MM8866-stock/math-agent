"""元数据分析结果的保存、人工决策与失效处理。

边界（计划 §3.3、§4.3）：
- 模型评估保留独立来源。有效结果在同一事务更新当前指针和投影，保留人工决定与来源不明的存量数据。
- 人工决策锁定题目行，依次比较 question.version、评估 input_hash 与当前快照 hash、
  适用性，然后在同一事务内写决策、指针、投影与审计事件；题目版本由乐观锁递增。
- 内容变化时把受影响维度标为 stale 并清空当前投影，历史评估与决策全部保留；legacy
  投影在首次失效前会先落一条 legacy 记录，避免丢历史。
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm.exc import StaleDataError

from app.models import (
    DifficultyDimension,
    DifficultyGradeMapping,
    DifficultyRubric,
    Question,
)
from app.models.question_metadata import (
    DECISION_ACTIONS,
    DECISION_DIMENSIONS,
    MetadataTaxonomyEntry,
    MetadataTaxonomyVersion,
    QuestionMetadataAssessment,
    QuestionMetadataDecision,
    QuestionMetadataRun,
)
from app.services.audit import append_audit_event
from app.services.metadata.catalog import (
    LEVEL_ORDER,
    RubricDimension,
    RubricSeed,
)
from app.services.metadata.matrix import MATRIX_SCHEME
from app.services.metadata.scoring import (
    ScoreSummary,
    serialize_difficulty,
    summarize_scores,
)
from app.services.metadata.schemas import EVIDENCE_TYPES, allowed_evidence_refs
from app.services.metadata.snapshot import (
    current_snapshot_hash,
    preferred_rubric_query,
    figure_snapshot_entries,
    metadata_error,
    resolve_course_scope,
)
from app.utils.errors import ErrorCode

KNOWLEDGE_PROJECTION_SCHEMA_VERSION = 1
KNOWLEDGE_ROLES = ("core", "tool", "auxiliary")
UNSET = object()

_CURRENT_FIELD = {
    "knowledge": "current_knowledge_assessment_id",
    "difficulty": "current_difficulty_assessment_id",
}


def assert_legacy_write_allowed(
    question: Question, *, knowledge: bool, difficulty: bool
) -> None:
    """旧字段写入前先检查：已人工确认的维度必须改走决策接口。

    在修改题目内容之前调用，避免请求被拒时留下部分写入。
    """

    for dimension, provided in (
        ("knowledge", knowledge),
        ("difficulty", difficulty),
    ):
        if not provided:
            continue
        if getattr(question, _STATUS_FIELD[dimension]) == "confirmed":
            raise metadata_error(
                ErrorCode.METADATA_LEGACY_WRITE_REJECTED,
                "该维度已有确认结果，请使用元数据决策接口修改",
                dimension=dimension,
            )
_STATUS_FIELD = {
    "knowledge": "knowledge_review_status",
    "difficulty": "difficulty_review_status",
}
_APPLICABILITY_FIELD = {
    "knowledge": "knowledge_applicability",
    "difficulty": "difficulty_applicability",
}


@dataclass(frozen=True)
class SavedAssessment:
    assessment: QuestionMetadataAssessment
    review_status: str
    adopted: bool
    stale: bool
    scope_superseded: bool = False


@dataclass(frozen=True)
class DecisionResult:
    question: Question
    decision: QuestionMetadataDecision
    assessment: QuestionMetadataAssessment | None
    review_status: str


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _dimension_field(mapping: dict[str, str], dimension: str) -> str:
    if dimension not in DECISION_DIMENSIONS:
        raise metadata_error(
            ErrorCode.VALIDATION_ERROR, "维度不合法", allowed=list(DECISION_DIMENSIONS)
        )
    return mapping[dimension]


def _projection_present(question: Question, dimension: str) -> bool:
    if dimension == "knowledge":
        return bool(question.knowledge_points)
    return (
        question.difficulty_score is not None
        or question.difficulty_label is not None
        or question.difficulty_rubric_id is not None
    )


def _clear_projection(question: Question, dimension: str) -> None:
    if dimension == "knowledge":
        question.knowledge_points = None
    else:
        question.difficulty_score = None
        question.difficulty_label = None
        question.difficulty_rubric_id = None


async def _lock_question(db, question_id: uuid.UUID) -> Question:
    question = await db.get(
        Question, question_id, with_for_update=True, populate_existing=True
    )
    if question is None:
        raise metadata_error(ErrorCode.RESOURCE_NOT_FOUND, "题目不存在")
    return question


async def _current_assessment(db, question: Question, dimension: str):
    pointer = getattr(question, _CURRENT_FIELD[dimension])
    if pointer is None:
        return None
    return await db.get(QuestionMetadataAssessment, pointer)


def _require_dimension_content(assessment: QuestionMetadataAssessment, dimension: str) -> None:
    if dimension == "knowledge":
        result = assessment.knowledge_result
        if not isinstance(result, dict) or not result.get("entries"):
            raise metadata_error(ErrorCode.VALIDATION_ERROR, "该评估没有可确认的知识结果")
        return
    if (
        assessment.difficulty_result is None
        and assessment.difficulty_final_score is None
        and assessment.difficulty_total_score is None
    ):
        raise metadata_error(ErrorCode.VALIDATION_ERROR, "该评估没有可确认的难度结果")


def _normalize_evidence_item(raw: object, allowed_refs: set[str], *, stable_id: str) -> dict:
    """人工替换的知识证据必须是可解析的 {type, ref}；不合法直接拒绝。"""

    if not isinstance(raw, dict):
        raise metadata_error(
            ErrorCode.METADATA_CATALOG_INVALID, "证据必须是对象", stable_id=stable_id
        )
    unknown = sorted(set(raw) - {"type", "ref"})
    if unknown:
        raise metadata_error(
            ErrorCode.METADATA_CATALOG_INVALID,
            "证据结构不合法",
            stable_id=stable_id,
            unknown=unknown,
        )
    evidence_type = raw.get("type") or "source"
    if evidence_type not in EVIDENCE_TYPES:
        raise metadata_error(
            ErrorCode.METADATA_CATALOG_INVALID,
            "证据类型不合法",
            stable_id=stable_id,
            allowed=list(EVIDENCE_TYPES),
        )
    ref = raw.get("ref")
    if not isinstance(ref, str) or ref not in allowed_refs:
        raise metadata_error(
            ErrorCode.METADATA_CATALOG_INVALID,
            "证据引用无法解析",
            stable_id=stable_id,
            ref=ref,
            allowed=sorted(allowed_refs),
        )
    return {"type": evidence_type, "ref": ref}


def _check_difficulty_evidence(difficulty_levels: object, allowed_refs: set[str]) -> None:
    """人工替换难度的证据类型与引用同样必须可解析（结构错误由计分器给出）。"""

    if not isinstance(difficulty_levels, dict):
        return
    for key, entry in difficulty_levels.items():
        if not isinstance(entry, dict):
            continue
        evidence_type = entry.get("evidence_type")
        if evidence_type is not None and evidence_type not in EVIDENCE_TYPES:
            raise metadata_error(
                ErrorCode.METADATA_CATALOG_INVALID,
                "evidence_type 不合法",
                dimension=key,
                allowed=list(EVIDENCE_TYPES),
            )
        evidence_ref = entry.get("evidence_ref")
        if evidence_ref is None:
            continue
        if not isinstance(evidence_ref, str) or evidence_ref not in allowed_refs:
            raise metadata_error(
                ErrorCode.METADATA_CATALOG_INVALID,
                "难度证据引用无法解析",
                dimension=key,
                ref=evidence_ref,
            )


async def _allowed_manual_evidence_refs(db, *, question: Question, parent_assessment) -> set[str]:
    """人工替换可引用的证据集合：当前题目快照的附图位置 + 合法父评估的步骤 ID。"""

    figures = await figure_snapshot_entries(db, question.id)
    step_ids: list[str] = []
    if parent_assessment is not None and isinstance(parent_assessment.evidence, dict):
        steps = parent_assessment.evidence.get("steps")
        if isinstance(steps, list):
            for step in steps:
                step_id = step.get("id") if isinstance(step, dict) else None
                if isinstance(step_id, str) and step_id.strip():
                    step_ids.append(step_id.strip())
    return allowed_evidence_refs(step_ids, [entry["position"] for entry in figures])


async def _knowledge_projection(db, assessment: QuestionMetadataAssessment) -> dict | None:
    result = assessment.knowledge_result
    if not isinstance(result, dict):
        return None
    version_key = None
    if assessment.taxonomy_version_id is not None:
        version = await db.get(MetadataTaxonomyVersion, assessment.taxonomy_version_id)
        version_key = version.version_key if version is not None else None
    entries: list[dict] = []
    for raw in result.get("entries") or []:
        if not isinstance(raw, dict) or not raw.get("stable_id"):
            continue
        entries.append(
            {
                "stable_id": raw.get("stable_id"),
                "category": raw.get("category"),
                "role": raw.get("role"),
                "sub_question": raw.get("sub_question"),
                "evidence": raw.get("evidence") or [],
                "confidence": raw.get("confidence"),
            }
        )
    return {
        "schema_version": KNOWLEDGE_PROJECTION_SCHEMA_VERSION,
        "taxonomy_version": version_key
        or (
            str(assessment.taxonomy_version_id)
            if assessment.taxonomy_version_id is not None
            else None
        ),
        "assessment_id": str(assessment.id),
        "source": assessment.source,
        "entries": entries,
    }


def _protected_metadata(question: Question, dimension: str, current: QuestionMetadataAssessment | None) -> bool:
    if getattr(question, _STATUS_FIELD[dimension]) in ("confirmed", "skipped"):
        return True
    if current is None:
        return getattr(question, _CURRENT_FIELD[dimension]) is not None or _projection_present(question, dimension)
    return current.question_id != question.id or current.source != "model"


async def _apply_model_result(
    db,
    question: Question,
    assessment: QuestionMetadataAssessment,
    *,
    dimension: str,
    review_status: str,
    stale: bool,
) -> bool:
    """仅更新本题可由模型管理的维度，内部状态保留模型异议，不能冒充人工确认。"""

    status_field = _dimension_field(_STATUS_FIELD, dimension)
    current = await _current_assessment(db, question, dimension)
    if _protected_metadata(question, dimension, current):
        return False
    if stale:
        # 迟到的旧结果不能使已有新结果失效。题目修改时另由 mark_metadata_stale 处理。
        if current is None:
            setattr(question, _APPLICABILITY_FIELD[dimension], "stale")
        return False
    # 相同输入重新分析时，未识别出知识点或难度待定的维度仅留在历史里，不清空原有有效值。
    keep_current = (
        current is not None and current.input_hash == assessment.input_hash
        and getattr(question, _APPLICABILITY_FIELD[dimension]) == "current"
    )
    if dimension == "knowledge":
        entries = (assessment.knowledge_result or {}).get("entries")
        if not entries and keep_current and (current.knowledge_result or {}).get("entries"):
            return False
        question.knowledge_points = await _knowledge_projection(db, assessment) if entries else None
    else:
        if (keep_current and assessment.difficulty_label is None and assessment.difficulty_final_score is None
                and (current.difficulty_label is not None or current.difficulty_final_score is not None)):
            return False
        matrix = (assessment.difficulty_result or {}).get("scheme") == MATRIX_SCHEME
        question.difficulty_score = assessment.difficulty_final_score
        question.difficulty_label = (
            assessment.difficulty_label if matrix or assessment.calibration_status == "calibrated" else None
        )
        question.difficulty_rubric_id = assessment.rubric_version_id
    setattr(question, _CURRENT_FIELD[dimension], assessment.id)
    setattr(question, status_field, review_status)
    setattr(question, _APPLICABILITY_FIELD[dimension], "current")
    return True


async def save_model_assessment(
    db,
    *,
    run,
    generation: int | None = None,
    knowledge_result: dict | None = None,
    difficulty_levels: dict | None = None,
    rubric: RubricSeed | None = None,
    rubric_version_id: uuid.UUID | None = None,
    taxonomy_version_id: uuid.UUID | None = None,
    calibration_status: str | None = None,
    grade_mapping: list[dict] | None = None,
    grade_mapping_version: str | None = None,
    evidence: dict | None = None,
    issues: list | None = None,
    review_result: dict | None = None,
    model_snapshot: dict | None = None,
    needs_review: bool = False,
    actor=None,
) -> SavedAssessment:
    """保存一次模型分析结果（只可能是 suggested／needs_review）。"""

    execution_generation = run.generation if generation is None else generation
    question = await db.scalar(
        select(Question).where(Question.id == run.question_id)
        .with_for_update().execution_options(populate_existing=True)
    )
    if question is None:
        raise metadata_error(ErrorCode.RESOURCE_NOT_FOUND, "题目已删除，任务终止")
    locked_run = await db.get(
        QuestionMetadataRun, run.id, with_for_update=True, populate_existing=True
    )
    if locked_run is None:
        raise metadata_error(ErrorCode.RESOURCE_NOT_FOUND, "元数据任务不存在")
    execution_stale = (
        locked_run.generation != execution_generation or locked_run.status != "running"
    )
    scope = run.course_scope
    summary: ScoreSummary | None = None
    if difficulty_levels is not None:
        if rubric is None:
            raise metadata_error(ErrorCode.METADATA_CATALOG_UNAVAILABLE, "缺少难度规则版本")
        summary = summarize_scores(
            rubric,
            difficulty_levels,
            grade_mapping=grade_mapping,
            grade_mapping_version=grade_mapping_version,
        )
    stale = await current_snapshot_hash(
        db, question, course_scope=scope
    ) != run.input_hash
    # 课程范围已被更新的 run 取代：旧范围的在途结果只记历史，不得改写当前指针与适用性。
    effective_scope = await resolve_course_scope(db, question.id)
    scope_superseded = effective_scope is not None and effective_scope != scope
    computed: dict = {
        "course_scope": scope, "stale_at_save": stale,
        "scope_superseded": scope_superseded,
        "execution_generation": execution_generation, "execution_stale": execution_stale,
    }
    if summary is not None:
        computed["difficulty"] = {
            **serialize_difficulty(summary),
            "calibration_status": summary.calibration_status,
            "grade_mapping_version": summary.grade_mapping_version,
            "uncertain_dimensions": list(summary.uncertain_dimensions),
        }
    if needs_review:
        computed["needs_review"] = True
    assessment = QuestionMetadataAssessment(
        question_id=question.id,
        run_id=run.id,
        source="model",
        question_version=run.question_version,
        input_hash=run.input_hash,
        knowledge_result=knowledge_result,
        difficulty_result=(
            serialize_difficulty(summary)
            if summary is not None
            else None
        ),
        difficulty_total_score=(summary.total_score if summary is not None else None),
        difficulty_final_score=(summary.rounded_total if summary is not None else None),
        difficulty_label=(summary.label if summary is not None else None),
        computed_result=computed,
        evidence=evidence,
        issues=issues,
        review_result=review_result,
        model_snapshot=model_snapshot,
        taxonomy_version_id=taxonomy_version_id,
        rubric_version_id=rubric_version_id,
        calibration_status=(
            calibration_status
            if calibration_status is not None
            else (summary.calibration_status if summary is not None else None)
        ),
        created_by=getattr(actor, "user_id", None),
    )
    db.add(assessment)
    await db.flush()

    review_status = "needs_review" if needs_review else "suggested"
    adopted = False
    # 读取第二个维度的旧评估时避免自动刷出半套投影，题目只递增一次版本。
    with db.no_autoflush:
        for dimension, present in (
            ("knowledge", knowledge_result is not None),
            ("difficulty", difficulty_levels is not None),
        ):
            if not present or execution_stale or scope_superseded:
                continue
            if run.config_snapshot.get("import_origin") and getattr(question, _CURRENT_FIELD[dimension]):
                # 随导入自动发起的任务仅补新题，不能替代此后用户主动生成的分析。
                continue
            if await _apply_model_result(
                db, question, assessment, dimension=dimension, review_status=review_status, stale=stale,
            ):
                adopted = True
    await db.flush()
    return SavedAssessment(
        assessment=assessment,
        review_status=review_status,
        adopted=adopted,
        stale=stale,
        scope_superseded=scope_superseded,
    )


async def _validate_knowledge_entries(
    db, entries: object, *, allowed_refs: set[str]
) -> tuple[dict, uuid.UUID]:
    """替换知识点：标准 ID 必须存在于已发布目录、类别合法且证据可解析。"""

    if not isinstance(entries, list) or not entries:
        raise metadata_error(ErrorCode.VALIDATION_ERROR, "替换知识点需要条目列表")
    version = await db.scalar(
        select(MetadataTaxonomyVersion)
        .where(MetadataTaxonomyVersion.status == "published")
        .order_by(
            MetadataTaxonomyVersion.published_at.desc().nullslast(),
            MetadataTaxonomyVersion.created_at.desc(),
        )
        .limit(1)
    )
    if version is None:
        raise metadata_error(ErrorCode.METADATA_CATALOG_UNAVAILABLE, "没有已发布的目录版本")
    rows = {
        row.stable_id: row
        for row in (
            await db.scalars(
                select(MetadataTaxonomyEntry).where(
                    MetadataTaxonomyEntry.taxonomy_version_id == version.id
                )
            )
        ).all()
    }
    normalized: list[dict] = []
    for raw in entries:
        if not isinstance(raw, dict):
            raise metadata_error(ErrorCode.METADATA_CATALOG_INVALID, "知识条目必须是对象")
        stable_id = raw.get("stable_id")
        row = rows.get(stable_id) if isinstance(stable_id, str) else None
        if row is None:
            raise metadata_error(
                ErrorCode.METADATA_CATALOG_INVALID, "标准 ID 不在已发布目录中", stable_id=stable_id
            )
        category = raw.get("category")
        if category is not None and category != row.category:
            raise metadata_error(
                ErrorCode.METADATA_CATALOG_INVALID,
                "类别与目录中的类别不一致",
                stable_id=stable_id,
                allowed=row.category,
            )
        role = raw.get("role")
        if role not in KNOWLEDGE_ROLES:
            raise metadata_error(
                ErrorCode.METADATA_CATALOG_INVALID,
                "知识点角色不合法",
                stable_id=stable_id,
                allowed=list(KNOWLEDGE_ROLES),
            )
        evidence = raw.get("evidence") or []
        if not isinstance(evidence, list):
            raise metadata_error(
                ErrorCode.METADATA_CATALOG_INVALID, "证据必须是列表", stable_id=stable_id
            )
        normalized_evidence = [
            _normalize_evidence_item(item, allowed_refs, stable_id=str(stable_id))
            for item in evidence
        ]
        normalized.append(
            {
                "stable_id": stable_id,
                "category": row.category,
                "role": role,
                "sub_question": raw.get("sub_question"),
                "evidence": normalized_evidence,
                "confidence": raw.get("confidence"),
            }
        )
    if not any(entry["role"] == "core" for entry in normalized):
        raise metadata_error(ErrorCode.METADATA_CATALOG_INVALID, "至少需要一个 core 知识点")
    return {"entries": normalized}, version.id


async def _resolve_rubric(db, *, question: Question, parent_assessment, frozen: dict | None = None):
    """重试和人工修订沿用原版本。新分析优先使用已发布的三维规则。"""

    if frozen is not None:
        rubric = await db.scalar(select(DifficultyRubric).where(
            DifficultyRubric.version_key == frozen.get("version_key"),
            DifficultyRubric.is_published.is_(True), DifficultyRubric.subject == "math",
        ))
        if not rubric or not rubric.version_key or rubric.content_hash != frozen.get("content_hash"):
            raise metadata_error(ErrorCode.METADATA_CATALOG_UNAVAILABLE, "原难度规则已失效")
    elif parent_assessment is not None and parent_assessment.rubric_version_id is not None:
        rubric = await db.get(DifficultyRubric, parent_assessment.rubric_version_id)
    else:
        rubric = await db.scalar(preferred_rubric_query(question))
    if rubric is None:
        raise metadata_error(ErrorCode.METADATA_CATALOG_UNAVAILABLE, "没有可用的难度规则版本")
    dimensions = (
        await db.scalars(
            select(DifficultyDimension)
            .where(DifficultyDimension.rubric_id == rubric.id)
            .order_by(DifficultyDimension.sort_order)
        )
    ).all()
    if not dimensions:
        raise metadata_error(
            ErrorCode.METADATA_CATALOG_UNAVAILABLE, "难度规则缺少维度", rubric_id=str(rubric.id)
        )
    view = RubricSeed(
        version_key=rubric.version_key or rubric.version,
        subject=rubric.subject,
        name=rubric.name,
        description=rubric.description or "",
        total_score=int(rubric.total_score),
        calibration_status=rubric.calibration_status or "uncalibrated",
        grade_mapping_status=rubric.grade_mapping_status or "uncalibrated",
        level_ratio={},
        level_order=LEVEL_ORDER,
        source_manifest=rubric.source_manifest or {},
        dimensions=tuple(
            RubricDimension(
                key=dimension.key,
                name=dimension.name,
                max_score=Decimal(dimension.max_score),
                sort_order=dimension.sort_order,
                focus="",
                levels=(),
            )
            for dimension in dimensions
        ),
        content_hash=rubric.content_hash or "",
    )
    grade_mapping = None
    if view.calibration_status == "calibrated" and rubric.is_published:
        rows = (
            await db.scalars(
                select(DifficultyGradeMapping)
                .where(DifficultyGradeMapping.rubric_id == rubric.id)
                .order_by(DifficultyGradeMapping.sort_order)
            )
        ).all()
        if rows:
            grade_mapping = [
                {"min_score": row.min_score, "max_score": row.max_score, "label": row.label}
                for row in rows
            ]
    return rubric, view, grade_mapping


async def _build_manual_assessment(
    db,
    *,
    question: Question,
    identity,
    dimension: str,
    current_hash: str,
    course_scope: str,
    knowledge_entries: list[dict] | None,
    difficulty_levels: dict | None,
    parent_assessment_id: uuid.UUID | None,
) -> QuestionMetadataAssessment:
    """人工替换：由后端重算，不接受任意总分。"""

    # 证据必须在写任何记录之前校验：引用只能指向当前题目快照与合法父评估的步骤。
    parent = (
        await db.get(QuestionMetadataAssessment, parent_assessment_id)
        if parent_assessment_id is not None
        else None
    )
    allowed_refs = await _allowed_manual_evidence_refs(
        db, question=question, parent_assessment=parent
    )
    computed: dict = {"course_scope": course_scope, "manual": True}
    values: dict = {
        "question_id": question.id,
        "run_id": None,
        "source": "manual",
        "question_version": question.version,
        "input_hash": current_hash,
        "parent_assessment_id": parent_assessment_id,
        "created_by": getattr(identity, "user_id", None),
    }
    if dimension == "knowledge":
        if knowledge_entries is None:
            raise metadata_error(ErrorCode.VALIDATION_ERROR, "替换知识点需要条目列表")
        normalized, taxonomy_version_id = await _validate_knowledge_entries(
            db, knowledge_entries, allowed_refs=allowed_refs
        )
        values.update(
            {
                "knowledge_result": normalized,
                "taxonomy_version_id": taxonomy_version_id,
            }
        )
    else:
        if difficulty_levels is None:
            raise metadata_error(ErrorCode.VALIDATION_ERROR, "替换难度需要各维度等级")
        _check_difficulty_evidence(difficulty_levels, allowed_refs)
        rubric, view, grade_mapping = await _resolve_rubric(
            db, question=question, parent_assessment=parent
        )
        summary = summarize_scores(
            view,
            difficulty_levels,
            grade_mapping=grade_mapping,
            grade_mapping_version=(view.version_key if grade_mapping else None),
        )
        computed["difficulty"] = {
            **serialize_difficulty(summary),
            "calibration_status": summary.calibration_status,
            "grade_mapping_version": summary.grade_mapping_version,
            "uncertain_dimensions": list(summary.uncertain_dimensions),
        }
        values.update(
            {
                "difficulty_result": serialize_difficulty(summary),
                "difficulty_total_score": summary.total_score,
                "difficulty_final_score": summary.rounded_total,
                "difficulty_label": summary.label,
                "rubric_version_id": rubric.id,
                "calibration_status": summary.calibration_status,
            }
        )
    assessment = QuestionMetadataAssessment(**values, computed_result=computed)
    db.add(assessment)
    await db.flush()
    return assessment


async def _prepare_decision(
    db,
    *,
    question: Question,
    identity,
    dimension: str,
    action: str,
    assessment_id: uuid.UUID | None = None,
    reason: str | None = None,
    knowledge_entries: list[dict] | None = None,
    difficulty_levels: dict | None = None,
    course_scope: str | None = None,
) -> tuple[DecisionResult, dict]:
    """先保存评估与审计，返回待统一应用的题目字段，不提前递增版本。"""

    _dimension_field(_CURRENT_FIELD, dimension)
    if action not in DECISION_ACTIONS:
        raise metadata_error(
            ErrorCode.VALIDATION_ERROR, "决策动作不合法", allowed=list(DECISION_ACTIONS)
        )
    locked = question
    changes = {}
    scope = course_scope or await resolve_course_scope(db, locked.id)
    # 课程范围校验放在读取评估之后：legacy 记录优先给出「不能直接确认」的明确错误。
    assessment = None
    if assessment_id is not None:
        assessment = await db.get(QuestionMetadataAssessment, assessment_id)
        if assessment is None or assessment.question_id != locked.id:
            raise metadata_error(ErrorCode.RESOURCE_NOT_FOUND, "评估不属于该题目")
    legacy_assessment = assessment is not None and assessment.source == "legacy"
    if action in ("confirm", "replace") and scope is None and not legacy_assessment:
        raise metadata_error(
            ErrorCode.METADATA_SCOPE_UNSUPPORTED,
            "缺少可校验的课程范围，请先发起分析或显式指定",
        )

    decision_assessment: QuestionMetadataAssessment | None = None
    if action == "confirm":
        if assessment is None:
            raise metadata_error(ErrorCode.VALIDATION_ERROR, "确认需要评估 ID")
        if assessment.source == "legacy":
            raise metadata_error(
                ErrorCode.METADATA_LEGACY_WRITE_REJECTED,
                "legacy 结果未经目录与规则核验，不能直接确认",
            )
        _require_dimension_content(assessment, dimension)
        current_hash = await current_snapshot_hash(db, locked, course_scope=scope)
        if assessment.input_hash != current_hash:
            raise metadata_error(ErrorCode.METADATA_RESULT_STALE, "评估输入与当前题目不一致")
        review_status = "confirmed"
        decision_assessment = assessment
    elif action == "replace":
        if reason is None or not reason.strip():
            raise metadata_error(ErrorCode.VALIDATION_ERROR, "替换必须给出理由")
        current_hash = await current_snapshot_hash(db, locked, course_scope=scope)
        parent_id = assessment.id if assessment is not None else getattr(
            locked, _CURRENT_FIELD[dimension]
        )
        decision_assessment = await _build_manual_assessment(
            db,
            question=locked,
            identity=identity,
            dimension=dimension,
            current_hash=current_hash,
            course_scope=scope,
            knowledge_entries=knowledge_entries,
            difficulty_levels=difficulty_levels,
            parent_assessment_id=parent_id,
        )
        review_status = "confirmed"
    else:
        review_status = "skipped"
        decision_assessment = assessment or await _current_assessment(db, locked, dimension)

    decision = QuestionMetadataDecision(
        question_id=locked.id,
        dimension=dimension,
        action=action,
        assessment_id=(
            decision_assessment.id if decision_assessment is not None else None
        ),
        operator_id=getattr(identity, "user_id", None),
        reason=reason,
        question_version=locked.version,
    )
    db.add(decision)
    changes[_STATUS_FIELD[dimension]] = review_status
    if action in ("confirm", "replace"):
        changes[_APPLICABILITY_FIELD[dimension]] = "current"
        changes[_CURRENT_FIELD[dimension]] = decision_assessment.id
        if dimension == "knowledge":
            changes["knowledge_points"] = await _knowledge_projection(db, decision_assessment)
        else:
            changes["difficulty_score"] = decision_assessment.difficulty_final_score
            changes["difficulty_label"] = decision_assessment.difficulty_label
            changes["difficulty_rubric_id"] = decision_assessment.rubric_version_id
    await append_audit_event(
        db,
        entity_type="question",
        entity_id=locked.id,
        action=f"question.metadata.{dimension}.{action}",
        actor=identity,
        reason=reason,
        context={"question_id": locked.id},
        evidence={
            "dimension": dimension,
            "action": action,
            "assessment_id": (
                str(decision_assessment.id) if decision_assessment else None
            ),
        },
    )
    return DecisionResult(
        question=locked,
        decision=decision,
        assessment=decision_assessment,
        review_status=review_status,
    ), changes


async def apply_decisions(
    db, *, question: Question, identity, question_version: int, decisions: list[dict]
) -> list[DecisionResult]:
    """同一请求只校验一次起始版本、最后统一更新题目；调用方负责提交事务。"""
    try:
        locked = await _lock_question(db, question.id)
    except StaleDataError as exc:
        raise metadata_error(ErrorCode.VERSION_CONFLICT, "题目版本冲突") from exc
    if locked.version != question_version:
        raise metadata_error(
            ErrorCode.VERSION_CONFLICT, "题目版本冲突", version=locked.version
        )
    results = []
    changes = {}
    for item in decisions:
        result, fields = await _prepare_decision(
            db, question=locked, identity=identity, **item
        )
        results.append(result)
        changes.update(fields)
    for field, value in changes.items():
        setattr(locked, field, value)
    try:
        await db.flush()
    except StaleDataError as exc:
        raise metadata_error(ErrorCode.VERSION_CONFLICT, "题目版本冲突") from exc
    return results


async def apply_decision(
    db, *, question: Question, identity, question_version: int, **decision
) -> DecisionResult:
    """保留单维调用接口，与请求级批量决策共享锁和版本检查。"""
    return (await apply_decisions(
        db, question=question, identity=identity,
        question_version=question_version, decisions=[decision],
    ))[0]


async def _save_projection_as_legacy(db, question: Question, dimensions: tuple[str, ...]):
    """失效前把没有可验证记录的兼容投影保存成 legacy 记录。"""

    score = question.difficulty_score
    assessment = QuestionMetadataAssessment(
        question_id=question.id,
        run_id=None,
        source="legacy",
        question_version=question.version,
        input_hash=None,
        knowledge_result=(
            question.knowledge_points if "knowledge" in dimensions else None
        ),
        difficulty_total_score=(
            Decimal(score)
            if score is not None and "difficulty" in dimensions
            else None
        ),
        difficulty_final_score=(score if "difficulty" in dimensions else None),
        difficulty_label=(
            question.difficulty_label if "difficulty" in dimensions else None
        ),
        rubric_version_id=(
            question.difficulty_rubric_id if "difficulty" in dimensions else None
        ),
        computed_result={
            "reason": "stale_before_clear",
            "dimensions": list(dimensions),
            "note": "兼容投影在失效前保存为 legacy 记录，未经目录与规则核验",
        },
    )
    db.add(assessment)
    await db.flush()
    return assessment


async def mark_metadata_stale(
    db,
    *,
    question: Question,
    reason: str,
    course_scope: str | None = None,
    actor=None,
    verified_only: bool = False,
) -> tuple[str, ...]:
    """标记过期并留痕；AI 单独补解答时仅失效有可比输入哈希的评估。"""

    locked = await _lock_question(db, question.id)
    scope = course_scope or await resolve_course_scope(db, locked.id)
    if scope is None:
        # 没有可比的输入范围：不清空无法验证的历史投影。
        return ()
    current_hash = await current_snapshot_hash(db, locked, course_scope=scope)
    invalid: list[str] = []
    unverified: list[str] = []
    for dimension in DECISION_DIMENSIONS:
        assessment = await _current_assessment(db, locked, dimension)
        if verified_only and (assessment is None or not assessment.input_hash):
            continue
        if assessment is not None and assessment.input_hash == current_hash:
            continue
        if (
            getattr(locked, _APPLICABILITY_FIELD[dimension]) == "stale"
            and not _projection_present(locked, dimension)
        ):
            continue
        if assessment is None and not _projection_present(locked, dimension):
            continue
        invalid.append(dimension)
        if assessment is None:
            unverified.append(dimension)
    if unverified:
        # 兼容投影还没有可验证记录：失效前保存一条 legacy 记录，历史不丢。
        legacy = await _save_projection_as_legacy(db, locked, tuple(unverified))
        for dimension in unverified:
            setattr(locked, _CURRENT_FIELD[dimension], legacy.id)
    for dimension in invalid:
        setattr(locked, _APPLICABILITY_FIELD[dimension], "stale")
        _clear_projection(locked, dimension)
    affected = invalid
    if affected:
        await append_audit_event(
            db,
            entity_type="question",
            entity_id=locked.id,
            action="question.metadata.stale",
            actor=actor,
            reason=reason,
            context={"question_id": locked.id},
            evidence={"dimensions": affected},
        )
        await db.flush()
    return tuple(affected)


async def apply_legacy_metadata_write(
    db,
    *,
    question: Question,
    actor,
    knowledge_points=UNSET,
    difficulty_score=UNSET,
    difficulty_label=UNSET,
) -> dict:
    """旧 PATCH 字段（knowledge_points／difficulty_*）的兼容写入。

    保留请求值，但只落成 legacy 记录，绝不标 confirmed；该维度已有人工确认时拒绝，
    提示改走决策接口。
    """

    locked = await _lock_question(db, question.id)
    for dimension, provided in (
        ("knowledge", knowledge_points is not UNSET),
        ("difficulty", difficulty_score is not UNSET or difficulty_label is not UNSET),
    ):
        if not provided:
            continue
        if getattr(locked, _STATUS_FIELD[dimension]) == "confirmed":
            raise metadata_error(
                ErrorCode.METADATA_LEGACY_WRITE_REJECTED,
                "该维度已有确认结果，请使用元数据决策接口修改",
                dimension=dimension,
            )
    scope = await resolve_course_scope(db, locked.id)
    input_hash = None
    if scope is not None:
        input_hash = await current_snapshot_hash(db, locked, course_scope=scope)
    score = difficulty_score if difficulty_score is not UNSET else None
    label = difficulty_label if difficulty_label is not UNSET else None
    assessment = QuestionMetadataAssessment(
        question_id=locked.id,
        run_id=None,
        source="legacy",
        question_version=locked.version,
        input_hash=input_hash,
        knowledge_result=(
            knowledge_points if knowledge_points is not UNSET else None
        ),
        difficulty_total_score=(Decimal(score) if score is not None else None),
        difficulty_final_score=score,
        difficulty_label=label,
        computed_result={
            "reason": "legacy_patch",
            "note": "旧字段兼容写入，未经目录与规则核验",
        },
        created_by=getattr(actor, "user_id", None),
    )
    db.add(assessment)
    await db.flush()

    changes: dict = {}
    if knowledge_points is not UNSET:
        locked.knowledge_points = knowledge_points
        locked.current_knowledge_assessment_id = assessment.id
        locked.knowledge_review_status = "needs_review"
        locked.knowledge_applicability = "current"
        changes["knowledge_points"] = knowledge_points
    if difficulty_score is not UNSET or difficulty_label is not UNSET:
        locked.difficulty_score = score
        locked.difficulty_label = label
        # 自由分值不再挂着旧规则引用，避免看起来像规则校验过的结果。
        locked.difficulty_rubric_id = None
        locked.current_difficulty_assessment_id = assessment.id
        locked.difficulty_review_status = "needs_review"
        locked.difficulty_applicability = "current"
        changes["difficulty_score"] = score
        changes["difficulty_label"] = label
    await append_audit_event(
        db,
        entity_type="question",
        entity_id=locked.id,
        action="question.metadata.legacy_write",
        actor=actor,
        summary=changes or None,
        context={"question_id": locked.id},
        evidence={"assessment_id": str(assessment.id)},
    )
    await db.flush()
    return changes
