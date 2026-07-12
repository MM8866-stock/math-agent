import hashlib
import io
import json
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select

import app.services.audit as audit_service
from app.api.dependencies import Identity, UserRole
from app.models.audit_event import AuditEvent
from app.services.audit import append_audit_event, build_changes


def test_build_changes_keeps_only_changed_fields() -> None:
    changes = build_changes(
        {"title": "旧标题", "status": "draft", "count": 1},
        {"title": "新标题", "status": "draft", "count": 2},
    )

    assert changes == {
        "title": {"old": "旧标题", "new": "新标题"},
        "count": {"old": 1, "new": 2},
    }


def test_build_changes_summarizes_long_text_with_hash() -> None:
    old_text = "旧" * 1001
    new_text = "新" * 5000

    changes = build_changes({"stem": old_text}, {"stem": new_text})

    assert changes["stem"]["old"] == {
        "preview": old_text[:1000],
        "sha256": hashlib.sha256(old_text.encode()).hexdigest(),
        "length": len(old_text),
    }
    assert changes["stem"]["new"] == {
        "preview": new_text[:1000],
        "sha256": hashlib.sha256(new_text.encode()).hexdigest(),
        "length": len(new_text),
    }


def test_build_changes_serializes_nested_json_uuid_and_datetime_stably() -> None:
    entity_id = uuid.UUID("11111111-1111-1111-1111-111111111111")
    happened_at = datetime(2026, 7, 12, 10, 30, tzinfo=UTC)

    changes = build_changes(
        {"metadata": None},
        {
            "metadata": {
                "target_id": entity_id,
                "happened_at": happened_at,
                "comparison": {"type_equal": True, "option_count": 4},
            }
        },
    )

    assert changes["metadata"]["new"] == {
        "comparison": {"option_count": 4, "type_equal": True},
        "happened_at": "2026-07-12T10:30:00+00:00",
        "target_id": str(entity_id),
    }
    assert json.dumps(changes, ensure_ascii=False, sort_keys=True)


@pytest.mark.parametrize(
    "field",
    ["api_key", "access_token", "clientSecret", "db_password", "Authorization"],
)
def test_build_changes_never_serializes_sensitive_values(field: str) -> None:
    changes = build_changes({field: "old-sensitive-value"}, {field: "new-sensitive-value"})

    assert changes[field] == {"changed": True}
    serialized = json.dumps(changes)
    assert "old-sensitive-value" not in serialized
    assert "new-sensitive-value" not in serialized


@pytest.mark.parametrize(
    ("old_value", "new_value"),
    [
        (b"old", b"new"),
        ([0.0] * 1024, [1.0] * 1024),
    ],
)
def test_build_changes_rejects_binary_and_embedding_payloads(
    old_value: object,
    new_value: object,
) -> None:
    with pytest.raises(ValueError, match="audit payload"):
        build_changes({"content": old_value}, {"content": new_value})


@pytest.mark.asyncio
async def test_append_audit_event_writes_actor_action_context_and_flushes(
    db_session,
) -> None:
    actor = Identity(user_id=uuid.uuid4(), role=UserRole.admin)
    entity_id = uuid.uuid4()
    import_job_id = uuid.uuid4()
    target_question_id = uuid.uuid4()

    event = await append_audit_event(
        db_session,
        entity_type="question_candidate",
        entity_id=entity_id,
        action="candidate.duplicate_detected",
        actor=actor,
        changes={"status": {"old": "pending", "new": "review_required"}},
        summary={"question_no": "12", "title": "最小身份摘要"},
        context={
            "import_job_id": import_job_id,
            "rule_version": "duplicate-v3",
            "embedding_model": "Qwen3-Embedding-8B",
            "embedding_version": "question-v1",
            "review_policy_version": 7,
        },
        request_id="req-123",
        trace_id="trace-456",
        reason="相似度达到自动判重阈值",
        evidence={
            "similarity": 0.9912,
            "target_question_id": target_question_id,
            "comparison": {"type_equal": True, "options_equal": True},
        },
    )

    assert event.id is not None
    assert event.actor_user_id == actor.user_id
    assert event.actor_role == "admin"
    assert event.entity_id == entity_id
    assert event.action == "candidate.duplicate_detected"
    assert event.identity_summary == {"question_no": "12", "title": "最小身份摘要"}
    assert event.import_job_id == import_job_id
    assert event.rule_version == "duplicate-v3"
    assert event.evidence["target_question_id"] == str(target_question_id)
    assert event.request_id == "req-123"
    assert event.trace_id == "trace-456"
    assert event not in db_session.new
    assert await db_session.scalar(select(AuditEvent).where(AuditEvent.id == event.id)) is event


@pytest.mark.asyncio
async def test_append_audit_event_allows_missing_business_entity_for_system_actor(
    db_session,
) -> None:
    missing_entity_id = uuid.uuid4()

    event = await append_audit_event(
        db_session,
        entity_type="deleted_business_entity",
        entity_id=missing_entity_id,
        action="entity.deleted",
        actor=None,
        changes={},
    )

    assert event.entity_id == missing_entity_id
    assert event.actor_user_id is None
    assert event.actor_role == "system"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("argument", "payload"),
    [
        ("summary", {"source": io.BytesIO(b"file")}),
        ("context", {"raw_payload": b"binary"}),
        ("evidence", {"embedding": [0.0] * 1024}),
    ],
)
async def test_append_audit_event_rejects_unsafe_payloads(
    db_session,
    argument: str,
    payload: dict,
) -> None:
    kwargs = {argument: payload}

    with pytest.raises(ValueError, match="audit payload"):
        await append_audit_event(
            db_session,
            entity_type="paper",
            entity_id=uuid.uuid4(),
            action="paper.updated",
            actor=None,
            changes={},
            **kwargs,
        )


def test_audit_service_exposes_no_update_or_delete_api() -> None:
    assert not hasattr(audit_service, "update_audit_event")
    assert not hasattr(audit_service, "delete_audit_event")
