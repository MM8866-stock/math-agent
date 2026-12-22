"""P1 事实、P2 教研与场景政策的独立契约。"""

from __future__ import annotations

from enum import StrEnum
from typing import Annotated, Literal, Self
from pydantic import BaseModel, ConfigDict, Field, model_validator

Name = Annotated[str, Field(min_length=1, pattern=r"\S")]
Hash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Scope = Literal["hs_required", "hs_required_plus_selective"]
Level = Literal["L0", "L1", "L2", "L3", "L4"]
Label = Literal["简单", "中等", "较难", "极难"]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TriBool(Record):
    value: Literal["yes", "no", "unknown"]
    unknown_reason: Name | None = None

    @model_validator(mode="after")
    def check(self) -> Self:
        if (self.value == "unknown") != (self.unknown_reason is not None):
            raise ValueError("仅未知判断必须给出原因")
        return self

    def __bool__(self):
        raise TypeError("必须显式判断三值")


YES = TriBool(value="yes")
NO = TriBool(value="no")
UNKNOWN = TriBool(value="unknown", unknown_reason="现有证据不足")


class Direction(StrEnum):
    EQUIVALENT = "equivalent"
    IMPLIES = "implies"
    CASE = "case_split"
    CONSTRUCT = "construction"
    VERIFY = "verification"


class Risk(StrEnum):
    POWER = "平方开方对数"
    DIVIDE = "除数非零"
    SIGN = "乘除符号"
    DOMAIN = "换元与定义域"
    QUANTIFIER = "量词与分支"
    EXTREMUM = "取等存在与构造"
    GEOMETRY = "退化与图形"
    REUSE = "跨问复用与路线"


class RiskCheck(Record):
    risk: Risk
    trigger: Name
    prerequisite: Name
    legal: TriBool
    evidence: str = ""


class StepRef(Record):
    question_id: Name
    question_input_hash: Hash
    source_kind: Literal["processing_run", "metadata_assessment", "research_derivation"]
    source_record_id: Name
    part_id: Name
    route_id: Name
    step_id: Name


class StepFact(Record):
    ref: StepRef
    source_input_hash: Hash
    action: Name
    depends_on: tuple[StepRef, ...]
    prerequisites: tuple[str, ...] = ()
    provenance: Name
    direction: Direction
    operations: tuple[Name, ...] = ()
    checks: tuple[RiskCheck, ...] = ()


VALID_ALIGNMENT_PREFIXES = (
    "同问公式片段与操作相似度",
    "解答分问与知识证据共同指向",
    "无唯一同问动作或结论匹配",
    "无对应解答块",
    "匹配公式",
)
INVALID_ALIGNMENT_BASES = frozenset(
    {"id", "step_id", "同名", "同名步骤", "编号", "序号", "位置", "顺序"}
)


class StepAlignmentMap(Record):
    card: tuple[StepRef, ...]
    assessment: tuple[StepRef, ...]
    relation: Literal["1:1", "1:N", "N:1", "unaligned"]
    basis: Name

    @model_validator(mode="after")
    def validate_sources(self) -> Self:
        refs = self.card + self.assessment
        if len({(x.question_id, x.question_input_hash) for x in refs}) != 1 or len(
            set(refs)
        ) != len(refs):
            raise ValueError("映射题面不一致或引用重复")
        if any(x.source_kind != "processing_run" for x in self.card) or any(
            x.source_kind != "metadata_assessment" for x in self.assessment
        ):
            raise ValueError("来源错误")
        a, b = len(self.card), len(self.assessment)
        if a > 1 and b > 1 or (not a or not b) and a + b != 1:
            raise ValueError("映射基数错误")
        expected = (
            "unaligned" if not a * b else "N:1" if a > 1 else "1:N" if b > 1 else "1:1"
        )
        cleaned = self.basis.strip()
        if (
            self.relation != expected
            or cleaned.lower() in INVALID_ALIGNMENT_BASES
            or not cleaned.startswith(VALID_ALIGNMENT_PREFIXES)
        ):
            raise ValueError("对齐依据或基数错误")
        return self


class PartFact(Record):
    part_id: Name
    shared: str
    condition: str
    variables: tuple[str, ...]
    domains: tuple[str, ...]
    quantifiers: tuple[str, ...]
    targets: tuple[Name, ...]
    prior_hint: TriBool
    reusable_conclusion: TriBool
    depends_on_prior: TriBool
    figure_dependency: TriBool
    independent: TriBool
    prior_parts: tuple[str, ...] = ()


def longest_chain(steps: tuple[StepFact, ...]) -> tuple[StepRef, ...]:
    graph = {x.ref: x.depends_on for x in steps}
    if not graph or len(graph) != len(steps):
        raise ValueError("空图或重复步骤")
    paths = {}
    while len(paths) < len(graph):
        before = len(paths)
        for ref, deps in graph.items():
            if ref not in paths and all(d in paths for d in deps):
                paths[ref] = max((paths[d] for d in deps), key=len, default=()) + (ref,)
        if len(paths) == before:
            raise ValueError("环或悬空引用")
    return max(paths.values(), key=len)


