"""Stable source locks shared by paper saving and private reference capture."""

from __future__ import annotations

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    File, MetadataTaxonomyEntry, MetadataTaxonomyVersion, Paper, PaperQuestion,
    ProcessingArtifact, Question, QuestionFigureReference,
    QuestionMetadataAssessment, QuestionMetadataRun,
)


class SourceDependencyChanged(Exception):
    """An input referenced by a locked question is no longer available."""


async def lock_source_papers(db: AsyncSession, question_ids: list[UUID]) -> None:
    """Source deletion holds Paper while waiting for Question: use the same order."""
    paper_ids = set((await db.scalars(
        select(PaperQuestion.paper_id).where(PaperQuestion.question_id.in_(question_ids)),
    )).all())
    if paper_ids:
        await db.scalars(
            select(Paper).where(Paper.id.in_(paper_ids)).order_by(Paper.id).with_for_update()
            .execution_options(populate_existing=True),
        )


async def lock_source_dependencies(
    db: AsyncSession, questions: list[Question], *, taxonomy_version_id: UUID | None = None,
) -> None:
    """Call only after locking Questions; preserve the existing dependency order."""
    question_ids = [question.id for question in questions]
    assessment_ids = {
        assessment_id for question in questions
        for assessment_id in (
            question.current_knowledge_assessment_id, question.current_difficulty_assessment_id,
        ) if assessment_id is not None
    }
    assessments = list((await db.scalars(
        select(QuestionMetadataAssessment).where(QuestionMetadataAssessment.id.in_(assessment_ids))
        .order_by(QuestionMetadataAssessment.id).with_for_update()
        .execution_options(populate_existing=True),
    )).all()) if assessment_ids else []
    if {assessment.id for assessment in assessments} != assessment_ids:
        raise SourceDependencyChanged()
    run_ids = {assessment.run_id for assessment in assessments if assessment.run_id is not None}
    if run_ids:
        await db.scalars(
            select(QuestionMetadataRun).where(QuestionMetadataRun.id.in_(run_ids))
            .order_by(QuestionMetadataRun.id).with_for_update()
            .execution_options(populate_existing=True),
        )
    taxonomy_ids = {
        assessment.taxonomy_version_id for assessment in assessments
        if assessment.taxonomy_version_id is not None
    }
    if taxonomy_version_id is not None:
        taxonomy_ids.add(taxonomy_version_id)
    if taxonomy_ids:
        await db.scalars(
            select(MetadataTaxonomyVersion).where(MetadataTaxonomyVersion.id.in_(taxonomy_ids))
            .order_by(MetadataTaxonomyVersion.id).with_for_update()
            .execution_options(populate_existing=True),
        )
        await db.scalars(
            select(MetadataTaxonomyEntry).where(MetadataTaxonomyEntry.taxonomy_version_id.in_(taxonomy_ids))
            .order_by(MetadataTaxonomyEntry.id).with_for_update()
            .execution_options(populate_existing=True),
        )
    references = list((await db.scalars(
        select(QuestionFigureReference).where(QuestionFigureReference.question_id.in_(question_ids))
        .order_by(QuestionFigureReference.question_id, QuestionFigureReference.position)
        .with_for_update().execution_options(populate_existing=True),
    )).all())
    artifact_ids = {reference.artifact_id for reference in references}
    artifacts = list((await db.scalars(
        select(ProcessingArtifact).where(ProcessingArtifact.id.in_(artifact_ids))
        .order_by(ProcessingArtifact.id).with_for_update()
        .execution_options(populate_existing=True),
    )).all()) if artifact_ids else []
    file_ids = {artifact.file_id for artifact in artifacts}
    if file_ids:
        await db.scalars(
            select(File).where(File.id.in_(file_ids)).order_by(File.id).with_for_update()
            .execution_options(populate_existing=True),
        )
    # Never acquire another Paper lock after Question: that would invert deletion.
    await db.scalars(
        select(PaperQuestion).where(PaperQuestion.question_id.in_(question_ids))
        .order_by(PaperQuestion.paper_id, PaperQuestion.source_order, PaperQuestion.id)
        .with_for_update().execution_options(populate_existing=True),
    )


__all__ = ["SourceDependencyChanged", "lock_source_papers", "lock_source_dependencies"]
