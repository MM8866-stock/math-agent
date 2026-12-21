"""S5-B 发布字典。保留讲义证据与发现集统计，按原冻结字段编译规则。"""

from pathlib import Path
import re
from typing import Literal, Self

from pydantic import NonNegativeInt, ValidationError, model_validator

from .schemas import Name, Record

DATA = Path(__file__).resolve().parents[2] / "data" / "knowledge"
DICTIONARY = DATA / "s5b_20261220.jsonl"
Status = Literal["reusable", "case", "observation", "handout_only"]


class Dimensions(Record):
    object: Name
    condition_structure: Name
    target: Name
    quantifier_logic: Name
    core_transform: Name
    method: Name
    operations: tuple[Name, ...]


class MathContract(Record):
    cue: Name
    premise: Name
    direction: Name
    invariant_proof: Name
    surface_variants: tuple[Name, ...]
    failure_boundary: Name
    alternative_route: Name
    handout_errata_fixed: Name


class Evidence(Record):
    source_id: Name
    group: Name
    view_link: str
    handout: Name | None = None
    loc: Name | None = None
    role: Name | None = None


class Rule(Record):
    priority: int
    part_condition_regex: Name
    full_part_regex: Name
    exclude_stem_regex: str | None
    step_evidence_regex: Name
    premise_regex: Name
    counterexample_stem_regex: str | None
    counterexample_reject_regex: str | None
    counterexample_reason: str

    def compile(self) -> dict:
        # S5-C frozen() 对缺省的排除和反例表达式不做匹配。
        return {
            "priority": self.priority,
            "cond": re.compile(self.part_condition_regex),
            "full": re.compile(self.full_part_regex),
            "excl": re.compile(self.exclude_stem_regex)
            if self.exclude_stem_regex
            else None,
            "step": re.compile(self.step_evidence_regex),
            "prem": re.compile(self.premise_regex),
            "ce_stem": re.compile(self.counterexample_stem_regex)
            if self.counterexample_stem_regex
            else None,
            "ce_rej": re.compile(self.counterexample_reject_regex)
            if self.counterexample_reject_regex
            else None,
            "ce_reason": self.counterexample_reason,
        }


class DiscoveryStats(Record):
    family_id: Name
    is_s5b_new: bool
    status: Status
    discovery_questions: NonNegativeInt
    discovery_unexposed_questions: NonNegativeInt
    discovery_clusters: NonNegativeInt
    discovery_papers: NonNegativeInt
    exam_question_breakdown: dict[Name, NonNegativeInt]
    sample_question_numbers: tuple[Name, ...]


class Family(Record):
    family_id: Name
    topic: Name
    canonical_name: Name
    handout_aliases: tuple[Name, ...]
    independent_series: tuple[Name, ...]
    consensus_level: Name
    handout_claimed_priority: Name
    textbook_section: Name
    knowledge_ids: tuple[Name, ...] | None = None
    seven_dimensions: Dimensions
    math_contract: MathContract
    handout_evidence: tuple[Evidence, ...]
    executable_rule: Rule
    domain_id: Name
    domain_name: Name
    phase: Name
    s3_frozen_status: Status | None = None
    s5b_frozen_status: Status
    empirical_s5b: DiscoveryStats

    @model_validator(mode="after")
    def consistent_stats(self) -> Self:
        if (
            self.empirical_s5b.family_id != self.family_id
            or self.empirical_s5b.status != self.s5b_frozen_status
        ):
            raise ValueError("发现集统计与冻结题族不一致")
        return self


def load_s5b(path: Path = DICTIONARY) -> tuple[dict[str, dict], list[dict], set[str]]:
    """按原 assess_part_14m 的参数顺序返回索引、全部候选、可复用 ID。"""
    by_id = {}
    reusable = set()
    with path.open(encoding="utf-8") as source:
        for line, raw in enumerate(source, 1):
            try:
                family = Family.model_validate_json(raw, strict=True)
                compiled = family.executable_rule.compile()
            except (ValidationError, re.error) as exc:
                raise ValueError(f"{path.name} 第 {line} 行无效，{exc}") from exc
            key = family.family_id
            if key in by_id:
                raise ValueError(f"{path.name} 第 {line} 行题族重复 {key}")
            by_id[key] = family.model_dump(mode="json", exclude_unset=True) | {
                "_compiled": compiled
            }
            if family.s5b_frozen_status == "reusable":
                reusable.add(key)
    if len(by_id) != 288 or len(reusable) != 276:
        raise ValueError(
            f"S5-B 题族数量异常，共 {len(by_id)} 族，可复用 {len(reusable)} 族"
        )
    return by_id, list(by_id.values()), reusable
