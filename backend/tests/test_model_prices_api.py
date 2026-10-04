"""模型单价接口：权限、校验、补算与审计事件。"""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.api.dependencies import Identity, UserRole, get_current_identity
from app.models.audit_event import AuditEvent
from app.models.model_call_attempt import ModelCallAttempt
from app.models.model_provider import ModelProvider
from app.models.model_provider_model import ModelProviderModel
from app.services.settings.usage_accounting import format_price
from tests.conftest import USER_ID

MODEL = "global:price-test-model"
OTHER_MODEL = "global:other-model"
NOW = datetime.now(timezone.utc)


@pytest.fixture(autouse=True)
def _clean_tables(clean_business_tables):
    """每个用例前后清空业务表，避免用量与审计数据互相干扰。"""

    yield


async def _seed_model(db_session, *, model: str = MODEL, input_price=None, output_price=None):
    """建一个服务商与模型条目，返回 (provider, model row)。"""

    provider = ModelProvider(
        display_name=f"price-test-{uuid.uuid4()}",
        provider_type="custom",
        api_base_url="http://127.0.0.1:3123/v1",
        api_key_ciphertext=b"ciphertext",
        api_key_mask="***-test",
        is_enabled=True,
        version=1,
        created_by=USER_ID,
        updated_by=USER_ID,
    )
    db_session.add(provider)
    await db_session.flush()
    row = ModelProviderModel(
        provider_id=provider.id,
        model_id=model,
        display_name=model,
        input_price_per_mtok_micros=input_price,
        output_price_per_mtok_micros=output_price,
    )
    db_session.add(row)
    await db_session.commit()
    return provider, row


async def _seed_attempt(
    db_session,
    *,
    provider_id,
    model: str = MODEL,
    cost_micros=None,
    input_tokens=1000,
    output_tokens=500,
):
    attempt = ModelCallAttempt(
        attempt_id=uuid.uuid4(),
        logical_call_id=uuid.uuid4(),
        purpose="question_split",
        model=model,
        operation="production_chat",
        status="succeeded",
        duration_ms=1,
        usage_estimated=input_tokens is None,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        token_usage=None if input_tokens is None else input_tokens + output_tokens,
        cost_micros=cost_micros,
        provider_id=provider_id,
        created_at=NOW - timedelta(days=1),
    )
    db_session.add(attempt)
    await db_session.commit()
    return attempt.attempt_id


async def _costs(db_session) -> dict[uuid.UUID, int | None]:
    rows = (
        await db_session.scalars(
            select(ModelCallAttempt).execution_options(populate_existing=True)
        )
    ).all()
    return {row.attempt_id: row.cost_micros for row in rows}


async def _model_row(db_session, model_row_id) -> ModelProviderModel:
    return await db_session.scalar(
        select(ModelProviderModel)
        .where(ModelProviderModel.id == model_row_id)
        .execution_options(populate_existing=True)
    )


@pytest.mark.parametrize(
    ("micros", "expected"),
    [
        (None, None),
        (1_000_000, "1.0000"),
        (4_000_000, "4.0000"),
        (2_500_000, "2.5000"),
        (1, "0.000001"),
        (1_234_567, "1.234567"),
    ],
)
def test_format_price_keeps_four_to_six_decimals(micros, expected):
    """单价对外是十进制字符串：至少 4 位小数，需要时保留到 6 位。"""

    assert format_price(micros) == expected


async def test_price_update_requires_admin(client, db_session):
    """非管理员不能改价。"""

    from app.main import app

    _, row = await _seed_model(db_session)
    model_row_id = row.id
    app.dependency_overrides[get_current_identity] = lambda: Identity(
        user_id=uuid.uuid4(), role=UserRole.user
    )
    response = await client.put(
        f"/api/v1/settings/model-prices/{model_row_id}",
        json={"input_price": "1", "output_price": "4"},
    )
    assert response.status_code == 403
    stored = await _model_row(db_session, model_row_id)
    assert stored.input_price_per_mtok_micros is None


@pytest.mark.parametrize(
    "body",
    [
        {"input_price": "abc", "output_price": "4"},
        {"input_price": "-1", "output_price": "4"},
        {"input_price": "1001", "output_price": "4"},
        {"input_price": "1.2345678", "output_price": "4"},
        {"input_price": "1"},
        {"output_price": "4"},
        {"input_price": "1", "output_price": "4", "unknown": 1},
    ],
)
async def test_invalid_price_body_is_rejected_with_422(client, db_session, body):
    """非法价格、两价不同空同非空、多余字段一律 422，且不落库。"""

    _, row = await _seed_model(db_session)
    model_row_id = row.id
    response = await client.put(
        f"/api/v1/settings/model-prices/{model_row_id}", json=body
    )
    assert response.status_code == 422
    stored = await _model_row(db_session, model_row_id)
    assert stored.input_price_per_mtok_micros is None
    assert stored.price_updated_at is None


