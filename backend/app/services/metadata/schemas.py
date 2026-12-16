"""模型输出的本地严格校验：不信任模型自述的结构、目录 ID 与证据引用。

这里的校验只依赖注入的目录快照（stable_id → category）与难度维度 key，不做数据库
查询；人工替换路径在 `application.py` 里另有一次基于已发布目录的校验，两者规则一致。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Mapping, Sequence

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from app.services.metadata.matrix import MATRIX_KEYS
from app.services.metadata.snapshot import MetadataRunFailure

KNOWLEDGE_ROLES = ("core", "tool", "auxiliary")
EVIDENCE_TYPES = ("source", "derived")
DIFFICULTY_LEVELS = ("L0", "L1", "L2", "L3", "L4")
ISSUE_TYPES = (
    "missing_solution",
    "ambiguous_scope",
    "catalog_unmatched",
    "source_tag_conflict",
    "image_missing",
    "uncertain_dimension",
    "duplicate_scoring",
    "evidence_gap",
)
ISSUE_SEVERITIES = ("low", "medium", "high")
_STEP_ID_PATTERN = r"^[A-Za-z0-9_.:-]{1,64}$"


def invalid(message: str, **details: object) -> MetadataRunFailure:
    """结构不合法：可由一次结构修复重试。"""

    return MetadataRunFailure(
        "metadata_output_invalid", message, details=details, repairable=True
    )


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Facts(_Strict):
    goal: str = Field(max_length=2000)
    conditions: list[str] = Field(default_factory=list, max_length=64)
    missing: list[str] = Field(default_factory=list, max_length=64)
    contradictions: list[str] = Field(default_factory=list, max_length=64)

    @field_validator("goal")
    @classmethod
    def _non_empty_goal(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("facts.goal must not be blank")
        return value


class Step(_Strict):
    id: str = Field(pattern=_STEP_ID_PATTERN)
    action: str = Field(max_length=2000)
    depends_on: list[str] = Field(default_factory=list, max_length=32)
    evidence_type: Literal["source", "derived"] = "derived"
    evidence_refs: list[str] = Field(default_factory=list, max_length=32)


class TagEntry(_Strict):
    stable_id: str = Field(max_length=128)
    category: str = Field(max_length=32)
    sub_question: str | None = Field(default=None, max_length=64)
    evidence_type: Literal["source", "derived"] = "source"
    evidence_refs: list[str] = Field(default_factory=list, max_length=32)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)


class KnowledgeEntry(TagEntry):
    role: str = Field(max_length=32)


class UnmappedConcept(_Strict):
    name: str = Field(max_length=256)
    evidence_refs: list[str] = Field(default_factory=list, max_length=32)
    candidates: list[str] = Field(default_factory=list, max_length=16)


class DimensionResult(_Strict):
    level: str | None = Field(default=None, max_length=8)
    uncertain: bool = False
    evidence_type: Literal["source", "derived"] | None = None
    evidence_refs: list[str] = Field(default_factory=list, max_length=32)
    note: str | None = Field(default=None, max_length=1000)


class Issue(_Strict):
    type: str = Field(max_length=64)
    severity: str = Field(max_length=16)
    fields: list[str] = Field(default_factory=list, max_length=32)
    reason: str = Field(max_length=2000)
    action: str = Field(max_length=2000)


class SourceTagCheck(_Strict):
    present: bool
    value: str | None = Field(default=None, max_length=512)
    verdict: Literal["accepted", "unmatched", "conflict"]
    reason: str | None = Field(default=None, max_length=2000)


class AnalysisPayload(_Strict):
    assessment_scope: Literal["hs_required", "hs_required_plus_selective"] | None = None
    facts: Facts
    steps: list[Step] = Field(default_factory=list, max_length=64)
    knowledge: list[KnowledgeEntry] = Field(default_factory=list, max_length=64)
    methods: list[TagEntry] = Field(default_factory=list, max_length=64)
    pitfalls: list[TagEntry] = Field(default_factory=list, max_length=64)
    unmapped_concepts: list[UnmappedConcept] = Field(default_factory=list, max_length=64)
    difficulty: dict[str, DimensionResult]
    issues: list[Issue] = Field(default_factory=list, max_length=64)
    source_tag_check: SourceTagCheck


class ReviewPayload(_Strict):
    scope: list[str] = Field(default_factory=list, max_length=32)
    accepted: bool
    corrected: AnalysisPayload | None = None
    remaining_conflicts: list[str] = Field(default_factory=list, max_length=32)


@dataclass(frozen=True)
class ValidatedAnalysis:
    """本地校验后的分析结果；结构已可直接用于计分与投影。"""

    payload: dict
    knowledge_entries: list[dict]
    difficulty_levels: dict
    issues: list[dict]
    unmapped_concepts: list[dict]
    source_tag_check: dict
    needs_review: bool
    evidence_index: list[str]


def allowed_evidence_refs(step_ids: Sequence[str], figure_positions: Sequence[int]) -> set[str]:
    refs = {"stem", "options", "answer", "solution", *step_ids}
    refs.update(f"figure:{position}" for position in figure_positions)
    return refs


def _check_step_graph(steps: Sequence[Step]) -> list[str]:
    ids = [step.id for step in steps]
    if len(ids) != len(set(ids)):
        raise invalid("步骤 ID 必须唯一")
    dependencies = {step.id: set(step.depends_on) for step in steps}
    known = set(ids)
    for step_id, depends_on in dependencies.items():
        unknown = sorted(depends_on - known)
        if unknown:
            raise invalid("步骤依赖引用了不存在的步骤", step=step_id, unknown=unknown)
        if step_id in depends_on:
            raise invalid("步骤不能依赖自身", step=step_id)
    # 依赖无环：深度优先搜索，遇到回边即失败。
    state: dict[str, int] = {}

    def visit(node: str) -> None:
        if state.get(node) == 1:
            raise invalid("步骤依赖存在环", step=node)
        if state.get(node) == 2:
            return
        state[node] = 1
        for parent in dependencies[node]:
            visit(parent)
        state[node] = 2

    for step_id in ids:
        visit(step_id)
    return ids


def _check_tag_entries(
    entries: Sequence[TagEntry],
    *,
    expected_category: str,
    catalog_categories: Mapping[str, str],
    allowed_refs: set[str],
    source_refs: set[str] | None = None,
) -> None:
    for entry in entries:
        catalog_category = catalog_categories.get(entry.stable_id)
        if catalog_category is None:
            raise invalid(
                "目录 ID 不存在", stable_id=entry.stable_id, category=expected_category
            )
        if entry.category != catalog_category:
            raise invalid(
                "目录类别与目录不一致",
                stable_id=entry.stable_id,
                declared=entry.category,
                catalog=catalog_category,
            )
        if source_refs is not None:
            if entry.category != expected_category:
                raise invalid("条目类别与所属数组不一致", stable_id=entry.stable_id, expected=expected_category)
            if not entry.evidence_refs:
                raise invalid("知识点与方法需要证据引用", stable_id=entry.stable_id)
            if entry.evidence_type == "source" and set(entry.evidence_refs) - source_refs:
                raise invalid("原文证据只能引用本题已有的原始输入", stable_id=entry.stable_id)
        if (
            expected_category == "knowledge"
            and isinstance(entry, KnowledgeEntry)
            and entry.role not in KNOWLEDGE_ROLES
        ):
            raise invalid(
                "知识点角色不合法",
                stable_id=entry.stable_id,
                allowed=list(KNOWLEDGE_ROLES),
            )
        unresolved = sorted(set(entry.evidence_refs) - allowed_refs)
        if unresolved:
            raise invalid(
                "证据引用无法解析", stable_id=entry.stable_id, unresolved=unresolved
            )


def _check_difficulty(
    results: Mapping[str, DimensionResult], dimension_keys: Sequence[str], allowed_refs: set[str],
    source_refs: set[str],
) -> None:
    expected = set(dimension_keys)
    provided = set(results)
    if expected - provided:
        raise invalid("缺少必需维度", missing=sorted(expected - provided))
    if provided - expected:
        raise invalid("出现未定义的维度", unexpected=sorted(provided - expected))
    for key, result in results.items():
        if expected == set(MATRIX_KEYS):
            if result.evidence_type == "source" and set(result.evidence_refs) - source_refs:
                raise invalid("原文难度证据只能引用本题已有的原始输入", dimension=key)
            if not (result.note or "").strip():
                raise invalid("三维难度缺少判断依据", dimension=key)
            if not result.uncertain and (not result.evidence_type or not result.evidence_refs):
                raise invalid("三维难度缺少证据引用", dimension=key)
        if result.uncertain and result.level is not None:
            raise invalid("uncertain 维度不能同时给出等级", dimension=key)
        if not result.uncertain and result.level not in DIFFICULTY_LEVELS:
            raise invalid(
                "难度等级不合法",
                dimension=key,
                allowed=list(DIFFICULTY_LEVELS),
            )
        unresolved = sorted(set(result.evidence_refs) - allowed_refs)
        if unresolved:
            raise invalid("难度证据引用无法解析", dimension=key, unresolved=unresolved)


def _check_issues(issues: Sequence[Issue]) -> None:
    for issue in issues:
        if issue.type not in ISSUE_TYPES:
            raise invalid("问题类型不合法", allowed=list(ISSUE_TYPES), value=issue.type)
        if issue.severity not in ISSUE_SEVERITIES:
            raise invalid("问题严重度不合法", allowed=list(ISSUE_SEVERITIES))


def _parse[Payload: BaseModel](model: type[Payload], raw: object) -> Payload:
    if isinstance(raw, str):
        import json

        try:
            raw = json.loads(raw)
        except json.JSONDecodeError as exc:
            raise invalid("模型输出不是合法 JSON") from exc
    if not isinstance(raw, dict):
        raise invalid("模型输出必须是 JSON 对象")
    try:
        return model.model_validate(raw)
    except ValidationError as exc:
        raise invalid("模型输出结构不符合契约", errors=exc.errors(include_url=False)) from exc


def validate_analysis_payload(
    raw: object,
    *,
    catalog_categories: Mapping[str, str],
    dimension_keys: Sequence[str],
    figure_positions: Sequence[int] = (),
    source_refs: Sequence[str] | None = None,
) -> ValidatedAnalysis:
    """严格校验首轮分析结果（目录 ID、类别、角色、依赖、证据、维度、问题项）。"""

    payload = _parse(AnalysisPayload, raw)
    matrix = set(dimension_keys) == set(MATRIX_KEYS)
    if matrix:
        if "assessment_scope" not in payload.model_fields_set:
            raise invalid("缺少课程范围判断，无法判断时请显式填 null")
        missing = {"knowledge", "methods"} - payload.model_fields_set
        if missing:
            raise invalid("请分别返回知识点和解题方法数组，确无适用条目时填 []", missing=sorted(missing))
    step_ids = _check_step_graph(payload.steps)
    allowed_refs = allowed_evidence_refs(step_ids, figure_positions)
    sources = set(source_refs) if source_refs is not None else allowed_evidence_refs((), figure_positions)
    analysis_refs = sources.union(step_ids) if matrix else allowed_refs
    for step in payload.steps:
        step_refs = sources if matrix and step.evidence_type == "source" else analysis_refs
        unresolved = sorted(set(step.evidence_refs) - step_refs)
        if unresolved:
            raise invalid("步骤证据引用无法解析", step=step.id, unresolved=unresolved)
    _check_tag_entries(
        payload.knowledge,
        expected_category="knowledge",
        catalog_categories=catalog_categories,
        allowed_refs=analysis_refs,
        source_refs=sources if matrix else None,
    )
    _check_tag_entries(
        payload.methods,
        expected_category="method",
        catalog_categories=catalog_categories,
        allowed_refs=analysis_refs,
        source_refs=sources if matrix else None,
    )
    _check_tag_entries(
        payload.pitfalls,
        expected_category="pitfall",
        catalog_categories=catalog_categories,
        allowed_refs=allowed_refs,
    )
    for concept in payload.unmapped_concepts:
        unresolved = sorted(set(concept.evidence_refs) - allowed_refs)
        if unresolved:
            raise invalid("未匹配概念的证据引用无法解析", concept=concept.name)
        unknown_candidates = sorted(
            candidate
            for candidate in concept.candidates
            if candidate not in catalog_categories
        )
        if unknown_candidates:
            raise invalid(
                "未匹配概念的候选 ID 不在目录中", candidates=unknown_candidates
            )
    _check_difficulty(payload.difficulty, dimension_keys, analysis_refs, sources)
    _check_issues(payload.issues)

    knowledge_entries = [
        {
            "stable_id": entry.stable_id,
            "category": entry.category,
            "role": entry.role,
            "sub_question": entry.sub_question,
            "evidence": [
                {"type": entry.evidence_type, "ref": ref}
                for ref in entry.evidence_refs
            ],
            "confidence": entry.confidence,
        }
        for entry in payload.knowledge
    ]
    difficulty_levels: dict[str, dict] = {}
    for key, result in payload.difficulty.items():
        entry: dict = {"uncertain": result.uncertain}
        if not result.uncertain:
            entry["level"] = result.level
        entry["evidence_type"] = result.evidence_type
        entry["evidence_ref"] = result.evidence_refs[0] if result.evidence_refs else None
        if result.note:
            entry["note"] = result.note
        difficulty_levels[key] = entry

    issues = [issue.model_dump(mode="json") for issue in payload.issues]
    unmapped = [
        concept.model_dump(mode="json") for concept in payload.unmapped_concepts
    ]
    source_tag_check = payload.source_tag_check.model_dump(mode="json")
    needs_review = (
        any(issue["severity"] in {"medium", "high"} for issue in issues)
        or bool(unmapped)
        or source_tag_check["verdict"] in {"unmatched", "conflict"}
        or any(result.uncertain for result in payload.difficulty.values())
        or not knowledge_entries
        or (matrix and payload.assessment_scope is None)
    )
    return ValidatedAnalysis(
        payload=payload.model_dump(mode="json"),
        knowledge_entries=knowledge_entries,
        difficulty_levels=difficulty_levels,
        issues=issues,
        unmapped_concepts=unmapped,
        source_tag_check=source_tag_check,
        needs_review=needs_review,
        evidence_index=sorted(allowed_refs),
    )


def validate_review_payload(
    raw: object,
    *,
    catalog_categories: Mapping[str, str],
    dimension_keys: Sequence[str],
    figure_positions: Sequence[int] = (),
    source_refs: Sequence[str] | None = None,
) -> tuple[dict, ValidatedAnalysis | None]:
    """校验定向复核结果；``corrected`` 存在时按同一套规则严格校验。"""

    payload = _parse(ReviewPayload, raw)
    corrected = None
    if payload.corrected is not None:
        corrected = validate_analysis_payload(
            payload.corrected.model_dump(mode="json", exclude_unset=True),
            catalog_categories=catalog_categories,
            dimension_keys=dimension_keys,
            figure_positions=figure_positions,
            source_refs=source_refs,
        )
    return (
        {
            "scope": payload.scope,
            "accepted": payload.accepted,
            "remaining_conflicts": payload.remaining_conflicts,
        },
        corrected,
    )
