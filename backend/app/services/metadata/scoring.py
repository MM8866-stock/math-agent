"""三维难度使用两次查表，旧版八维保留 Decimal 计分及 ROUND_HALF_UP 取整。"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal

from app.services.metadata.catalog import LEVEL_ORDER, RubricSeed
from app.services.metadata.matrix import MATRIX_KEYS, MATRIX_SCHEME, MATRIX_VERSION, load_matrix_seed, matrix_label
from app.utils.errors import BusinessError, ErrorCode

# 计分使用的等级顺序（与种子中的 level_order 一致）。
DIMENSION_SCORE_LEVELS = LEVEL_ORDER

_LEVEL_INDEX = {level: index for index, level in enumerate(LEVEL_ORDER)}
_EVIDENCE_TYPES = ("source", "derived")


def scoring_error(message: str, **details: object) -> BusinessError:
    return BusinessError(ErrorCode.METADATA_CATALOG_INVALID, message, details or None)


@dataclass(frozen=True)
class DimensionScore:
    key: str
    name: str
    level: str | None
    uncertain: bool
    score: Decimal | None
    max_score: Decimal | None
    evidence_type: str | None = None
    evidence_ref: str | None = None
    note: str | None = None


@dataclass(frozen=True)
class ScoreSummary:
    dimensions: tuple[DimensionScore, ...]
    total_score: Decimal | None
    rounded_total: int | None
    label: str | None
    calibration_status: str
    grade_mapping_version: str | None
    uncertain_dimensions: tuple[str, ...]

    @property
    def scored(self) -> bool:
        return self.total_score is not None or self.label is not None


def level_score(max_score: Decimal, level: str) -> Decimal:
    """维度分 = 维度满分 × 等级序号 / 4。"""

    index = _LEVEL_INDEX.get(level)
    if index is None:
        raise scoring_error("难度等级不合法", level=level, allowed=list(LEVEL_ORDER))
    return Decimal(max_score) * Decimal(index) / Decimal(4)


def round_total(value: Decimal) -> int:
    """汇总末尾统一按 ROUND_HALF_UP 取整到 0～100。"""

    if not isinstance(value, Decimal):
        raise scoring_error("总分必须是 Decimal")
    rounded = value.quantize(Decimal(1), rounding=ROUND_HALF_UP)
    total = int(rounded)
    if not 0 <= total <= 100:
        raise scoring_error("总分超出 0～100", value=str(value))
    return total


def _coerce_dimension_entry(entry: object, key: str) -> tuple[str | None, bool, str | None, str | None, str | None]:
    if not isinstance(entry, dict):
        raise scoring_error("维度结果必须是对象", dimension=key)
    uncertain = entry.get("uncertain")
    if uncertain is not None and not isinstance(uncertain, bool):
        raise scoring_error("uncertain 必须是布尔值", dimension=key)
    evidence_type = entry.get("evidence_type")
    if evidence_type is not None and evidence_type not in _EVIDENCE_TYPES:
        raise scoring_error(
            "evidence_type 不合法", dimension=key, allowed=list(_EVIDENCE_TYPES)
        )
    evidence_ref = entry.get("evidence_ref")
    if evidence_ref is not None and not isinstance(evidence_ref, str):
        raise scoring_error("evidence_ref 必须是字符串", dimension=key)
    note = entry.get("note")
    if note is not None and not isinstance(note, str):
        raise scoring_error("note 必须是字符串", dimension=key)
    level = entry.get("level")
    if level is not None and not isinstance(level, str):
        raise scoring_error("level 必须是字符串", dimension=key)
    if uncertain:
        # uncertain 维度不得同时给出等级，避免把未知当成某个等级。
        if level is not None:
            raise scoring_error("uncertain 维度不能同时给出等级", dimension=key)
        return None, True, evidence_type, evidence_ref, note
    if level is None:
        raise scoring_error("维度缺少等级或 uncertain 标记", dimension=key)
    if level not in _LEVEL_INDEX:
        raise scoring_error(
            "难度等级不合法", dimension=key, level=level, allowed=list(LEVEL_ORDER)
        )
    return level, False, evidence_type, evidence_ref, note


def summarize_scores(
    rubric: RubricSeed,
    dimension_levels: dict,
    *,
    grade_mapping: list[dict] | None = None,
    grade_mapping_version: str | None = None,
) -> ScoreSummary:
    """按版本应用三维映射或旧版八维计分。

    参数:
        rubric: 已发布的难度规则版本。
        dimension_levels: 维度 key 到 `{level|uncertain, evidence_type, evidence_ref, note}` 的映射。
        grade_mapping: 已校准的分级映射；未校准时必须为空。
        grade_mapping_version: 分级映射版本标识。

    异常:
        BusinessError: 维度缺失、多余、等级非法或未校准却给出分级映射。
    """

    expected_keys = [dimension.key for dimension in rubric.dimensions]
    matrix = rubric.version_key == MATRIX_VERSION
    if matrix and (
        len(expected_keys) != len(MATRIX_KEYS) or set(expected_keys) != set(MATRIX_KEYS)
        or rubric.content_hash != load_matrix_seed().content_hash
    ):
        raise scoring_error("三维难度规则与发布版本不一致")
    provided = set(dimension_levels)
    missing = [key for key in expected_keys if key not in provided]
    if missing:
        raise scoring_error("缺少必需维度", missing=missing)
    unexpected = sorted(provided - set(expected_keys))
    if unexpected:
        raise scoring_error("出现未定义的维度", unexpected=unexpected)

    if rubric.calibration_status != "calibrated" and grade_mapping:
        raise scoring_error("未校准规则不能产出正式难度标签")

    results: list[DimensionScore] = []
    uncertain_dimensions: list[str] = []
    total = Decimal(0)
    for dimension in rubric.dimensions:
        level, uncertain, evidence_type, evidence_ref, note = _coerce_dimension_entry(
            dimension_levels[dimension.key], dimension.key
        )
        if uncertain:
            uncertain_dimensions.append(dimension.key)
        if matrix or uncertain:
            score = None
        else:
            score = level_score(dimension.max_score, level)
            total += score
        results.append(
            DimensionScore(
                key=dimension.key,
                name=dimension.name,
                level=level,
                uncertain=uncertain,
                score=score,
                max_score=None if matrix else dimension.max_score,
                evidence_type=evidence_type,
                evidence_ref=evidence_ref,
                note=note,
            )
        )

    if matrix:
        return ScoreSummary(
            dimensions=tuple(results), total_score=None, rounded_total=None,
            label=None if uncertain_dimensions else matrix_label(*(dimension_levels[key]["level"] for key in MATRIX_KEYS)),
            calibration_status=rubric.calibration_status, grade_mapping_version=MATRIX_VERSION,
            uncertain_dimensions=tuple(uncertain_dimensions),
        )
    if uncertain_dimensions:
        # 任一必需维度 uncertain：不计算总分，也不对剩余维度重新归一化。
        return ScoreSummary(
            dimensions=tuple(results),
            total_score=None,
            rounded_total=None,
            label=None,
            calibration_status=rubric.calibration_status,
            grade_mapping_version=None,
            uncertain_dimensions=tuple(uncertain_dimensions),
        )

    rounded = round_total(total)
    label = None
    if rubric.calibration_status == "calibrated" and grade_mapping:
        label = _map_label(rounded, grade_mapping)
    return ScoreSummary(
        dimensions=tuple(results),
        total_score=total,
        rounded_total=rounded,
        label=label,
        calibration_status=rubric.calibration_status,
        grade_mapping_version=grade_mapping_version if label is not None else None,
        uncertain_dimensions=(),
    )


def _map_label(total: int, grade_mapping: list[dict]) -> str:
    """按已校准区间映射展示标签；区间必须互不重叠且覆盖总分。"""

    matched = [
        item
        for item in grade_mapping
        if isinstance(item, dict)
        and isinstance(item.get("min_score"), int)
        and isinstance(item.get("max_score"), int)
        and item["min_score"] <= total <= item["max_score"]
    ]
    if len(matched) != 1:
        raise scoring_error("难度分级映射未覆盖该分数或存在重叠", total=total)
    label = matched[0].get("label")
    if not isinstance(label, str) or not label.strip():
        raise scoring_error("难度分级映射缺少标签", total=total)
    return label.strip()


def serialize_dimension_scores(summary: ScoreSummary) -> list[dict]:
    """把维度结果转成可持久化/可返回的结构（Decimal 用字符串表示）。"""

    return [
        {
            "key": item.key,
            "name": item.name,
            "level": item.level,
            "uncertain": item.uncertain,
            "score": None if item.score is None else str(item.score),
            "max_score": None if item.max_score is None else str(item.max_score),
            "evidence_type": item.evidence_type,
            "evidence_ref": item.evidence_ref,
            "note": item.note,
        }
        for item in summary.dimensions
    ]


def serialize_difficulty(summary: ScoreSummary) -> dict:
    result: dict = {"dimensions": serialize_dimension_scores(summary)}
    if summary.grade_mapping_version == MATRIX_VERSION:
        result["scheme"] = MATRIX_SCHEME
    return result
