"""固定去重代表、同权覆盖抽样和人工标签处置的纯函数。"""

from collections.abc import Sequence
from hashlib import sha256
from uuid import UUID

from app.schemas.difficulty_reference import (
    COVERAGE_AXES,
    CoverageSummary,
    ExclusionReason,
    HumanGrade,
    ReviewDisposition,
)
from app.services.difficulty_calibration.types import CoverageCandidate


def label_disposition(
    grade: HumanGrade,
    *,
    contaminated: bool,
    content_error: bool,
    solution_conflict: bool,
) -> tuple[ReviewDisposition, tuple[ExclusionReason, ...]]:
    reasons: list[ExclusionReason] = []
    if grade == "uncertain":
        reasons.append("uncertain")
    if contaminated:
        reasons.append("contaminated")
    if content_error:
        reasons.append("content_error")
    if solution_conflict:
        reasons.append("solution_conflict")
    return ("review_required" if reasons else "usable_development", tuple(reasons))


def _axis_strata(row: CoverageCandidate, axis: str) -> tuple[str, ...]:
    return (
        (row.question_type,)
        if axis == "question_type"
        else (row.strata.get(axis) or ("unknown",))
    )


def _coverage_tokens(row: CoverageCandidate) -> set[tuple[str, str]]:
    return {
        (axis, key)
        for axis in COVERAGE_AXES
        for key in _axis_strata(row, axis)
    }


def deduplicate_reference_candidates(
    candidates: Sequence[CoverageCandidate],
) -> tuple[CoverageCandidate, ...]:
    by_id: dict[UUID, CoverageCandidate] = {}
    for row in candidates:
        if row.question_id in by_id and by_id[row.question_id] != row:
            raise ValueError("同一候选ID存在冲突记录")
        by_id[row.question_id] = row
    result: list[CoverageCandidate] = []
    fingerprints: set[str] = set()
    for row in sorted(by_id.values(), key=lambda item: item.question_id):
        fingerprint = row.content_fingerprint or None
        if fingerprint and fingerprint in fingerprints:
            continue
        if fingerprint:
            fingerprints.add(fingerprint)
        result.append(row)
    return tuple(result)


def select_reference_candidates(
    candidates: Sequence[CoverageCandidate], *, seed: str, target_count: int = 20
) -> tuple[CoverageCandidate, ...]:
    if type(target_count) is not int or not 1 <= target_count <= 20:
        raise ValueError("抽样目标量必须为1至20的整数")
    if (
        not isinstance(seed, str)
        or len(seed) != 64
        or any(char not in "0123456789abcdef" for char in seed)
    ):
        raise ValueError("抽样种子必须为64位小写hex")
    remaining = list(deduplicate_reference_candidates(candidates))

    def rank(row: CoverageCandidate) -> tuple[str, UUID]:
        return (sha256(f"{seed}:{row.question_id}".encode()).hexdigest(), row.question_id)

    selected: list[CoverageCandidate] = []
    covered: set[tuple[str, str]] = set()
    while remaining and len(selected) < target_count:
        row = min(
            remaining,
            key=lambda item: (-len(_coverage_tokens(item) - covered), rank(item)),
        )
        selected.append(row)
        covered.update(_coverage_tokens(row))
        remaining.remove(row)
    return tuple(sorted(selected, key=rank))


def summarize_coverage(
    candidates: Sequence[CoverageCandidate], selected: Sequence[CoverageCandidate]
) -> list[CoverageSummary]:
    pool = deduplicate_reference_candidates(candidates)
    if (
        len({row.question_id for row in selected}) != len(selected)
        or any(row not in pool for row in selected)
    ):
        raise ValueError("样本不是固定去重候选的子集")
    result: list[CoverageSummary] = []
    for axis in COVERAGE_AXES:
        all_tokens = {token for row in pool for token in _axis_strata(row, axis)}
        selected_tokens = {token for row in selected for token in _axis_strata(row, axis)}
        result.append(CoverageSummary(
            axis=axis,
            candidate_strata_count=len(all_tokens),
            covered_strata_count=len(selected_tokens),
            uncovered_strata_count=len(all_tokens - selected_tokens),
            unknown_candidate_count=sum("unknown" in _axis_strata(row, axis) for row in pool),
            unknown_sample_count=sum("unknown" in _axis_strata(row, axis) for row in selected),
        ))
    return result
