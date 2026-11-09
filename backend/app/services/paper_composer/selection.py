"""先固定精确去重代表，再按题型进行可重放的确定性选题。"""

import hashlib
from collections.abc import Sequence
from uuid import UUID

from app.schemas.paper_composer import Counts
from app.services.paper_composer.types import (
    QUESTION_KINDS,
    Candidate,
    CountRow,
    QuestionKind,
    ResultStatus,
    Selection,
)


def select_candidates(
    candidates: Sequence[Candidate], request: Counts, seed: str
) -> Selection:
    """仅去重题目ID及非空精确指纹；不足时保留实际数量与缺口。"""
    unique_by_id: dict[UUID, Candidate] = {}
    for candidate in candidates:
        previous = unique_by_id.get(candidate.question_id)
        if previous is not None and (
            previous.question_type != candidate.question_type
            or (previous.content_fingerprint or "")
            != (candidate.content_fingerprint or "")
        ):
            raise ValueError("同一题目ID的候选信息不一致")
        unique_by_id[candidate.question_id] = candidate

    by_kind: dict[QuestionKind, list[Candidate]] = {
        kind: [] for kind in QUESTION_KINDS
    }
    seen_fingerprints: set[str] = set()
    for candidate in sorted(unique_by_id.values(), key=lambda row: row.question_id):
        fingerprint = candidate.content_fingerprint
        if fingerprint:
            if fingerprint in seen_fingerprints:
                continue
            seen_fingerprints.add(fingerprint)
        by_kind[candidate.question_type].append(candidate)

    question_ids: list[UUID] = []
    counts: dict[QuestionKind, CountRow] = {}
    for kind in QUESTION_KINDS:
        ranked = sorted(
            by_kind[kind],
            key=lambda row: (
                hashlib.sha256(
                    f"composer-v1\0{seed}\0{row.question_id}".encode()
                ).digest(),
                row.question_id,
            ),
        )
        requested = getattr(request, kind)
        available = len(ranked)
        actual = min(requested, available)
        counts[kind] = CountRow(
            requested=requested,
            available=available,
            actual=actual,
            shortfall=requested - actual,
        )
        question_ids.extend(row.question_id for row in ranked[:actual])

    result_status: ResultStatus
    if not question_ids:
        result_status = "empty"
    elif any(row.shortfall for row in counts.values()):
        result_status = "partial"
    else:
        result_status = "complete"
    return Selection(
        question_ids=tuple(question_ids), counts=counts, result_status=result_status
    )
