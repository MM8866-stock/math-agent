"""Append-only audit event helpers."""

import enum
import hashlib
import io
import json
import math
import re
import uuid
from collections.abc import Mapping
from datetime import date, datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.audit_event import AuditEvent
from app.utils.tracing import get_trace_id

if TYPE_CHECKING:
    from app.api.dependencies import Identity

_MAX_TEXT_LENGTH = 1000
_MAX_COLLECTION_ITEMS = 100
_MAX_NESTING_DEPTH = 10
_MAX_CHANGE_FIELDS = 256
_MAX_FIELD_NAME_LENGTH = 256
_MAX_EVENT_PAYLOAD_BYTES = 64 * 1024
_MAX_REQUEST_ID_LENGTH = 128
_MAX_TRACE_ID_LENGTH = 128
_MAX_REASON_LENGTH = 4000
_SENSITIVE_PARTS = {
    "authorization",
    "bearer",
    "credential",
    "credentials",
    "passphrase",
    "passwd",
    "password",
    "secret",
    "token",
}
_MISSING = object()


class _UnsetCorrelationId(enum.Enum):
    UNSET = "unset"


_CONTEXT_FIELDS = {
    "import_job_id",
    "candidate_id",
    "question_id",
    "paper_id",
    "rule_version",
    "embedding_model",
    "embedding_version",
    "review_policy_version",
}
_CONTEXT_UUID_FIELDS = {"import_job_id", "candidate_id", "question_id", "paper_id"}
_CONTEXT_STRING_LIMITS = {
    "rule_version": 64,
    "embedding_model": 256,
    "embedding_version": 256,
}
_MODEL_CONFIGURATION_ENTITY_TYPES = frozenset({
    "model_binding",
    "model_provider",
    "model_purpose_control",
    "review_policy",
})


def _is_sensitive_field(field: str) -> bool:
    snake_case = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", field).lower()
    parts = [part for part in re.split(r"[^a-z0-9]+", snake_case) if part]
    return (
        any(part in _SENSITIVE_PARTS for part in parts)
        or any(left == "api" and right == "key" for left, right in zip(parts, parts[1:]))
        or any(
            left == "private" and right == "key"
            for left, right in zip(parts, parts[1:])
        )
        or "".join(parts) == "apikey"
    )


def _field_parts(field: str) -> list[str]:
    snake_case = re.sub(r"(?<=[a-z0-9])(?=[A-Z])", "_", field).lower()
    return [part for part in re.split(r"[^a-z0-9]+", snake_case) if part]


def _is_numeric_sequence(value: Any) -> bool:
    return isinstance(value, (list, tuple)) and bool(value) and all(
        not isinstance(item, bool) and isinstance(item, (int, float)) for item in value
    )


def _is_vector_payload(field: str, value: Any) -> bool:
    parts = _field_parts(field)
    if not _is_numeric_sequence(value) or not parts:
        return False
    return parts[-1] in {"embedding", "embeddings", "vector", "vectors"} or (
        len(parts) >= 2
        and parts[-2:] in (["embedding", "values"], ["vector", "data"])
    )


def _summarize_text(value: str) -> str | dict[str, str | int]:
    if len(value) <= _MAX_TEXT_LENGTH:
        return value
    try:
        encoded = value.encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("audit payload contains invalid Unicode") from exc
    return {
        "preview": value[:_MAX_TEXT_LENGTH],
        "sha256": hashlib.sha256(encoded).hexdigest(),
        "length": len(value),
    }


