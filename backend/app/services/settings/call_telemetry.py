"""模型调用脱敏元数据的 append-only 写入服务。"""

from __future__ import annotations

import asyncio
import re
import time
import uuid
from dataclasses import asdict, dataclass, field

from sqlalchemy import text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.split_constants import REVIEW_PURPOSE
from app.models.model_call_attempt import ModelCallAttempt
from app.models.model_call_outcome import ModelCallOutcome
from app.utils.errors import BusinessError, ErrorCode
from app.utils.tracing import get_trace_id, normalize_trace_id


_KNOWN_PURPOSES = {
    "question_embedding",
    "llm_analyzer",
    "llm_auditor",
    "mineru_ocr",
    # 生产导入的对话用途：用量记录器不经 CallTelemetryContext，但用途白名单保持一致。
    "question_split",
    "question_layout",
    "question_extract_vision",
    "question_extract_text",
    REVIEW_PURPOSE,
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
    trace_id: str | None = field(default_factory=get_trace_id)

    def __post_init__(self) -> None:
        object.__setattr__(self, "trace_id", normalize_trace_id(self.trace_id))


@dataclass(frozen=True)
class CallOutcomeRecord:
    """一次逻辑调用的最终结果记录：状态、耗时与错误信息。"""
    logical_call_id: uuid.UUID
    purpose: str
    model: str
    operation: str
    status: str
    duration_ms: int
    binding_id: uuid.UUID | None = None
    revision_id: uuid.UUID | None = None
    error_code: str | None = None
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
    trace_id: str | None = field(default_factory=get_trace_id)
    _records: list[CallAttemptRecord] = field(
        default_factory=list,
        init=False,
        repr=False,
        compare=False,
    )
    attempts_recorded: int = field(default=0, init=False)
    outcome: CallOutcomeRecord | None = field(default=None, init=False)

    def __post_init__(self) -> None:
        # Keep the logical call's authority even if recording/persistence happens later.
        self.trace_id = normalize_trace_id(self.trace_id)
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
        """记录一次调用尝试并返回记录，字段校验失败时抛错。"""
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
            trace_id=self.trace_id,
        )
        _validate_record(record)
        self._records.append(record)
        self.attempts_recorded += 1
        return record

    def finish(self, *, status: str, duration_ms: int, error_code: str | None = None) -> None:
        """记录逻辑调用的最终结果，重复设置不同结果时抛错。"""
        record = CallOutcomeRecord(
            logical_call_id=self.logical_call_id, purpose=self.purpose, model=self.model,
            operation=self.operation, status=status, duration_ms=duration_ms,
            binding_id=self.binding_id, revision_id=self.revision_id, error_code=error_code,
            fallback_reason=self.fallback_reason, task_id=self.task_id,
        )
        _validate_outcome(record)
        if self.outcome is not None and self.outcome != record:
            raise ValueError("Logical call outcome is already final")
        self.outcome = record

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
        "trace_id": record.trace_id,
    }


def _matches_record(stored: ModelCallAttempt, record: CallAttemptRecord) -> bool:
    return all(
        getattr(stored, field_name) == value
        for field_name, value in _record_values(record).items()
        # Observation context must never turn a replay into a metadata conflict.
        if field_name != "trace_id"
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
    if telemetry.outcome is not None:
        await record_outcome(db, telemetry.outcome)
    telemetry.mark_records_persisted(records)


def _validate_outcome(record: CallOutcomeRecord) -> None:
    values = asdict(record)
    error_code = values.pop("error_code")
    # Validation-only attempt: outcomes have no trace column or ambient capture.
    _validate_record(CallAttemptRecord(attempt_id=record.logical_call_id, trace_id=None, **values))
    if record.status not in {"succeeded", "failed", "cancelled", "rejected"}:
        raise ValueError("Logical call outcome is invalid")
    if error_code is not None and error_code not in {code.value for code in ErrorCode}:
        raise ValueError("Logical call error code is invalid")


async def record_outcome(db: AsyncSession, record: CallOutcomeRecord) -> ModelCallOutcome:
    """把逻辑调用结果写入数据库，同 ID 内容不同时抛幂等冲突。"""
    _validate_outcome(record)
    values = asdict(record)
    try:
        await db.execute(insert(ModelCallOutcome).values(**values).on_conflict_do_nothing(index_elements=["logical_call_id"]))
        stored = await db.get(ModelCallOutcome, record.logical_call_id, populate_existing=True)
    except SQLAlchemyError:
        raise BusinessError(ErrorCode.CALL_TELEMETRY_UNAVAILABLE, "Logical call telemetry is unavailable") from None
    if stored is None or any(getattr(stored, key) != value for key, value in values.items()):
        raise BusinessError(ErrorCode.IDEMPOTENCY_CONFLICT, "Logical call ID was reused with different metadata")
    return stored


async def persist_finished_call(db: AsyncSession, telemetry: CallTelemetryContext) -> None:
    """Commit only observation metadata, never a caller's pending business edits."""
    try:
        async with asyncio.timeout(2):
            async with AsyncSession(bind=db.bind, expire_on_commit=False) as session:
                await session.execute(text("SELECT set_config('statement_timeout', '1500ms', true)"))
                if telemetry.outcome is not None:
                    await record_outcome(session, telemetry.outcome)
                await session.commit()
    except (SQLAlchemyError, TimeoutError):
        raise BusinessError(ErrorCode.CALL_TELEMETRY_UNAVAILABLE, "Logical call telemetry could not be committed") from None


async def observe_call(telemetry, invoke, persist, *, clock=time.monotonic):
    """Record one terminal result around the complete admission/retry boundary."""
    started = clock()
    try:
        result = await invoke()
    except BaseException as error:
        status = "rejected" if not telemetry.attempts_recorded else "cancelled" if isinstance(error, asyncio.CancelledError) else "failed"
        code = error.code.value if isinstance(error, BusinessError) else "UPSTREAM_TIMEOUT" if isinstance(error, TimeoutError) else None
        telemetry.finish(status=status, duration_ms=min(_MAX_DURATION_MS, max(0, round((clock() - started) * 1000))), error_code=code)
        await persist(telemetry)
        raise
    else:
        truncated = getattr(result, "output_truncated", False) is True
        failed = truncated or getattr(result, "status", None) == "failed"
        telemetry.finish(status="failed" if failed else "succeeded",
            duration_ms=min(_MAX_DURATION_MS, max(0, round((clock() - started) * 1000))),
            error_code="OUTPUT_TRUNCATED" if truncated else "BINDING_FAILED" if failed else None)
        await persist(telemetry)
        return result
