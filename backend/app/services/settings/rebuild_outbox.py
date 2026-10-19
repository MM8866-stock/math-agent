"""重建任务的事务 outbox：提交后投递，崩溃可重放。"""

from __future__ import annotations

import uuid
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, or_, select
from sqlalchemy.orm import Session

from app.models.model_hub_outbox import ModelHubOutbox
from app.models.embedding_rebuild_job import EmbeddingRebuildJob
from app.utils.tracing import normalize_trace_id, trace_context

logger = logging.getLogger(__name__)

DISPATCH_EVENT = "dispatch"
DEFAULT_LEASE_SECONDS = 60


@dataclass(frozen=True)
class OutboxClaim:
    """一次 outbox 认领：记录 ID、重建 ID 与认领令牌。"""
    id: uuid.UUID
    rebuild_id: uuid.UUID
    claim_token: uuid.UUID
    trace_id: str | None = None


def utcnow() -> datetime:
    """返回当前 UTC 时间。"""
    return datetime.now(timezone.utc)


def enqueue_rebuild_outbox(
    db: Session,
    *,
    rebuild_id: uuid.UUID,
    event_type: str = DISPATCH_EVENT,
) -> ModelHubOutbox:
    """写入重建 outbox 事件，同类型事件已存在时直接复用。"""
    existing = db.scalar(
        select(ModelHubOutbox).where(
            ModelHubOutbox.rebuild_id == rebuild_id,
            ModelHubOutbox.event_type == event_type,
        )
    )
    if existing is not None:
        return existing
    row = ModelHubOutbox(
        rebuild_id=rebuild_id,
        event_type=event_type,
        payload={"rebuild_id": str(rebuild_id)},
        state="pending",
        attempt_count=0,
    )
    db.add(row)
    db.flush()
    return row


def requeue_rebuild_outbox(
    db: Session,
    *,
    rebuild_id: uuid.UUID,
    now: datetime | None = None,
    force: bool = False,
) -> ModelHubOutbox:
    """Ensure a recoverable rebuild has a deliverable outbox event.

    A sent event is normally final.  A still-running rebuild is exceptional: its
    worker may have died after Celery acknowledged the task, so the reconciler
    may re-arm it after one lease interval.  An explicit retry can re-arm a
    sent event immediately.  An unexpired claim is deliberately left alone so
    recovery never bypasses the dispatcher lease.
    """
    current = now or utcnow()
    row = db.scalar(
        select(ModelHubOutbox)
        .where(
            ModelHubOutbox.rebuild_id == rebuild_id,
            ModelHubOutbox.event_type == DISPATCH_EVENT,
        )
        .with_for_update()
    )
    if row is None:
        return enqueue_rebuild_outbox(db, rebuild_id=rebuild_id)
    if row.state != "sent":
        return row
    if not force and (
        row.sent_at is not None
        and row.sent_at > current - timedelta(seconds=DEFAULT_LEASE_SECONDS)
    ):
        return row
    row.state = "pending"
    row.claim_token = None
    row.lease_until = None
    row.next_attempt_at = None
    row.sent_at = None
    db.flush()
    return row


def claim_rebuild_outbox(
    db: Session,
    *,
    now: datetime | None = None,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
) -> OutboxClaim | None:
    """认领一条待发送 outbox 记录并设置租约，无可认领记录时返回 None。"""
    current = now or utcnow()
    row = db.scalar(
        select(ModelHubOutbox)
        .where(
            or_(
                and_(
                    ModelHubOutbox.state == "pending",
                    ModelHubOutbox.next_attempt_at.is_(None),
                ),
                and_(
                    ModelHubOutbox.state == "pending",
                    ModelHubOutbox.next_attempt_at <= current,
                ),
                and_(
                    ModelHubOutbox.state == "claimed",
                    ModelHubOutbox.lease_until.is_(None),
                ),
                and_(
                    ModelHubOutbox.state == "claimed",
                    ModelHubOutbox.lease_until <= current,
                ),
            )
        )
        .order_by(ModelHubOutbox.created_at, ModelHubOutbox.id)
        .with_for_update(skip_locked=True)
    )
    if row is None:
        db.rollback()
        return None
    row.state = "claimed"
    row.claim_token = uuid.uuid4()
    row.lease_until = current + timedelta(seconds=lease_seconds)
    row.attempt_count = int(row.attempt_count) + 1
    row.next_attempt_at = row.lease_until
    # Read the job, never lock it after the outbox row: retry locks job -> outbox.
    # Legacy NULL is deterministic and is persisted by the job execution entry.
    rebuild = db.get(EmbeddingRebuildJob, row.rebuild_id, populate_existing=True)
    trace_id = normalize_trace_id(getattr(rebuild, "trace_id", None)) or row.rebuild_id.hex
    claim = OutboxClaim(row.id, row.rebuild_id, row.claim_token, trace_id)
    db.commit()
    return claim


def mark_rebuild_outbox_sent(
    db: Session,
    *,
    outbox_id: uuid.UUID,
    claim_token: uuid.UUID,
    now: datetime | None = None,
) -> bool:
    """把 outbox 记录标记为已发送，令牌或状态不符时回滚并返回 False。"""
    current = now or utcnow()
    row = db.scalar(
        select(ModelHubOutbox)
        .where(ModelHubOutbox.id == outbox_id)
        .with_for_update()
    )
    if row is None or row.claim_token != claim_token or row.state != "claimed":
        db.rollback()
        return False
    row.state = "sent"
    row.sent_at = current
    row.lease_until = None
    row.next_attempt_at = None
    db.commit()
    return True


def drain_rebuild_outbox(
    db: Session,
    *,
    dispatcher,
    now: datetime | None = None,
    limit: int = 100,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
) -> int:
    """批量认领并派发 outbox 事件，返回成功发送的条数。"""
    current = now or utcnow()
    sent = 0
    for _ in range(limit):
        item = claim_rebuild_outbox(
            db, now=current, lease_seconds=lease_seconds
        )
        if item is None:
            break
        with trace_context(item.trace_id or item.rebuild_id.hex, stage="embedding_rebuild_dispatch"):
            try:
                dispatcher(str(item.rebuild_id))
            except Exception as exc:
                # The claim is intentionally retained until its lease expires. If the
                # process died after handing work to Celery, redelivery is safe because
                # the rebuild consumer fences ownership by rebuild id.
                logger.warning(
                    "embedding rebuild dispatch failed; reconciliation will retry",
                    extra={"rebuild_id": str(item.rebuild_id), "error_type": type(exc).__name__},
                )
                continue
            if mark_rebuild_outbox_sent(
                db,
                outbox_id=item.id,
                claim_token=item.claim_token,
                now=current,
            ):
                sent += 1
    return sent