def _sanitize_value(value: Any, *, path: str, depth: int = 0) -> Any:
    if depth > _MAX_NESTING_DEPTH:
        raise ValueError(f"audit payload nesting is too deep at {path}")
    if isinstance(value, (bytes, bytearray, memoryview, io.IOBase)):
        raise ValueError(f"audit payload contains binary or file data at {path}")
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError(f"audit payload contains a non-finite number at {path}")
        return value
    if isinstance(value, str):
        return _summarize_text(value)
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, enum.Enum):
        return _sanitize_value(value.value, path=path, depth=depth + 1)
    if isinstance(value, Mapping):
        if len(value) > _MAX_COLLECTION_ITEMS:
            raise ValueError(f"audit payload mapping is too large at {path}")
        sanitized: dict[str, Any] = {}
        if any(not isinstance(key, str) for key in value):
            raise ValueError(f"audit payload mapping keys must be strings at {path}")
        for key in sorted(value):
            child_path = f"{path}.{key}"
            if _is_vector_payload(key, value[key]):
                raise ValueError(f"audit payload contains vector data at {child_path}")
            if key.lower() == "similarity":
                similarity = value[key]
                if (
                    isinstance(similarity, bool)
                    or not isinstance(similarity, (int, float))
                    or not math.isfinite(similarity)
                    or not 0 <= similarity <= 1
                ):
                    raise ValueError(
                        f"audit payload contains invalid similarity at {child_path}"
                    )
                sanitized[key] = similarity
            elif _is_sensitive_field(key):
                _sanitize_value(value[key], path=child_path, depth=depth + 1)
                sanitized[key] = {"changed": True}
            else:
                sanitized[key] = _sanitize_value(
                    value[key], path=child_path, depth=depth + 1
                )
        return sanitized
    if isinstance(value, (list, tuple)):
        if len(value) > _MAX_COLLECTION_ITEMS:
            raise ValueError(f"audit payload sequence is too large at {path}")
        return [
            _sanitize_value(item, path=f"{path}[{index}]", depth=depth + 1)
            for index, item in enumerate(value)
        ]
    raise ValueError(f"audit payload contains unsupported value at {path}")


def _assert_payload_budget(*payloads: Any) -> None:
    try:
        serialized = json.dumps(
            payloads,
            ensure_ascii=False,
            sort_keys=True,
            separators=(",", ":"),
            default=str,
        ).encode("utf-8")
    except UnicodeEncodeError as exc:
        raise ValueError("audit payload contains invalid Unicode") from exc
    if len(serialized) > _MAX_EVENT_PAYLOAD_BYTES:
        raise ValueError(
            f"audit payload budget exceeds {_MAX_EVENT_PAYLOAD_BYTES} bytes"
        )


def build_changes(old: Mapping[str, Any], new: Mapping[str, Any]) -> dict[str, Any]:
    """Return old/new pairs for fields whose values changed."""

    if len(old) > _MAX_CHANGE_FIELDS or len(new) > _MAX_CHANGE_FIELDS:
        raise ValueError(
            f"audit changes exceed {_MAX_CHANGE_FIELDS} top-level fields"
        )
    fields = set(old) | set(new)
    if len(fields) > _MAX_CHANGE_FIELDS:
        raise ValueError(
            f"audit changes exceed {_MAX_CHANGE_FIELDS} top-level fields"
        )
    for field in fields:
        if not isinstance(field, str) or len(field) > _MAX_FIELD_NAME_LENGTH:
            raise ValueError("audit changes contain an invalid field name")

    changes: dict[str, Any] = {}
    for field in sorted(fields):
        old_value = old.get(field, _MISSING)
        new_value = new.get(field, _MISSING)
        if (
            old_value is not _MISSING
            and _is_vector_payload(field, old_value)
            or new_value is not _MISSING
            and _is_vector_payload(field, new_value)
        ):
            raise ValueError(f"audit payload contains vector data at changes.{field}")
        if old_value is not _MISSING:
            _sanitize_value(old_value, path=f"changes.{field}.old")
        if new_value is not _MISSING:
            _sanitize_value(new_value, path=f"changes.{field}.new")
        if old_value == new_value:
            continue
        if _is_sensitive_field(field):
            changes[field] = {"changed": True}
            continue
        changes[field] = {
            "old": None
            if old_value is _MISSING
            else _sanitize_value(old_value, path=f"changes.{field}.old"),
            "new": None
            if new_value is _MISSING
            else _sanitize_value(new_value, path=f"changes.{field}.new"),
        }
    _assert_payload_budget(changes)
    return changes


def _sanitize_mapping(value: Mapping[str, Any] | None, *, path: str) -> dict | None:
    if value is None:
        return None
    sanitized = _sanitize_value(value, path=path)
    if not isinstance(sanitized, dict):
        raise ValueError(f"audit payload at {path} must be a mapping")
    return sanitized


def _validate_optional_text(value: str | None, *, field: str, max_length: int) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or len(value) > max_length:
        raise ValueError(f"audit payload contains invalid {field}")
    return value


