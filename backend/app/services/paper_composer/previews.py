"""Commit a complete private preview and its durable receipt in one RR transaction."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.identity import Identity
from app.models import (
    ComposedPaper, ComposedPaperItem, ComposerGenerationRequest, ComposerSnapshot,
    PaperQuestion, Question,
)
from app.models.learning import LearningExam, LearningGrading, LearningStudent, LearningTask
from app.schemas.paper_composer import (
    ComposerConditions, GenerateInput, GenerationResult, PaperItemView, PaperView,
)
from app.services.audit import append_audit_event
from app.services.composer_snapshots.capture import capture_question
from app.services.composer_snapshots.source_locks import lock_source_papers
from app.services.composer_snapshots.storage import check_paper_image_budget
from app.services.composer_snapshots.types import CapturedQuestion
from app.services.metadata.snapshot import canonical_hash
from app.services.paper_composer.repository import (
    eligible_candidates,
    verify_locked_shanghai_sources,
)
from app.services.paper_composer.selection import (
    select_candidates,
    select_locked_candidates,
)
from app.services.paper_composer.session import begin_composer_transaction, database_error_chain
from app.services.questions.english_group import with_english_group
from app.services.questions.english_passage import READING, formal_reading_passages
from app.utils.errors import BusinessError, ErrorCode

ALGORITHM_VERSION = "composer-v1"
PREVIEW_LIFETIME = timedelta(hours=24)
# Promotion, reference creation and GC all take this same transaction-level lock.
RESOURCE_LOCK_KEY = int.from_bytes(
    hashlib.sha256(b"paper-composer-resources-v1").digest()[:8], "big", signed=True,
)
_RECEIPT_UNIQUE = "uq_composer_generation_requests_owner_key"


def _json_scalar(value: object) -> str:
    if isinstance(value, Enum):
        return str(value.value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, (UUID, Decimal)):
        return str(value)
    raise TypeError("unsupported composer snapshot value")


def frozen_json(value: Any) -> Any:
    """Detach server-owned structured data and make it suitable for JSONB and DTOs."""
    return json.loads(json.dumps(
        value, ensure_ascii=False, allow_nan=False, default=_json_scalar,
    ))


def normalized_conditions(conditions: ComposerConditions) -> ComposerConditions:
    values = conditions.model_dump(mode="json")
    values["knowledge_ids"] = sorted(set(values["knowledge_ids"]))
    return ComposerConditions.model_validate(values)


async def lock_composer_resources(db: AsyncSession) -> None:
    await db.execute(select(func.pg_advisory_xact_lock(RESOURCE_LOCK_KEY)))


def _conflict() -> BusinessError:
    return BusinessError(ErrorCode.IDEMPOTENCY_CONFLICT, "该生成请求发生冲突，请重试原请求")


def _expired() -> BusinessError:
    return BusinessError(ErrorCode.SNAPSHOT_EXPIRED, "该预览已过期，请明确发起新的组卷请求")


def _invalid_source() -> BusinessError:
    return BusinessError(ErrorCode.VERSION_CONFLICT, "组卷来源发生变化，未生成不完整试卷")


def _retryable_database_error(exc: BaseException) -> bool:
    states: set[str] = set()
    constraints: set[str] = set()
    for error, state in database_error_chain(exc):
        if state is not None:
            states.add(state)
        diagnostic = getattr(error, "diag", None)
        constraint = getattr(error, "constraint_name", None) or getattr(diagnostic, "constraint_name", None)
        if isinstance(constraint, str):
            constraints.add(constraint)
    if "40001" in states:
        return True
    return "23505" in states and (not constraints or constraints == {_RECEIPT_UNIQUE})


async def paper_view(db: AsyncSession, paper: ComposedPaper, *, actor: Identity) -> PaperView:
    """Render only the stored snapshots; live rows contribute an existence flag only."""
    if paper.owner_id != actor.user_id:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "试卷不存在")
    rows = (await db.execute(
        select(ComposedPaperItem, ComposerSnapshot)
        .join(ComposerSnapshot, ComposerSnapshot.id == ComposedPaperItem.snapshot_id)
        .where(ComposedPaperItem.paper_id == paper.id)
        .order_by(ComposedPaperItem.position)
    )).all()
    source_ids = {item.source_question_id for item, _ in rows}
    available = set((await db.scalars(
        select(Question.id).where(Question.id.in_(source_ids)),
    )).all()) if source_ids else set()
    if (
        not rows
        or len(rows) != sum(row["actual"] for row in paper.counts.values())
        or any(
            item.position != index or item.source_question_id != snapshot.source_question_id
            for index, (item, snapshot) in enumerate(rows, start=1)
        )
    ):
        raise _invalid_source()
    return PaperView(
        id=paper.id, state=paper.state, result_status=paper.result_status,
        title=paper.title, conditions=paper.conditions, counts=paper.counts,
        preview_hash=paper.preview_hash, created_at=paper.created_at,
        expires_at=paper.expires_at, saved_at=paper.saved_at,
        items=[PaperItemView(
            id=item.id, position=item.position, snapshot_id=item.snapshot_id,
            source_question_id=item.source_question_id,
            source_available=item.source_question_id in available,
            snapshot=with_english_group(frozen_json(snapshot.payload)),
        ) for item, snapshot in rows],
    )


async def _replay(
    db: AsyncSession, receipt: ComposerGenerationRequest, *, actor: Identity, payload_hash: str,
) -> GenerationResult:
    if receipt.payload_hash != payload_hash:
        raise _conflict()
    if receipt.result_status == "empty":
        return GenerationResult(result_status="empty", counts=receipt.counts, preview=None)
    paper = await db.scalar(
        select(ComposedPaper)
        .where(ComposedPaper.id == receipt.paper_id, ComposedPaper.owner_id == actor.user_id)
        .with_for_update(),
    )
    if paper is None:
        raise _expired()
    if paper.state != "saved" and (
        paper.expires_at is None or paper.expires_at <= datetime.now(timezone.utc)
        or receipt.expires_at is None or receipt.expires_at <= datetime.now(timezone.utc)
    ):
        raise _expired()
    view = await paper_view(db, paper, actor=actor)
    return GenerationResult(result_status=receipt.result_status, counts=receipt.counts, preview=view)


async def _student_done_question_ids(
    db: AsyncSession, *, owner_id: UUID, student_id: UUID,
) -> set[UUID]:
    student = await db.scalar(select(LearningStudent.id).where(
        LearningStudent.id == student_id, LearningStudent.owner_id == owner_id,
    ))
    if student is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "学生档案不存在")
    cutoff_date = date.today() - timedelta(days=180)
    cutoff_dt = datetime.now(timezone.utc) - timedelta(days=180)
    exam_papers = set((await db.scalars(select(LearningExam.paper_id).where(
        LearningExam.student_id == student_id,
        LearningExam.paper_id.is_not(None),
        LearningExam.exam_date >= cutoff_date,
    ))).all())
    grading_papers = set((await db.scalars(select(LearningGrading.paper_id).where(
        LearningGrading.student_id == student_id,
        LearningGrading.paper_id.is_not(None),
        LearningGrading.created_at >= cutoff_dt,
    ))).all())
    paper_ids = exam_papers | grading_papers
    done_ids: set[UUID] = set()
    if paper_ids:
        done_ids.update((await db.scalars(select(PaperQuestion.question_id).where(
            PaperQuestion.paper_id.in_(paper_ids),
        ))).all())
    composed_ids = set((await db.scalars(select(LearningTask.composed_paper_id).where(
        LearningTask.student_id == student_id,
        LearningTask.composed_paper_id.is_not(None),
        LearningTask.created_at >= cutoff_dt,
    ))).all())
    if composed_ids:
        done_ids.update((await db.scalars(select(ComposedPaperItem.source_question_id).where(
            ComposedPaperItem.paper_id.in_(composed_ids),
        ))).all())
    return done_ids


async def _new_generation(
    db: AsyncSession, *, actor: Identity, body: GenerateInput,
    conditions: ComposerConditions, payload_hash: str, storage_root: Path,
) -> GenerationResult:
    pool = await eligible_candidates(db, conditions)
    candidates_pool = pool.candidates
    if conditions.exclude_student_id is not None:
        done_ids = await _student_done_question_ids(
            db, owner_id=actor.user_id, student_id=conditions.exclude_student_id,
        )
        if done_ids:
            candidates_pool = [c for c in candidates_pool if c.question_id not in done_ids]
    seed = uuid4().hex
    if conditions.question_ids is not None:
        selection = select_locked_candidates(
            candidates_pool, conditions.question_ids, conditions.counts,
        )
    else:
        selection = select_candidates(candidates_pool, conditions.counts, seed)
    counts = {kind: asdict(row) for kind, row in selection.counts.items()}
    receipt = ComposerGenerationRequest(
        id=uuid4(), owner_id=actor.user_id, request_key=body.request_key,
        payload_hash=payload_hash, result_status=selection.result_status, counts=counts,
    )
    preview = None
    if selection.question_ids:
        if conditions.subject in {"english", "physics"}:
            await lock_source_papers(db, list(selection.question_ids))
        # Lock source rows in a global UUID order before the resource namespace.
        # A concurrent source edit under RR raises 40001 rather than mixing versions.
        questions = (await db.scalars(
            select(Question).where(Question.id.in_(selection.question_ids))
            .order_by(Question.id).with_for_update()
            .execution_options(populate_existing=True),
        )).all()
        by_id = {question.id: question for question in questions}
        candidates = {candidate.question_id: candidate for candidate in pool.candidates}
        if set(by_id) != set(selection.question_ids):
            raise _invalid_source()
        if conditions.subject in {"english", "physics"}:
            await db.scalars(
                select(PaperQuestion).where(PaperQuestion.question_id.in_(selection.question_ids))
                .order_by(PaperQuestion.paper_id, PaperQuestion.source_order, PaperQuestion.id)
                .with_for_update().execution_options(populate_existing=True),
            )
            await verify_locked_shanghai_sources(
                db,
                questions=[by_id[question_id] for question_id in selection.question_ids],
                conditions=conditions,
                matching_basis_by_question=pool.matching_basis_by_question,
            )
        await lock_composer_resources(db)
        passages = await formal_reading_passages(db, [q.id for q in questions if q.english_question_kind == READING])
        captures: list[tuple[UUID, CapturedQuestion, str | None]] = []
        total_image_bytes = 0
        for question_id in selection.question_ids:
            question = by_id[question_id]
            basis = pool.matching_basis_by_question.get(question_id)
            if basis is None or question_id not in candidates:
                raise _invalid_source()
            captured = await capture_question(
                db, question, matching_basis=basis, storage_root=storage_root,
                **({"passages": passages} if question.english_question_kind == READING else {}),
            )
            if captured.source_question_id != question_id or captured.source_version != question.version:
                raise _invalid_source()
            total_image_bytes += sum(figure.size_bytes for figure in captured.figures)
            check_paper_image_budget(total_image_bytes)
            captures.append((uuid4(), captured, candidates[question_id].content_fingerprint or None))
        if len(captures) != sum(row["actual"] for row in counts.values()):
            raise _invalid_source()
        created_at = datetime.now(timezone.utc)
        paper_id = uuid4()
        condition_values = conditions.model_dump(mode="json")
        expanded_scope = frozen_json(pool.expanded_scope)
        preview_hash = canonical_hash({
            "schema_version": 1, "paper_id": str(paper_id), "owner_id": str(actor.user_id),
            "conditions": condition_values, "expanded_scope": expanded_scope,
            "seed": seed, "algorithm_version": ALGORITHM_VERSION, "counts": counts,
            "items": [{
                "id": str(item_id), "position": position,
                "snapshot_id": str(captured.snapshot_id),
                "source_question_id": str(captured.source_question_id),
                "source_version": captured.source_version, "source_hash": captured.source_hash,
                "content_fingerprint": fingerprint, "snapshot": captured.payload,
            } for position, (item_id, captured, fingerprint) in enumerate(captures, start=1)],
        })
        paper = ComposedPaper(
            id=paper_id, owner_id=actor.user_id, state="preview",
            result_status=selection.result_status, conditions=condition_values,
            expanded_scope=expanded_scope, seed=seed, algorithm_version=ALGORITHM_VERSION,
            counts=counts, preview_hash=preview_hash, title=None, created_at=created_at,
            expires_at=created_at + PREVIEW_LIFETIME, saved_at=None,
        )
        db.add(paper)
        await db.flush()
        db.add_all([ComposedPaperItem(
            id=item_id, paper_id=paper_id, position=position,
            snapshot_id=captured.snapshot_id, source_question_id=captured.source_question_id,
            content_fingerprint=fingerprint,
        ) for position, (item_id, captured, fingerprint) in enumerate(captures, start=1)])
        receipt.paper_id = paper_id
        receipt.expires_at = paper.expires_at
        await db.flush()
        preview = await paper_view(db, paper, actor=actor)
    db.add(receipt)
    await db.flush()
    summary = {
        "request_key": str(body.request_key), "payload_hash": payload_hash,
        "result_status": selection.result_status, "counts": counts,
        "algorithm_version": ALGORITHM_VERSION,
    }
    context = None
    if receipt.paper_id is not None:
        summary["paper_id"] = str(receipt.paper_id)
        context = {"paper_id": receipt.paper_id}
    await append_audit_event(
        db, entity_type="composer_generation", entity_id=receipt.id,
        action="generated", actor=actor, summary=summary, context=context,
    )
    return GenerationResult(result_status=selection.result_status, counts=counts, preview=preview)


async def generate_preview(
    db: AsyncSession, *, actor: Identity, body: GenerateInput, storage_root: Path,
) -> GenerationResult:
    """Commit before returning; only owner/key uniqueness and 40001 get one retry."""
    conditions = normalized_conditions(body.conditions)
    payload_hash = canonical_hash(conditions.model_dump(mode="json"))
    for attempt in range(2):
        try:
            await begin_composer_transaction(db)
            receipt = await db.scalar(
                select(ComposerGenerationRequest)
                .where(
                    ComposerGenerationRequest.owner_id == actor.user_id,
                    ComposerGenerationRequest.request_key == body.request_key,
                ).with_for_update(),
            )
            if receipt is not None:
                result = await _replay(db, receipt, actor=actor, payload_hash=payload_hash)
            else:
                result = await _new_generation(
                    db, actor=actor, body=body, conditions=conditions,
                    payload_hash=payload_hash, storage_root=storage_root,
                )
            await db.commit()
            return result
        except BaseException as exc:
            await db.rollback()
            if _retryable_database_error(exc):
                if attempt == 0:
                    continue
                raise _conflict() from exc
            raise
    raise _conflict()


def compute_preview_hash(
    paper: ComposedPaper, rows: list[tuple[ComposedPaperItem, ComposerSnapshot]],
) -> str:
    """Recompute the fixed content contract for save-time integrity checks."""
    return canonical_hash({
        "schema_version": 1, "paper_id": str(paper.id), "owner_id": str(paper.owner_id),
        "conditions": paper.conditions, "expanded_scope": paper.expanded_scope,
        "seed": paper.seed, "algorithm_version": paper.algorithm_version, "counts": paper.counts,
        "items": [{
            "id": str(item.id), "position": item.position,
            "snapshot_id": str(snapshot.id), "source_question_id": str(item.source_question_id),
            "source_version": snapshot.source_version, "source_hash": snapshot.source_hash,
            "content_fingerprint": item.content_fingerprint, "snapshot": snapshot.payload,
        } for item, snapshot in rows],
    })
