"""从真实题库收集完整候选，按已确认、可复核的同版本知识证据匹配。"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    MetadataTaxonomyEntry,
    MetadataTaxonomyVersion,
    Question,
    QuestionMetadataAssessment,
    QuestionMetadataRun,
)
from app.schemas.difficulty_reference import CourseScope
from app.schemas.paper_composer import ComposerConditions
from app.services.metadata.snapshot import current_snapshot_hash
from app.services.paper_composer.eligibility import (
    base_exclusion_reason,
    has_verified_stem,
    normalized_text,
    valid_digest,
)
from app.services.paper_composer.estimated_difficulty import estimated_difficulty_basis, estimated_rubric
from app.services.paper_composer.types import Candidate, CandidatePool, QuestionKind
from app.utils.errors import BusinessError, ErrorCode

_COURSE_SCOPES = frozenset({"hs_required", "hs_required_plus_selective"})
_ENTRY_SCOPES = _COURSE_SCOPES | {"tool_prerequisite"}
_KNOWLEDGE_ROLES = frozenset({"core", "tool", "auxiliary"})


def _invalid_scope() -> BusinessError:
    return BusinessError(ErrorCode.VALIDATION_ERROR, "请选择已发布高中数学目录中的有效知识点")


def is_eligible_taxonomy(version: MetadataTaxonomyVersion | None) -> bool:
    """选题和页面选项共用资格，不把发布状态当成课程范围的充分证据。"""
    return (
        version is not None
        and normalized_text(version.subject) == "math"
        and version.status == "published"
        and version.published_at is not None
        and valid_digest(version.content_hash)
        and isinstance(version.course_scopes, list)
        and bool(version.course_scopes)
        and all(isinstance(scope, str) and scope in _COURSE_SCOPES for scope in version.course_scopes)
    )


def is_eligible_knowledge_entry(entry: MetadataTaxonomyEntry) -> bool:
    """只允许有明确课程归属的正式知识点，方法和易错点不是选题范围。"""
    return (
        isinstance(entry.stable_id, str)
        and bool(entry.stable_id.strip())
        and entry.category == "knowledge"
        and entry.course_scope in _ENTRY_SCOPES
    )


async def _selected_scope(
    db: AsyncSession, conditions: ComposerConditions,
) -> tuple[MetadataTaxonomyVersion, dict[str, MetadataTaxonomyEntry], set[str], dict[str, Any]]:
    version = await db.get(MetadataTaxonomyVersion, conditions.taxonomy_version_id)
    if version is None or not is_eligible_taxonomy(version):
        raise _invalid_scope()
    rows = (await db.scalars(
        select(MetadataTaxonomyEntry)
        .where(MetadataTaxonomyEntry.taxonomy_version_id == version.id)
        .order_by(MetadataTaxonomyEntry.stable_id)
    )).all()
    entries = {entry.stable_id: entry for entry in rows}
    requested = set(conditions.knowledge_ids)
    if not requested or any(
        not isinstance(stable_id, str)
        or not stable_id.strip()
        or stable_id not in entries
        or not is_eligible_knowledge_entry(entries[stable_id])
        for stable_id in requested
    ):
        raise _invalid_scope()
    children: dict[str, list[str]] = defaultdict(list)
    for entry in rows:
        if entry.parent_stable_id is not None:
            children[entry.parent_stable_id].append(entry.stable_id)
    visited: set[str] = set()
    pending = list(requested)
    while pending:
        stable_id = pending.pop()
        if stable_id in visited:
            continue
        visited.add(stable_id)
        pending.extend(children.get(stable_id, ()))
    expanded = {stable_id for stable_id in visited if is_eligible_knowledge_entry(entries[stable_id])}
    return version, entries, expanded, {
        "subject": "math", "stage": "high_school", "knowledge_mode": "selected",
        "taxonomy_version_id": version.id, "taxonomy_version_key": version.version_key,
        "taxonomy_content_hash": version.content_hash,
        "selected_knowledge_ids": sorted(requested), "expanded_knowledge_ids": sorted(expanded),
    }


async def _assessment_course(
    db: AsyncSession, question: Question, assessment: QuestionMetadataAssessment,
) -> str | None:
    if assessment.source not in {"model", "manual", "legacy"}:
        return None
    computed = assessment.computed_result
    computed_scope = None
    if isinstance(computed, dict) and "course_scope" in computed:
        computed_scope = computed["course_scope"]
        if not isinstance(computed_scope, str) or computed_scope not in _COURSE_SCOPES:
            return None
    run_scope = None
    if assessment.run_id is not None:
        run = await db.get(QuestionMetadataRun, assessment.run_id)
        if run is None or run.question_id != question.id or run.course_scope not in _COURSE_SCOPES:
            return None
        run_scope = run.course_scope
    elif assessment.source == "model":
        return None
    if run_scope is not None and computed_scope is not None and run_scope != computed_scope:
        return None
    return run_scope or computed_scope


async def _knowledge_basis(
    db: AsyncSession,
    question: Question,
    version: MetadataTaxonomyVersion,
    entries: dict[str, MetadataTaxonomyEntry],
    expanded: set[str],
) -> tuple[dict[str, Any] | None, str | None]:
    if question.knowledge_review_status != "confirmed":
        return None, "knowledge_not_confirmed"
    if question.knowledge_applicability != "current":
        return None, "knowledge_not_current"
    assessment = (
        await db.get(QuestionMetadataAssessment, question.current_knowledge_assessment_id)
        if question.current_knowledge_assessment_id is not None else None
    )
    if assessment is None or assessment.question_id != question.id:
        return None, "knowledge_assessment_untrusted"
    if (
        assessment.taxonomy_version_id != version.id
        or not valid_digest(assessment.taxonomy_content_hash)
        or assessment.taxonomy_content_hash != version.content_hash
    ):
        return None, "knowledge_taxonomy_mismatch"
    course = await _assessment_course(db, question, assessment)
    if course is None or course not in version.course_scopes:
        return None, "knowledge_course_untrusted"
    if not valid_digest(assessment.input_hash) or assessment.input_hash != await current_snapshot_hash(
        db, question, course_scope=course,
    ):
        return None, "knowledge_input_stale"
    result = assessment.knowledge_result
    raw_entries = result.get("entries") if isinstance(result, dict) else None
    if not isinstance(raw_entries, list):
        return None, "knowledge_result_untrusted"
    matched: set[tuple[str, str, str]] = set()
    for raw in raw_entries:
        if not isinstance(raw, dict) or not isinstance(raw.get("stable_id"), str):
            return None, "knowledge_result_untrusted"
        entry = entries.get(raw["stable_id"])
        if entry is None or raw.get("category") != entry.category or entry.course_scope not in _ENTRY_SCOPES:
            return None, "knowledge_result_untrusted"
        if entry.category != "knowledge":
            continue
        role = raw.get("role")
        if not isinstance(role, str) or role not in _KNOWLEDGE_ROLES:
            return None, "knowledge_result_untrusted"
        if entry.stable_id not in expanded:
            continue
        if course == "hs_required" and entry.course_scope == "hs_required_plus_selective":
            continue
        matched.add((entry.stable_id, role, entry.course_scope))
    if not matched:
        return None, "knowledge_not_matched"
    return {
        "assessment_id": assessment.id, "source": assessment.source,
        "input_hash": assessment.input_hash, "course_scope": course,
        "taxonomy_version_id": version.id, "taxonomy_content_hash": version.content_hash,
        "review_status": question.knowledge_review_status,
        "knowledge_applicability": question.knowledge_applicability,
        "matched_knowledge": [{
            "stable_id": stable_id, "category": "knowledge", "role": role,
            "course_scope": entry_scope,
        } for stable_id, role, entry_scope in sorted(matched)],
    }, None


async def reference_knowledge_basis(
    db: AsyncSession, *, question: Question, course_scope: CourseScope,
) -> dict[str, Any] | None:
    """Reuse verified knowledge evidence, retaining explicit sub-question identities.

    The returned course is the assessment's verified course. A required-only
    caller can therefore exclude a trusted selective assessment rather than
    mistakenly treating the course conflict as unknown evidence.
    """
    if course_scope not in _COURSE_SCOPES:
        raise _invalid_scope()
    if (
        question.knowledge_review_status != "confirmed"
        or question.knowledge_applicability != "current"
        or question.current_knowledge_assessment_id is None
    ):
        return None
    assessment = await db.get(
        QuestionMetadataAssessment, question.current_knowledge_assessment_id,
    )
    if (
        assessment is None
        or assessment.question_id != question.id
        or assessment.taxonomy_version_id is None
    ):
        return None
    version = await db.get(MetadataTaxonomyVersion, assessment.taxonomy_version_id)
    if not is_eligible_taxonomy(version):
        return None
    rows = (await db.scalars(
        select(MetadataTaxonomyEntry)
        .where(MetadataTaxonomyEntry.taxonomy_version_id == version.id)
        .order_by(MetadataTaxonomyEntry.stable_id),
    )).all()
    entries = {entry.stable_id: entry for entry in rows}
    expanded = {
        entry.stable_id for entry in rows if is_eligible_knowledge_entry(entry)
    }
    basis, _ = await _knowledge_basis(db, question, version, entries, expanded)
    if basis is None:
        return None
    matched = {
        (row["stable_id"], row["role"], row["course_scope"])
        for row in basis["matched_knowledge"]
    }
    explicit: set[tuple[str, str, str, str | None]] = set()
    sub_questions: set[str] = set()
    for raw in assessment.knowledge_result["entries"]:
        sub_question = raw.get("sub_question")
        if sub_question is not None and (
            not isinstance(sub_question, str) or len(sub_question) > 64
        ):
            return None
        sub_question = (sub_question.strip() or None) if sub_question is not None else None
        identity = (raw["stable_id"], raw.get("role"), entries[raw["stable_id"]].course_scope)
        if identity not in matched:
            continue
        stable_id, role, entry_scope = identity
        explicit.add((stable_id, role, entry_scope, sub_question))
        if sub_question is not None:
            sub_questions.add(sub_question)
    return {
        **basis,
        "question_version": question.version,
        "matched_knowledge": [{
            "stable_id": stable_id, "category": "knowledge", "role": role,
            "course_scope": entry_scope, "sub_question": sub_question,
        } for stable_id, role, entry_scope, sub_question in sorted(
            explicit, key=lambda row: (row[0], row[1], row[2], row[3] or ""),
        )],
        "sub_questions": sorted(sub_questions),
    }


async def eligible_candidates(db: AsyncSession, conditions: ComposerConditions) -> CandidatePool:
    """只读完整池；只在显式估计模式下复核已存评估，不调用模型。"""
    diagnostics: Counter[str] = Counter()
    candidates: list[Candidate] = []
    matching_basis: dict = {}
    selected = None
    with db.no_autoflush:
        if conditions.knowledge_mode == "selected":
            selected = await _selected_scope(db, conditions)
            expanded_scope = selected[3]
        else:
            expanded_scope = {"subject": "math", "stage": "high_school", "knowledge_mode": "all"}
        requested_difficulty = conditions.difficulty
        estimate_rule = await estimated_rubric(db) if requested_difficulty != "any" else None
        questions = (await db.scalars(select(Question).order_by(Question.id))).all()
        for question in questions:
            reason = base_exclusion_reason(question)
            if reason is not None:
                diagnostics[reason] += 1
                continue
            question_kind = cast(QuestionKind, question.question_type.value)
            basis: dict[str, Any] = {
                "subject": "math", "stage": "high_school",
                "grade": normalized_text(question.grade) or None,
                "quality_status": "active", "question_type": question_kind,
                "knowledge_mode": conditions.knowledge_mode,
                "assessment_id": question.current_knowledge_assessment_id,
                "review_status": question.knowledge_review_status,
                "knowledge_applicability": question.knowledge_applicability,
            }
            if selected is not None:
                version, entries, expanded, _ = selected
                knowledge_basis, reason = await _knowledge_basis(db, question, version, entries, expanded)
                if knowledge_basis is None:
                    diagnostics[reason or "knowledge_untrusted"] += 1
                    continue
                basis.update(knowledge_basis)
            if requested_difficulty != "any":
                estimate_basis, reason = await estimated_difficulty_basis(
                    db, question, requested=requested_difficulty, rubric=estimate_rule,
                )
                if estimate_basis is None:
                    diagnostics[reason or "estimated_difficulty_untrusted"] += 1
                    continue
                basis["estimated_difficulty"] = estimate_basis
            if not await has_verified_stem(db, question):
                diagnostics["stem_missing"] += 1
                continue
            candidates.append(Candidate(
                question_id=question.id, question_type=question_kind,
                content_fingerprint=question.content_fingerprint,
            ))
            matching_basis[question.id] = basis
    return CandidatePool(
        candidates=tuple(candidates), expanded_scope=expanded_scope,
        matching_basis_by_question=matching_basis, diagnostics=dict(sorted(diagnostics.items())),
    )
