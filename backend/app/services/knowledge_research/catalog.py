"""题族字典。S5-C 及既有研究默认读冻结版，后续版本须显式选择。

发布 JSONL 去掉 domain_name 和 empirical_s5b 后与签署的冻结数组逐条一致。
冻结文件 SHA-256 为 4f055440d561bf96f76a4bbb1d4a4dae0a3108d5ed0f52e396e7ef75ff3ca0f3。
编译字段来自 S5-C 签署的 s5c_final_evaluate.py 的 frozen()，原脚本 SHA-256
为 a2f0d79ce0e5498fb7386c0e11cf0fb4159470765ca9a31ae72569f0d516cc95。

字典同目录 artifacts.csv 记录 S0–S7 研究产物，s0_inputs.csv.gz 记录
S0 历史分表、补解析和归并三个上游目录（含同批辅助文件）。两表路径均相对
仓库根目录，大小为字节数，SHA-256 按文件原始字节计算。
"""

import json
from pathlib import Path
import re
from typing import Annotated, Literal, Self

from pydantic import Field, NonNegativeInt, ValidationError, model_validator

from .schemas import Name, Record

DATA = Path(__file__).resolve().parents[2] / "data" / "knowledge"
DICTIONARY = DATA / "s5b_20261220.jsonl"
DICTIONARY_V2 = DATA / "families_v2.jsonl"
DICTIONARY_V3 = DATA / "families_v3.jsonl"
DICTIONARY_V3_1 = DATA / "families_v3_1.jsonl"
DICTIONARY_V3_2 = DATA / "families_v3_2.jsonl"
DICTIONARY_V3_3 = DATA / "families_v3_3.jsonl"
JH_DICTIONARY_V1 = DATA / "jh_families_v1.jsonl"
JH_TEXTBOOK_CATALOG = (
    Path(__file__).resolve().parents[2] / "data" / "textbooks" / "sh_jh_math_v1.json"
)
Version = Literal["v1", "v2", "v3", "v3.1", "v3.2", "v3.3"]
JhVersion = Literal["v1"]
JhGrade = Literal["六上", "六下", "七上", "七下", "八上", "八下", "九上", "九下"]
Syllabus = Literal["in", "out", "unverified"]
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


class FamilyDefinition(Record):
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


class Family(FamilyDefinition):
    s3_frozen_status: Status | None = None
    s5b_frozen_status: Status
    empirical_s5b: DiscoveryStats = Field(
        description="S5-B 冻结发现集的题干规则命中数，不代表考频。合并后仍为原 ID 的历史值。"
    )

    @model_validator(mode="after")
    def consistent_stats(self) -> Self:
        if (
            self.empirical_s5b.family_id != self.family_id
            or self.empirical_s5b.status != self.s5b_frozen_status
        ):
            raise ValueError("发现集统计与冻结题族不一致")
        return self


class SyllabusDetail(Record):
    content: Name
    syllabus: Syllabus
    evidence: Name


class ReviewedFamily(FamilyDefinition):
    syllabus: Syllabus = Field(
        description="主题范围，部分方法的适用范围见 syllabus_details"
    )
    syllabus_details: tuple[SyllabusDetail, ...]
    status: Status = Field(description="复核状态，与历史冻结状态、课程范围独立")
    question_numbers: tuple[Annotated[str, Field(pattern=r"^#[1-9]\d*$")], ...]
    methods: tuple[Name, ...]
    knowledge_tags: tuple[Name, ...]

    @model_validator(mode="after")
    def check_scope(self) -> Self:
        if self.syllabus != "in" and not any(
            item.syllabus == self.syllabus for item in self.syllabus_details
        ):
            raise ValueError("超纲或待确认题族须说明依据")
        return self


class FamilyV2(ReviewedFamily, Family):
    pass


class TagClue(Record):
    """旧族的原始检索线索。命中只能提示方法或背景，不能独立决定目标族。"""

    source_id: Name
    name: Name
    aliases: tuple[Name, ...]
    rule: Rule
    tags: tuple[Name, ...] = Field(min_length=1)


class FamilyV3(ReviewedFamily):
    method_tags: tuple[Name, ...]
    framing_tags: tuple[Name, ...]
    tag_clues: tuple[TagClue, ...] = ()
    # 新增族没有历史冻结记录。
    s3_frozen_status: Status | None = None
    s5b_frozen_status: Status | None = None
    empirical_s5b: DiscoveryStats | None = None

    @model_validator(mode="after")
    def check_v3(self) -> Self:
        tags = self.method_tags + self.framing_tags
        if len(set(tags)) != len(tags) or any(t != t.strip() for t in tags):
            raise ValueError("题族属性重复或带首尾空白")
        for clue in self.tag_clues:
            if not set(clue.tags).issubset(tags):
                raise ValueError("识别线索必须指向本族的属性")
            clue.rule.compile()
        if self.empirical_s5b is None:
            if self.s5b_frozen_status or self.s3_frozen_status:
                raise ValueError("缺少冻结统计")
        elif (
            self.empirical_s5b.family_id != self.family_id
            or self.empirical_s5b.status != self.s5b_frozen_status
        ):
            raise ValueError("发现集统计与冻结题族不一致")
        return self


