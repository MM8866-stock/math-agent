"""Closed-UTC-day aggregation and retention under an independent DB identity."""

import logging
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, create_engine, delete, exists, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session
from sqlalchemy.pool import NullPool

from app.config import settings
from app.models import AuditEvent, ModelCallAttempt, ModelCallOutcome, ModelMetricDaily
from app.services.settings.usage_accounting import PRODUCTION_CHAT_OPERATION
from app.tasks.celery_app import celery_app

logger = logging.getLogger(__name__)
MAINTENANCE_ROLE = "math_agent_audit_maintenance"
MODEL_AUDIT_ENTITIES = ("model_provider", "model_binding", "model_purpose_control")
COUNTERS = (
    "attempts",
    "duration_sum_ms",
    "total_tokens",
    "known_usage_count",
    "unknown_usage_count",
    "estimated_usage_count",
    "succeeded_calls",
    "failed_calls",
    "cancelled_calls",
    "rejected_calls",
)


def _merge_groups(db, groups, now):
    # A common key order avoids competing aggregation jobs locking groups in
    # reverse order. The unique index treats a missing revision as one group.
    for key in sorted(groups, key=lambda value: tuple(str(part) for part in value)):
        day, purpose, revision_id, model, operation = key
        values = {name: groups[key].get(name, 0) for name in COUNTERS}
        statement = insert(ModelMetricDaily).values(
            id=uuid.uuid4(),
            day=day,
            purpose=purpose,
            revision_id=revision_id,
            model=model,
            operation=operation,
            aggregated_at=now,
            **values,
        )
        db.execute(
            statement.on_conflict_do_update(
                index_elements=["day", "purpose", "revision_id", "model", "operation"],
                set_={
                    **{
                        name: getattr(ModelMetricDaily, name)
                        + getattr(statement.excluded, name)
                        for name in COUNTERS
                    },
                    "aggregated_at": now,
                },
            )
        )


