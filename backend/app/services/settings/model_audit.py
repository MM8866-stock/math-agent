"""模型服务与绑定配置的审计事件查询。"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_event import AuditEvent
from app.models.model_binding import ModelBinding
from app.models.model_provider import ModelProvider
from app.schemas.settings import ModelAuditEventResponse

_MODEL_SETTINGS_ENTITY_TYPES = (
    "model_provider",
    "model_binding",
    "model_purpose_control",
    "embedding_rebuild",
)


def _extract_string(mapping: dict[str, Any] | None, key: str) -> str | None:
    if not isinstance(mapping, dict):
        return None
    value = mapping.get(key)
    if isinstance(value, str) and value.strip():
        return value.strip()
    if isinstance(value, dict):
        for candidate in ("new", "old"):
            nested = value.get(candidate)
            if isinstance(nested, str) and nested.strip():
                return nested.strip()
    return None


async def list_model_audit_events(
    db: AsyncSession,
    *,
    limit: int = 50,
) -> list[ModelAuditEventResponse]:
    """按时间倒序返回模型服务商、用途绑定与重建的真实审计事件。"""
    events = (
        await db.scalars(
            select(AuditEvent)
            .where(AuditEvent.entity_type.in_(_MODEL_SETTINGS_ENTITY_TYPES))
            .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
            .limit(limit)
        )
    ).all()

    provider_ids: set[uuid.UUID] = set()
    binding_ids: set[uuid.UUID] = set()
    for event in events:
        if event.entity_type == "model_provider":
            provider_ids.add(event.entity_id)
        elif event.entity_type == "model_binding":
            binding_ids.add(event.entity_id)

    providers_by_id: dict[uuid.UUID, str] = {}
    if provider_ids:
        rows = (
            await db.execute(
                select(ModelProvider.id, ModelProvider.display_name).where(
                    ModelProvider.id.in_(provider_ids)
                )
            )
        ).all()
        providers_by_id = {row.id: row.display_name for row in rows}

    bindings_by_id: dict[uuid.UUID, tuple[str, str, int]] = {}
    if binding_ids:
        rows = (
            await db.execute(
                select(
                    ModelBinding.id,
                    ModelBinding.purpose,
                    ModelBinding.model_name,
                    ModelBinding.config_version,
                ).where(ModelBinding.id.in_(binding_ids))
            )
        ).all()
        bindings_by_id = {
            row.id: (row.purpose, row.model_name, row.config_version) for row in rows
        }

    items: list[ModelAuditEventResponse] = []
    for event in events:
        changes = event.changes if isinstance(event.changes, dict) else None
        evidence = event.evidence if isinstance(event.evidence, dict) else None

        entity_label: str | None = None
        purpose = _extract_string(evidence, "purpose") or _extract_string(
            changes, "purpose"
        )
        model_name = (
            _extract_string(evidence, "model_name")
            or _extract_string(changes, "model_name")
            or event.embedding_model
        )

        if event.entity_type == "model_provider":
            entity_label = providers_by_id.get(event.entity_id) or _extract_string(
                changes, "name"
            )
        elif event.entity_type == "model_binding":
            binding_info = bindings_by_id.get(event.entity_id)
            if binding_info is not None:
                purpose = purpose or binding_info[0]
                model_name = model_name or binding_info[1]
                entity_label = f"v{binding_info[2]}"
            else:
                config_version = (
                    evidence.get("config_version")
                    if isinstance(evidence, dict)
                    else None
                )
                if isinstance(config_version, int):
                    entity_label = f"v{config_version}"

        items.append(
            ModelAuditEventResponse(
                id=event.id,
                entity_type=event.entity_type,
                entity_id=event.entity_id,
                entity_label=entity_label,
                action=event.action,
                actor_role=event.actor_role,
                purpose=purpose,
                model_name=model_name,
                changes=changes,
                evidence=evidence,
                reason=event.reason,
                created_at=event.created_at,
            )
        )
    return items