class RouteFact(Record):
    route_id: Name
    part_id: Name
    approach: Name
    minimum_scope: Scope
    steps: tuple[StepFact, ...]
    chain: tuple[StepRef, ...] = ()
    branches: int | None = Field(ge=1)
    parameters: int | None = Field(ge=0)
    unknown_reason: str | None = None
    expression_size: int = Field(ge=0)
    domains: tuple[str, ...]
    transforms: tuple[str, ...]
    answer: str
    answer_verified: TriBool
    verification: str
    complete: TriBool
    ordinary: bool = True
    basis: tuple[StepRef, ...] = ()

    @model_validator(mode="after")
    def dag(self) -> Self:
        path = longest_chain(self.steps)
        if self.chain and self.chain != path:
            raise ValueError("最长链必须从图推导")
        object.__setattr__(self, "chain", path)
        if (
            self.parameters is None or self.branches is None
        ) and not self.unknown_reason:
            raise ValueError("计数未知须说明")
        if not any(s.ref.part_id == self.part_id for s in self.steps):
            raise ValueError("无本问证据")
        if len(
            {
                (
                    s.ref.question_id,
                    s.ref.question_input_hash,
                    s.ref.source_kind,
                    s.ref.source_record_id,
                    s.source_input_hash,
                )
                for s in self.steps
            }
        ) != 1 or any(s.ref.route_id != self.route_id for s in self.steps):
            raise ValueError("禁止拼接不同记录或路线")
        return self


class QuestionFact(Record):
    version: Literal["fact.v1"] = "fact.v1"
    question_id: Name
    question_input_hash: Hash
    material_version: int
    occurrences: tuple[Name, ...]
    parts: tuple[PartFact, ...]
    card: tuple[StepFact, ...]
    assessment: tuple[StepFact, ...]
    alignment: tuple[StepAlignmentMap, ...]
    routes: tuple[RouteFact, ...]
    gaps: tuple[str, ...] = ()

    @model_validator(mode="after")
    def closed(self) -> Self:
        parts = {p.part_id for p in self.parts}
        if not parts or len(parts) != len(self.parts):
            raise ValueError("分问重复或为空")
        order = {p.part_id: idx for idx, p in enumerate(self.parts)}
        for p in self.parts:
            if any(
                prev not in order or order[prev] >= order[p.part_id]
                for prev in p.prior_parts
            ):
                raise ValueError("禁止后问充当前问依赖")
        for graph in (self.card, self.assessment):
            if graph:
                longest_chain(graph)
        source = {x.ref: x for x in self.card + self.assessment}
        refs = [x for m in self.alignment for x in m.card + m.assessment]
        if len(refs) != len(source) or set(refs) != set(source):
            raise ValueError("映射必须完整且互斥")
        for route in self.routes:
            if route.part_id not in parts or any(
                ref not in source for ref in route.basis
            ):
                raise ValueError("路线来源缺失")
            if any(
                st.ref.part_id not in order
                or order[st.ref.part_id] > order[route.part_id]
                for st in route.steps
            ):
                raise ValueError("路线含未定问别或后问步骤")
            for st in route.steps:
                if st.ref.source_kind == "research_derivation":
                    if not route.basis:
                        raise ValueError("推导缺少依据")
                elif source.get(st.ref) != st:
                    raise ValueError("原文步骤不一致")
        for ref in [*refs, *(st.ref for r in self.routes for st in r.steps)]:
            if (
                ref.question_id != self.question_id
                or ref.question_input_hash != self.question_input_hash
                or ref.part_id not in parts | {"unassigned"}
            ):
                raise ValueError("引用越界")
        return self


class Entry(Record):
    version: Literal["research.v1"] = "research.v1"
    key: Name
    evidence: tuple[StepRef, ...] = Field(min_length=1)


class ConceptEntry(Entry):
    objects: Name
    quantifier: Name
    premise: Name
    conclusion: Name
    converse: TriBool
    scope: Scope
    textbook: Name
    prerequisites: tuple[str, ...]


class OperationEntry(Entry):
    input_form: Name
    action: Name
    output_form: Name
    restriction: Name
    branch: Name


class TransformEntry(Entry):
    clue: Name
    target: Name
    premise: Name
    direction: Direction
    relation: Name
    failure: Name
    alternative: Name
    concept: Name


class FamilyEntry(Entry):
    transform: Name
    necessary: Name
    variable: Name
    reversible: tuple[str, ...]
    non_equivalent: tuple[str, ...]
    boundary: Name
    counterexamples: tuple[StepRef, ...]
    structures: tuple[Name, ...]
    source_groups: tuple[Name, ...]
    independently_checked: TriBool
    status: Literal["case", "observation", "reusable"]

    @model_validator(mode="after")
    def admission(self) -> Self:
        if self.status == "reusable" and (
            len(set(self.structures)) < 3
            or len({r.question_id for r in self.evidence}) < 3
            or len(set(self.source_groups)) < 2
            or not self.counterexamples
            or self.independently_checked.value != "yes"
            or {r.question_id for r in self.counterexamples}
            & {r.question_id for r in self.evidence}
        ):
            raise ValueError("题族缺独立结构、卷组或边界对照")
        return self


class TeachingPathEntry(Entry):
    hint: Name
    basic: StepRef
    withdraw: StepRef
    transfer: StepRef
    boundary: StepRef
    activities: tuple[Name, Name, Name, Name]


class Grade(Record):
    knowledge: Level
    computation: Level
    thinking: Level
    label: Label


class Choice(Record):
    route_id: Name
    grade: Grade
    ordinary: bool
    cost: int
    domains: tuple[str, ...]


class PartEvaluation(Record):
    part_id: Name
    choices: tuple[Choice, ...]
    selected: str | None
    ties: tuple[str, ...]
    independent: Grade | Literal["不可独立评价", "待核"]
    hinted: Grade | None


class Scenario(Record):
    version: Literal["policy.v1"] = "policy.v1"
    context_id: Literal["g12_review"] = "g12_review"
    available_scope: Literal["hs_required_plus_selective"] = (
        "hs_required_plus_selective"
    )
    question_id: Name
    parts: tuple[PartEvaluation, ...]
    total: Grade | None
    raw_cost: int
    distinct_cost: int
    domains: tuple[str, ...]
    reason: str
