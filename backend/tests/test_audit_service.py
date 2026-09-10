import hashlib
import io
import json
import uuid
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import select

import app.services.audit as audit_service
from app.api.dependencies import Identity, UserRole
from app.models.audit_event import AuditEvent
from app.services.audit import (
    append_audit_event,
    append_model_configuration_audit_event,
    build_changes,
)


class OversizedMapping(Mapping[str, object]):
    def __getitem__(self, key: str) -> object:
        raise AssertionError("oversized mapping must not be indexed")

    def __iter__(self) -> Iterator[str]:
        raise AssertionError("oversized mapping must not be iterated")

    def __len__(self) -> int:
        return 257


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
    "field",
    [
        "private_key",
        "serviceCredential",
        "credentials",
        "client_secret",
        "access_token",
        "refresh_token",
        "bearer",
    ],
)
def test_build_changes_redacts_extended_sensitive_fields(field: str) -> None:
    changes = build_changes({field: "old-plain-text"}, {field: "new-plain-text"})

    assert changes[field] == {"changed": True}
    assert "plain-text" not in json.dumps(changes)


def test_build_changes_does_not_redact_public_key() -> None:
    changes = build_changes({"public_key": "old-public"}, {"public_key": "new-public"})

    assert changes["public_key"] == {"old": "old-public", "new": "new-public"}


@pytest.mark.parametrize(
    "field",
    ["passwd", "dbPasswd", "passwd_hash", "passphrase", "keyPassphrase", "PASSPHRASE"],
)
def test_build_changes_redacts_password_aliases(field: str) -> None:
    changes = build_changes({field: "old-plain-text"}, {field: "new-plain-text"})

    assert changes[field] == {"changed": True}
    assert "plain-text" not in json.dumps(changes)


def test_build_changes_rejects_too_many_top_level_fields_before_processing() -> None:
    oversized = {f"field_{index}": object() for index in range(257)}

    with pytest.raises(ValueError, match="top-level fields"):
        build_changes(oversized, oversized)


def test_build_changes_rejects_custom_large_mapping_before_iteration() -> None:
    with pytest.raises(ValueError, match="top-level fields"):
        build_changes(OversizedMapping(), {})


def test_build_changes_rejects_oversized_field_names() -> None:
    field = "f" * 257

    with pytest.raises(ValueError, match="field name"):
        build_changes({field: "old"}, {field: "new"})


@pytest.mark.parametrize(
    "value",
    ["bad-surrogate-\ud800", "x" * 1001 + "\udfff"],
)
def test_build_changes_normalizes_invalid_unicode_to_value_error(value: str) -> None:
    with pytest.raises(ValueError, match="invalid Unicode"):
        build_changes({"text": "old"}, {"text": value})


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


@pytest.mark.parametrize("field", ["embedding", "vector", "answer_embedding", "stemVector"])
def test_build_changes_rejects_short_vectors_by_field_path(field: str) -> None:
    with pytest.raises(ValueError, match="vector data"):
        build_changes({field: [0.1, 0.2]}, {field: [0.2, 0.3]})


def test_build_changes_rejects_unchanged_and_nested_vectors() -> None:
    with pytest.raises(ValueError, match="vector data"):
        build_changes(
            {"metadata": {"answer_vector": [0.1, 0.2]}},
            {"metadata": {"answer_vector": [0.1, 0.2]}},
        )


@pytest.mark.parametrize(
    "field",
    [
        "embeddings",
        "vectors",
        "embedding_values",
        "vector_data",
        "answer_embeddings",
        "stem_vectors",
    ],
)
def test_build_changes_rejects_numeric_vector_payload_aliases(field: str) -> None:
    with pytest.raises(ValueError, match="vector data"):
        build_changes({}, {"evidence": {field: [0.1, 0.2]}})


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("embedding_version", "question-v1"),
        ("embedding_model", "Qwen3-Embedding-8B"),
        ("embedding_dimension", 1024),
        ("vector_text_version", "v2"),
        ("output_dtype", "float32"),
        ("embedding", "metadata-label"),
        ("vector_data", {"format": "float32"}),
    ],
)
def test_build_changes_allows_non_numeric_vector_metadata(field: str, value: object) -> None:
    changes = build_changes({}, {field: value})

    assert field in changes


def test_build_changes_allows_normal_numeric_lists() -> None:
    changes = build_changes(
        {"options": [1, 2], "coordinates": [10.5, 20.5]},
        {"options": [1, 3], "coordinates": [10.5, 21.5]},
    )

    assert changes["options"]["new"] == [1, 3]
    assert changes["coordinates"]["new"] == [10.5, 21.5]


