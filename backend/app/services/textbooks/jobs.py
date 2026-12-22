"""Textbook batch control and pollable transactional publication outbox."""

import uuid
from collections import Counter
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from typing import TypeGuard

from sqlalchemy import exists, func, or_, select, update
from sqlalchemy.dialects.postgresql import insert

from app.clients.split_constants import CHAT_MODEL_ROLES
from app.config import settings
from app.models.model_binding import ModelBinding, ModelBindingStatus
from app.models.question import Question, QuestionQuality
from app.models.question_textbook import QuestionTextbookRevision as Revision
from app.models.textbook_jobs import TextbookBatch as Batch, TextbookJob as Job
from app.services.metadata.snapshot import assert_question_supported
from app.services.textbooks.catalog import CATALOG_VERSION
from app.services.textbooks.queries import current_revision
from app.utils.errors import BusinessError, ErrorCode

# One claimant at a time across worker processes; no DB transaction spans a network call.
_CLAIM_MUTEX = int.from_bytes(sha256(b"mathagent:textbook:claim:v1").digest()[:8], "big", signed=True)
_CREATE_MUTEX = int.from_bytes(sha256(b"mathagent:textbook:create:v1").digest()[:8], "big", signed=True)
LEASE = timedelta(minutes=5)


def now() -> datetime:
    return datetime.now(timezone.utc)


def binding_id() -> uuid.UUID | None:
    value = settings.TEXTBOOK_MODEL_BINDING_ID
    if not value or not settings.TEXTBOOK_CONTENTS_SOURCE_DIR:
        return None
    try:
        return uuid.UUID(value)
    except ValueError:
        return None


def usable_binding(binding: ModelBinding | None) -> TypeGuard[ModelBinding]:
    return bool(binding and binding.is_enabled and binding.status == ModelBindingStatus.active
                and binding.purpose in CHAT_MODEL_ROLES)


def eligible(question) -> bool:
    if question is None or question.quality_status != QuestionQuality.active or question.subject != "math":
        return False
    try:
        assert_question_supported(question)
    except BusinessError as exc:
        if exc.code != ErrorCode.METADATA_SCOPE_UNSUPPORTED:
            raise
        return False
    return True


def _job_values(question, binding, *, revision=0, batch_id=None):
    return {
        "id": uuid.uuid4(), "batch_id": batch_id, "question_id": question.id,
        "question_version": question.version, "content_fingerprint": question.content_fingerprint,
        "association_revision": revision, "catalog_version": CATALOG_VERSION, "state": "queued",
        "model_binding_id": binding.id, "provider_revision_id": binding.provider_revision_id,
    }


def _insert_jobs(rows):
    return insert(Job).values(rows).on_conflict_do_nothing(constraint="uq_textbook_job_input")


def enqueue_on_publish_sync(db, question) -> None:
    """New canonical question only; rollback removes this work atomically."""
    if not settings.TEXTBOOK_AUTO_LINK_ON_PUBLISH or not eligible(question):
        return
    identifier = binding_id()
    if identifier is None:
        return
    binding = db.get(ModelBinding, identifier)
    if usable_binding(binding):
        db.execute(_insert_jobs([_job_values(question, binding)]))


async def _candidates(db, ids, *, lock=False):
    stmt = select(Question).where(Question.id.in_(ids)).order_by(Question.id)
    if lock:
        stmt = stmt.with_for_update()
    questions = {q.id: q for q in (await db.scalars(stmt)).all()}
    current = {r.question_id: r for r in (await db.scalars(select(Revision).where(
        Revision.question_id.in_(ids), *current_revision(),
    ))).all()}
    submitted = {(q, v, r) for q, v, r in (await db.execute(select(
        Job.question_id, Job.question_version, Job.association_revision,
    ).where(Job.question_id.in_(ids), Job.catalog_version == CATALOG_VERSION))).all()}
    rows = []
    categories: Counter[str] = Counter()
    for qid in ids:
        q = questions.get(qid)
        rev = current.get(qid)
        if q is None or not eligible(q):
            categories["unsupported_or_missing"] += 1
        elif rev and rev.source == "manual":
            categories["manual_preserved"] += 1
        elif rev and rev.state == "linked" and rev.question_version == q.version:
            categories["already_linked"] += 1
        elif (qid, q.version, rev.revision if rev else 0) in submitted:
            categories["already_submitted"] += 1
        else:
            categories["eligible"] += 1
            rows.append((q, rev.revision if rev else 0))
    return rows, dict(categories)


async def preview(db, ids) -> dict:
    rows, categories = await _candidates(db, ids)
    identifier = binding_id()
    ready = usable_binding(await db.get(ModelBinding, identifier)) if identifier else False
    used = await reserved_calls(db)
    limit = settings.TEXTBOOK_DAILY_MODEL_CALL_LIMIT
    return {
        "requested_count": len(ids), "categories": categories,
        "max_model_calls": len(rows), "submission_configured": ready,
        "daily_call_limit": limit, "daily_calls_remaining": max(0, limit - used),
    }