def _validate_context(context: Mapping[str, Any] | None) -> dict[str, Any]:
    if context is None:
        return {}
    if not isinstance(context, Mapping):
        raise ValueError("audit payload at context must be a mapping")
    unknown_context_fields = set(context) - _CONTEXT_FIELDS
    if unknown_context_fields:
        unknown = ", ".join(sorted(unknown_context_fields))
        raise ValueError(f"audit payload contains unsupported context fields: {unknown}")

    validated: dict[str, Any] = {}
    for field, value in context.items():
        _sanitize_value({field: value}, path="context")
        if value is None:
            validated[field] = None
        elif field in _CONTEXT_UUID_FIELDS:
            try:
                validated[field] = value if isinstance(value, uuid.UUID) else uuid.UUID(value)
            except (AttributeError, TypeError, ValueError) as exc:
                raise ValueError(
                    f"audit payload contains an invalid UUID at context.{field}"
                ) from exc
        elif field == "review_policy_version":
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError("audit payload contains invalid review_policy_version")
            validated[field] = value
        else:
            limit = _CONTEXT_STRING_LIMITS[field]
            if not isinstance(value, str) or len(value) > limit:
                raise ValueError(f"audit payload contains invalid {field}")
            validated[field] = value
    return validated


async def append_audit_event(
    db: AsyncSession,
    *,
    entity_type: str,
    entity_id: uuid.UUID,
    action: str,
    actor: "Identity | None",
    changes: Mapping[str, Any] | None = None,
    summary: Mapping[str, Any] | None = None,
    context: Mapping[str, Any] | None = None,
    request_id: str | None | _UnsetCorrelationId = _UnsetCorrelationId.UNSET,
    trace_id: str | None | _UnsetCorrelationId = _UnsetCorrelationId.UNSET,
    reason: str | None = None,
    evidence: Mapping[str, Any] | None = None,
) -> AuditEvent:
    """Append one audit event and flush it without committing the transaction."""

    # Preserve explicit legacy IDs/None, and capture omitted IDs before any flush.
    current_trace = get_trace_id()
    if request_id is _UnsetCorrelationId.UNSET:
        request_id = current_trace
    if trace_id is _UnsetCorrelationId.UNSET:
        trace_id = current_trace
    sanitized_changes = _sanitize_mapping(changes, path="changes")
    sanitized_summary = _sanitize_mapping(summary, path="summary")
    sanitized_evidence = _sanitize_mapping(evidence, path="evidence")
    sanitized_context = _validate_context(context)
    request_id = _validate_optional_text(
        request_id, field="request_id", max_length=_MAX_REQUEST_ID_LENGTH
    )
    trace_id = _validate_optional_text(
        trace_id, field="trace_id", max_length=_MAX_TRACE_ID_LENGTH
    )
    reason = _validate_optional_text(
        reason, field="reason", max_length=_MAX_REASON_LENGTH
    )
    _assert_payload_budget(
        sanitized_changes,
        sanitized_summary,
        sanitized_evidence,
        sanitized_context,
    )

    actor_role = "system" if actor is None else actor.role.value
    event = AuditEvent(
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        actor_user_id=None if actor is None else actor.user_id,
        actor_role=actor_role,
        request_id=request_id,
        trace_id=trace_id,
        changes=sanitized_changes,
        identity_summary=sanitized_summary,
        reason=reason,
        evidence=sanitized_evidence,
        **sanitized_context,
    )
    db.add(event)
    await db.flush()
    return event


async def append_model_configuration_audit_event(
    db: AsyncSession,
    *,
    entity_type: str,
    entity_id: uuid.UUID,
    action: str,
    actor: "Identity | None",
    changes: Mapping[str, Any] | None = None,
    summary: Mapping[str, Any] | None = None,
    context: Mapping[str, Any] | None = None,
    request_id: str | None | _UnsetCorrelationId = _UnsetCorrelationId.UNSET,
    trace_id: str | None | _UnsetCorrelationId = _UnsetCorrelationId.UNSET,
    reason: str | None = None,
    evidence: Mapping[str, Any] | None = None,
) -> AuditEvent:
    """追加模型配置审计，保持与配置变更相同的调用方事务。"""

    if entity_type not in _MODEL_CONFIGURATION_ENTITY_TYPES:
        raise ValueError("model configuration audit entity type is invalid")
    if not isinstance(action, str) or not action.startswith(f"{entity_type}."):
        raise ValueError("model configuration audit action is invalid")
    return await append_audit_event(
        db,
        entity_type=entity_type,
        entity_id=entity_id,
        action=action,
        actor=actor,
        changes=changes,
        summary=summary,
        context=context,
        request_id=request_id,
        trace_id=trace_id,
        reason=reason,
        evidence=evidence,
    )
