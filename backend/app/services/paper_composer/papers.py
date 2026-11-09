"""Owner-scoped papers and explicit save-time verification of fixed snapshots."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.identity import Identity
from app.models import (
    ComposerResource, ComposerSnapshot, ComposerSnapshotFigure, ComposedPaper,
    ComposedPaperItem, File, MetadataTaxonomyEntry, MetadataTaxonomyVersion, Paper,
    PaperQuestion, ProcessingArtifact, Question, QuestionFigureReference,
    QuestionMetadataAssessment, QuestionMetadataRun,
)
from app.schemas.paper_composer import (
    ComposerConditions, PaperListView, PaperSummaryView, PaperView, SaveInput,
)
from app.services.audit import append_audit_event
from app.services.composer_snapshots.capture import current_source_hash
from app.services.composer_snapshots.storage import (
    check_paper_image_budget, read_storage_bytes, validate_image,
)
from app.services.paper_composer.previews import (
    compute_preview_hash, frozen_json, lock_composer_resources, paper_view,
)
from app.services.paper_composer.repository import eligible_candidates
from app.services.paper_composer.session import begin_composer_transaction
from app.utils.errors import BusinessError, ErrorCode

PaperState = Literal["preview", "saved"]
_SHA256 = re.compile(r"[0-9a-f]{64}")
_SUFFIXES = {
    "image/png": "png", "image/jpeg": "jpg", "image/gif": "gif",
    "image/webp": "webp", "image/bmp": "bmp", "image/tiff": "tif",
}


def _not_found() -> BusinessError:
    return BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "试卷不存在")


def _changed() -> BusinessError:
    return BusinessError(ErrorCode.VERSION_CONFLICT, "原题或题图发生变化，未保存不完整试卷")


def _payload_conflict() -> BusinessError:
    return BusinessError(ErrorCode.IDEMPOTENCY_CONFLICT, "保存请求与原试卷不一致")


def _check_expiry(paper: ComposedPaper) -> None:
    if paper.state == "preview" and (
        paper.expires_at is None or paper.expires_at <= datetime.now(timezone.utc)
    ):
        raise BusinessError(ErrorCode.SNAPSHOT_EXPIRED, "该预览已过期，请明确重新组卷")


async def _owned_paper(
    db: AsyncSession, *, actor: Identity, paper_id: UUID,
    state: PaperState | None = None, lock: bool = False,
) -> ComposedPaper:
    statement = select(ComposedPaper).where(
        ComposedPaper.id == paper_id, ComposedPaper.owner_id == actor.user_id,
    )
    if state is not None:
        statement = statement.where(ComposedPaper.state == state)
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    paper = await db.scalar(statement)
    if paper is None:
        raise _not_found()
    return paper


async def _fixed_items(
    db: AsyncSession, paper: ComposedPaper,
) -> list[tuple[ComposedPaperItem, ComposerSnapshot]]:
    rows = list((await db.execute(
        select(ComposedPaperItem, ComposerSnapshot)
        .join(ComposerSnapshot, ComposerSnapshot.id == ComposedPaperItem.snapshot_id)
        .where(ComposedPaperItem.paper_id == paper.id)
        .order_by(ComposedPaperItem.position).with_for_update()
        .execution_options(populate_existing=True),
    )).all())
    try:
        conditions = ComposerConditions.model_validate(paper.conditions)
        if not isinstance(paper.counts, dict) or set(paper.counts) != set(type(conditions.counts).model_fields):
            raise _changed()
        actual_total = shortfall_total = 0
        for kind, requested in conditions.counts.model_dump().items():
            count = paper.counts[kind]
            if (
                not isinstance(count, dict)
                or set(count) != {"requested", "available", "actual", "shortfall"}
                or any(type(value) is not int or value < 0 for value in count.values())
                or count["requested"] != requested
                or count["actual"] > min(requested, count["available"])
                or count["shortfall"] != requested - count["actual"]
            ):
                raise _changed()
            actual_total += count["actual"]
            shortfall_total += count["shortfall"]
        sources = [item.source_question_id for item, _ in rows]
        fingerprints = [item.content_fingerprint for item, _ in rows if item.content_fingerprint]
        if (
            not rows or actual_total != len(rows)
            or len(sources) != len(set(sources))
            or len(fingerprints) != len(set(fingerprints))
            or paper.result_status != ("partial" if shortfall_total else "complete")
            or any(
                item.position != position
                or item.source_question_id != snapshot.source_question_id
                or snapshot.schema_version != 1
                or type(snapshot.source_version) is not int or snapshot.source_version < 1
                or not isinstance(snapshot.source_hash, str)
                or _SHA256.fullmatch(snapshot.source_hash) is None
                for position, (item, snapshot) in enumerate(rows, start=1)
            )
            or compute_preview_hash(paper, rows) != paper.preview_hash
        ):
            raise _changed()
    except (KeyError, TypeError, ValueError, ValidationError) as exc:
        raise _changed() from exc
    return rows


async def _lock_source_papers(db: AsyncSession, question_ids: list[UUID]) -> None:
    """Match source deletion: source Paper locks precede all source Question locks."""
    paper_ids = set((await db.scalars(
        select(PaperQuestion.paper_id).where(PaperQuestion.question_id.in_(question_ids)),
    )).all())
    if paper_ids:
        await db.scalars(
            select(Paper).where(Paper.id.in_(paper_ids)).order_by(Paper.id).with_for_update()
            .execution_options(populate_existing=True),
        )


async def _lock_source_dependencies(
    db: AsyncSession, questions: list[Question], conditions: ComposerConditions,
) -> None:
    """Question locks prevent new child references; lock existing inputs in stable order."""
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
        raise _changed()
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
    if conditions.taxonomy_version_id is not None:
        taxonomy_ids.add(conditions.taxonomy_version_id)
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
    # Source Papers are already locked before Questions. Never acquire a new
    # Paper lock here: deletion holds Paper while it waits for Question.
    await db.scalars(
        select(PaperQuestion).where(PaperQuestion.question_id.in_(question_ids))
        .order_by(PaperQuestion.paper_id, PaperQuestion.source_order, PaperQuestion.id)
        .with_for_update().execution_options(populate_existing=True),
    )


async def _figure_rows(
    db: AsyncSession, snapshot: ComposerSnapshot, *, lock: bool = False,
) -> list[tuple[ComposerSnapshotFigure, ComposerResource]]:
    statement = (
        select(ComposerSnapshotFigure, ComposerResource)
        .join(ComposerResource, ComposerResource.id == ComposerSnapshotFigure.resource_id)
        .where(ComposerSnapshotFigure.snapshot_id == snapshot.id)
        .order_by(ComposerSnapshotFigure.position)
    )
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    rows = list((await db.execute(statement)).all())
    figures = snapshot.payload.get("figures") if isinstance(snapshot.payload, dict) else None
    if not isinstance(figures, list) or len(rows) != len(figures):
        raise _changed()
    for position, ((reference, resource), figure) in enumerate(zip(rows, figures, strict=True)):
        suffix = _SUFFIXES.get(resource.mime_type)
        if (
            reference.position != position
            or not isinstance(figure, dict)
            or set(figure) != {"artifact_id", "path", "role", "option_label"}
            or figure["artifact_id"] != str(resource.id)
            or figure["path"] != f"题图 {position + 1}"
            or figure["role"] != reference.role
            or figure["option_label"] != reference.option_label
            or suffix is None
            or resource.storage_key != f"composer/{resource.id.hex}.{suffix}"
        ):
            raise _changed()
    return rows


def _resource_bytes(resource: ComposerResource, *, storage_root: Path) -> bytes:
    raw = read_storage_bytes(storage_root=storage_root, storage_key=resource.storage_key)
    validate_image(
        raw=raw, expected_sha256=resource.sha256, expected_size=resource.size_bytes,
        mime_type=resource.mime_type,
    )
    return raw


async def _verify_sources_and_resources(
    db: AsyncSession, paper: ComposedPaper,
    rows: list[tuple[ComposedPaperItem, ComposerSnapshot]], *, storage_root: Path,
) -> None:
    conditions = ComposerConditions.model_validate(paper.conditions)
    source_ids = [item.source_question_id for item, _ in rows]
    # Paper -> Question -> input dependencies matches delete_papers. Under RR,
    # a deletion committed while waiting raises 40001 and is rechecked in the
    # existing bounded fresh-transaction retry, never hidden as a successful save.
    await _lock_source_papers(db, source_ids)
    questions = list((await db.scalars(
        select(Question).where(Question.id.in_(source_ids)).order_by(Question.id)
        .with_for_update().execution_options(populate_existing=True),
    )).all())
    by_id = {question.id: question for question in questions}
    if set(by_id) != set(source_ids):
        raise _changed()
    await _lock_source_dependencies(db, questions, conditions)
    pool = await eligible_candidates(db, conditions)
    candidates = {candidate.question_id: candidate for candidate in pool.candidates}
    if frozen_json(pool.expanded_scope) != paper.expanded_scope:
        raise _changed()
    # This is the same namespace lock as promotion and GC, after the source locks.
    await lock_composer_resources(db)
    total_image_bytes = 0
    for item, snapshot in rows:
        question = by_id[item.source_question_id]
        candidate = candidates.get(question.id)
        basis = pool.matching_basis_by_question.get(question.id)
        if (
            candidate is None or basis is None
            or question.version != snapshot.source_version
            or (candidate.content_fingerprint or None) != item.content_fingerprint
            or frozen_json(basis) != snapshot.payload.get("matching_basis")
            or await current_source_hash(db, question, matching_basis=basis) != snapshot.source_hash
        ):
            raise _changed()
        figures = await _figure_rows(db, snapshot, lock=True)
        # Private copies must still match the locked originals, not merely a
        # mutable resource row's declarations. The source hash already verified
        # every original file's exact bytes and bitmap container.
        source_files = list((await db.execute(
            select(QuestionFigureReference, File)
            .join(ProcessingArtifact, ProcessingArtifact.id == QuestionFigureReference.artifact_id)
            .join(File, File.id == ProcessingArtifact.file_id)
            .where(QuestionFigureReference.question_id == question.id)
            .order_by(QuestionFigureReference.position),
        )).all())
        if len(figures) != len(source_files):
            raise _changed()
        for (_, resource), (_, file_record) in zip(figures, source_files, strict=True):
            if (resource.sha256, resource.size_bytes, resource.mime_type) != (
                file_record.sha256, file_record.size_bytes, file_record.mime_type,
            ):
                raise _changed()
            total_image_bytes += len(_resource_bytes(resource, storage_root=storage_root))
            check_paper_image_budget(total_image_bytes)


def _serialization_failure(error: BaseException) -> bool:
    if not isinstance(error, DBAPIError):
        return False
    pending = [error]
    visited: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in visited:
            continue
        visited.add(id(current))
        if (getattr(current, "sqlstate", None) or getattr(current, "pgcode", None)) == "40001":
            return True
        for nested in (getattr(current, "orig", None), current.__cause__, current.__context__):
            if isinstance(nested, BaseException):
                pending.append(nested)
    return False


async def save_preview(
    db: AsyncSession, *, actor: Identity, paper_id: UUID, body: SaveInput,
    storage_root: Path,
) -> PaperView:
    """One explicit commit; a concurrent winner is replayed in at most one new RR attempt."""
    for attempt in range(2):
        try:
            await begin_composer_transaction(db)
            paper = await _owned_paper(db, actor=actor, paper_id=paper_id, lock=True)
            if paper.preview_hash != body.preview_hash:
                raise _payload_conflict()
            if paper.state == "saved":
                if paper.title != body.title:
                    raise _payload_conflict()
                result = await paper_view(db, paper, actor=actor)
            else:
                _check_expiry(paper)
                rows = await _fixed_items(db, paper)
                try:
                    await _verify_sources_and_resources(db, paper, rows, storage_root=storage_root)
                except (BusinessError, ValidationError, KeyError, TypeError, ValueError) as exc:
                    raise _changed() from exc
                paper.state = "saved"
                paper.title = body.title
                paper.saved_at = datetime.now(timezone.utc)
                paper.expires_at = None
                await db.flush()
                await append_audit_event(
                    db, entity_type="composed_paper", entity_id=paper.id, action="saved",
                    actor=actor, summary={"preview_hash": paper.preview_hash, "counts": paper.counts},
                    context={"paper_id": paper.id},
                )
                result = await paper_view(db, paper, actor=actor)
            await db.commit()
            return result
        except BaseException as exc:
            await db.rollback()
            if _serialization_failure(exc):
                if attempt == 0:
                    continue
                raise _changed() from exc
            raise
    raise _changed()


async def list_papers(
    db: AsyncSession, *, actor: Identity, page: int, page_size: int,
) -> PaperListView:
    if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= 100:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "分页参数无效")
    predicate = (ComposedPaper.owner_id == actor.user_id, ComposedPaper.state == "saved")
    total = await db.scalar(select(func.count()).select_from(ComposedPaper).where(*predicate))
    papers = (await db.scalars(
        select(ComposedPaper).where(*predicate)
        .order_by(ComposedPaper.saved_at.desc(), ComposedPaper.id.desc())
        .offset((page - 1) * page_size).limit(page_size),
    )).all()
    return PaperListView(
        items=[PaperSummaryView(
            id=paper.id, state=paper.state, result_status=paper.result_status, title=paper.title,
            conditions=paper.conditions, counts=paper.counts, preview_hash=paper.preview_hash,
            created_at=paper.created_at, expires_at=paper.expires_at, saved_at=paper.saved_at,
        ) for paper in papers], total=total or 0, page=page, page_size=page_size,
    )


async def paper_detail(
    db: AsyncSession, *, actor: Identity, paper_id: UUID, state: PaperState,
) -> PaperView:
    paper = await _owned_paper(db, actor=actor, paper_id=paper_id, state=state)
    _check_expiry(paper)
    return await paper_view(db, paper, actor=actor)


async def read_figure(
    db: AsyncSession, *, actor: Identity, paper_id: UUID, item_id: UUID, figure_id: UUID,
    state: PaperState, storage_root: Path,
) -> tuple[bytes, str]:
    # Authorization is intentionally completed before any filesystem access.
    paper = await _owned_paper(db, actor=actor, paper_id=paper_id, state=state)
    _check_expiry(paper)
    item = await db.scalar(select(ComposedPaperItem).where(
        ComposedPaperItem.id == item_id, ComposedPaperItem.paper_id == paper.id,
    ))
    if item is None:
        raise _not_found()
    snapshot = await db.get(ComposerSnapshot, item.snapshot_id)
    if snapshot is None or snapshot.source_question_id != item.source_question_id:
        raise _changed()
    association = await db.scalar(select(ComposerSnapshotFigure).where(
        ComposerSnapshotFigure.snapshot_id == snapshot.id,
        ComposerSnapshotFigure.resource_id == figure_id,
    ))
    if association is None:
        raise _not_found()
    rows = await _figure_rows(db, snapshot)
    resource = next((resource for _, resource in rows if resource.id == figure_id), None)
    if resource is None:
        raise _not_found()
    return _resource_bytes(resource, storage_root=storage_root), resource.mime_type
