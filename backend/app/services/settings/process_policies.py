"""流程参数只从版本化策略读取；GET 与冻结均不补种、不测试模型。"""

from datetime import datetime, timezone
from sqlalchemy import func, select

from app.clients.split_constants import CHAT_CHANNEL_PURPOSES, REVIEW_PURPOSE
from app.models.process_policy import ProcessPolicy
from app.schemas.process_policy import (
    ProcessPolicyDto,
    fixed_parameters,
    parameter_defaults,
    review_policy_parameters,
    validate_parameters,
)
from app.services.audit import append_audit_event, build_changes
from app.utils.errors import BusinessError, ErrorCode


def _public_policy_parameters(purpose: str, raw: dict) -> dict:
    params = {key: value for key, value in raw.items() if key != "max_output_tokens"}
    if purpose == REVIEW_PURPOSE:
        return review_policy_parameters(params)
    defaults = parameter_defaults(purpose)
    if "thinking_level" not in params and "thinking_level" in defaults:
        params["thinking_level"] = defaults["thinking_level"]
    return params


def to_dto(row):
    fixed = fixed_parameters(row.purpose)
    return ProcessPolicyDto(
        purpose=row.purpose,
        version=row.version,
        parameters=_public_policy_parameters(row.purpose, row.parameters),
        editable_fields=[
            key for key in parameter_defaults(row.purpose) if key not in fixed
        ],
        fixed_parameters=fixed,
        initialization_source=row.initialization_source,
        created_at=row.created_at,
    )


def _statement(purpose):
    parameter_defaults(purpose)
    return select(ProcessPolicy).where(
        ProcessPolicy.purpose == purpose, ProcessPolicy.is_current.is_(True)
    )


def require_policy(row):
    if row is None:
        raise BusinessError(
            ErrorCode.CONFIG_UNAVAILABLE, "流程设置尚未初始化，请完成数据库迁移"
        )
    return row


async def current_policy(db, purpose):
    return require_policy(await db.scalar(_statement(purpose)))


def current_policy_sync(db, purpose):
    return require_policy(db.scalar(_statement(purpose)))


async def list_policies(db):
    rows = (
        await db.scalars(
            select(ProcessPolicy)
            .where(ProcessPolicy.is_current.is_(True))
            .order_by(ProcessPolicy.purpose)
        )
    ).all()
    if {row.purpose for row in rows} != set(CHAT_CHANNEL_PURPOSES):
        raise BusinessError(
            ErrorCode.CONFIG_UNAVAILABLE, "流程设置尚未完整初始化，请完成数据库迁移"
        )
    return [to_dto(row) for row in rows]


async def patch_policy(db, purpose, body, actor):
    parameter_defaults(purpose)
    # Stable per-purpose transaction lock serializes optimistic writers, including retirement.
    await db.execute(
        select(
            func.pg_advisory_xact_lock(
                6_210_040_000 + CHAT_CHANNEL_PURPOSES.index(purpose)
            )
        )
    )
    row = require_policy(await db.scalar(_statement(purpose).with_for_update()))
    if row.version != body.version:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "流程设置版本已变化，请刷新后重试",
            details={"current_version": row.version},
        )
    current_values = _public_policy_parameters(purpose, row.parameters)
    values = validate_parameters(purpose, {**current_values, **body.parameters})
    if values == current_values:
        return to_dto(row)
    row.is_current, row.retired_at = False, datetime.now(timezone.utc)
    await db.flush()
    new = ProcessPolicy(
        purpose=purpose,
        version=row.version + 1,
        parameters=values,
        initialization_source=row.initialization_source,
        created_by=actor.user_id,
    )
    db.add(new)
    await db.flush()
    await append_audit_event(
        db,
        entity_type="process_policy",
        entity_id=new.id,
        action="process_policy.updated",
        actor=actor,
        changes=build_changes(row.parameters, values),
        evidence={"purpose": purpose, "version": new.version},
    )
    return to_dto(new)