async def start(db, ids, *, key: str, actor_id):
    digest = sha256(",".join(sorted(map(str, ids))).encode()).hexdigest()
    await db.execute(select(func.pg_advisory_xact_lock(_CREATE_MUTEX)))
    existing = await db.scalar(select(Batch).where(Batch.idempotency_key == key))
    if existing is not None:
        if existing.request_hash != digest or existing.actor_id != actor_id:
            raise BusinessError(ErrorCode.IDEMPOTENCY_CONFLICT, "幂等键已被其他教材关联请求使用")
        return existing, True
    identifier = binding_id()
    binding = await db.get(ModelBinding, identifier) if identifier else None
    if not usable_binding(binding):
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "教材分类需要显式配置目录来源和已启用的视觉模型")
    rows, _ = await _candidates(db, ids, lock=True)
    batch = Batch(
        idempotency_key=key, request_hash=digest, actor_id=actor_id,
        requested_count=len(ids), queued_count=0,
    )
    db.add(batch)
    await db.flush()
    if rows:
        result = await db.scalars(_insert_jobs([
            _job_values(q, binding, revision=revision, batch_id=batch.id) for q, revision in rows
        ]).returning(Job.id))
        batch.queued_count = len(result.all())
    return batch, False


async def get_batch(db, bid, *, lock=False):
    query = select(Batch).where(Batch.id == bid)
    if lock:
        query = query.with_for_update()
    batch = await db.scalar(query)
    if batch is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "教材关联批次不存在")
    return batch


async def status(db, batch):
    counts = dict((await db.execute(
        select(Job.state, func.count()).where(Job.batch_id == batch.id).group_by(Job.state),
    )).all())
    state = batch.state if counts.get("queued") or counts.get("running") else "completed"
    rows = (await db.execute(select(Job.id, Job.question_id, Job.state, Job.result_code).where(
        Job.batch_id == batch.id,
    ).order_by(Job.created_at, Job.id))).all()
    return {
        "batch_id": batch.id, "state": state, "requested_count": batch.requested_count,
        "queued_count": batch.queued_count, "counts": counts,
        "jobs": [{"id": jid, "question_id": qid, "state": status, "code": code}
                 for jid, qid, status, code in rows],
    }


async def set_paused(db, bid, paused: bool):
    batch = await get_batch(db, bid, lock=True)
    batch.state = "paused" if paused else "running"
    return await status(db, batch)


def finish(job, state: str, code: str, *, moment=None):
    job.state = state
    job.result_code = code
    job.finished_at = moment or now()
    job.lease_expires_at = None


async def reserved_calls(db) -> int:
    # Conservatively count reservations even when delivery status is unknown or the question is deleted.
    cutoff = now() - timedelta(days=1)
    return await db.scalar(select(func.count()).select_from(Job).where(Job.send_reserved_at >= cutoff))


async def has_capacity(db, *, limit: int) -> bool:
    return limit > 0 and await reserved_calls(db) < limit


async def claim(db):
    moment = now()
    if not await db.scalar(select(func.pg_try_advisory_xact_lock(_CLAIM_MUTEX))):
        return None
    # Before reservation an interrupted worker has definitely sent nothing; after it, never resend.
    for reserved, values in (
        (False, {"state": "queued", "lease_expires_at": None}),
        (True, {"state": "unknown", "lease_expires_at": None,
                "finished_at": moment, "result_code": "receipt_unknown"}),
    ):
        condition = Job.send_reserved_at.is_not(None) if reserved else Job.send_reserved_at.is_(None)
        await db.execute(update(Job).where(Job.state == "running", Job.lease_expires_at <= moment, condition)
                         .values(**values))
    if binding_id() is None:
        await db.commit()
        return None
    if await db.scalar(select(exists().where(Job.state == "running"))):
        await db.commit()
        return None
    if not await has_capacity(db, limit=settings.TEXTBOOK_DAILY_MODEL_CALL_LIMIT):
        await db.commit()
        return None
    job = await db.scalar(
        select(Job).where(Job.state == "queued", or_(
            Job.batch_id.is_(None), exists().where(Batch.id == Job.batch_id, Batch.state == "running"),
        )).order_by(Job.created_at, Job.id).limit(1).with_for_update(skip_locked=True)
    )
    if job is None:
        await db.commit()
        return None
    job.state = "running"
    job.lease_expires_at = moment + LEASE
    job_id, lease = job.id, job.lease_expires_at
    await db.commit()
    return job_id, lease


async def retry_unsent(db, bid):
    """Explicit administrator action; never requeue a reserved or ambiguous provider receipt."""
    identifier = binding_id()
    binding = await db.get(ModelBinding, identifier) if identifier else None
    if not usable_binding(binding):
        raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "教材分类需要已配置且启用的视觉模型")
    result = await db.scalars(update(Job).where(
        Job.batch_id == bid, Job.state == "failed", Job.send_reserved_at.is_(None), Job.question_id.is_not(None),
    ).values(
        state="queued", result_code=None, finished_at=None, lease_expires_at=None,
        model_binding_id=binding.id, provider_revision_id=binding.provider_revision_id,
    ).returning(Job.id))
    retried = len(result.all())
    return {**await status(db, await get_batch(db, bid)), "retried_count": retried}