def test_build_changes_rejects_cumulative_nested_payload_over_budget() -> None:
    oversized = {f"field_{index}": "x" * 1001 for index in range(70)}

    with pytest.raises(ValueError, match="payload budget"):
        build_changes({}, {"metadata": oversized})


@pytest.mark.asyncio
async def test_append_audit_event_writes_actor_action_context_and_flushes(
    db_session,
    monkeypatch,
) -> None:
    actor = Identity(user_id=uuid.uuid4(), role=UserRole.admin)
    entity_id = uuid.uuid4()
    import_job_id = uuid.uuid4()
    target_question_id = uuid.uuid4()

    commit_mock = AsyncMock()
    monkeypatch.setattr(db_session, "commit", commit_mock)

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
    commit_mock.assert_not_awaited()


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
async def test_model_configuration_audit_stays_in_the_caller_transaction(
    db_session,
    monkeypatch,
) -> None:
    commit_mock = AsyncMock()
    monkeypatch.setattr(db_session, "commit", commit_mock)

    event = await append_model_configuration_audit_event(
        db_session,
        entity_type="model_provider",
        entity_id=uuid.uuid4(),
        action="model_provider.updated",
        actor=None,
        changes={"enabled": {"old": True, "new": False}},
    )

    assert event.action == "model_provider.updated"
    commit_mock.assert_not_awaited()
    with pytest.raises(ValueError, match="entity type"):
        await append_model_configuration_audit_event(
            db_session,
            entity_type="paper",
            entity_id=uuid.uuid4(),
            action="paper.updated",
            actor=None,
        )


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


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("context", "message"),
    [
        ({"review_policy_version": "7"}, "review_policy_version"),
        ({"rule_version": "r" * 65}, "rule_version"),
        ({"embedding_model": "m" * 257}, "embedding_model"),
        ({"question_id": "not-a-uuid"}, "question_id"),
        ({"rule_version": {"nested": "value"}}, "rule_version"),
    ],
)
async def test_append_audit_event_rejects_invalid_context_schema(
    db_session,
    context: dict,
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        await append_audit_event(
            db_session,
            entity_type="paper",
            entity_id=uuid.uuid4(),
            action="paper.updated",
            actor=None,
            changes={},
            context=context,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("similarity", [float("nan"), float("inf"), -0.01, 1.01])
async def test_append_audit_event_rejects_invalid_similarity(
    db_session,
    similarity: float,
) -> None:
    with pytest.raises(ValueError, match="similarity"):
        await append_audit_event(
            db_session,
            entity_type="question_candidate",
            entity_id=uuid.uuid4(),
            action="candidate.compared",
            actor=None,
            changes={},
            evidence={"similarity": similarity},
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("argument", "value", "message"),
    [
        ("request_id", "r" * 129, "request_id"),
        ("trace_id", "t" * 129, "trace_id"),
        ("reason", "原因" * 2001, "reason"),
    ],
)
async def test_append_audit_event_rejects_oversized_text_columns(
    db_session,
    argument: str,
    value: str,
    message: str,
) -> None:
    with pytest.raises(ValueError, match=message):
        await append_audit_event(
            db_session,
            entity_type="paper",
            entity_id=uuid.uuid4(),
            action="paper.updated",
            actor=None,
            changes={},
            **{argument: value},
        )


@pytest.mark.asyncio
async def test_append_audit_event_accepts_text_column_boundaries(db_session) -> None:
    event = await append_audit_event(
        db_session,
        entity_type="paper",
        entity_id=uuid.uuid4(),
        action="paper.updated",
        actor=None,
        changes={},
        request_id="r" * 128,
        trace_id="t" * 128,
        reason="原" * 4000,
    )

    assert len(event.request_id) == 128
    assert len(event.trace_id) == 128
    assert len(event.reason) == 4000


@pytest.mark.asyncio
async def test_append_audit_event_rejects_combined_payload_over_budget(db_session) -> None:
    payload = {f"field_{index}": "x" * 1001 for index in range(20)}

    with pytest.raises(ValueError, match="payload budget"):
        await append_audit_event(
            db_session,
            entity_type="paper",
            entity_id=uuid.uuid4(),
            action="paper.updated",
            actor=None,
            changes=payload,
            summary=payload,
            evidence=payload,
            context={"rule_version": "v1"},
        )


def test_audit_service_exposes_no_update_or_delete_api() -> None:
    assert not hasattr(audit_service, "update_audit_event")
    assert not hasattr(audit_service, "delete_audit_event")