async def test_backfill_fills_only_unpriced_rows_of_this_model(client, db_session):
    """补算只填空值：已有费用、token 未知、其他模型与其他服务商的行都不动。"""

    provider, row = await _seed_model(db_session)
    model_row_id = row.id
    other_provider, _ = await _seed_model(db_session, model=OTHER_MODEL)
    unpriced = await _seed_attempt(db_session, provider_id=provider.id)
    priced = await _seed_attempt(db_session, provider_id=provider.id, cost_micros=777)
    unknown_tokens = await _seed_attempt(
        db_session, provider_id=provider.id, input_tokens=None, output_tokens=None
    )
    other_model = await _seed_attempt(
        db_session, provider_id=provider.id, model=OTHER_MODEL
    )
    other_provider_attempt = await _seed_attempt(
        db_session, provider_id=other_provider.id
    )

    response = await client.put(
        f"/api/v1/settings/model-prices/{model_row_id}",
        json={"input_price": "1", "output_price": "4", "backfill_unpriced": True},
    )
    assert response.status_code == 200
    body = response.json()
    assert body["backfilled"] == 1
    assert (body["input_price"], body["output_price"]) == ("1.0000", "4.0000")

    costs = await _costs(db_session)
    assert costs[unpriced] == 3000
    assert costs[priced] == 777
    assert costs[unknown_tokens] is None
    assert costs[other_model] is None
    assert costs[other_provider_attempt] is None


async def test_backfill_is_skipped_when_not_requested(client, db_session):
    """不勾选补算时只写单价，历史未定价行保持为空。"""

    provider, row = await _seed_model(db_session)
    model_row_id = row.id
    attempt_id = await _seed_attempt(db_session, provider_id=provider.id)

    response = await client.put(
        f"/api/v1/settings/model-prices/{model_row_id}",
        json={"input_price": "1", "output_price": "4", "backfill_unpriced": False},
    )
    assert response.status_code == 200
    assert response.json()["backfilled"] == 0
    costs = await _costs(db_session)
    assert costs[attempt_id] is None


async def test_price_update_writes_audit_event_with_old_and_new_prices(client, db_session):
    """改价写一条审计事件：只有旧价与新价，不含密钥、地址或其他字段。"""

    provider, row = await _seed_model(
        db_session, input_price=1_000_000, output_price=4_000_000
    )
    provider_id, model_row_id = provider.id, row.id
    response = await client.put(
        f"/api/v1/settings/model-prices/{model_row_id}",
        json={"input_price": "2", "output_price": "8", "backfill_unpriced": False},
    )
    assert response.status_code == 200
    events = (
        await db_session.scalars(
            select(AuditEvent)
            .where(AuditEvent.action == "model_provider.price_updated")
            .execution_options(populate_existing=True)
        )
    ).all()
    assert len(events) == 1
    event = events[0]
    assert event.entity_type == "model_provider"
    assert event.entity_id == provider_id
    assert event.actor_user_id == USER_ID
    assert event.changes == {
        "input_price": {"old": "1.0000", "new": "2.0000"},
        "output_price": {"old": "4.0000", "new": "8.0000"},
    }


async def test_unknown_model_row_returns_404(client, db_session):
    """目标模型条目不存在时返回 404，不写任何审计事件。"""

    response = await client.put(
        f"/api/v1/settings/model-prices/{uuid.uuid4()}",
        json={"input_price": "1", "output_price": "4"},
    )
    assert response.status_code == 404
    assert (
        await db_session.scalars(
            select(AuditEvent).execution_options(populate_existing=True)
        )
    ).all() == []


async def test_provider_list_exposes_configured_prices(client, db_session):
    """改价后服务商列表的模型条目带出单价与改价时间，变更记录页签据此展示。"""

    provider, row = await _seed_model(db_session)
    response = await client.put(
        f"/api/v1/settings/model-prices/{row.id}",
        json={"input_price": "1", "output_price": "4"},
    )
    assert response.status_code == 200

    listing = await client.get("/api/v1/settings/model-providers")
    assert listing.status_code == 200
    target = next(item for item in listing.json() if item["id"] == str(provider.id))
    entry = next(model for model in target["models"] if model["id"] == MODEL)
    assert entry["input_price"] == "1.0000"
    assert entry["output_price"] == "4.0000"
    assert entry["price_updated_at"] is not None
