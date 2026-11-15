"""Owner-only append-only blind labels and exact committed request receipts."""

from uuid import UUID

from sqlalchemy import and_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.identity import Identity
from app.models import (
    DifficultyReferenceEntry,
    DifficultyReferenceLabel,
    DifficultyReferenceSet,
)
from app.schemas.difficulty_reference import (
    LabelInput,
    LabelResult,
    LabelView,
    ReviewProgress,
)
from app.services.audit import append_audit_event
from app.services.difficulty_calibration.sampling import label_disposition
from app.services.difficulty_calibration.session import (
    begin_reference_transaction,
    database_error_details,
)
from app.services.metadata.snapshot import canonical_hash
from app.utils.errors import BusinessError, ErrorCode


async def reference_progress(db: AsyncSession, *, set_id: UUID) -> ReviewProgress:
    """Internal read: the caller must already have authorized the parent set."""
    rows = (await db.execute(
        select(DifficultyReferenceEntry.label_version, DifficultyReferenceLabel)
        .outerjoin(
            DifficultyReferenceLabel,
            and_(
                DifficultyReferenceLabel.set_id == DifficultyReferenceEntry.set_id,
                DifficultyReferenceLabel.entry_id == DifficultyReferenceEntry.id,
                DifficultyReferenceLabel.version == DifficultyReferenceEntry.label_version,
            ),
        )
        .where(DifficultyReferenceEntry.set_id == set_id),
    )).all()
    labels: list[LabelView] = []
    for version, label in rows:
        if version > 0 and label is None:
            raise BusinessError(ErrorCode.INTERNAL_ERROR, "参考标注游标缺少对应修订")
        if label is not None:
            labels.append(LabelView.model_validate(label))
    review_required = sum(label.disposition == "review_required" for label in labels)
    return ReviewProgress(
        total=len(rows), reviewed=len(labels), unreviewed=len(rows) - len(labels),
        usable_development=len(labels) - review_required, review_required=review_required,
    )


def _historical_result(label: DifficultyReferenceLabel, *, body: LabelInput) -> LabelResult:
    try:
        result = LabelResult.model_validate(label.result_json)
    except (TypeError, ValueError) as exc:
        raise BusinessError(ErrorCode.INTERNAL_ERROR, "参考标注回执不完整") from exc
    if (
        result.set_id != label.set_id
        or result.entry_id != label.entry_id
        or result.content_hash != body.content_hash
        or result.label.id != label.id
        or result.label.version != label.version
    ):
        raise BusinessError(ErrorCode.INTERNAL_ERROR, "参考标注回执不完整")
    return result


async def _save_reference_label_once(
    db: AsyncSession, *, actor: Identity, set_id: UUID, body: LabelInput,
) -> LabelResult:
    from app.services.difficulty_calibration.sets import get_owned_reference_set

    reference = await get_owned_reference_set(db, actor=actor, set_id=set_id, lock=True)
    # FOR UPDATE alone does not refresh a waiting RR snapshot when only a child
    # changes. Keep every immutable set value unchanged, but write its row so a
    # concurrent waiter must reopen RR after PostgreSQL's definite 40001 abort.
    await db.execute(
        update(DifficultyReferenceSet)
        .where(DifficultyReferenceSet.id == reference.id)
        .values(content_hash=DifficultyReferenceSet.content_hash)
        .execution_options(synchronize_session=False),
    )
    input_hash = canonical_hash({
        "schema_version": 1,
        "set_id": str(set_id),
        "input": body.model_dump(mode="json", exclude={"request_key"}),
    })
    previous = await db.scalar(select(DifficultyReferenceLabel).where(
        DifficultyReferenceLabel.set_id == set_id,
        DifficultyReferenceLabel.request_key == body.request_key,
    ))
    if previous is not None:
        if previous.input_hash != input_hash:
            raise BusinessError(ErrorCode.IDEMPOTENCY_CONFLICT, "标注请求与原修订不一致")
        # Never reconstruct a historical receipt from current cursors/progress.
        return _historical_result(previous, body=body)
    entry = await db.scalar(
        select(DifficultyReferenceEntry)
        .where(
            DifficultyReferenceEntry.set_id == set_id,
            DifficultyReferenceEntry.id == body.entry_id,
        )
        .with_for_update()
        .execution_options(populate_existing=True),
    )
    if entry is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "参考条目不存在")
    if body.content_hash != reference.content_hash or body.expected_version != entry.label_version:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "参考内容或标注版本已变化，请读取当前修订")
    disposition, reasons = label_disposition(
        body.grade, contaminated=body.contaminated,
        content_error=body.content_error, solution_conflict=body.solution_conflict,
    )
    version = entry.label_version + 1
    label = DifficultyReferenceLabel(
        set_id=set_id, entry_id=entry.id, actor_id=actor.user_id,
        request_key=body.request_key, version=version, phase="blind",
        grade=body.grade, reason=body.reason, contaminated=body.contaminated,
        content_error=body.content_error, solution_conflict=body.solution_conflict,
        exclusion_reasons=list(reasons), disposition=disposition,
        input_hash=input_hash, result_json={},
    )
    db.add(label)
    entry.label_version = version
    await db.flush()
    result = LabelResult(
        set_id=set_id, entry_id=entry.id, content_hash=reference.content_hash,
        label=LabelView.model_validate(label),
        progress=await reference_progress(db, set_id=set_id),
    )
    label.result_json = result.model_dump(mode="json")
    await append_audit_event(
        db, entity_type="difficulty_reference_label", entity_id=label.id,
        action="reference_label_saved", actor=actor,
        summary={
            "set_id": str(set_id), "entry_id": str(entry.id), "version": version,
            "grade": body.grade, "disposition": disposition,
            "contaminated": body.contaminated, "content_error": body.content_error,
            "solution_conflict": body.solution_conflict,
        },
    )
    await db.flush()
    return result


async def save_reference_label(
    db: AsyncSession, *, actor: Identity, set_id: UUID, body: LabelInput,
) -> LabelResult:
    for attempt in range(2):
        try:
            await begin_reference_transaction(db)
            result = await _save_reference_label_once(db, actor=actor, set_id=set_id, body=body)
            await db.commit()
            return result
        except BaseException as exc:
            await db.rollback()
            states, _ = database_error_details(exc)
            if isinstance(exc, Exception) and attempt == 0 and states == {"40001"}:
                continue  # Known abort only; the next attempt starts a fresh RR view.
            raise
    raise AssertionError("标注重试循环不应耗尽")


__all__ = ["reference_progress", "save_reference_label"]