def _aggregate(db, *, model, closed_before, now, limit):
    identifier = (
        model.attempt_id if model is ModelCallAttempt else model.logical_call_id
    )
    rows = list(
        db.scalars(
            select(model)
            .where(model.created_at < closed_before, model.aggregated_at.is_(None))
            .order_by(model.created_at, identifier)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
    )
    groups = defaultdict(lambda: defaultdict(int))
    for row in rows:
        group = groups[
            (
                row.created_at.astimezone(timezone.utc).date(),
                row.purpose,
                row.revision_id,
                row.model,
                row.operation,
            )
        ]
        if model is ModelCallAttempt:
            group["attempts"] += 1
            group["duration_sum_ms"] += row.duration_ms
            if row.token_usage is None:
                group["unknown_usage_count"] += 1
            else:
                group["total_tokens"] += row.token_usage
                group["known_usage_count"] += 1
                group["estimated_usage_count"] += int(row.usage_estimated)
        else:
            group[f"{row.status}_calls"] += 1
    _merge_groups(db, groups, now)
    for row in rows:
        row.aggregated_at = now
    db.flush()
    return len(rows)


def retention_targets(*, raw_before, summary_before):
    """保留期目标：诊断明细按保留天数清理，生产对话明细永久保留。

    生产调用的逐次记录是「任务明细」的唯一来源，删掉就无法回答某次导入到底花了
    多少 token；连接测试等诊断调用照旧过期清理。这里的条件同时用于选择待删记录
    和判断是否还有待处理批次。
    """

    return (
        (
            "attempts",
            ModelCallAttempt,
            (
                ModelCallAttempt.created_at < raw_before,
                ModelCallAttempt.aggregated_at.is_not(None),
                ModelCallAttempt.operation != PRODUCTION_CHAT_OPERATION,
            ),
        ),
        (
            "outcomes",
            ModelCallOutcome,
            (
                ModelCallOutcome.created_at < raw_before,
                ModelCallOutcome.aggregated_at.is_not(None),
                ModelCallOutcome.operation != PRODUCTION_CHAT_OPERATION,
            ),
        ),
        ("daily", ModelMetricDaily, (ModelMetricDaily.day < summary_before.date(),)),
        (
            "audit",
            AuditEvent,
            (
                AuditEvent.created_at < summary_before,
                AuditEvent.entity_type.in_(MODEL_AUDIT_ENTITIES),
            ),
        ),
    )


def _prune(db, *, model, predicates, limit):
    identifier = (
        model.attempt_id
        if model is ModelCallAttempt
        else model.logical_call_id
        if model is ModelCallOutcome
        else model.id
    )
    chronological = model.day if model is ModelMetricDaily else model.created_at
    selected = (
        select(identifier)
        .where(*predicates)
        .order_by(chronological, identifier)
        .limit(limit)
        .with_for_update(skip_locked=True)
    )
    ids = list(db.scalars(selected))
    if ids:
        db.execute(delete(model).where(identifier.in_(ids)))
    return len(ids)


def maintain_metrics_batch(
    db: Session, *, now=None, batch_size=1000, raw_days=None, summary_days=None
):
    """One atomic bounded batch; caller owns commit/rollback, never the API role."""
    if db.scalar(text("SELECT current_user")) != MAINTENANCE_ROLE:
        raise PermissionError("Model metrics require the maintenance role")
    # Attempts and outcomes can share a daily group. One maintenance writer
    # per database avoids cross-table group lock inversions, including redelivery.
    if not db.scalar(text("SELECT pg_try_advisory_xact_lock(745982131002)")):
        return {
            "busy": True,
            "more_pending": True,
            **{
                name: 0
                for name in (
                    "aggregated_attempts",
                    "aggregated_outcomes",
                    "deleted_attempts",
                    "deleted_outcomes",
                    "deleted_daily",
                    "deleted_audit",
                )
            },
        }
    if type(batch_size) is not int or not 1 <= batch_size <= 1000:
        raise ValueError("Invalid model metrics batch size")
    raw_days = (
        settings.MODEL_METRICS_RAW_RETENTION_DAYS if raw_days is None else raw_days
    )
    summary_days = (
        settings.MODEL_METRICS_SUMMARY_RETENTION_DAYS
        if summary_days is None
        else summary_days
    )
    if (
        type(raw_days) is not int
        or type(summary_days) is not int
        or not 7 <= raw_days <= summary_days <= 3650
    ):
        raise ValueError("Invalid model metrics retention")
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        raise ValueError("Model metrics require a timezone-aware clock")
    now = now.astimezone(timezone.utc)
    closed_before = now.replace(hour=0, minute=0, second=0, microsecond=0)
    raw_before = closed_before - timedelta(days=raw_days)
    summary_before = closed_before - timedelta(days=summary_days)
    db.execute(
        text(
            "SELECT set_config('statement_timeout', '5000ms', true), set_config('lock_timeout', '1000ms', true)"
        )
    )
    result = {
        "aggregated_attempts": _aggregate(
            db,
            model=ModelCallAttempt,
            closed_before=closed_before,
            now=now,
            limit=batch_size,
        ),
        "aggregated_outcomes": _aggregate(
            db,
            model=ModelCallOutcome,
            closed_before=closed_before,
            now=now,
            limit=batch_size,
        ),
    }
    predicates = retention_targets(raw_before=raw_before, summary_before=summary_before)
    for name, model, conditions in predicates:
        result[f"deleted_{name}"] = _prune(
            db, model=model, predicates=conditions, limit=batch_size
        )
    pending = [
        exists(select(1).select_from(model).where(*conditions))
        for _, model, conditions in predicates
    ]
    pending += [
        exists(
            select(1)
            .select_from(model)
            .where(
                and_(model.created_at < closed_before, model.aggregated_at.is_(None))
            )
        )
        for model in (ModelCallAttempt, ModelCallOutcome)
    ]
    result["more_pending"] = bool(db.scalar(select(or_(*pending))))
    return result


def maintenance_database_url() -> str:
    """Do not fall back to the API DB credential or change a connection's role."""
    configured = settings.MODEL_METRICS_MAINTENANCE_DATABASE_URL
    try:
        source, target = make_url(settings.DATABASE_URL_SYNC), make_url(configured)
        if (
            target.drivername != "postgresql+psycopg2"
            or target.username != MAINTENANCE_ROLE
        ):
            raise ValueError
        if (source.host, source.port or 5432, source.database) != (
            target.host,
            target.port or 5432,
            target.database,
        ):
            raise ValueError
    except Exception:
        raise ValueError(
            "Independent model metrics maintenance database is not configured"
        ) from None
    return configured


@celery_app.task(
    name="app.tasks.maintain_model_metrics",
    soft_time_limit=60,
    time_limit=90,
    ignore_result=True,
)
def maintain_model_metrics():
    """分批聚合模型调用记录并清理过期明细，达到批次数上限即停。"""
    engine = None
    try:
        engine = create_engine(
            maintenance_database_url(),
            poolclass=NullPool,
            echo=False,
            connect_args={"connect_timeout": 3},
        )
        totals = {
            name: 0
            for name in (
                "aggregated_attempts",
                "aggregated_outcomes",
                "deleted_attempts",
                "deleted_outcomes",
                "deleted_daily",
                "deleted_audit",
            )
        }
        for _ in range(settings.MODEL_METRICS_MAINTENANCE_MAX_BATCHES):
            with Session(engine) as db:
                batch = maintain_metrics_batch(db)
                db.commit()
            for name in totals:
                totals[name] += batch[name]
            if batch.get("busy"):
                return {"status": "busy", **totals}
            if not batch["more_pending"]:
                return {"status": "complete", **totals}
        logger.warning("Model metrics maintenance has pending batches")
        return {"status": "pending", **totals}
    except Exception:
        # Celery must receive a safe exception as well; URLs and DB errors can
        # contain credentials. Never log an exception repr or traceback here.
        logger.error(
            "Model metrics maintenance failed; check its independent database role"
        )
        raise RuntimeError("Model metrics maintenance failed") from None
    finally:
        if engine is not None:
            engine.dispose()
