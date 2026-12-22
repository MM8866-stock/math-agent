"""单卷 AI 并发设置。阶段启动时读取一次，未覆盖的字段继续沿用环境配置。"""

import os
import uuid

from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.auth.identity import Identity
from app.models import AiConcurrencyConfig, AuditEvent
from app.models.ai_concurrency import RECOGNITION_MAX, REVIEW_MAX
from app.schemas.settings import AiConcurrencyResponse, AiConcurrencyUpdateRequest
from app.services.audit import build_changes

_DEFAULT_CONCURRENCY = 10
_AUDIT_ID = uuid.uuid5(uuid.NAMESPACE_URL, "math-agent:ai-concurrency")


def _env_limit(name: str, maximum: int) -> int:
    try:
        value = int(os.getenv(name, ""))
    except ValueError:
        return _DEFAULT_CONCURRENCY
    return max(1, min(value, maximum))


def _effective(row: AiConcurrencyConfig | None) -> AiConcurrencyResponse:
    recognition = row.recognition_concurrency if row else None
    review = row.review_concurrency if row else None
    return AiConcurrencyResponse(
        recognition_concurrency=recognition or _env_limit("ZJW_EXTRACT_MAX_CONCURRENCY", RECOGNITION_MAX),
        review_concurrency=review or _env_limit("AI_REVIEW_MAX_CONCURRENCY", REVIEW_MAX),
    )


def get_ai_concurrency(db: Session | None = None) -> AiConcurrencyResponse:
    row = db.get(AiConcurrencyConfig, 1, populate_existing=True) if db is not None else None
    return _effective(row)


def update_ai_concurrency(
    db: Session, *, payload: AiConcurrencyUpdateRequest, actor: Identity
) -> AiConcurrencyResponse:
    # 首次写入也需串行化，锁内刷新旧快照并只改显式提交的字段。
    db.execute(pg_insert(AiConcurrencyConfig).values(id=1).on_conflict_do_nothing())
    row = db.get_one(AiConcurrencyConfig, 1, with_for_update=True, populate_existing=True)
    updates = payload.model_dump(exclude_unset=True)
    previous = {name: getattr(row, name) for name in updates}
    if previous != updates:
        for name, value in updates.items():
            setattr(row, name, value)
        db.add(AuditEvent(
            entity_type="ai_concurrency_config",
            entity_id=_AUDIT_ID,
            action="ai_concurrency_config.updated",
            actor_user_id=actor.user_id,
            actor_role=actor.role.value,
            changes=build_changes(previous, updates),
        ))
        db.flush()
    return _effective(row)
