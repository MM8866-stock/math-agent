"""C1: bounded, read-only metrics never invent completion or missing usage."""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select

from app.models import ModelCallAttempt, ModelCallOutcome

pytestmark = pytest.mark.usefixtures("clean_business_tables")


def attempt(*, identifier=None, logical_id=None, created_at=None, **changes):
    values = dict(
        attempt_id=identifier or uuid.uuid4(),
        logical_call_id=logical_id or uuid.uuid4(),
        purpose="llm_analyzer",
        model="fixture-model",
        operation="chat",
        status="succeeded",
        duration_ms=10,
        token_usage=None,
        usage_estimated=True,
        created_at=created_at or datetime.now(timezone.utc) - timedelta(seconds=1),
    )
    values.update(changes)
    return ModelCallAttempt(**values)


@pytest.mark.asyncio
async def test_empty_metrics_are_not_a_perfect_success_rate(client):
    response = await client.get("/api/v1/settings/model-metrics")
    assert response.status_code == 200
    payload = response.json()
    assert payload["groups"] == []
    assert payload["recent_calls"] == []
    assert payload["next_cursor"] is None
    assert payload["window"] == "24h"
    start = datetime.fromisoformat(payload["window_start"])
    end = datetime.fromisoformat(payload["window_end"])
    assert end - start == timedelta(hours=24)
    assert payload["generated_at"] == payload["window_end"]


@pytest.mark.asyncio
async def test_legacy_retries_and_missing_usage_remain_unknown(client, db_session):
    logical = uuid.uuid4()
    db_session.add_all(
        [
            attempt(logical_id=logical, status="upstream_http_5xx", duration_ms=10),
            attempt(
                logical_id=logical,
                duration_ms=20,
                token_usage=30,
                usage_estimated=False,
            ),
            attempt(duration_ms=100, token_usage=50, usage_estimated=True),
        ]
    )
    await db_session.commit()
    response = await client.get("/api/v1/settings/model-metrics?purpose=llm_analyzer")
    assert response.status_code == 200
    (group,) = response.json()["groups"]
    assert group["call_kind"] == "unknown"
    assert group["logical_calls"] == 2
    assert group["attempts"] == 3
    assert group["completed_calls"] == 0
    assert group["unknown_outcome_calls"] == 2
    assert group["success_rate"] is None
    assert group["avg_duration_ms"] == pytest.approx(130 / 3)
    assert group["p95_duration_ms"] == pytest.approx(92)
    assert group["total_tokens"] == 80
    assert group["known_usage_count"] == 2
    assert group["unknown_usage_count"] == 1
    assert group["estimated_usage_count"] == 1
    assert group["input_tokens"] is None and group["output_tokens"] is None
    assert (
        await db_session.scalar(select(func.count()).select_from(ModelCallAttempt)) == 3
    )


@pytest.mark.asyncio
async def test_window_and_purpose_filters_apply_to_counts_and_recent_calls(
    client, db_session
):
    now = datetime.now(timezone.utc)
    db_session.add_all(
        [
            attempt(purpose="question_embedding", operation="embedding_playground"),
            attempt(created_at=now - timedelta(days=2), operation="production_split"),
            attempt(created_at=now - timedelta(days=8)),
        ]
    )
    await db_session.commit()
    recent = await client.get("/api/v1/settings/model-metrics?purpose=llm_analyzer")
    assert recent.status_code == 200
    assert recent.json()["groups"] == []
    week = await client.get(
        "/api/v1/settings/model-metrics?window=7d&purpose=llm_analyzer"
    )
    (group,) = week.json()["groups"]
    assert group["attempts"] == 1 and group["call_kind"] == "production_split"
    (row,) = week.json()["recent_calls"]
    assert row["operation"] == "production_split"
    assert row["purpose"] == "llm_analyzer"


@pytest.mark.asyncio
async def test_cursor_is_stable_and_bound_to_original_filters(client, db_session):
    stamp = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.add_all(
        [attempt(identifier=uuid.UUID(int=i), created_at=stamp) for i in (1, 2, 3)]
    )
    db_session.add(attempt(purpose="llm_auditor", created_at=stamp))
    await db_session.commit()
    url = "/api/v1/settings/model-call-attempts"
    params = {"purpose": "llm_analyzer", "window": "24h", "limit": 2}
    first = await client.get(url, params=params)
    assert first.status_code == 200
    assert [item["attempt_id"] for item in first.json()["items"]] == [
        str(uuid.UUID(int=i)) for i in (3, 2)
    ]
    cursor = first.json()["next_cursor"]
    assert cursor
    # Concurrent inserts must not move the anchored window or duplicate page 1.
    db_session.add(attempt())
    await db_session.commit()
    second = await client.get(url, params={**params, "cursor": cursor})
    assert second.status_code == 200
    assert [item["attempt_id"] for item in second.json()["items"]] == [
        str(uuid.UUID(int=1))
    ]
    assert second.json()["next_cursor"] is None
    assert second.json()["window_end"] == first.json()["window_end"]
    for changed in (
        {"purpose": "llm_auditor"},
        {"window": "7d"},
        {"cursor": cursor + "tampered"},
    ):
        rejected = await client.get(url, params={**params, "cursor": cursor, **changed})
        assert rejected.status_code == 422
        assert cursor not in rejected.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "query",
    [
        "window=all",
        "purpose=sql",
        "limit=0",
        "limit=101",
        "limit=1.5",
        "cursor=invalid",
    ],
)
async def test_attempt_query_rejects_unbounded_or_invalid_input(client, query):
    response = await client.get(f"/api/v1/settings/model-call-attempts?{query}")
    assert response.status_code == 422


