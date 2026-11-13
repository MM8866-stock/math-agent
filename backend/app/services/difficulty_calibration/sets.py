"""Create immutable, owner-private references and read only their blind projection."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from secrets import token_hex
from typing import Any
from uuid import UUID, uuid4

from pydantic import ValidationError
from sqlalchemy import and_, func, or_, select
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.identity import Identity
from app.models import (
    ComposerResource, ComposerSnapshot, ComposerSnapshotFigure,
    DifficultyReferenceEntry, DifficultyReferenceLabel, DifficultyReferenceRequest,
    DifficultyReferenceSet, Question,
)
from app.schemas.difficulty_reference import (
    COVERAGE_AXES, BlindEntryView, CourseScope, CreateReferenceInput,
    CreateReferenceResult, LabelView, ReferenceList, ReferenceSummary, ReferenceView,
)
from app.services.audit import append_audit_event
from app.services.composer_snapshots.capture import capture_question
from app.services.composer_snapshots.source_locks import (
    SourceDependencyChanged, lock_source_dependencies, lock_source_papers,
)
from app.services.composer_snapshots.storage import (
    check_paper_image_budget, read_storage_bytes, validate_image,
)
from app.services.difficulty_calibration.projection import project_blind_question
from app.services.difficulty_calibration.repository import (
    load_reference_candidates, reference_candidate, reference_source_signature,
)
from app.services.difficulty_calibration.sampling import (
    deduplicate_reference_candidates, select_reference_candidates, summarize_coverage,
)
from app.services.difficulty_calibration.session import (
    begin_reference_transaction, database_error_details,
)
from app.services.difficulty_calibration.types import CoverageCandidate
from app.services.metadata.snapshot import canonical_hash
from app.services.paper_composer.previews import frozen_json, lock_composer_resources
from app.utils.errors import BusinessError, ErrorCode

SAMPLING_VERSION = "reference-v1"
_REQUEST_UNIQUE = "uq_difficulty_reference_requests_owner_key"
_PAYLOAD_FIELDS = frozenset({
    "question_number", "question_type", "subject", "stage", "grade", "stem_text",
    "options_json", "answer_text", "solution_text", "notes_text", "formulas",
    "content_provenance", "figures", "metadata", "sources", "matching_basis",
})
_IMAGE_SUFFIXES = {
    "image/png": "png", "image/jpeg": "jpg", "image/gif": "gif",
    "image/webp": "webp", "image/bmp": "bmp", "image/tiff": "tif",
}


def _not_found() -> BusinessError:
    return BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "参考批次或题图不存在")


def _source_changed() -> BusinessError:
    return BusinessError(ErrorCode.VERSION_CONFLICT, "参考题来源发生变化，未建立不完整参考批次")


def _invalid_reference() -> BusinessError:
    return BusinessError(ErrorCode.VERSION_CONFLICT, "参考批次快照不完整或已发生变化")


def retryable_reference_creation_error(exc: BaseException) -> bool:
    """Only known-aborted serialization or this owner/key uniqueness may retry."""
    if not isinstance(exc, DBAPIError):
        return False
    states, constraints = database_error_details(exc)
    return states == {"40001"} or (
        states == {"23505"} and constraints == {_REQUEST_UNIQUE}
    )


def _summary(reference: DifficultyReferenceSet) -> ReferenceSummary:
    try:
        return ReferenceSummary(
            id=reference.id, course_scope=reference.course_scope,
            purpose=reference.purpose, sampling_version=reference.sampling_version,
            content_hash=reference.content_hash, requested_count=reference.requested_count,
            available_count=reference.available_count, actual_count=reference.actual_count,
            shortfall_count=reference.shortfall_count, created_at=reference.created_at,
            coverage=frozen_json(reference.public_coverage),
        )
    except (TypeError, ValueError, ValidationError) as exc:
        raise _invalid_reference() from exc


def _private_coverage(
    pool: Sequence[CoverageCandidate], selected: Sequence[CoverageCandidate],
) -> dict[str, Any]:
    def tokens(rows: Sequence[CoverageCandidate], axis: str) -> list[str]:
        return sorted({
            token for row in rows
            for token in (
                (row.question_type,) if axis == "question_type"
                else row.strata.get(axis) or ("unknown",)
            )
        })

    return {
        "schema_version": 1,
        "axes": [{
            "axis": axis, "candidate_strata": tokens(pool, axis),
            "sample_strata": tokens(selected, axis),
            "unknown_candidate_count": sum(
                "unknown" in (row.strata.get(axis) or ("unknown",))
                for row in pool
            ) if axis != "question_type" else 0,
            "unknown_sample_count": sum(
                "unknown" in (row.strata.get(axis) or ("unknown",))
                for row in selected
            ) if axis != "question_type" else 0,
        } for axis in COVERAGE_AXES],
    }


def _resource_material(
    snapshot: ComposerSnapshot,
    resources: Sequence[tuple[ComposerSnapshotFigure, ComposerResource]],
) -> list[dict[str, Any]]:
    payload = snapshot.payload
    if (
        snapshot.schema_version != 1
        or type(snapshot.source_version) is not int or snapshot.source_version < 1
        or not isinstance(snapshot.source_hash, str) or len(snapshot.source_hash) != 64
        or any(char not in "0123456789abcdef" for char in snapshot.source_hash)
        or not isinstance(payload, dict) or set(payload) != _PAYLOAD_FIELDS
        or not isinstance(payload["figures"], list)
    ):
        raise _invalid_reference()
    ordered = sorted(resources, key=lambda row: row[0].position)
    if len(ordered) != len(payload["figures"]):
        raise _invalid_reference()
    result: list[dict[str, Any]] = []
    for position, ((association, resource), figure) in enumerate(
        zip(ordered, payload["figures"], strict=True),
    ):
        suffix = _IMAGE_SUFFIXES.get(resource.mime_type)
        if (
            association.snapshot_id != snapshot.id or association.position != position
            or association.resource_id != resource.id
            or not isinstance(figure, dict)
            or set(figure) != {"artifact_id", "path", "role", "option_label"}
            or figure["artifact_id"] != str(resource.id)
            or figure["path"] != f"题图 {position + 1}"
            or figure["role"] != association.role
            or figure["option_label"] != association.option_label
            or suffix is None
            or resource.storage_key != f"composer/{resource.id.hex}.{suffix}"
            or type(resource.size_bytes) is not int or resource.size_bytes < 0
            or not isinstance(resource.sha256, str) or len(resource.sha256) != 64
            or any(char not in "0123456789abcdef" for char in resource.sha256)
        ):
            raise _invalid_reference()
        result.append({
            "resource_id": str(resource.id), "position": position,
            "sha256": resource.sha256, "size_bytes": resource.size_bytes,
            "mime_type": resource.mime_type, "role": association.role,
            "option_label": association.option_label,
        })
    return result


def compute_reference_content_hash(
    reference: DifficultyReferenceSet,
    entries: Sequence[tuple[DifficultyReferenceEntry, ComposerSnapshot]],
    resources: Sequence[tuple[ComposerSnapshotFigure, ComposerResource]],
) -> str:
    """Bind frozen snapshots and image identities, never labels or current sources."""
    ordered = sorted(entries, key=lambda row: row[0].position)
    snapshot_ids = {snapshot.id for _, snapshot in ordered}
    if (
        len(ordered) != reference.actual_count
        or [entry.position for entry, _ in ordered] != list(range(1, len(ordered) + 1))
        or len({entry.id for entry, _ in ordered}) != len(ordered)
        or len({entry.source_question_id for entry, _ in ordered}) != len(ordered)
        or len(snapshot_ids) != len(ordered)
        or any(association.snapshot_id not in snapshot_ids for association, _ in resources)
    ):
        raise _invalid_reference()
    by_snapshot: dict[UUID, list[tuple[ComposerSnapshotFigure, ComposerResource]]] = {
        snapshot_id: [] for snapshot_id in snapshot_ids
    }
    for association, resource in resources:
        by_snapshot[association.snapshot_id].append((association, resource))
    materials: list[dict[str, Any]] = []
    for entry, snapshot in ordered:
        if (
            entry.set_id != reference.id or entry.snapshot_id != snapshot.id
            or entry.source_question_id != snapshot.source_question_id
        ):
            raise _invalid_reference()
        materials.append({
            "id": str(entry.id), "position": entry.position,
            "snapshot_id": str(snapshot.id), "source_question_id": str(entry.source_question_id),
            "source_version": snapshot.source_version, "source_hash": snapshot.source_hash,
            "snapshot_schema_version": snapshot.schema_version,
            "content_fingerprint": entry.content_fingerprint,
            "payload": snapshot.payload,
            "figures": _resource_material(snapshot, by_snapshot[snapshot.id]),
        })
    return canonical_hash({
        "schema_version": 1, "set_id": str(reference.id), "owner_id": str(reference.owner_id),
        "course_scope": reference.course_scope, "purpose": reference.purpose,
        "sampling_version": reference.sampling_version, "seed": reference.seed,
        "requested_count": reference.requested_count, "available_count": reference.available_count,
        "actual_count": reference.actual_count, "shortfall_count": reference.shortfall_count,
        "private_coverage": reference.private_coverage,
        "public_coverage": reference.public_coverage, "entries": materials,
    })


async def _snapshot_resources(
    db: AsyncSession, snapshot_ids: set[UUID],
) -> list[tuple[ComposerSnapshotFigure, ComposerResource]]:
    if not snapshot_ids:
        return []
    return list((await db.execute(
        select(ComposerSnapshotFigure, ComposerResource)
        .join(ComposerResource, ComposerResource.id == ComposerSnapshotFigure.resource_id)
        .where(ComposerSnapshotFigure.snapshot_id.in_(snapshot_ids))
        .order_by(ComposerSnapshotFigure.snapshot_id, ComposerSnapshotFigure.position),
    )).all())


async def _reference_contents(
    db: AsyncSession, reference: DifficultyReferenceSet,
) -> list[tuple[DifficultyReferenceEntry, ComposerSnapshot]]:
    rows = list((await db.execute(
        select(DifficultyReferenceEntry, ComposerSnapshot)
        .join(ComposerSnapshot, ComposerSnapshot.id == DifficultyReferenceEntry.snapshot_id)
        .where(DifficultyReferenceEntry.set_id == reference.id)
        .order_by(DifficultyReferenceEntry.position),
    )).all())
    resources = await _snapshot_resources(db, {snapshot.id for _, snapshot in rows})
    if compute_reference_content_hash(reference, rows, resources) != reference.content_hash:
        raise _invalid_reference()
    return rows


async def _selected_sources(
    db: AsyncSession, *, selected: Sequence[CoverageCandidate], course_scope: CourseScope,
) -> tuple[dict[UUID, Question], dict[UUID, dict[str, Any]]]:
    ids = [row.question_id for row in selected]
    originals = list((await db.scalars(
        select(Question).where(Question.id.in_(ids)).order_by(Question.id)
        .execution_options(populate_existing=True),
    )).all())
    if {question.id for question in originals} != set(ids):
        raise _source_changed()
    chosen = {row.question_id: row for row in selected}
    before: dict[UUID, tuple[int, str, str]] = {}
    for question in originals:
        evidence = await reference_candidate(db, question=question, course_scope=course_scope)
        if evidence is None or evidence[0] != chosen[question.id]:
            raise _source_changed()
        before[question.id] = (
            question.version, await reference_source_signature(db, question),
            canonical_hash(evidence[1]),
        )
    await lock_source_papers(db, ids)
    questions = list((await db.scalars(
        select(Question).where(Question.id.in_(ids)).order_by(Question.id).with_for_update()
        .execution_options(populate_existing=True),
    )).all())
    if {question.id for question in questions} != set(ids):
        raise _source_changed()
    try:
        await lock_source_dependencies(db, questions)
    except SourceDependencyChanged as exc:
        raise _source_changed() from exc
    basis: dict[UUID, dict[str, Any]] = {}
    for question in questions:
        evidence = await reference_candidate(db, question=question, course_scope=course_scope)
        if (
            evidence is None or evidence[0] != chosen[question.id]
            or before[question.id] != (
                question.version, await reference_source_signature(db, question),
                canonical_hash(evidence[1]),
            )
        ):
            raise _source_changed()
        basis[question.id] = frozen_json(evidence[1])
    return {question.id: question for question in questions}, basis


async def _create_new_reference(
    db: AsyncSession, *, actor: Identity, body: CreateReferenceInput,
    input_hash: str, storage_root: Path,
) -> CreateReferenceResult:
    pool = deduplicate_reference_candidates(await load_reference_candidates(
        db, course_scope=body.course_scope,
    ))
    seed = token_hex(32)
    selected = select_reference_candidates(pool, seed=seed)
    coverage = summarize_coverage(pool, selected)
    counts = {
        "requested_count": 20, "available_count": len(pool),
        "actual_count": len(selected), "shortfall_count": 20 - len(selected),
    }
    status = "empty" if not selected else "complete" if len(selected) == 20 else "partial"
    summary = None
    if selected:
        questions, basis = await _selected_sources(
            db, selected=selected, course_scope=body.course_scope,
        )
        await lock_composer_resources(db)
        reference = DifficultyReferenceSet(
            id=uuid4(), owner_id=actor.user_id, course_scope=body.course_scope,
            purpose="development", sampling_version=SAMPLING_VERSION, seed=seed,
            content_hash="0" * 64, **counts,
            private_coverage=_private_coverage(pool, selected),
            public_coverage=[row.model_dump(mode="json") for row in coverage],
            created_at=datetime.now(timezone.utc),
        )
        entries: list[DifficultyReferenceEntry] = []
        total_bytes = 0
        for position, candidate in enumerate(selected, 1):
            question = questions[candidate.question_id]
            captured = await capture_question(
                db, question, matching_basis=basis[question.id], storage_root=storage_root,
            )
            if captured.source_question_id != question.id or captured.source_version != question.version:
                raise _source_changed()
            total_bytes += sum(figure.size_bytes for figure in captured.figures)
            check_paper_image_budget(total_bytes)
            # A successfully created batch must already support its blind reader.
            project_blind_question(captured.payload, course_scope=body.course_scope)
            entries.append(DifficultyReferenceEntry(
                id=uuid4(), set_id=reference.id, position=position,
                snapshot_id=captured.snapshot_id, source_question_id=question.id,
                content_fingerprint=candidate.content_fingerprint, label_version=0,
            ))
        snapshots = {snapshot.id: snapshot for snapshot in (await db.scalars(
            select(ComposerSnapshot).where(ComposerSnapshot.id.in_(
                [entry.snapshot_id for entry in entries],
            )),
        )).all()}
        if set(snapshots) != {entry.snapshot_id for entry in entries}:
            raise _invalid_reference()
        resources = await _snapshot_resources(db, set(snapshots))
        reference.content_hash = compute_reference_content_hash(
            reference, [(entry, snapshots[entry.snapshot_id]) for entry in entries], resources,
        )
        db.add(reference)
        await db.flush()
        db.add_all(entries)
        await db.flush()
        summary = _summary(reference)
    result = CreateReferenceResult(result_status=status, reference_set=summary, **counts)
    receipt = DifficultyReferenceRequest(
        id=uuid4(), owner_id=actor.user_id, request_key=body.request_key, input_hash=input_hash,
        seed=seed, result_status=status, set_id=summary.id if summary else None,
        result_json=result.model_dump(mode="json"),
    )
    db.add(receipt)
    await db.flush()
    await append_audit_event(
        db, entity_type="difficulty_reference_set", entity_id=receipt.set_id or receipt.id,
        action="reference_set_created", actor=actor,
        summary={
            "request_key": str(body.request_key), "input_hash": input_hash,
            "set_id": str(receipt.set_id) if receipt.set_id is not None else None,
            "result_status": status, "counts": counts, "sampling_version": SAMPLING_VERSION,
        },
    )
    return result


async def create_reference_set(
    db: AsyncSession, *, actor: Identity, body: CreateReferenceInput, storage_root: Path,
) -> CreateReferenceResult:
    """Commit one complete batch/empty receipt, or replay the exact committed result."""
    normalized = {
        "schema_version": 1, "course_scope": body.course_scope, "requested_count": 20,
        "purpose": "development", "sampling_version": SAMPLING_VERSION,
    }
    input_hash = canonical_hash(normalized)
    for attempt in range(2):
        try:
            await begin_reference_transaction(db)
            receipt = await db.scalar(
                select(DifficultyReferenceRequest).where(
                    DifficultyReferenceRequest.owner_id == actor.user_id,
                    DifficultyReferenceRequest.request_key == body.request_key,
                ).with_for_update().execution_options(populate_existing=True),
            )
            if receipt is None:
                result = await _create_new_reference(
                    db, actor=actor, body=body, input_hash=input_hash, storage_root=storage_root,
                )
            else:
                if receipt.input_hash != input_hash:
                    raise BusinessError(ErrorCode.IDEMPOTENCY_CONFLICT, "创建请求与原参考批次不一致")
                try:
                    result = CreateReferenceResult.model_validate(frozen_json(receipt.result_json))
                except (TypeError, ValueError, ValidationError) as exc:
                    raise _invalid_reference() from exc
                if (
                    result.result_status != receipt.result_status
                    or (result.reference_set.id if result.reference_set else None) != receipt.set_id
                    or (result.reference_set is not None and result.reference_set.course_scope != body.course_scope)
                ):
                    raise _invalid_reference()
            await db.commit()
            return result
        except BaseException as exc:
            await db.rollback()
            if retryable_reference_creation_error(exc):
                if attempt == 0:
                    continue
                raise _source_changed() from exc
            raise
    raise _source_changed()


async def get_owned_reference_set(
    db: AsyncSession, *, actor: Identity, set_id: UUID, lock: bool = False,
) -> DifficultyReferenceSet:
    statement = select(DifficultyReferenceSet).where(
        DifficultyReferenceSet.id == set_id, DifficultyReferenceSet.owner_id == actor.user_id,
    )
    if lock:
        statement = statement.with_for_update().execution_options(populate_existing=True)
    reference = await db.scalar(statement)
    if reference is None:
        raise _not_found()
    return reference


async def _latest_labels(
    db: AsyncSession, reference: DifficultyReferenceSet,
    entries: Sequence[DifficultyReferenceEntry],
) -> dict[UUID, LabelView]:
    reviewed = [entry for entry in entries if entry.label_version > 0]
    if not reviewed:
        return {}
    rows = (await db.scalars(
        select(DifficultyReferenceLabel).where(
            DifficultyReferenceLabel.set_id == reference.id,
            or_(*(and_(
                DifficultyReferenceLabel.entry_id == entry.id,
                DifficultyReferenceLabel.version == entry.label_version,
            ) for entry in reviewed)),
        ),
    )).all()
    if len(rows) != len(reviewed) or {row.entry_id for row in rows} != {entry.id for entry in reviewed}:
        raise _invalid_reference()
    try:
        return {row.entry_id: LabelView.model_validate(row) for row in rows}
    except (TypeError, ValueError, ValidationError) as exc:
        raise _invalid_reference() from exc


async def reference_detail(
    db: AsyncSession, *, actor: Identity, set_id: UUID,
) -> ReferenceView:
    reference = await get_owned_reference_set(db, actor=actor, set_id=set_id)
    rows = await _reference_contents(db, reference)
    labels = await _latest_labels(db, reference, [entry for entry, _ in rows])
    from app.services.difficulty_calibration.review import reference_progress

    return ReferenceView(
        reference_set=_summary(reference),
        progress=await reference_progress(db, set_id=reference.id),
        entries=[BlindEntryView(
            id=entry.id, position=entry.position,
            question=project_blind_question(snapshot.payload, course_scope=reference.course_scope),
            latest_label=labels.get(entry.id), label_version=entry.label_version,
        ) for entry, snapshot in rows],
    )


async def reference_list(
    db: AsyncSession, *, actor: Identity, page: int, page_size: int,
) -> ReferenceList:
    if type(page) is not int or page < 1 or type(page_size) is not int or not 1 <= page_size <= 100:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "参考批次分页参数无效")
    predicate = DifficultyReferenceSet.owner_id == actor.user_id
    total = int(await db.scalar(select(func.count()).select_from(DifficultyReferenceSet).where(predicate)) or 0)
    rows = (await db.scalars(
        select(DifficultyReferenceSet).where(predicate)
        .order_by(DifficultyReferenceSet.created_at.desc(), DifficultyReferenceSet.id.desc())
        .offset((page - 1) * page_size).limit(page_size),
    )).all()
    return ReferenceList(items=[_summary(row) for row in rows], total=total, page=page, page_size=page_size)


async def read_reference_figure(
    db: AsyncSession, *, actor: Identity, set_id: UUID, entry_id: UUID,
    figure_id: UUID, storage_root: Path,
) -> tuple[bytes, str]:
    reference = await get_owned_reference_set(db, actor=actor, set_id=set_id)
    entry = await db.scalar(select(DifficultyReferenceEntry).where(
        DifficultyReferenceEntry.set_id == reference.id, DifficultyReferenceEntry.id == entry_id,
    ))
    if entry is None:
        raise _not_found()
    resource = await db.scalar(
        select(ComposerResource)
        .join(ComposerSnapshotFigure, ComposerSnapshotFigure.resource_id == ComposerResource.id)
        .where(ComposerSnapshotFigure.snapshot_id == entry.snapshot_id, ComposerResource.id == figure_id),
    )
    if resource is None:
        raise _not_found()
    # Authorize all three parents before touching bytes. Only this resource's
    # server-generated private filename can be opened, even if its MIME changed.
    if resource.storage_key not in {
        f"composer/{resource.id.hex}.{suffix}" for suffix in _IMAGE_SUFFIXES.values()
    }:
        raise _invalid_reference()
    raw = read_storage_bytes(storage_root=storage_root, storage_key=resource.storage_key)
    validate_image(
        raw=raw, expected_sha256=resource.sha256, expected_size=resource.size_bytes,
        mime_type=resource.mime_type,
    )
    # Specific byte/MIME failures take precedence, but no bytes are returned until
    # the whole immutable binding is verified. Never read the original source.
    await _reference_contents(db, reference)
    return raw, resource.mime_type


__all__ = [
    "create_reference_set", "get_owned_reference_set", "reference_detail", "reference_list",
    "read_reference_figure", "compute_reference_content_hash", "retryable_reference_creation_error",
]
