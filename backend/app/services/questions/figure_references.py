"""Validate and synchronize normalized formal-question figure references."""

from __future__ import annotations

import uuid

from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models import File, ProcessingArtifact, QuestionFigureReference
from app.schemas.figures import QuestionFigure
from app.utils.errors import BusinessError, ErrorCode


def normalize_question_figures(value: object) -> list[dict[str, str]] | None:
    if value is None:
        return None
    if not isinstance(value, list):
        raise _invalid_figures()

    normalized: list[dict[str, str]] = []
    try:
        for item in value:
            figure = (
                item
                if isinstance(item, QuestionFigure)
                else QuestionFigure.model_validate(item)
            )
            normalized.append(
                {
                    "artifact_id": str(figure.artifact_id),
                    "path": figure.path,
                }
            )
    except ValidationError as exc:
        raise _invalid_figures() from exc
    return normalized or None


async def validate_question_figures(
    db,
    value: object,
    *,
    import_job_id: uuid.UUID | None = None,
) -> list[dict[str, str]] | None:
    normalized = normalize_question_figures(value)
    if not normalized:
        return None
    artifact_ids = {uuid.UUID(item["artifact_id"]) for item in normalized}
    statement = (
        select(
            ProcessingArtifact.id,
            ProcessingArtifact.artifact_type,
            File.mime_type,
        )
        .join(File, File.id == ProcessingArtifact.file_id)
        .where(ProcessingArtifact.id.in_(artifact_ids))
        .with_for_update(of=ProcessingArtifact)
    )
    if import_job_id is not None:
        statement = statement.where(
            ProcessingArtifact.import_job_id == import_job_id
        )
    rows = (await db.execute(statement)).all()
    _validate_artifact_rows(artifact_ids, rows)
    return normalized


def validate_question_figures_sync(
    db: Session,
    value: object,
    *,
    import_job_id: uuid.UUID | None = None,
) -> list[dict[str, str]] | None:
    normalized = normalize_question_figures(value)
    if not normalized:
        return None
    artifact_ids = {uuid.UUID(item["artifact_id"]) for item in normalized}
    statement = (
        select(
            ProcessingArtifact.id,
            ProcessingArtifact.artifact_type,
            File.mime_type,
        )
        .join(File, File.id == ProcessingArtifact.file_id)
        .where(ProcessingArtifact.id.in_(artifact_ids))
        .with_for_update(of=ProcessingArtifact)
    )
    if import_job_id is not None:
        statement = statement.where(
            ProcessingArtifact.import_job_id == import_job_id
        )
    rows = db.execute(statement).all()
    _validate_artifact_rows(artifact_ids, rows)
    return normalized


async def replace_question_figure_references(
    db,
    *,
    question_id: uuid.UUID,
    figures: list[dict[str, str]] | None,
) -> None:
    await db.execute(
        delete(QuestionFigureReference).where(
            QuestionFigureReference.question_id == question_id
        )
    )
    db.add_all(_reference_rows(question_id, figures))
    await db.flush()


def replace_question_figure_references_sync(
    db: Session,
    *,
    question_id: uuid.UUID,
    figures: list[dict[str, str]] | None,
) -> None:
    db.execute(
        delete(QuestionFigureReference).where(
            QuestionFigureReference.question_id == question_id
        )
    )
    db.add_all(_reference_rows(question_id, figures))
    db.flush()


async def question_figure_values(db, question_id: uuid.UUID) -> list[dict[str, str]]:
    rows = (
        await db.scalars(
            select(QuestionFigureReference)
            .where(QuestionFigureReference.question_id == question_id)
            .order_by(QuestionFigureReference.position)
        )
    ).all()
    return [
        {"artifact_id": str(row.artifact_id), "path": row.path}
        for row in rows
    ]


def _reference_rows(
    question_id: uuid.UUID,
    figures: list[dict[str, str]] | None,
) -> list[QuestionFigureReference]:
    return [
        QuestionFigureReference(
            question_id=question_id,
            position=position,
            artifact_id=uuid.UUID(figure["artifact_id"]),
            path=figure["path"],
        )
        for position, figure in enumerate(figures or [])
    ]


def _validate_artifact_rows(artifact_ids, rows) -> None:
    valid_ids = {
        artifact_id
        for artifact_id, artifact_type, mime_type in rows
        if artifact_type == "mineru_image" and mime_type.startswith("image/")
    }
    if valid_ids != artifact_ids:
        raise _invalid_figures()


def _invalid_figures() -> BusinessError:
    return BusinessError(
        ErrorCode.VALIDATION_ERROR,
        "Question figures must reference existing image artifacts",
    )
