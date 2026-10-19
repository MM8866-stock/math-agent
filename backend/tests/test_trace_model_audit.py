"""模型调用与审计的 trace 捕获：构造期快照、flush 安全、重放幂等与显式值权威。"""

import uuid

import pytest
from sqlalchemy import select, text

from app.api.dependencies import Identity, UserRole
from app.models.audit_event import AuditEvent
from app.models.model_call_attempt import ModelCallAttempt
from app.models.model_call_outcome import ModelCallOutcome
from app.services.audit import _UnsetCorrelationId, append_audit_event
from app.services.settings.call_telemetry import (
    CallAttemptRecord,
    CallTelemetryContext,
    record_attempt,
)
from app.services.settings.usage_accounting import (
    ChatUsageContext,
    UsageCounts,
    record_chat_attempt,
)
from app.utils.errors import BusinessError, ErrorCode
from app.utils.tracing import get_trace_id, trace_context
from tests.conftest import USER_ID

TRACE_A = "a" * 32
TRACE_B = "b" * 32
identity = Identity(user_id=USER_ID, role=UserRole.admin)


_UNSET = object()


def _record(*, attempt_id=None, trace_id=_UNSET, status="succeeded"):
    """构造一条最少字段的调用记录。

    trace_id 不传时由 dataclass 默认工厂捕获上下文；传 None 表示「捕获时就没有 trace」。
    """

    extra = {} if trace_id is _UNSET else {"trace_id": trace_id}
    return CallAttemptRecord(
        logical_call_id=uuid.uuid4(),
        attempt_id=attempt_id or uuid.uuid4(),
        purpose="question_split",
        model="global:trace-model",
        operation="production_chat",
        status=status,
        duration_ms=12,
        token_usage=30,
        usage_estimated=False,
        **extra,
    )


def test_attempt_record_captures_context_at_construction():
    """需求：构造期捕获。记录在上下文里构造就带上该 trace。"""
    with trace_context(TRACE_A):
        record = _record()
    assert record.trace_id == TRACE_A

    # 显式值优先并被归一化（大写转小写）。
    with trace_context(TRACE_A):
        explicit = _record(trace_id=TRACE_B.upper())
    assert explicit.trace_id == TRACE_B

    # 非法显式值不写入，也不借用上下文。
    with trace_context(TRACE_A):
        bogus = _record(trace_id="not-a-trace")
    assert bogus.trace_id is None

    # 无上下文时保持 None，而不是随机生成。
    record_without = _record()
    assert record_without.trace_id is None


def test_telemetry_context_captures_trace_and_records_carry_it():
    """需求：telemetry 上下文在构造时定住 trace，重试记录共享同一值。"""
    with trace_context(TRACE_A):
        telemetry = CallTelemetryContext(
            logical_call_id=uuid.uuid4(),
            purpose="question_split",
            model="global:trace-model",
            operation="production_chat",
        )
    assert telemetry.trace_id == TRACE_A

    with trace_context(TRACE_B):
        first = telemetry.record(
            attempt_id=uuid.uuid4(), status="upstream_error", duration_ms=5,
            token_usage=None, usage_estimated=True,
        )
    assert first.trace_id == TRACE_A
    assert telemetry.attempts_recorded == 1


async def test_recorded_attempt_persists_construction_time_trace(db_session):
    """需求：flush 上下文安全。落库发生在别的上下文里，仍写构造时的 trace。"""
    attempt_id = uuid.uuid4()
    with trace_context(TRACE_A):
        record = _record(attempt_id=attempt_id)

    with trace_context(TRACE_B):
        stored = await record_attempt(db_session, record)
        assert stored.trace_id == TRACE_A
        await db_session.commit()

    row = await db_session.scalar(
        select(ModelCallAttempt).where(ModelCallAttempt.attempt_id == attempt_id)
    )
    assert row.trace_id == TRACE_A


async def test_attempt_without_captured_trace_stays_null(db_session):
    """需求：无 trace 的记录落库为 NULL，不借用之后的上下文。"""
    attempt_id = uuid.uuid4()
    record = _record(attempt_id=attempt_id)
    assert record.trace_id is None

    with trace_context(TRACE_B):
        await record_attempt(db_session, record)
        await db_session.commit()

    raw = await db_session.scalar(
        text("SELECT trace_id FROM model_call_attempts WHERE attempt_id = :id"),
        {"id": attempt_id},
    )
    assert raw is None


