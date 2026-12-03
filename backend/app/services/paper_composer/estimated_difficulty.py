"""估计难度只消费当前可复核的八维评估，不使用正式难度标签或分级映射。"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import DifficultyRubric, Question, QuestionMetadataAssessment, QuestionMetadataRun
from app.services.metadata.catalog import RubricSeed, load_rubric_seed
from app.services.metadata.scoring import ScoreSummary, serialize_dimension_scores, summarize_scores
from app.services.metadata.snapshot import canonical_hash, current_snapshot_hash
from app.services.paper_composer.eligibility import normalized_text, valid_digest
from app.services.paper_composer.types import EstimatedDifficulty
from app.utils.errors import BusinessError

ESTIMATED_MAPPING_VERSION = "estimated-v1"
ESTIMATED_RUBRIC_VERSION = "hs_math_rubric_v1"
_COURSE_SCOPES = frozenset({"hs_required", "hs_required_plus_selective"})
_BANDS: dict[EstimatedDifficulty, tuple[int, int]] = {
    "estimated_easy": (0, 33),
    "estimated_medium": (34, 66),
    "estimated_hard": (67, 100),
}


async def estimated_rubric(db: AsyncSession) -> tuple[DifficultyRubric, RubricSeed] | None:
    """只读已发布的不可变正文，不引入可变维度表或官方分级映射依赖。

    发布服务拒绝同版正文覆盖，且已发布版本不再更新维度。用同 hash 的
    仓库种子重算，使组卷不必在 Question 锁之后追加规则发布所用的锁。
    """
    row = await db.scalar(select(DifficultyRubric).where(
        DifficultyRubric.version_key == ESTIMATED_RUBRIC_VERSION,
    ))
    if (
        row is None
        or normalized_text(row.subject) != "math"
        or not row.is_published
        or row.published_at is None
        or row.total_score != 100
        or not valid_digest(row.content_hash)
    ):
        return None
    seed = load_rubric_seed()
    if (
        seed.version_key != ESTIMATED_RUBRIC_VERSION
        or seed.content_hash != row.content_hash
        or len(seed.dimensions) != 8
        or seed.total_score != 100
    ):
        return None
    return row, seed


def _serialized_decimal(value: object) -> Decimal | None:
    # serialize_dimension_scores 持久化 Decimal 字符串；不接收 bool/浮点替代。
    if not isinstance(value, str):
        return None
    try:
        parsed = Decimal(value)
    except InvalidOperation:
        return None
    return parsed if parsed.is_finite() else None


def _verified_scores(assessment: QuestionMetadataAssessment, seed: RubricSeed) -> ScoreSummary | None:
    result = assessment.difficulty_result
    rows = result.get("dimensions") if isinstance(result, dict) else None
    if not isinstance(rows, list) or len(rows) != len(seed.dimensions):
        return None
    levels: dict[str, dict[str, Any]] = {}
    serialized: dict[str, dict[str, Any]] = {}
    for raw in rows:
        if not isinstance(raw, dict):
            return None
        key = raw.get("key")
        if not isinstance(key, str) or key in levels or raw.get("uncertain") is not False:
            return None
        # 真实模型/人工流水线允许证据引用为空，但八维记录本身不能缺失。
        if not {"level", "score", "max_score", "evidence_type", "evidence_ref", "note"} <= raw.keys():
            return None
        levels[key] = {field: raw[field] for field in (
            "level", "uncertain", "evidence_type", "evidence_ref", "note",
        )}
        serialized[key] = raw
    try:
        summary = summarize_scores(seed, levels)  # 故意不传 grade_mapping。
    except BusinessError:
        return None
    if summary.total_score is None or summary.rounded_total is None or summary.uncertain_dimensions:
        return None
    if (
        not isinstance(assessment.difficulty_total_score, Decimal)
        or not assessment.difficulty_total_score.is_finite()
        or assessment.difficulty_total_score != summary.total_score
        or type(assessment.difficulty_final_score) is not int
        or assessment.difficulty_final_score != summary.rounded_total
    ):
        return None
    for dimension in summary.dimensions:
        raw = serialized[dimension.key]
        if (
            _serialized_decimal(raw["score"]) != dimension.score
            or _serialized_decimal(raw["max_score"]) != dimension.max_score
        ):
            return None
    computed = assessment.computed_result
    difficulty = computed.get("difficulty") if isinstance(computed, dict) else None
    if isinstance(difficulty, dict) and difficulty.get("uncertain_dimensions") not in (None, []):
        return None
    return summary


async def estimated_difficulty_basis(
    db: AsyncSession, question: Question, *, requested: EstimatedDifficulty,
    rubric: tuple[DifficultyRubric, RubricSeed] | None,
) -> tuple[dict[str, Any] | None, str | None]:
    """在抽样前核验当前评估；保存时由同一候选入口重建并比较冻结依据。"""
    if question.difficulty_review_status not in {"suggested", "confirmed"}:
        return None, "estimated_difficulty_not_reviewed"
    if question.difficulty_applicability != "current":
        return None, "estimated_difficulty_not_current"
    assessment = (
        await db.get(QuestionMetadataAssessment, question.current_difficulty_assessment_id)
        if question.current_difficulty_assessment_id is not None else None
    )
    if (
        assessment is None
        or assessment.question_id != question.id
        or assessment.source not in {"model", "manual"}
    ):
        return None, "estimated_difficulty_assessment_untrusted"
    if rubric is None:
        return None, "estimated_difficulty_rubric_untrusted"
    row, seed = rubric
    if assessment.rubric_version_id != row.id or (
        assessment.rubric_content_hash is not None
        and assessment.rubric_content_hash != seed.content_hash
    ):
        return None, "estimated_difficulty_rubric_mismatch"
    computed = assessment.computed_result
    course = computed.get("course_scope") if isinstance(computed, dict) else None
    if not isinstance(course, str) or course not in _COURSE_SCOPES:
        return None, "estimated_difficulty_course_untrusted"
    if question.difficulty_review_status == "suggested" and computed.get("needs_review"):
        return None, "estimated_difficulty_not_reviewed"
    if not valid_digest(assessment.input_hash):
        return None, "estimated_difficulty_input_stale"

    run_basis = None
    if assessment.run_id is not None:
        run = await db.get(QuestionMetadataRun, assessment.run_id)
        if (
            run is None
            or run.question_id != question.id
            or run.course_scope != course
            or run.input_hash != assessment.input_hash
            or not isinstance(run.input_snapshot, dict)
            or run.input_snapshot.get("course_scope") != course
            or canonical_hash(run.input_snapshot) != run.input_hash
            or assessment.question_version != run.question_version
        ):
            return None, "estimated_difficulty_run_untrusted"
        if assessment.source == "model":
            config = run.config_snapshot
            rule = config.get("rubric") if isinstance(config, dict) else None
            model = assessment.model_snapshot
            if (
                run.status != "succeeded"
                or run.finished_at is None
                or type(computed.get("execution_generation")) is not int
                or computed["execution_generation"] != run.generation
                or computed.get("execution_stale") is not False
                or computed.get("stale_at_save") is not False
                or computed.get("scope_superseded") is not False
                or not isinstance(rule, dict)
                or rule.get("version_key") != seed.version_key
                or rule.get("content_hash") != seed.content_hash
                or not isinstance(model, dict)
                or model.get("rubric_version_key") != seed.version_key
            ):
                return None, "estimated_difficulty_run_untrusted"
            run_basis = {
                "id": run.id, "input_hash": run.input_hash,
                "question_version": run.question_version, "course_scope": run.course_scope,
                "execution_generation": computed["execution_generation"],
                "rubric_version_key": rule["version_key"],
                "rubric_content_hash": rule["content_hash"],
            }
        else:
            run_basis = {"id": run.id, "input_hash": run.input_hash, "course_scope": run.course_scope}
    elif assessment.source == "model":
        return None, "estimated_difficulty_run_untrusted"

    if assessment.input_hash != await current_snapshot_hash(db, question, course_scope=course):
        return None, "estimated_difficulty_input_stale"
    summary = _verified_scores(assessment, seed)
    if summary is None:
        return None, "estimated_difficulty_score_untrusted"
    low, high = _BANDS[requested]
    if not low <= summary.rounded_total <= high:
        return None, "estimated_difficulty_not_matched"
    basis: dict[str, Any] = {
        "score": summary.rounded_total, "band": requested,
        "mapping_version": ESTIMATED_MAPPING_VERSION,
        "score_range": {"min": low, "max": high},
        "assessment_id": assessment.id, "source": assessment.source,
        "assessment_question_version": assessment.question_version,
        "input_hash": assessment.input_hash, "course_scope": course,
        "review_status": question.difficulty_review_status,
        "difficulty_applicability": question.difficulty_applicability,
        "rubric_version_id": row.id, "rubric_version_key": seed.version_key,
        "rubric_content_hash": seed.content_hash,
        "total_score": summary.total_score, "rounding": "ROUND_HALF_UP",
        "dimensions": serialize_dimension_scores(summary),
    }
    # 两条评估写入路径并不填 rubric_content_hash；存在时才冻结其独立证据。
    if assessment.rubric_content_hash is not None:
        basis["assessment_rubric_content_hash"] = assessment.rubric_content_hash
    if run_basis is not None:
        basis["run"] = run_basis
    return basis, None