@pytest.mark.asyncio
async def test_metrics_require_administrator(client):
    from app.api.dependencies import Identity, UserRole, get_current_identity
    from app.main import app

    app.dependency_overrides[get_current_identity] = lambda: Identity(
        user_id=uuid.uuid4(), role=UserRole.user
    )
    for endpoint in ("model-metrics", "model-call-attempts"):
        response = await client.get(f"/api/v1/settings/{endpoint}")
        assert response.status_code == 403


@pytest.mark.asyncio
async def test_metrics_require_authentication(unauthenticated_client):
    response = await unauthenticated_client.get("/api/v1/settings/model-metrics")
    assert response.status_code == 401


@pytest.mark.asyncio
async def test_explicit_outcomes_count_fallback_once_and_rejection_separately(
    client, db_session
):
    call, failed, rejected, job = (uuid.uuid4() for _ in range(4))
    stamp = datetime.now(timezone.utc) - timedelta(seconds=1)
    rows = [
        attempt(
            logical_id=call,
            operation="production_split",
            status="upstream_http_5xx",
            task_id=job,
        )
        for _ in range(2)
    ]
    rows += [
        attempt(
            logical_id=call,
            operation="production_split",
            model="backup",
            fallback_reason="primary_temporary",
            token_usage=17,
            usage_estimated=False,
            task_id=job,
        ),
        attempt(
            logical_id=failed,
            operation="production_split",
            status="upstream_http_401",
            task_id=job,
        ),
    ]
    db_session.add_all(rows)
    for identifier, state, model in (
        (call, "succeeded", "backup"),
        (failed, "failed", "fixture-model"),
        (rejected, "rejected", "fixture-model"),
    ):
        db_session.add(
            ModelCallOutcome(
                logical_call_id=identifier,
                purpose="llm_analyzer",
                operation="production_split",
                model=model,
                status=state,
                duration_ms=100,
                task_id=job,
                created_at=stamp,
            )
        )
    await db_session.commit()
    payload = (await client.get("/api/v1/settings/model-metrics")).json()
    (group,) = payload["groups"]
    assert group["logical_calls"] == 2 and group["attempts"] == 4
    assert group["completed_calls"] == 2 and group["succeeded_calls"] == 1
    assert group["rejected_calls"] == 1 and group["unknown_outcome_calls"] == 0
    assert group["success_rate"] == 0.5
    (task,) = payload["tasks"]
    assert (
        task["task_id"] == str(job)
        and task["logical_calls"] == 2
        and task["attempts"] == 4
    )
    (fallback,) = [row for row in payload["recent_calls"] if row["fallback_reason"]]
    assert fallback["model"] == "backup" and fallback["logical_status"] == "succeeded"
    assert "aggregated_at" not in fallback and "api_key" not in fallback


@pytest.mark.asyncio
async def test_utc_boundary_and_p95_use_raw_samples_not_daily_percentiles(db_session):
    from app.services.settings.model_metrics import get_model_metrics

    now = datetime(2026, 9, 12, 0, 0, tzinfo=timezone.utc)
    db_session.add_all(
        [attempt(created_at=now - timedelta(days=1), duration_ms=10) for _ in range(9)]
    )
    db_session.add_all(
        [
            attempt(created_at=now - timedelta(days=2), duration_ms=1000),
            attempt(created_at=now, duration_ms=10000),
            attempt(
                created_at=now - timedelta(days=7, microseconds=1), duration_ms=10000
            ),
        ]
    )
    await db_session.flush()
    day = await get_model_metrics(db_session, now=now)
    assert day.groups[0].attempts == 9
    assert day.groups[0].total_tokens is None
    assert (
        day.groups[0].unknown_usage_count == 9
        and day.groups[0].estimated_usage_count == 0
    )
    week = await get_model_metrics(db_session, window="7d", now=now)
    assert week.groups[0].attempts == 10
    assert week.groups[0].p95_duration_ms == pytest.approx(554.5)


@pytest.mark.asyncio
async def test_pagination_defaults_to_fifty_and_has_no_unbounded_read(
    client, db_session
):
    db_session.add_all([attempt() for _ in range(51)])
    await db_session.commit()
    response = await client.get("/api/v1/settings/model-call-attempts")
    assert len(response.json()["items"]) == 50 and response.json()["next_cursor"]
    metrics = await client.get("/api/v1/settings/model-metrics")
    assert len(metrics.json()["recent_calls"]) == 50 and metrics.json()["next_cursor"]


@pytest.mark.asyncio
async def test_window_query_uses_time_index_with_large_old_history(db_session):
    from sqlalchemy import text

    now = datetime.now(timezone.utc)
    old = now - timedelta(days=90)
    db_session.add_all(
        [attempt(created_at=old + timedelta(seconds=i)) for i in range(3000)]
    )
    db_session.add_all([attempt() for _ in range(5)])
    await db_session.commit()
    await db_session.execute(text("ANALYZE model_call_attempts"))
    plan = await db_session.scalar(
        text(
            "EXPLAIN (FORMAT JSON) SELECT attempt_id FROM model_call_attempts "
            "WHERE purpose = 'llm_analyzer' AND created_at >= :start AND created_at < :end "
            "ORDER BY created_at DESC, attempt_id DESC LIMIT 50"
        ),
        {"start": now - timedelta(days=7), "end": now},
    )
    assert "ix_model_call_attempts_purpose_created" in str(
        plan
    ) or "ix_model_call_attempts_created" in str(plan)
    assert "Seq Scan" not in str(plan)