async def test_replay_ignores_observation_trace_difference(db_session):
    """需求：重放幂等。同一 attempt 在不同 trace 下重放不冲突，也不改已存值。"""
    attempt_id = uuid.uuid4()
    logical_call_id = uuid.uuid4()
    payload = dict(
        logical_call_id=logical_call_id,
        attempt_id=attempt_id,
        purpose="question_split",
        model="global:trace-model",
        operation="production_chat",
        status="succeeded",
        duration_ms=12,
        token_usage=30,
        usage_estimated=False,
    )
    with trace_context(TRACE_A):
        await record_attempt(db_session, CallAttemptRecord(**payload))
        await db_session.commit()

    with trace_context(TRACE_B):
        replayed = await record_attempt(db_session, CallAttemptRecord(**payload))
        await db_session.commit()
    assert replayed.trace_id == TRACE_A

    # 历史 NULL 行 + 带 trace 的重放同样不冲突，NULL 保持权威。
    historical = _record(attempt_id=uuid.uuid4(), trace_id=None)
    with trace_context(TRACE_A):
        await record_attempt(db_session, historical)
        await db_session.commit()
    with trace_context(TRACE_B):
        replay = CallAttemptRecord(
            logical_call_id=historical.logical_call_id,
            attempt_id=historical.attempt_id,
            purpose=historical.purpose,
            model=historical.model,
            operation=historical.operation,
            status=historical.status,
            duration_ms=historical.duration_ms,
            token_usage=historical.token_usage,
            usage_estimated=historical.usage_estimated,
        )
        stored = await record_attempt(db_session, replay)
        await db_session.commit()
    assert stored.trace_id is None


async def test_replay_with_different_business_metadata_conflicts(db_session):
    """trace 不参与比较，但业务字段不同仍必须报幂等冲突。"""
    attempt_id = uuid.uuid4()
    record = _record(attempt_id=attempt_id)
    await record_attempt(db_session, record)
    await db_session.commit()

    conflicting = CallAttemptRecord(
        logical_call_id=record.logical_call_id,
        attempt_id=attempt_id,
        purpose=record.purpose,
        model=record.model,
        operation=record.operation,
        status="failed",
        duration_ms=record.duration_ms,
        token_usage=record.token_usage,
        usage_estimated=record.usage_estimated,
        trace_id=TRACE_A,
    )
    with pytest.raises(BusinessError) as excinfo:
        await record_attempt(db_session, conflicting)
    assert excinfo.value.code is ErrorCode.IDEMPOTENCY_CONFLICT


def test_outcome_has_no_trace_column():
    """逻辑结果表不带 trace 列，避免与 attempt 观测语义混淆。"""
    from app.services.settings.call_telemetry import CallOutcomeRecord

    assert "trace_id" not in CallOutcomeRecord.__dataclass_fields__
    assert "trace_id" not in ModelCallOutcome.__table__.columns


def test_audit_event_direct_construction_snapshots_context():
    """需求：AuditEvent 构造期捕获，request_id 与 trace_id 同值。"""
    with trace_context(TRACE_A):
        event = AuditEvent(
            entity_type="question", entity_id=uuid.uuid4(), action="review.rejected"
        )
    assert event.trace_id == TRACE_A
    assert event.request_id == TRACE_A

    # 显式值（含 None 与历史 ID）保持权威。
    with trace_context(TRACE_A):
        explicit = AuditEvent(
            entity_type="question",
            entity_id=uuid.uuid4(),
            action="review.rejected",
            trace_id="legacy-request-1",
            request_id="legacy-request-1",
        )
    assert explicit.trace_id == "legacy-request-1"
    assert explicit.request_id == "legacy-request-1"

    with trace_context(TRACE_A):
        cleared = AuditEvent(
            entity_type="question",
            entity_id=uuid.uuid4(),
            action="review.rejected",
            trace_id=None,
            request_id=None,
        )
    assert cleared.trace_id is None
    assert cleared.request_id is None


