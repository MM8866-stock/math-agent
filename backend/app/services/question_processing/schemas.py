"""统一解题合同。答案必须能追溯到解题步骤，教学属性使用已发布的目录与量规。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.clients.embedding_constants import EMBEDDING_DIMENSION
from app.services.metadata.catalog import REQUIRED_DIMENSION_MAX_SCORES
from app.services.metadata.matrix import MATRIX_KEYS, MATRIX_VERSION
from app.services.metadata.schemas import _check_step_graph
from app.services.metadata.snapshot import MetadataRunFailure, allowed_source_refs

CARD_VERSION = 2
Text = Annotated[str, Field(min_length=1, max_length=2000, pattern=r"\S")]
_MAX_REF_PREVIEW_CHARS = 64
_MAX_ALLOWED_DISPLAY = 12


def dimension_keys(rubric_version_key):
    return MATRIX_KEYS if rubric_version_key == MATRIX_VERSION else tuple(REQUIRED_DIMENSION_MAX_SCORES)


def _difficulty_json_schema(schema: dict, keys) -> None:
    rating_ref = schema["additionalProperties"]
    schema["properties"] = {key: rating_ref for key in keys}
    schema["required"] = list(keys)
    schema["additionalProperties"] = False


def _preview_ref(value: str) -> str:
    if len(value) <= _MAX_REF_PREVIEW_CHARS:
        return value
    return f"{value[:_MAX_REF_PREVIEW_CHARS]}..."


def _format_allowed_refs(allowed_list: list[str]) -> str:
    if len(allowed_list) <= _MAX_ALLOWED_DISPLAY:
        return ", ".join(allowed_list)
    return f"{', '.join(allowed_list[:_MAX_ALLOWED_DISPLAY])} 等 {len(allowed_list)} 项"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Completeness(Strict):
    status: Literal["analyzable", "missing", "needs_review"]
    reasons: list[Text] = Field(max_length=64)
    missing: list[Text] = Field(max_length=64)
    conflicts: list[Text] = Field(max_length=64)


class Meaning(Strict):
    objects: list[Text] = Field(max_length=64)
    representations: list[Text] = Field(max_length=64)
    variables: list[Text] = Field(max_length=64)
    quantifiers: list[Text] = Field(max_length=64)
    conditions: list[Text] = Field(max_length=64)
    goal: Text
    fixed_relations: list[Text] = Field(max_length=64)
    varying_relations: list[Text] = Field(max_length=64)


class Step(Strict):
    id: str = Field(pattern=r"^step:[A-Za-z0-9_.-]{1,48}$")
    action: Text
    depends_on: list[str] = Field(max_length=32)
    prerequisites: list[Text] = Field(max_length=32)
    evidence_type: Literal["source", "derived"]
    evidence_refs: list[str] = Field(min_length=1, max_length=32)


class TurningPoint(Strict):
    description: Text
    step_id: str
    evidence_refs: list[str] = Field(min_length=1, max_length=32)


class Knowledge(Strict):
    stable_id: str = Field(min_length=1, max_length=128)
    role: Literal["core", "auxiliary", "tool"]
    evidence_refs: list[str] = Field(min_length=1, max_length=32)


class Method(Strict):
    stable_id: str = Field(min_length=1, max_length=128)
    evidence_refs: list[str] = Field(min_length=1, max_length=32)


class Unmapped(Strict):
    name: Text
    evidence_refs: list[str] = Field(min_length=1, max_length=32)


class Scope(Strict):
    applicable: list[Literal["hs_required", "hs_required_plus_selective"]] = Field(max_length=2)
    uncertain: bool
    explanation: Text


class FinalAnswer(Strict):
    text: Text
    step_ids: list[str] = Field(min_length=1, max_length=64)


class DifficultyRating(Strict):
    level: Literal["L0", "L1", "L2", "L3", "L4"] | None = Field(
        description="难度等级（L0-L4）；必须与 uncertain 互斥：uncertain=false 时填 L0-L4，uncertain=true 时必须为 null",
    )
    uncertain: bool = Field(
        description="是否因证据不足而无法确定等级；为 true 时 level 必须为 null，为 false 时 level 必须为 L0-L4",
    )
    evidence_type: Literal["source", "derived"] = Field(
        description='证据类型："source" 仅限引用 allowed_source_refs 中的原始输入；引用 step:id 时必须为 "derived"',
    )
    evidence_ref: str = Field(
        min_length=1,
        max_length=128,
        description="单个非空引用 ID，不得留空或用逗号等拼接多个；只能取自 allowed_source_refs 或本轮 steps[].id（附图格式为 figure:<position>，position 为 0-based 实际值）",
    )
    note: str = Field(max_length=1000, description="该维度评分依据说明")


class SolutionCard(Strict):
    completeness: Completeness
    meaning: Meaning
    steps: list[Step] = Field(min_length=1, max_length=64)
    turning_points: list[TurningPoint] = Field(max_length=32)
    final_answer: FinalAnswer | None
    uncertainties: list[Text] = Field(max_length=64)
    retrieval_summary: Annotated[str, Field(min_length=1, max_length=4000, pattern=r"\S")]


class FeatureCard(SolutionCard):
    assessment_scope: Literal["hs_required", "hs_required_plus_selective"]
    difficulty: dict[str, DifficultyRating] = Field(
        description="八个必填难度维度逐项评分；键集合必须与 rubric 维度完全一致",
        json_schema_extra=lambda schema: _difficulty_json_schema(schema, REQUIRED_DIMENSION_MAX_SCORES),
    )
    knowledge: list[Knowledge] = Field(max_length=64)
    methods: list[Method] = Field(max_length=64)
    unmapped_concepts: list[Unmapped] = Field(max_length=64)
    course_scope: Scope


class TeachingNotes(Strict):
    entry: Text | None = Field(default=None, description="思路点睛，说明如何想到关键切入点")
    verification: Text | None = Field(default=None, description="验算，仅写有意义的独立检验")
    pitfall: Text | None = Field(default=None, description="易错点，仅写本题具体误区")


class TeachingSolutionCard(SolutionCard, TeachingNotes):
    pass


class PreviewCard(TeachingSolutionCard):
    input_missing_fields: list[Literal["answer_text", "solution_text"]]


class SolutionPreview(Strict):
    """已通过模型输出校验的候选与预生成索引；仅在用户保存时发布。"""
    card: PreviewCard
    vector: list[Annotated[float, Field(allow_inf_nan=False)]] | None = Field(
        min_length=EMBEDDING_DIMENSION, max_length=EMBEDDING_DIMENSION,
    )
    index_error: str | None


class TeachingFeatureCard(FeatureCard, TeachingNotes):
    pass


class MatrixRating(DifficultyRating):
    note: str = Field(min_length=1, max_length=1000, pattern=r"\S", description="本题该维度的具体评级依据或不确定原因")


class MatrixFeatureCard(TeachingFeatureCard):
    difficulty: dict[str, MatrixRating] = Field(
        description="按量规逐项评估知识、计算与数学转化，不输出总分或难度标签",
        json_schema_extra=lambda schema: _difficulty_json_schema(schema, MATRIX_KEYS),
    )


def card_schema(mode, *, rubric_version_key=None, card_version=CARD_VERSION):
    if card_version == 1 and rubric_version_key != MATRIX_VERSION:
        return SolutionCard if mode == "solution" else FeatureCard
    if card_version != CARD_VERSION:
        raise MetadataRunFailure("frozen_config_unavailable", "任务输出版本无效，请重新分析")
    if mode == "solution":
        return TeachingSolutionCard
    return MatrixFeatureCard if rubric_version_key == MATRIX_VERSION else TeachingFeatureCard


def invalid(message: str, **details: object) -> MetadataRunFailure:
    return MetadataRunFailure("processing_output_invalid", message, details=details or None)


def validate_card(raw, *, catalog: dict | None, snapshot: dict, mode="full",
                  rubric_version_key=None, card_version=CARD_VERSION) -> dict:
    schema = card_schema(mode, rubric_version_key=rubric_version_key, card_version=card_version)
    message = "模型输出不符合题意、解法和答案结构要求" if mode == "solution" else "模型输出不符合题意、解法、答案和教学属性结构要求"
    try:
        card = schema.model_validate_json(raw) if isinstance(raw, str) else schema.model_validate(raw)
    except ValidationError as exc:
        issues = [
            {
                "loc": ".".join(str(part) for part in item.get("loc", ())),
                "type": item.get("type"),
                "msg": str(item.get("msg", ""))[:120],
            }
            for item in exc.errors(include_url=False)[:8]
        ]
        raise invalid(
            message,
            reason="schema_validation_failed",
            error_count=exc.error_count(),
            issues=issues,
        ) from exc
    except ValueError as exc:
        raise invalid(
            message,
            reason="schema_validation_failed",
        ) from exc
    try:
        ids = _check_step_graph(card.steps)
    except MetadataRunFailure as exc:
        raise invalid(exc.message) from exc
    if card.final_answer is None:
        if card.completeness.status == "analyzable" or not card.uncertainties:
            raise invalid("无法得出答案时必须标明待复核并说明原因")
    elif set(card.final_answer.step_ids) - set(ids):
        raise invalid("最终答案引用了不存在的解题步骤")
    source_list = allowed_source_refs(snapshot)
    source_refs = set(source_list)
    allowed_list = [*source_list, *ids]
    allowed = set(allowed_list)
    for entry in [*card.steps, *card.turning_points]:
        if set(entry.evidence_refs) - allowed:
            raise invalid("证据引用不存在或对应输入缺失")
    for step in card.steps:
        if step.evidence_type == "source" and not set(step.evidence_refs) & source_refs:
            raise invalid("原文步骤必须引用原始输入证据")
        if not snapshot.get("solution_text") and step.evidence_type != "derived":
            raise invalid("缺少原解析时解法步骤必须标为模型推导")
    for point in card.turning_points:
        if point.step_id not in ids:
            raise invalid("关键转折引用了不存在的步骤")
    missing_fields = [name for name in ("answer_text", "solution_text") if not snapshot.get(name)]
    # 题面可独立求解时，原卷未提供答案并不代表题目条件缺失。
    if (card.completeness.missing or card.completeness.conflicts) and card.completeness.status == "analyzable":
        raise invalid("存在缺失或冲突时不能声明完整")
    if card.completeness.status != "analyzable" and not (card.completeness.reasons or card.completeness.missing or card.completeness.conflicts):
        raise invalid("完整性异常必须说明原因")
    result = card.model_dump(mode="json", exclude_unset=True)
    result["input_missing_fields"] = missing_fields
    if not isinstance(card, FeatureCard):
        return result
    if catalog is None:
        raise invalid("缺少已发布目录")
    if not card.course_scope.uncertain and card.assessment_scope not in card.course_scope.applicable:
        raise invalid("评分范围与课程适用范围不一致")
    keys = dimension_keys(rubric_version_key)
    if card.difficulty.keys() != set(keys):
        missing_dims = [key for key in keys if key not in card.difficulty]
        extra_dims = sorted(set(card.difficulty) - set(keys))
        raise invalid(
            "必须逐项评估完整的三个难度维度" if rubric_version_key == MATRIX_VERSION else "必须逐项评估完整的八个难度维度",
            reason="difficulty_dimensions_mismatch",
            missing_dimensions=missing_dims,
            extra_dimensions=extra_dims,
        )
    for dimension, rating in card.difficulty.items():
        if rating.uncertain != (rating.level is None):
            uncertain_text = "true" if rating.uncertain else "false"
            level_text = "null" if rating.level is None else rating.level
            raise invalid(
                f"难度维度 {dimension} 的等级与确定性不匹配（uncertain={uncertain_text}，level={level_text}）",
                reason="difficulty_level_uncertainty_mismatch",
                dimension=dimension,
                uncertain=rating.uncertain,
                level=rating.level,
            )
        if rating.evidence_ref not in allowed:
            offending = _preview_ref(rating.evidence_ref)
            allowed_text = _format_allowed_refs(allowed_list)
            raise invalid(
                f"难度维度 {dimension} 的证据引用不在允许范围（实际：{offending}；允许：{allowed_text}）",
                reason="difficulty_evidence_ref_invalid",
                dimension=dimension,
                evidence_ref=offending,
                evidence_type=rating.evidence_type,
                allowed_source_refs=source_list,
                allowed_step_ids=list(ids),
            )
        if rating.evidence_type == "source" and rating.evidence_ref not in source_refs:
            offending = _preview_ref(rating.evidence_ref)
            raise invalid(
                "原文难度证据必须引用原始输入",
                reason="difficulty_source_evidence_not_from_source",
                dimension=dimension,
                evidence_ref=offending,
                allowed_source_refs=source_list,
            )
    for entry in [*card.knowledge, *card.methods, *card.unmapped_concepts]:
        if set(entry.evidence_refs) - allowed:
            raise invalid("证据引用不存在或对应输入缺失")
    for category, entries in (("knowledge", card.knowledge), ("method", card.methods)):
        if len({entry.stable_id for entry in entries}) != len(entries):
            raise invalid("目录条目重复")
        for entry in entries:
            if catalog.get(entry.stable_id, {}).get("category") != category:
                raise invalid("目录 ID 不存在或知识/方法类别错误")
    if not card.knowledge and not card.unmapped_concepts:
        raise invalid("知识映射为空时必须保留未匹配概念")
    # 名称来自冻结的受控目录，不信任模型自造名称；原题/人工投影不写入。
    for key in ("knowledge", "methods"):
        for entry in result[key]:
            entry.update(name=catalog[entry["stable_id"]]["name"], course_scope=catalog[entry["stable_id"]]["course_scope"])
    return result


def needs_review(card):
    if card["completeness"]["status"] != "analyzable" or card["uncertainties"]:
        return True
    if "difficulty" not in card:
        return False
    return (any(item["uncertain"] for item in card["difficulty"].values())
            or bool(card["unmapped_concepts"]) or card["course_scope"]["uncertain"])
