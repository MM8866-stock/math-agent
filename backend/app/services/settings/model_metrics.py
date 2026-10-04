"""Bounded read-only queries over sanitized model metadata, never call bodies."""

import base64
import hashlib
import hmac
import json
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import and_, case, distinct, func, select, text, tuple_
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.models import ModelCallAttempt, ModelCallOutcome
from app.schemas.model_hub import (
    MetricsPurpose,
    MetricsWindow,
    ModelCallAttemptDto,
    ModelCallPage,
    ModelMetricGroup,
    ModelMetricsDto,
    ModelTaskMetric,
)
from app.utils.errors import BusinessError, ErrorCode

DIAGNOSTIC_OPERATIONS = (
    "models",
    "provider_test",
    "binding_test",
    "embedding_playground",
    "llm_playground",
)
PURPOSES = ("question_embedding", "llm_analyzer", "llm_auditor", "mineru_ocr")
WINDOWS = {"24h": timedelta(hours=24), "7d": timedelta(days=7)}


def call_kind(operation: str) -> str:
    """按操作名归类调用类型：诊断、生产切题、生产对话或未知。"""
    if operation in DIAGNOSTIC_OPERATIONS:
        return "diagnostic"
    if operation == "production_split":
        return "production_split"
    if operation == "production_chat":
        return "production"
    return "unknown"


def _kind_expression(operation):
    return case(
        (operation.in_(DIAGNOSTIC_OPERATIONS), "diagnostic"),
        (operation == "production_split", "production_split"),
        (operation == "production_chat", "production"),
        else_="unknown",
    )


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        raise ValueError("Metrics timestamps must be timezone-aware")
    return value.astimezone(timezone.utc)


def _filters(model, start, end, purpose):
    return (
        model.created_at >= start,
        model.created_at < end,
        model.purpose.in_(PURPOSES) if purpose is None else model.purpose == purpose,
    )


def _encode_cursor(*, window, purpose, start, end, at, identifier) -> str:
    payload = json.dumps(
        {
            "v": 1,
            "window": window,
            "purpose": purpose,
            "start": start.isoformat(),
            "end": end.isoformat(),
            "at": at.isoformat(),
            "id": str(identifier),
        },
        separators=(",", ":"),
        sort_keys=True,
    ).encode()
    signature = hmac.new(
        settings.JWT_SECRET.encode(),
        b"model-metrics-cursor/v1\0" + payload,
        hashlib.sha256,
    ).digest()
    return base64.urlsafe_b64encode(payload + signature).decode().rstrip("=")


def _decode_cursor(cursor, *, window, purpose, now):
    try:
        if not isinstance(cursor, str) or not 1 <= len(cursor) <= 2048:
            raise ValueError
        data = base64.b64decode(
            cursor + "=" * (-len(cursor) % 4), altchars=b"-_", validate=True
        )
        payload, signature = data[:-32], data[-32:]
        expected = hmac.new(
            settings.JWT_SECRET.encode(),
            b"model-metrics-cursor/v1\0" + payload,
            hashlib.sha256,
        ).digest()
        if not hmac.compare_digest(signature, expected):
            raise ValueError
        value = json.loads(payload)
        if set(value) != {"v", "window", "purpose", "start", "end", "at", "id"}:
            raise ValueError
        if value["v"] != 1 or value["window"] != window or value["purpose"] != purpose:
            raise ValueError
        start, end, at = (
            _utc(datetime.fromisoformat(value[key])) for key in ("start", "end", "at")
        )
        if (
            end - start != WINDOWS[window]
            or not start <= at < end
            or not now - timedelta(days=30) <= end <= now
        ):
            raise ValueError
        return start, end, at, uuid.UUID(value["id"])
    except (ValueError, TypeError, KeyError, OverflowError):
        raise ValueError("Invalid model metrics cursor") from None


async def _query_budget(db: AsyncSession):
    await db.execute(text("SELECT set_config('statement_timeout', '5000ms', true)"))


async def list_model_call_attempts(
    db: AsyncSession,
    *,
    window: MetricsWindow = "24h",
    purpose: MetricsPurpose | None = None,
    cursor: str | None = None,
    limit: int = 50,
    now: datetime | None = None,
) -> ModelCallPage:
    """分页查询模型调用尝试记录，返回条目与下一页游标。"""
    if (
        window not in WINDOWS
        or (purpose is not None and purpose not in PURPOSES)
        or type(limit) is not int
        or not 1 <= limit <= 100
    ):
        raise ValueError("Invalid model metrics query")
    end = _utc(now or datetime.now(timezone.utc))
    start, after = end - WINDOWS[window], None
    if cursor is not None:
        start, end, at, identifier = _decode_cursor(
            cursor, window=window, purpose=purpose, now=end
        )
        after = (at, identifier)
    a, o = ModelCallAttempt, ModelCallOutcome
    query = (
        select(a, o.status)
        .outerjoin(o, and_(o.logical_call_id == a.logical_call_id, o.created_at < end))
        .where(*_filters(a, start, end, purpose))
    )
    if after:
        query = query.where(tuple_(a.created_at, a.attempt_id) < after)
    query = query.order_by(a.created_at.desc(), a.attempt_id.desc()).limit(limit + 1)
    try:
        await _query_budget(db)
        rows = (await db.execute(query)).all()
    except SQLAlchemyError:
        raise BusinessError(
            ErrorCode.CONFIG_UNAVAILABLE, "Model metrics are temporarily unavailable"
        ) from None
    items = [
        ModelCallAttemptDto(
            **{
                field: getattr(row, field)
                for field in ModelCallAttemptDto.model_fields
                if field not in {"call_kind", "logical_status"}
            },
            call_kind=call_kind(row.operation),
            logical_status=outcome or "unknown",
        )
        for row, outcome in rows[:limit]
    ]
    next_cursor = None
    if len(rows) > limit:
        last = items[-1]
        next_cursor = _encode_cursor(
            window=window,
            purpose=purpose,
            start=start,
            end=end,
            at=last.created_at,
            identifier=last.attempt_id,
        )
    return ModelCallPage(
        window=window,
        purpose=purpose,
        window_start=start,
        window_end=end,
        items=items,
        next_cursor=next_cursor,
    )


