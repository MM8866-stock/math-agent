"""从真实题库收集完整候选，按已确认、可复核的同版本知识证据匹配。"""

from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any, cast
from uuid import UUID

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    MetadataTaxonomyEntry,
    MetadataTaxonomyVersion,
    Paper,
    PaperQuestion,
    Question,
    QuestionMetadataAssessment,
    QuestionMetadataRun,
    QuestionQuality,
    QuestionType,
)
from app.schemas.difficulty_reference import CourseScope
from app.schemas.paper_composer import ComposerConditions
from app.services.metadata.snapshot import current_snapshot_hash
from app.services.paper_composer.eligibility import (
    ENGLISH_GRADE_ALIASES,
    base_exclusion_reason,
    has_verified_stem,
    is_eligible_shanghai_source_paper,
    normalized_text,
    shanghai_question_exclusion_reason,
    valid_digest,
)
from app.services.paper_composer.estimated_difficulty import estimated_difficulty_basis, estimated_rubric
from app.services.paper_composer.types import (
    Candidate,
    CandidatePool,
    EnglishGrade,
    QuestionKind,
    ShanghaiRolloutSubject,
)
from app.utils.errors import BusinessError, ErrorCode

_COURSE_SCOPES = frozenset({"hs_required", "hs_required_plus_selective"})
_ENTRY_SCOPES = _COURSE_SCOPES | {"tool_prerequisite"}
_KNOWLEDGE_ROLES = frozenset({"core", "tool", "auxiliary"})
_ENGLISH_DB_QUESTION_TYPES = (
    QuestionType.choice,
    QuestionType.fill_blank,
    QuestionType.subjective,
)
_TEXT_WHITESPACE = (
    "\t\n\v\f\r\x1c\x1d\x1e\x1f \x85\xa0\u1680"
    "\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008\u2009\u200a"
    "\u2028\u2029\u202f\u205f\u3000"
)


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


def _trimmed(column: Any) -> Any:
    return func.btrim(column, _TEXT_WHITESPACE)


def _trimmed_lower(column: Any) -> Any:
    return func.lower(_trimmed(column))


def _shanghai_source_paper_predicates(
    subject: ShanghaiRolloutSubject, grade: EnglishGrade,
) -> tuple[Any, ...]:
    return (
        Paper.subject.is_not(None),
        _trimmed_lower(Paper.subject) == subject,
        Paper.stage.is_not(None),
        _trimmed_lower(Paper.stage).in_(("high_school", "高中")),
        Paper.grade.is_not(None),
        _trimmed_lower(Paper.grade).in_(ENGLISH_GRADE_ALIASES[grade]),
        Paper.region.is_not(None),
        _trimmed(Paper.region).startswith("上海"),
    )


def _shanghai_matching_basis(
    question_kind: QuestionKind,
    *,
    subject: ShanghaiRolloutSubject,
    grade: EnglishGrade,
    matched_sources: list[tuple[Paper, PaperQuestion]],
) -> dict[str, Any]:
    return {
        "subject": subject,
        "stage": "high_school",
        "region": "上海",
        "grade": grade,
        "quality_status": "active",
        "question_type": question_kind,
        "knowledge_mode": "all",
        "matched_sources": [
            {
                "paper_id": paper.id,
                "paper_version": paper.version,
                "subject": paper.subject,
                "stage": paper.stage,
                "grade": paper.grade,
                "region": paper.region,
                "source_order": occurrence.source_order,
                "question_no": occurrence.question_no,
            }
            for paper, occurrence in matched_sources
        ],
    }


async def _load_shanghai_sources(
    db: AsyncSession,
    question_ids: list[UUID],
    *,
    subject: ShanghaiRolloutSubject,
    grade: EnglishGrade,
    populate_existing: bool = False,
) -> dict[UUID, list[tuple[Paper, PaperQuestion]]]:
    if not question_ids:
        return {}
    statement = (
        select(Paper, PaperQuestion)
        .join(PaperQuestion, PaperQuestion.paper_id == Paper.id)
        .where(
            PaperQuestion.question_id.in_(question_ids),
            *_shanghai_source_paper_predicates(subject, grade),
        )
        .order_by(
            PaperQuestion.question_id,
            Paper.id,
            PaperQuestion.source_order,
            PaperQuestion.id,
        )
    )
    if populate_existing:
        statement = statement.execution_options(populate_existing=True)
    rows = (await db.execute(statement)).all()
    grouped: dict[UUID, list[tuple[Paper, PaperQuestion]]] = defaultdict(list)
    for paper, occurrence in rows:
        if is_eligible_shanghai_source_paper(paper, subject=subject, grade=grade):
            grouped[occurrence.question_id].append((paper, occurrence))
    return grouped


