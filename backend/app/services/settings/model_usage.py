"""模型用量与单价的读写服务。

金额一律用整数微元（百万分之一元）存储与计算，接口层再转成十进制字符串。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.model_call_attempt import ModelCallAttempt
from app.models.model_provider_model import ModelProviderModel
from app.schemas.model_hub import ModelPriceResponse, ModelPriceUpdate
from app.services.audit import append_model_configuration_audit_event, build_changes
from app.services.settings.usage_accounting import (
    MICROS_PER_YUAN,
    format_price,
    parse_price,
)
from app.utils.errors import BusinessError, ErrorCode

BACKFILL_BATCH_SIZE = 1000


def _cost_expression(row: ModelProviderModel):
    """按该模型条目当前单价算费用的 SQL 表达式（向上取整到微元）。

    只在同一事务内、给尚未定价的行补算时使用；行内已有费用一律不改。
    """

    total_micros = (
        ModelCallAttempt.input_tokens * row.input_price_per_mtok_micros
        + ModelCallAttempt.output_tokens * row.output_price_per_mtok_micros
    )
    return func.div(total_micros + MICROS_PER_YUAN - 1, MICROS_PER_YUAN)


async def _backfill_unpriced_costs(
    db: AsyncSession, *, row: ModelProviderModel
) -> int:
    """只给该模型此前未定价、且输入输出已知的历史调用补算费用。

    分批执行（每批 1000 行），已有费用、token 与状态都不改动；返回补算条数。
    """

    backfilled = 0
    while True:
        attempt_ids = list(
            await db.scalars(
                select(ModelCallAttempt.attempt_id)
                .where(
                    ModelCallAttempt.provider_id == row.provider_id,
                    ModelCallAttempt.model == row.model_id,
                    ModelCallAttempt.cost_micros.is_(None),
                    ModelCallAttempt.input_tokens.is_not(None),
                    ModelCallAttempt.output_tokens.is_not(None),
                )
                .order_by(ModelCallAttempt.created_at, ModelCallAttempt.attempt_id)
                .limit(BACKFILL_BATCH_SIZE)
            )
        )
        if not attempt_ids:
            return backfilled
        await db.execute(
            update(ModelCallAttempt)
            .where(ModelCallAttempt.attempt_id.in_(attempt_ids))
            .values(cost_micros=_cost_expression(row))
        )
        backfilled += len(attempt_ids)


async def update_model_price(
    db: AsyncSession,
    *,
    provider_model_id: uuid.UUID,
    body: ModelPriceUpdate,
    actor,
) -> ModelPriceResponse:
    """更新模型单价，并按需为未定价的历史调用补算费用。"""

    row = await db.get(ModelProviderModel, provider_model_id)
    if row is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model price target not found")
    input_micros = parse_price(body.input_price)
    output_micros = parse_price(body.output_price)
    if (input_micros is None) != (output_micros is None):
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Input and output prices must be set together",
        )
    old_prices = {
        "input_price": format_price(row.input_price_per_mtok_micros),
        "output_price": format_price(row.output_price_per_mtok_micros),
    }
    new_prices = {
        "input_price": format_price(input_micros),
        "output_price": format_price(output_micros),
    }
    row.input_price_per_mtok_micros = input_micros
    row.output_price_per_mtok_micros = output_micros
    row.price_updated_at = datetime.now(timezone.utc)
    await append_model_configuration_audit_event(
        db,
        entity_type="model_provider",
        entity_id=row.provider_id,
        action="model_provider.price_updated",
        actor=actor,
        changes=build_changes(old_prices, new_prices),
    )
    backfilled = 0
    if body.backfill_unpriced and input_micros is not None:
        backfilled = await _backfill_unpriced_costs(db, row=row)
    await db.flush()
    return ModelPriceResponse(
        provider_model_id=row.id,
        provider_id=row.provider_id,
        model=row.model_id,
        input_price=format_price(row.input_price_per_mtok_micros),
        output_price=format_price(row.output_price_per_mtok_micros),
        price_updated_at=row.price_updated_at,
        backfilled=backfilled,
    )
