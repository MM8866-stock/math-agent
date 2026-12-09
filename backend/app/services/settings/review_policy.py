"""全局审核策略的版本化读写服务。"""

from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity
from app.models.review_policy import ReviewPolicy
from app.schemas.settings import ReviewPolicyUpdate, ReviewPolicyValues
from app.services.audit import append_audit_event, build_changes
from app.services.questions.publication import lock_question_embedding_purpose
from app.utils.errors import BusinessError, ErrorCode

DEFAULT_REVIEW_POLICY = ReviewPolicyValues(
    auto_approve_enabled=True,
    auto_approve_min_confidence=Decimal("0.9500"),
    provisional_min_confidence=Decimal("0.8000"),
    random_sample_rate=Decimal("0.1000"),
    duplicate_detection_enabled=True,
    similar_candidate_threshold=Decimal("0.9200"),
    auto_duplicate_threshold=Decimal("0.9800"),
)

_POLICY_LOCK_KEY = 0x726576696577
_POLICY_FIELDS = tuple(ReviewPolicyValues.model_fields)


def _policy_values(policy: ReviewPolicy) -> dict[str, bool | float]:
    values = {}
    for field in _POLICY_FIELDS:
        value = getattr(policy, field)
        values[field] = value if isinstance(value, bool) else float(value)
    return values


async def _lock_policy_scope(db: AsyncSession) -> None:
    await db.execute(select(func.pg_advisory_xact_lock(_POLICY_LOCK_KEY)))


async def _select_current(
    db: AsyncSession,
    *,
    for_update: bool = False,
) -> ReviewPolicy | None:
    statement = select(ReviewPolicy).where(ReviewPolicy.is_current.is_(True))
    if for_update:
        statement = statement.with_for_update()
    return await db.scalar(statement)


async def _create_default_policy(
    db: AsyncSession,
    *,
    actor: Identity,
) -> ReviewPolicy:
    policy = ReviewPolicy(
        version=1,
        created_by=actor.user_id,
        **DEFAULT_REVIEW_POLICY.model_dump(),
    )
    db.add(policy)
    await db.flush()
    await append_audit_event(
        db,
        entity_type="review_policy",
        entity_id=policy.id,
        action="review_policy.created",
        actor=actor,
        changes=build_changes({}, _policy_values(policy)),
        context={"review_policy_version": policy.version},
    )
    return policy


async def get_or_create_review_policy(
    db: AsyncSession,
    *,
    actor: Identity,
) -> ReviewPolicy:
    """读取当前审核策略，不存在时加锁创建默认策略。"""
    current = await _select_current(db)
    if current is not None:
        return current

    await _lock_policy_scope(db)
    current = await _select_current(db, for_update=True)
    if current is not None:
        return current
    return await _create_default_policy(db, actor=actor)


async def _create_policy_version(
    db: AsyncSession,
    *,
    expected_version: int,
    values: ReviewPolicyValues,
    actor: Identity,
    action: str,
) -> ReviewPolicy:
    await db.run_sync(lock_question_embedding_purpose)
    await _lock_policy_scope(db)
    current = await _select_current(db, for_update=True)
    if current is None:
        current = await _create_default_policy(db, actor=actor)

    if current.version != expected_version:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Review policy version conflict",
            details={"current_version": current.version},
        )

    payload = values.model_dump(exclude={"version"})
    if payload["duplicate_detection_enabled"] is None:
        # 旧客户端省略开关时，继承锁内读取的当前版本。
        payload["duplicate_detection_enabled"] = current.duplicate_detection_enabled

    old_values = _policy_values(current)
    current.is_current = False
    current.retired_at = datetime.now(timezone.utc)
    await db.flush()

    policy = ReviewPolicy(
        version=current.version + 1,
        created_by=actor.user_id,
        **payload,
    )
    db.add(policy)
    await db.flush()
    await append_audit_event(
        db,
        entity_type="review_policy",
        entity_id=policy.id,
        action=action,
        actor=actor,
        changes=build_changes(old_values, _policy_values(policy)),
        context={"review_policy_version": policy.version},
    )
    return policy


async def update_review_policy(
    db: AsyncSession,
    *,
    body: ReviewPolicyUpdate,
    actor: Identity,
) -> ReviewPolicy:
    """按请求内容创建新的审核策略版本；省略字段继承当前生效值。"""
    return await _create_policy_version(
        db,
        expected_version=body.version,
        values=body,
        actor=actor,
        action="review_policy.updated",
    )


async def restore_default_review_policy(
    db: AsyncSession,
    *,
    expected_version: int,
    actor: Identity,
) -> ReviewPolicy:
    """把审核策略恢复为默认值并生成新版本。"""
    return await _create_policy_version(
        db,
        expected_version=expected_version,
        values=DEFAULT_REVIEW_POLICY,
        actor=actor,
        action="review_policy.defaults_restored",
    )
