"""全局审核策略的版本化读写服务。"""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Mapping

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
    return {
        field: (
            value
            if isinstance(value, bool)
            else float(value)
        )
        for field in _POLICY_FIELDS
        if (value := getattr(policy, field)) is not None
    }


def _new_policy(
    *,
    version: int,
    values: ReviewPolicyValues,
    actor: Identity,
) -> ReviewPolicy:
    payload = values.model_dump()
    return ReviewPolicy(
        version=version,
        auto_approve_enabled=payload["auto_approve_enabled"],
        auto_approve_min_confidence=Decimal(
            str(payload["auto_approve_min_confidence"])
        ),
        provisional_min_confidence=Decimal(
            str(payload["provisional_min_confidence"])
        ),
        random_sample_rate=Decimal(str(payload["random_sample_rate"])),
        duplicate_detection_enabled=bool(payload["duplicate_detection_enabled"]),
        similar_candidate_threshold=Decimal(
            str(payload["similar_candidate_threshold"])
        ),
        auto_duplicate_threshold=Decimal(
            str(payload["auto_duplicate_threshold"])
        ),
        created_by=actor.user_id,
    )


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
    policy = _new_policy(version=1, values=DEFAULT_REVIEW_POLICY, actor=actor)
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


def merge_review_policy_update(
    current: ReviewPolicy | None,
    payload: Mapping[str, object],
) -> dict[str, object]:
    """补齐请求中省略的字段：``duplicate_detection_enabled`` 继承当前生效值。

    旧客户端或未刷新页面不会提交该开关；若无条件回退默认 ``True``，会把用户
    已关闭的判重静默改回开启。没有现行策略时才回退默认值。
    """
    merged = dict(payload)
    if merged.get("duplicate_detection_enabled") is None:
        inherited = getattr(current, "duplicate_detection_enabled", None)
        merged["duplicate_detection_enabled"] = (
            inherited
            if isinstance(inherited, bool)
            else DEFAULT_REVIEW_POLICY.duplicate_detection_enabled
        )
    return merged


async def _create_policy_version(
    db: AsyncSession,
    *,
    expected_version: int,
    values: ReviewPolicyValues | None = None,
    payload: Mapping[str, object] | None = None,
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

    if payload is not None:
        # 持锁读取当前值后再补齐省略字段，避免读旧值造成开关回翻。
        values = ReviewPolicyValues.model_validate(
            merge_review_policy_update(current, payload)
        )
    if values is None:
        raise ValueError("review policy update requires values or payload")

    old_values = _policy_values(current)
    current.is_current = False
    current.retired_at = datetime.now(timezone.utc)
    await db.flush()

    policy = _new_policy(
        version=current.version + 1,
        values=values,
        actor=actor,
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
        payload=body.model_dump(exclude={"version"}),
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