async def test_audit_event_flush_is_context_safe(db_session):
    """需求：构造与 flush 分离安全。flush 发生在别的上下文，仍写构造时的 trace。"""
    question_id = uuid.uuid4()
    with trace_context(TRACE_A):
        event = AuditEvent(
            entity_type="question", entity_id=question_id, action="question.updated"
        )
    assert get_trace_id() is None

    with trace_context(TRACE_B):
        db_session.add(event)
        await db_session.flush()
    assert event.trace_id == TRACE_A

    stored = await db_session.scalar(
        select(AuditEvent).where(AuditEvent.id == event.id)
    )
    assert stored.trace_id == TRACE_A


async def test_append_audit_event_uses_ambient_trace_by_default(db_session):
    """append_audit_event 缺省取当前上下文；显式 legacy/None 必须保留。"""
    with trace_context(TRACE_A):
        defaulted = await append_audit_event(
            db_session,
            entity_type="question",
            entity_id=uuid.uuid4(),
            action="question.updated",
            actor=identity,
        )
    assert defaulted.trace_id == TRACE_A
    assert defaulted.request_id == TRACE_A

    with trace_context(TRACE_A):
        explicit = await append_audit_event(
            db_session,
            entity_type="question",
            entity_id=uuid.uuid4(),
            action="question.updated",
            actor=identity,
            request_id="legacy-1",
            trace_id="legacy-1",
        )
    assert explicit.trace_id == "legacy-1"

    with trace_context(TRACE_A):
        cleared = await append_audit_event(
            db_session,
            entity_type="question",
            entity_id=uuid.uuid4(),
            action="question.updated",
            actor=identity,
            request_id=None,
            trace_id=None,
        )
    assert cleared.trace_id is None
    assert cleared.request_id is None
    # 哨兵只用于区分「未传」，不能泄漏进数据行。
    assert _UnsetCorrelationId.UNSET not in (cleared.trace_id, cleared.request_id)


def test_chat_usage_context_captures_trace_at_construction():
    """生产对话用量上下文构造期捕获 trace，非法显式值归一为 None。"""
    with trace_context(TRACE_A):
        context = ChatUsageContext(purpose="question_split")
    assert context.trace_id == TRACE_A

    with trace_context(TRACE_A):
        explicit = ChatUsageContext(purpose="question_split", trace_id=TRACE_B.upper())
    assert explicit.trace_id == TRACE_B

    with trace_context(TRACE_A):
        bogus = ChatUsageContext(purpose="question_split", trace_id="zzz")
    assert bogus.trace_id is None


def test_chat_attempt_row_keeps_captured_trace(
    sync_session_factory, monkeypatch
):
    """用量写入是独立短事务：捕获值为 NULL 时落库必须保持 SQL NULL。"""
    from app.services.settings import usage_accounting

    monkeypatch.setattr(usage_accounting, "SyncSessionLocal", sync_session_factory)

    with trace_context(TRACE_A):
        context = ChatUsageContext(purpose="question_split")
    with trace_context(TRACE_B):
        record_chat_attempt(
            context,
            model="global:trace-model",
            status="succeeded",
            duration_ms=9,
            counts=UsageCounts(input=10, output=5, total=15),
        )
    with sync_session_factory() as session:
        row = session.scalar(
            select(ModelCallAttempt).where(
                ModelCallAttempt.logical_call_id == context.logical_call_id
            )
        )
        assert row.trace_id == TRACE_A

    # 构造时无上下文：即便写入时的上下文有 trace，也必须留 NULL。
    captured_absence = ChatUsageContext(purpose="question_split")
    assert captured_absence.trace_id is None
    with trace_context(TRACE_B):
        record_chat_attempt(
            captured_absence,
            model="global:trace-model",
            status="succeeded",
            duration_ms=9,
            counts=UsageCounts(input=1, output=1, total=2),
        )
    with sync_session_factory() as session:
        row = session.scalar(
            select(ModelCallAttempt).where(
                ModelCallAttempt.logical_call_id == captured_absence.logical_call_id
            )
        )
        assert row.trace_id is None
