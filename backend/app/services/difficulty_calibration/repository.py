"""Read complete reference eligibility and evidence without inferring unknown tags."""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    File, MetadataTaxonomyEntry, MetadataTaxonomyVersion, Paper, PaperQuestion,
    ProcessingArtifact, Question, QuestionFigureReference,
    QuestionMetadataAssessment, QuestionMetadataRun,
)
from app.schemas.difficulty_reference import CourseScope
from app.services.difficulty_calibration.types import CoverageCandidate
from app.services.metadata.snapshot import canonical_hash
from app.services.paper_composer.eligibility import (
    base_exclusion_reason, has_verified_stem, normalized_text,
)
from app.services.paper_composer.repository import reference_knowledge_basis
from app.utils.errors import BusinessError, ErrorCode

_COURSE_SCOPES = frozenset({"hs_required", "hs_required_plus_selective"})


async def reference_candidate(
    db: AsyncSession, *, question: Question, course_scope: CourseScope,
) -> tuple[CoverageCandidate, dict[str, Any]] | None:
    """Return reference-only coverage and its private evidence, never source writes."""
    if course_scope not in _COURSE_SCOPES:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "请选择有效的人工判断课程口径")
    if base_exclusion_reason(question) is not None or not await has_verified_stem(db, question):
        return None
    knowledge = await reference_knowledge_basis(
        db, question=question, course_scope=course_scope,
    )
    if (
        course_scope == "hs_required"
        and knowledge is not None
        and knowledge["course_scope"] == "hs_required_plus_selective"
    ):
        return None

    question_type = question.question_type.value
    figure_ids = tuple((await db.scalars(
        select(QuestionFigureReference.artifact_id)
        .where(QuestionFigureReference.question_id == question.id)
        .order_by(QuestionFigureReference.position),
    )).all())
    paper_ids = tuple((await db.scalars(
        select(Paper.id).join(PaperQuestion, PaperQuestion.paper_id == Paper.id)
        .where(PaperQuestion.question_id == question.id).distinct().order_by(Paper.id),
    )).all())
    knowledge_tokens = ("unknown",)
    multipart = "unknown"
    if knowledge is not None:
        knowledge_tokens = tuple(sorted({
            f"{knowledge['taxonomy_version_id']}:{entry['stable_id']}"
            for entry in knowledge["matched_knowledge"]
        })) or ("unknown",)
        sub_questions = knowledge["sub_questions"]
        if sub_questions:
            multipart = "multi" if len(sub_questions) >= 2 else "single"
    score = question.difficulty_score
    raw_score = "unknown"
    if type(score) is int and 0 <= score <= 100:
        raw_score = "0..33" if score <= 33 else "34..66" if score <= 66 else "67..100"
    strata = {
        "question_type": (question_type,),
        "knowledge": knowledge_tokens,
        "figures": ("with_figures" if figure_ids else "without_figures",),
        "multipart": (multipart,),
        "source": tuple(str(identifier) for identifier in paper_ids) or ("unknown",),
        "raw_score": (raw_score,),
    }
    candidate = CoverageCandidate(
        question_id=question.id, question_type=question_type,
        content_fingerprint=normalized_text(question.content_fingerprint) or None,
        strata=strata,
    )
    basis: dict[str, Any] = {
        "subject": "math", "stage": "high_school",
        "grade": normalized_text(question.grade) or None,
        "quality_status": "active", "question_type": question_type,
        "review_course_scope": course_scope,
        "verified_source_course_scope": (
            knowledge["course_scope"] if knowledge is not None else "unknown"
        ),
        "question_version": question.version,
        "knowledge_basis": knowledge,
        "coverage_strata": strata,
        "eligibility_basis": "database_and_verified_figure_references",
    }
    return candidate, basis


async def load_reference_candidates(
    db: AsyncSession, *, course_scope: CourseScope,
) -> tuple[CoverageCandidate, ...]:
    """Read the entire eligible pool; bytes are checked only on selected capture."""
    if course_scope not in _COURSE_SCOPES:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "请选择有效的人工判断课程口径")
    result: list[CoverageCandidate] = []
    with db.no_autoflush:
        questions = (await db.scalars(select(Question).order_by(Question.id))).all()
        for question in questions:
            evidence = await reference_candidate(
                db, question=question, course_scope=course_scope,
            )
            if evidence is not None:
                result.append(evidence[0])
    return tuple(result)


async def reference_source_signature(db: AsyncSession, question: Question) -> str:
    """Compare selected DB source state before/after locks, without reading files.

    Literal column queries deliberately bypass the ORM identity cache. The locked
    graph mirrors the capture inputs, including source associations and metadata,
    rather than mistaking the analysis input hash for a complete source hash.
    """
    async def rows(model: Any, predicate: Any) -> list[dict[str, Any]]:
        table = model.__table__
        values = (await db.execute(
            select(table).where(predicate).order_by(*table.primary_key.columns),
        )).mappings().all()
        return [dict(value) for value in values]

    question_rows = await rows(Question, Question.id == question.id)
    assessment_ids = {
        identifier for identifier in (
            question.current_knowledge_assessment_id,
            question.current_difficulty_assessment_id,
        ) if identifier is not None
    }
    assessments = await rows(
        QuestionMetadataAssessment, QuestionMetadataAssessment.id.in_(assessment_ids),
    )
    run_ids = {row["run_id"] for row in assessments if row["run_id"] is not None}
    taxonomy_ids = {
        row["taxonomy_version_id"] for row in assessments
        if row["taxonomy_version_id"] is not None
    }
    references = await rows(
        QuestionFigureReference, QuestionFigureReference.question_id == question.id,
    )
    artifact_ids = {row["artifact_id"] for row in references}
    artifacts = await rows(ProcessingArtifact, ProcessingArtifact.id.in_(artifact_ids))
    file_ids = {row["file_id"] for row in artifacts}
    associations = await rows(PaperQuestion, PaperQuestion.question_id == question.id)
    paper_ids: set[UUID] = {row["paper_id"] for row in associations}
    return canonical_hash({
        "question": question_rows,
        "assessments": assessments,
        "runs": await rows(QuestionMetadataRun, QuestionMetadataRun.id.in_(run_ids)),
        "taxonomies": await rows(MetadataTaxonomyVersion, MetadataTaxonomyVersion.id.in_(taxonomy_ids)),
        "taxonomy_entries": await rows(
            MetadataTaxonomyEntry, MetadataTaxonomyEntry.taxonomy_version_id.in_(taxonomy_ids),
        ),
        "figure_references": references,
        "artifacts": artifacts,
        "files": await rows(File, File.id.in_(file_ids)),
        "paper_questions": associations,
        "papers": await rows(Paper, Paper.id.in_(paper_ids)),
    })


__all__ = ["load_reference_candidates"]
