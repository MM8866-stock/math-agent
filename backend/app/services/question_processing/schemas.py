"""统一解题合同。答案必须能追溯到解题步骤，教学属性使用已发布的目录与量规。"""

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from app.services.metadata.catalog import REQUIRED_DIMENSION_MAX_SCORES
from app.services.metadata.schemas import _check_step_graph
from app.services.metadata.snapshot import MetadataRunFailure

Text = Annotated[str, Field(min_length=1, max_length=2000, pattern=r"\S")]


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
    level: Literal["L0", "L1", "L2", "L3", "L4"] | None
    uncertain: bool
    evidence_type: Literal["source", "derived"]
    evidence_ref: str
    note: Annotated[str, Field(max_length=1000)]


class FeatureCard(Strict):
    completeness: Completeness
    meaning: Meaning
    steps: list[Step] = Field(min_length=1, max_length=64)
    turning_points: list[TurningPoint] = Field(max_length=32)
    final_answer: FinalAnswer | None
    assessment_scope: Literal["hs_required", "hs_required_plus_selective"]
    difficulty: dict[str, DifficultyRating]
    knowledge: list[Knowledge] = Field(max_length=64)
    methods: list[Method] = Field(max_length=64)
    unmapped_concepts: list[Unmapped] = Field(max_length=64)
    course_scope: Scope
    uncertainties: list[Text] = Field(max_length=64)
    retrieval_summary: Annotated[str, Field(min_length=1, max_length=4000, pattern=r"\S")]


def invalid(message):
    return MetadataRunFailure("processing_output_invalid", message)


def validate_card(raw, *, catalog: dict, snapshot: dict) -> dict:
    try:
        card = FeatureCard.model_validate_json(raw) if isinstance(raw, str) else FeatureCard.model_validate(raw)
    except ValueError as exc:
        raise invalid("模型输出不符合题意、解法、答案和教学属性结构要求") from exc
    ids = _check_step_graph(card.steps)
    if card.final_answer is None:
        if card.completeness.status == "analyzable" or not card.uncertainties:
            raise invalid("无法得出答案时必须标明待复核并说明原因")
    elif set(card.final_answer.step_ids) - set(ids):
        raise invalid("最终答案引用了不存在的解题步骤")
    if not card.course_scope.uncertain and card.assessment_scope not in card.course_scope.applicable:
        raise invalid("评分范围与课程适用范围不一致")
    source_refs = {"stem"}
    for field, ref in (("options_json", "options"), ("answer_text", "answer"), ("solution_text", "solution")):
        if snapshot.get(field):
            source_refs.add(ref)
    source_refs.update(f"figure:{entry['position']}" for entry in snapshot.get("figures", []))
    allowed = {*source_refs, *ids}
    if card.difficulty.keys() != REQUIRED_DIMENSION_MAX_SCORES.keys():
        raise invalid("必须逐项评估完整的八个难度维度")
    for rating in card.difficulty.values():
        if rating.uncertain != (rating.level is None) or rating.evidence_ref not in allowed:
            raise invalid("难度等级、确定性或证据引用无效")
        if rating.evidence_type == "source" and rating.evidence_ref not in source_refs:
            raise invalid("原文难度证据必须引用原始输入")
    for entry in [*card.steps, *card.turning_points, *card.knowledge, *card.methods, *card.unmapped_concepts]:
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
    for category, entries in (("knowledge", card.knowledge), ("method", card.methods)):
        if len({entry.stable_id for entry in entries}) != len(entries):
            raise invalid("目录条目重复")
        for entry in entries:
            if catalog.get(entry.stable_id, {}).get("category") != category:
                raise invalid("目录 ID 不存在或知识/方法类别错误")
    missing_fields = [name for name in ("answer_text", "solution_text") if not snapshot.get(name)]
    # 题面可独立求解时，原卷未提供答案并不代表题目条件缺失。
    if (card.completeness.missing or card.completeness.conflicts) and card.completeness.status == "analyzable":
        raise invalid("存在缺失或冲突时不能声明完整")
    if card.completeness.status != "analyzable" and not (card.completeness.reasons or card.completeness.missing or card.completeness.conflicts):
        raise invalid("完整性异常必须说明原因")
    if not card.knowledge and not card.unmapped_concepts:
        raise invalid("知识映射为空时必须保留未匹配概念")
    result = card.model_dump(mode="json")
    # 名称来自冻结的受控目录，不信任模型自造名称；原题/人工投影不写入。
    for key in ("knowledge", "methods"):
        for entry in result[key]:
            entry.update(name=catalog[entry["stable_id"]]["name"], course_scope=catalog[entry["stable_id"]]["course_scope"])
    result["input_missing_fields"] = missing_fields
    return result


def needs_review(card):
    return (card["completeness"]["status"] != "analyzable" or bool(card["uncertainties"])
            or any(item["uncertain"] for item in card["difficulty"].values())
            or bool(card["unmapped_concepts"]) or card["course_scope"]["uncertain"])
