"""模型调用与审计的 trace 捕获：构造期快照、flush 安全、重放幂等与显式值权威。"""

import uuid

from sqlalchemy import select

from app.api.dependencies import Identity, UserRole
from app.models.audit_event import AuditEvent
from app.services.audit import _UnsetCorrelationId, append_audit_event
from app.utils.tracing import get_trace_id, trace_context
from tests.conftest import USER_ID

TRACE_A = "a" * 32
TRACE_B = "b" * 32
identity = Identity(user_id=USER_ID, role=UserRole.admin)


_UNSET = object()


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