def _rollout_subject_zh(subject: ShanghaiRolloutSubject) -> str:
    return "物理" if subject == "physics" else "英语"


async def verify_locked_shanghai_sources(
    db: AsyncSession,
    *,
    questions: list[Question],
    conditions: ComposerConditions,
    matching_basis_by_question: dict[UUID, dict[str, Any]],
) -> None:
    """在持有 Paper、Question、PaperQuestion 行锁后复核同一上海来源卷资格未变。"""
    if conditions.subject not in {"english", "physics"}:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "不支持的组卷学科")
    subject = cast(ShanghaiRolloutSubject, conditions.subject)
    if conditions.grade not in ENGLISH_GRADE_ALIASES:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, f"{_rollout_subject_zh(subject)}组卷年级无效")
    grade = conditions.grade
    sources_by_qid = await _load_shanghai_sources(
        db,
        [question.id for question in questions],
        subject=subject,
        grade=grade,
        populate_existing=True,
    )
    for question in questions:
        if shanghai_question_exclusion_reason(question, subject=subject) is not None:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "组卷来源发生变化，未生成不完整试卷")
        matched = sources_by_qid.get(question.id, [])
        if not matched:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "组卷来源发生变化，未生成不完整试卷")
        question_kind = cast(QuestionKind, question.question_type.value)
        expected = matching_basis_by_question.get(question.id)
        recomputed = _shanghai_matching_basis(
            question_kind, subject=subject, grade=grade, matched_sources=matched,
        )
        if expected != recomputed:
            raise BusinessError(ErrorCode.VERSION_CONFLICT, "组卷来源发生变化，未生成不完整试卷")


verify_locked_english_sources = verify_locked_shanghai_sources