class CoAssignment(Record):
    family_id: Name
    when: Name
    annotation_count: NonNegativeInt = Field(description="四方同一人同一问共选次数")
    rule_count: NonNegativeInt = Field(description="125 卷按小问去重的规则共命中数")


class FamilyV32(FamilyV3):
    co_assign: tuple[CoAssignment, ...]


class JuniorFamilyV1(FamilyV32):
    grade_levels: tuple[JhGrade, ...] = Field(min_length=1)
    exam_positions: tuple[Name, ...] = ()
    old_textbook_section: str = ""


def load_jh_textbook_node_ids(path: Path | None = None) -> set[str]:
    target = path or JH_TEXTBOOK_CATALOG
    payload = json.loads(target.read_text(encoding="utf-8"))
    return {node["id"] for node in payload["nodes"]}


def load_jh_families(
    path: Path | None = None,
    *,
    version: JhVersion = "v1",
    textbook_path: Path | None = None,
) -> tuple[dict[str, dict], list[dict], set[str]]:
    """加载上海初中数学题族字典，校验契约、兼标对称性与教材节点归属。"""
    sources = {
        "v1": (JH_DICTIONARY_V1, JuniorFamilyV1),
    }
    if version not in sources:
        raise ValueError(f"未知初中题族字典版本 {version}")
    default, schema = sources[version]
    path = path or default
    valid_nodes = load_jh_textbook_node_ids(textbook_path)
    by_id = {}
    reusable = set()
    with path.open(encoding="utf-8") as source:
        for line, raw in enumerate(source, 1):
            if not raw.strip():
                continue
            try:
                family = schema.model_validate_json(raw, strict=True)
                compiled = family.executable_rule.compile()
            except (ValidationError, re.error) as exc:
                raise ValueError(f"{path.name} 第 {line} 行无效，{exc}") from exc
            key = family.family_id
            if key in by_id:
                raise ValueError(f"{path.name} 第 {line} 行题族重复 {key}")
            if family.knowledge_ids:
                missing = [k for k in family.knowledge_ids if k not in valid_nodes]
                if missing:
                    raise ValueError(
                        f"{path.name} 第 {line} 行 {key} 含未知教材节点 {missing}"
                    )
            by_id[key] = family.model_dump(mode="json", exclude_unset=True) | {
                "_compiled": compiled
            }
            if family.status == "reusable":
                reusable.add(key)
    check_cross_links(by_id)
    if not by_id:
        raise ValueError(f"{path.name} 初中题族字典为空")
    return by_id, list(by_id.values()), reusable


def check_cross_links(by_id):
    links = {}
    for key, family in by_id.items():
        for item in family["co_assign"]:
            other = item["family_id"]
            if other == key or other not in by_id or (key, other) in links:
                raise ValueError(f"无效或重复的兼标题族 {key} / {other}")
            if not (item["annotation_count"] or item["rule_count"]):
                raise ValueError(f"兼标缺少证据 {key} / {other}")
            links[key, other] = (
                item["when"],
                item["annotation_count"],
                item["rule_count"],
            )
    for (key, other), detail in links.items():
        if links.get((other, key)) != detail:
            raise ValueError(f"兼标关系不对称 {key} / {other}")


def load_s5b(
    path: Path | None = None, *, version: Version = "v1"
) -> tuple[dict[str, dict], list[dict], set[str]]:
    """返回索引、全部候选、可复用 ID。所有版本均不按课程范围过滤。"""
    sources = {
        "v1": (DICTIONARY, Family),
        "v2": (DICTIONARY_V2, FamilyV2),
        "v3": (DICTIONARY_V3, FamilyV3),
        "v3.1": (DICTIONARY_V3_1, FamilyV3),
        "v3.2": (DICTIONARY_V3_2, FamilyV32),
        "v3.3": (DICTIONARY_V3_3, FamilyV32),
    }
    if version not in sources:
        raise ValueError(f"未知题族字典版本 {version}")
    default, schema = sources[version]
    path = path or default
    by_id = {}
    reusable = set()
    with path.open(encoding="utf-8") as source:
        for line, raw in enumerate(source, 1):
            try:
                family = schema.model_validate_json(raw, strict=True)
                compiled = family.executable_rule.compile()
            except (ValidationError, re.error) as exc:
                raise ValueError(f"{path.name} 第 {line} 行无效，{exc}") from exc
            key = family.family_id
            if key in by_id:
                raise ValueError(f"{path.name} 第 {line} 行题族重复 {key}")
            by_id[key] = family.model_dump(mode="json", exclude_unset=True) | {
                "_compiled": compiled
            }
            status = (
                family.status
                if isinstance(family, ReviewedFamily)
                else family.s5b_frozen_status
            )
            if status == "reusable":
                reusable.add(key)
    expected = {"v2": 251, "v3": 245, "v3.1": 245, "v3.2": 245, "v3.3": 246}
    if schema is FamilyV32:
        check_cross_links(by_id)
    if version in expected and len(by_id) != expected[version]:
        raise ValueError(f"{version} 题族数量异常，共 {len(by_id)} 族")
    if version == "v1" and (len(by_id) != 288 or len(reusable) != 276):
        raise ValueError(
            f"S5-B 题族数量异常，共 {len(by_id)} 族，可复用 {len(reusable)} 族"
        )
    return by_id, list(by_id.values()), reusable
