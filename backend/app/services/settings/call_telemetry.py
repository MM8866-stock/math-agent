"""模型调用脱敏元数据的 append-only 写入服务。"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass, field

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.model_call_attempt import ModelCallAttempt
from app.utils.errors import BusinessError, ErrorCode


_KNOWN_PURPOSES = {
    "question_embedding",
    "llm_analyzer",
    "llm_auditor",
    "mineru_ocr",
}
_SAFE_IDENTIFIER = re.compile(r"[a-z][a-z0-9_:-]{0,63}\Z")
_MAX_DURATION_MS = 86_400_000
_MAX_USAGE_UNITS = 10_000_000_000


@dataclass(frozen=True)
class CallAttemptRecord:
    """单次真实模型调用的持久化元数据，刻意没有正文或响应字段。"""

    logical_call_id: uuid.UUID
    attempt_id: uuid.UUID
    purpose: str
    model: str
    operation: str
    status: str
    duration_ms: int
    binding_id: uuid.UUID | None = None
    revision_id: uuid.UUID | None = None
    token_usage: int | None = None
    usage_estimated: bool = True
    fallback_reason: str | None = None
    task_id: uuid.UUID | None = None


@dataclass
class CallTelemetryContext:
    """一次逻辑调用的内存元数据收集器，不持有数据库会话。"""

    logical_call_id: uuid.UUID
    purpose: str
    model: str
    operation: str
    binding_id: uuid.UUID | None = None
    revision_id: uuid.UUID | None = None
    fallback_reason: str | None = None
    task_id: uuid.UUID | None = None
    _records: list[CallAttemptRecord] = field(
        default_factory=list,
        init=False,
        repr=False,
        compare=False,
    )

    def __post_init__(self) -> None:
        _require_uuid(self.logical_call_id, "logical_call_id", optional=False)
        _require_uuid(self.binding_id, "binding_id", optional=True)
        _require_uuid(self.revision_id, "revision_id", optional=True)
        _require_uuid(self.task_id, "task_id", optional=True)
        if self.purpose not in _KNOWN_PURPOSES:
            raise ValueError("call telemetry purpose is invalid")
        _require_model(self.model)
        _require_safe_identifier(self.operation, "operation")
        _require_safe_identifier(self.fallback_reason, "fallback_reason", optional=True)

    def record(
        self,
        *,
        attempt_id: uuid.UUID,
        status: str,
        duration_ms: int,
        token_usage: int | None,
        usage_estimated: bool,
    ) -> CallAttemptRecord:
        record = CallAttemptRecord(
            logical_call_id=self.logical_call_id,
            attempt_id=attempt_id,
            purpose=self.purpose,
            binding_id=self.binding_id,
            revision_id=self.revision_id,
            model=self.model,
            operation=self.operation,
            status=status,
            duration_ms=duration_ms,
            token_usage=token_usage,
            usage_estimated=usage_estimated,
            fallback_reason=self.fallback_reason,
            task_id=self.task_id,
        )
        _validate_record(record)
        self._records.append(record)
        return record

    @property
    def records(self) -> tuple[CallAttemptRecord, ...]:
        """返回尚未确认落库的记录，避免网关接触数据库事务。"""

        return tuple(self._records)

    def mark_records_persisted(self, records: tuple[CallAttemptRecord, ...]) -> None:
        """仅在全部幂等写入成功后移除这一批内存记录。"""

        if tuple(self._records[:len(records)]) != records:
            raise ValueError("call telemetry records changed before persistence")
        del self._records[:len(records)]


def _require_uuid(value: uuid.UUID | None, field_name: str, *, optional: bool) -> None:
    if value is None and optional:
        return
    if not isinstance(value, uuid.UUID):
        raise ValueError(f"call telemetry {field_name} must be a UUID")


def _require_safe_identifier(value: str, field_name: str, *, optional: bool = False) -> None:
    if value is None and optional:
        return
    if not isinstance(value, str) or _SAFE_IDENTIFIER.fullmatch(value) is None:
        raise ValueError(f"call telemetry {field_name} is invalid")


def _require_model(value: str) -> None:
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > 256
        or any(not character.isprintable() for character in value)
    ):
        raise ValueError("call telemetry model is invalid")


def _validate_record(record: CallAttemptRecord) -> None:
    if not isinstance(record, CallAttemptRecord):
        raise ValueError("call telemetry record has an invalid type")
    _require_uuid(record.logical_call_id, "logical_call_id", optional=False)
    _require_uuid(record.attempt_id, "attempt_id", optional=False)
    _require_uuid(record.binding_id, "binding_id", optional=True)
    _require_uuid(record.revision_id, "revision_id", optional=True)
    _require_uuid(record.task_id, "task_id", optional=True)
    if record.purpose not in _KNOWN_PURPOSES:
        raise ValueError("call telemetry purpose is invalid")
    _require_model(record.model)
    _require_safe_identifier(record.operation, "operation")
    _require_safe_identifier(record.status, "status")
    _require_safe_identifier(record.fallback_reason, "fallback_reason", optional=True)
    if (
        isinstance(record.duration_ms, bool)
        or not isinstance(record.duration_ms, int)
        or not 0 <= record.duration_ms <= _MAX_DURATION_MS
    ):
        raise ValueError("call telemetry duration_ms is invalid")
    if record.token_usage is not None and (
        isinstance(record.token_usage, bool)
        or not isinstance(record.token_usage, int)
        or not 0 <= record.token_usage <= _MAX_USAGE_UNITS
    ):
        raise ValueError("call telemetry token_usage is invalid")
    if not isinstance(record.usage_estimated, bool):
        raise ValueError("call telemetry usage_estimated is invalid")
    if record.token_usage is None and not record.usage_estimated:
        raise ValueError("missing token usage must be marked estimated")


def _record_values(record: CallAttemptRecord) -> dict[str, object]:
    return {
        "attempt_id": record.attempt_id,
        "logical_call_id": record.logical_call_id,
        "purpose": record.purpose,
        "binding_id": record.binding_id,
        "revision_id": record.revision_id,
        "model": record.model,
        "operation": record.operation,
        "status": record.status,
        "duration_ms": record.duration_ms,
        "token_usage": record.token_usage,
        "usage_estimated": record.usage_estimated,
        "fallback_reason": record.fallback_reason,
        "task_id": record.task_id,
    }


def _matches_record(stored: ModelCallAttempt, record: CallAttemptRecord) -> bool:
    return all(
        getattr(stored, field_name) == value
        for field_name, value in _record_values(record).items()
    )


async def record_attempt(
    db: AsyncSession,
    record: CallAttemptRecord,
) -> ModelCallAttempt:
    """按 attempt ID 幂等插入；不提交，供调用方保持自己的事务边界。"""

    _validate_record(record)
    try:
        inserted = await db.scalar(
            insert(ModelCallAttempt)
            .values(**_record_values(record))
            .on_conflict_do_nothing(index_elements=["attempt_id"])
            .returning(ModelCallAttempt.attempt_id)
        )
        stored = await db.get(
            ModelCallAttempt,
            record.attempt_id,
            populate_existing=True,
        )
    except SQLAlchemyError as exc:
        await db.rollback()
        raise BusinessError(
            ErrorCode.CALL_TELEMETRY_UNAVAILABLE,
            "Model call telemetry dependency is unavailable",
        ) from exc
    if stored is None:
        raise BusinessError(
            ErrorCode.CALL_TELEMETRY_UNAVAILABLE,
            "Model call telemetry record is unavailable",
        )
    if inserted is None and not _matches_record(stored, record):
        raise BusinessError(
            ErrorCode.IDEMPOTENCY_CONFLICT,
            "Model call attempt ID was reused with different metadata",
        )
    return stored


async def persist_attempt_records(
    db: AsyncSession,
    telemetry: CallTelemetryContext,
) -> None:
    """在所有 HTTP 尝试结束后批量写入，成功前不丢弃内存记录。"""

    records = telemetry.records
    for record in records:
        await record_attempt(db, record)
    telemetry.mark_records_persisted(records)