async def _shanghai_eligible_candidates(
    db: AsyncSession, conditions: ComposerConditions,
) -> CandidatePool:
    """数据库直接过滤上海高中指定年级的英语/物理正式题，避免加载全库数学题。"""
    if conditions.subject not in {"english", "physics"}:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "不支持的组卷学科")
    subject = cast(ShanghaiRolloutSubject, conditions.subject)
    subj_zh = _rollout_subject_zh(subject)
    if (
        conditions.grade not in ENGLISH_GRADE_ALIASES
        or conditions.knowledge_mode != "all"
        or conditions.taxonomy_version_id is not None
        or conditions.knowledge_ids
        or conditions.difficulty != "any"
        or conditions.counts.proof != 0
    ):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, f"{subj_zh}组卷条件不受支持")
    grade = conditions.grade
    expanded_scope: dict[str, Any] = {
        "subject": subject,
        "stage": "high_school",
        "region": "上海",
        "grade": grade,
        "knowledge_mode": "all",
    }
    if conditions.question_ids is not None:
        expanded_scope["question_ids"] = [str(qid) for qid in conditions.question_ids]

    diagnostics: Counter[str] = Counter()
    candidates: list[Candidate] = []
    matching_basis: dict[UUID, dict[str, Any]] = {}
    with db.no_autoflush:
        if conditions.question_ids is not None:
            requested_ids = list(conditions.question_ids)
            if not 1 <= len(requested_ids) <= 200 or len(set(requested_ids)) != len(requested_ids):
                raise BusinessError(ErrorCode.VALIDATION_ERROR, "手选题目ID列表无效")
            rows = (await db.scalars(
                select(Question)
                .where(
                    Question.id.in_(requested_ids),
                    Question.merged_into_id.is_(None),
                )
                .order_by(Question.id)
            )).all()
            by_id = {question.id: question for question in rows}
            if set(by_id) != set(requested_ids):
                raise BusinessError(ErrorCode.VALIDATION_ERROR, "手选题目不存在或已合并，无法组卷")
            sources_by_qid = await _load_shanghai_sources(
                db, requested_ids, subject=subject, grade=grade,
            )
            seen_fingerprints: set[str] = set()
            actual_counts: Counter[str] = Counter()
            for question_id in requested_ids:
                question = by_id[question_id]
                if shanghai_question_exclusion_reason(question, subject=subject) is not None:
                    raise BusinessError(
                        ErrorCode.VALIDATION_ERROR, f"手选题目不符合上海高中{subj_zh}正式题条件",
                    )
                matched_sources = sources_by_qid.get(question_id, [])
                if not matched_sources:
                    raise BusinessError(
                        ErrorCode.VALIDATION_ERROR,
                        f"手选题目缺少匹配的上海{grade}高中{subj_zh}来源卷",
                    )
                if not await has_verified_stem(db, question):
                    raise BusinessError(
                        ErrorCode.VALIDATION_ERROR, "手选题目缺少完整题干或题图",
                    )
                fingerprint = question.content_fingerprint
                if fingerprint:
                    if fingerprint in seen_fingerprints:
                        raise BusinessError(
                            ErrorCode.VALIDATION_ERROR,
                            "手选题目存在重复内容指纹，无法同时入卷",
                        )
                    seen_fingerprints.add(fingerprint)
                question_kind = cast(QuestionKind, question.question_type.value)
                actual_counts[question_kind] += 1
                candidates.append(Candidate(
                    question_id=question.id,
                    question_type=question_kind,
                    content_fingerprint=question.content_fingerprint,
                ))
                matching_basis[question.id] = _shanghai_matching_basis(
                    question_kind,
                    subject=subject,
                    grade=grade,
                    matched_sources=matched_sources,
                )
            for kind in ("choice", "fill_blank", "subjective", "proof"):
                if actual_counts[kind] != getattr(conditions.counts, kind):
                    raise BusinessError(
                        ErrorCode.VALIDATION_ERROR, "手选题目题型数量与题量配额不一致",
                    )
            return CandidatePool(
                candidates=tuple(candidates),
                expanded_scope=expanded_scope,
                matching_basis_by_question=matching_basis,
                diagnostics={},
            )

        questions = (await db.scalars(
            select(Question)
            .where(
                Question.merged_into_id.is_(None),
                Question.subject.is_not(None),
                _trimmed_lower(Question.subject) == subject,
                Question.quality_status == QuestionQuality.active,
                Question.question_type.in_(_ENGLISH_DB_QUESTION_TYPES),
                exists(
                    select(PaperQuestion.id)
                    .join(Paper, Paper.id == PaperQuestion.paper_id)
                    .where(
                        PaperQuestion.question_id == Question.id,
                        *_shanghai_source_paper_predicates(subject, grade),
                    )
                ),
            )
            .order_by(Question.id)
        )).all()
        sources_by_qid = await _load_shanghai_sources(
            db, [question.id for question in questions], subject=subject, grade=grade,
        )
        for question in questions:
            reason = shanghai_question_exclusion_reason(question, subject=subject)
            if reason is not None:
                diagnostics[reason] += 1
                continue
            matched_sources = sources_by_qid.get(question.id, [])
            if not matched_sources:
                diagnostics["source_paper_not_matched"] += 1
                continue
            if not await has_verified_stem(db, question):
                diagnostics["stem_missing"] += 1
                continue
            question_kind = cast(QuestionKind, question.question_type.value)
            candidates.append(Candidate(
                question_id=question.id,
                question_type=question_kind,
                content_fingerprint=question.content_fingerprint,
            ))
            matching_basis[question.id] = _shanghai_matching_basis(
                question_kind,
                subject=subject,
                grade=grade,
                matched_sources=matched_sources,
            )
    return CandidatePool(
        candidates=tuple(candidates),
        expanded_scope=expanded_scope,
        matching_basis_by_question=matching_basis,
        diagnostics=dict(sorted(diagnostics.items())),
    )


async def eligible_candidates(db: AsyncSession, conditions: ComposerConditions) -> CandidatePool:
    """只读完整池；只在显式估计模式下复核已存评估，不调用模型。"""
    if conditions.subject in {"english", "physics"}:
        return await _shanghai_eligible_candidates(db, conditions)
    if conditions.subject != "math":
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "不支持的组卷学科")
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