def _usage_columns(model):
    return (
        func.sum(model.token_usage).label("total_tokens"),
        func.count().filter(model.token_usage.is_not(None)).label("known_usage_count"),
        func.count().filter(model.token_usage.is_(None)).label("unknown_usage_count"),
        func.count()
        .filter(and_(model.token_usage.is_not(None), model.usage_estimated))
        .label("estimated_usage_count"),
    )


async def get_model_metrics(
    db: AsyncSession,
    *,
    window: MetricsWindow = "24h",
    purpose: MetricsPurpose | None = None,
    now: datetime | None = None,
) -> ModelMetricsDto:
    """汇总时间窗内的模型调用指标、最近调用与任务统计。"""
    if window not in WINDOWS or (purpose is not None and purpose not in PURPOSES):
        raise ValueError("Invalid model metrics query")
    end = _utc(now or datetime.now(timezone.utc))
    start = end - WINDOWS[window]
    a, o = ModelCallAttempt, ModelCallOutcome
    kind = _kind_expression(a.operation)
    attempt_query = (
        select(
            a.purpose,
            kind.label("call_kind"),
            func.count().label("attempts"),
            func.avg(a.duration_ms).label("avg_duration_ms"),
            func.percentile_cont(0.95)
            .within_group(a.duration_ms)
            .label("p95_duration_ms"),
            *_usage_columns(a),
        )
        .where(*_filters(a, start, end, purpose))
        .group_by(a.purpose, kind)
    )
    outcomes = select(o).where(*_filters(o, start, end, purpose)).cte("window_outcomes")
    calls = (
        select(a.logical_call_id, a.purpose, kind.label("call_kind"))
        .where(*_filters(a, start, end, purpose))
        .union(
            select(
                outcomes.c.logical_call_id,
                outcomes.c.purpose,
                _kind_expression(outcomes.c.operation).label("call_kind"),
            ),
        )
        .cte("observed_calls")
    )
    status = outcomes.c.status
    logical_query = (
        select(
            calls.c.purpose,
            calls.c.call_kind,
            func.count()
            .filter(func.coalesce(status, "unknown") != "rejected")
            .label("logical_calls"),
            func.count().filter(status.is_(None)).label("unknown_outcome_calls"),
            *[
                func.count().filter(status == value).label(f"{value}_calls")
                for value in ("succeeded", "failed", "cancelled", "rejected")
            ],
        )
        .select_from(
            calls.outerjoin(
                outcomes,
                and_(
                    calls.c.logical_call_id == outcomes.c.logical_call_id,
                    calls.c.purpose == outcomes.c.purpose,
                ),
            )
        )
        .group_by(calls.c.purpose, calls.c.call_kind)
    )
    task_query = (
        select(
            a.task_id,
            func.count(distinct(a.logical_call_id)).label("logical_calls"),
            func.count().label("attempts"),
            *_usage_columns(a),
            func.max(a.created_at).label("last_call_at"),
        )
        .where(
            *_filters(a, start, end, purpose),
            a.operation == "production_split",
            a.task_id.is_not(None),
        )
        .group_by(a.task_id)
        .order_by(func.max(a.created_at).desc(), a.task_id)
        .limit(50)
    )
    try:
        await _query_budget(db)
        attempts = (await db.execute(attempt_query)).mappings().all()
        logical = (await db.execute(logical_query)).mappings().all()
        tasks = (await db.execute(task_query)).mappings().all()
        page = await list_model_call_attempts(
            db, window=window, purpose=purpose, now=end
        )
    except SQLAlchemyError:
        raise BusinessError(
            ErrorCode.CONFIG_UNAVAILABLE, "Model metrics are temporarily unavailable"
        ) from None
    groups: dict[tuple[str, str], dict] = {}
    for row in [*attempts, *logical]:
        groups.setdefault((row["purpose"], row["call_kind"]), {}).update(row)
    result = []
    for key in sorted(groups):
        group = ModelMetricGroup(**groups[key])
        group.completed_calls = (
            group.succeeded_calls + group.failed_calls + group.cancelled_calls
        )
        group.success_rate = (
            group.succeeded_calls / group.completed_calls
            if group.completed_calls
            else None
        )
        result.append(group)
    return ModelMetricsDto(
        window=window,
        purpose=purpose,
        generated_at=end,
        window_start=start,
        window_end=end,
        groups=result,
        recent_calls=page.items,
        next_cursor=page.next_cursor,
        tasks=[ModelTaskMetric(**row) for row in tasks],
    )
