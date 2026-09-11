"""A6：模型调用元数据只记录安全、不可变的 attempt 信息。"""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from datetime import datetime, timezone
from unittest.mock import AsyncMock

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.pool import NullPool

from app.api.dependencies import Identity, UserRole
from app.clients.embedding_constants import EMBEDDING_MODEL
from app.clients.provider_gateway import ProviderGateway
from app.models.audit_event import AuditEvent
from app.models.model_call_attempt import ModelCallAttempt
from app.models.model_call_outcome import ModelCallOutcome
from app.models.model_provider import ModelProvider
from app.models.model_provider_revision import ModelProviderRevision
from app.services.secrets import encrypt_secret
from app.services.settings.call_telemetry import (
    CallAttemptRecord,
    CallTelemetryContext,
    persist_attempt_records,
    record_attempt,
)
from app.services.settings.model_providers import test_model_provider as run_model_provider_test
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import TEST_DB_SYNC_URL


class Resolver:
    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        return ("93.184.216.34",)


def _record(**overrides: object) -> CallAttemptRecord:
    values: dict[str, object] = {
        "logical_call_id": uuid.uuid4(),
        "attempt_id": uuid.uuid4(),
        "purpose": "question_embedding",
        "binding_id": uuid.uuid4(),
        "revision_id": uuid.uuid4(),
        "model": EMBEDDING_MODEL,
        "operation": "embedding",
        "status": "succeeded",
        "duration_ms": 17,
        "token_usage": 31,
        "usage_estimated": False,
        "fallback_reason": None,
        "task_id": None,
    }
    values.update(overrides)
    return CallAttemptRecord(**values)  # type: ignore[arg-type]


def _context(*, logical_call_id: uuid.UUID | None = None) -> CallTelemetryContext:
    return CallTelemetryContext(
        logical_call_id=logical_call_id or uuid.uuid4(),
        purpose="question_embedding",
        binding_id=uuid.uuid4(),
        revision_id=uuid.uuid4(),
        model=EMBEDDING_MODEL,
        operation="embedding",
    )


@pytest.mark.asyncio
async def test_record_attempt_is_idempotent_and_never_commits(db_session, monkeypatch):
    record = _record()
    commit_mock = AsyncMock()
    monkeypatch.setattr(db_session, "commit", commit_mock)

    first = await record_attempt(db_session, record)
    second = await record_attempt(db_session, record)

    assert first.attempt_id == record.attempt_id
    assert second.attempt_id == record.attempt_id
    assert (
        await db_session.scalar(
            select(func.count())
            .select_from(ModelCallAttempt)
            .where(ModelCallAttempt.attempt_id == record.attempt_id)
        )
    ) == 1
    assert first.revision_id == record.revision_id
    assert first.token_usage == 31
    assert first.usage_estimated is False
    commit_mock.assert_not_awaited()


@pytest.mark.asyncio
async def test_record_attempt_rejects_conflicting_id_without_reflecting_metadata(db_session):
    record = _record()
    await record_attempt(db_session, record)

    with pytest.raises(BusinessError) as exc_info:
        await record_attempt(
            db_session,
            _record(
                logical_call_id=record.logical_call_id,
                attempt_id=record.attempt_id,
                model="different-model-canary",
            ),
        )

    assert exc_info.value.code is ErrorCode.IDEMPOTENCY_CONFLICT
    assert "different-model-canary" not in exc_info.value.message


@pytest.mark.asyncio
async def test_logical_outcome_is_idempotent_and_refuses_conflicting_completion(db_session):
    from dataclasses import replace
    from app.services.settings.call_telemetry import CallOutcomeRecord, record_outcome

    record = CallOutcomeRecord(logical_call_id=uuid.uuid4(), purpose="llm_analyzer", model="fixture", operation="production_split", status="succeeded", duration_ms=10)
    await record_outcome(db_session, record)
    await record_outcome(db_session, record)
    assert await db_session.scalar(select(func.count()).select_from(ModelCallOutcome).where(ModelCallOutcome.logical_call_id == record.logical_call_id)) == 1
    with pytest.raises(BusinessError) as conflict:
        await record_outcome(db_session, replace(record, status="failed"))
    assert conflict.value.code is ErrorCode.IDEMPOTENCY_CONFLICT


@pytest.mark.asyncio
async def test_outcome_commit_failure_is_safe_and_never_reported_as_success(db_session, monkeypatch):
    from sqlalchemy.exc import SQLAlchemyError
    from sqlalchemy.ext.asyncio import AsyncSession
    from app.services.settings.call_telemetry import persist_finished_call

    context = _context()
    context.finish(status="succeeded", duration_ms=5)

    async def fail_commit(_self):
        raise SQLAlchemyError("database-password-canary")

    monkeypatch.setattr(AsyncSession, "commit", fail_commit)
    with pytest.raises(BusinessError) as failed:
        await persist_finished_call(db_session, context)
    assert failed.value.code is ErrorCode.CALL_TELEMETRY_UNAVAILABLE
    assert "password-canary" not in str(failed.value)


def test_call_attempt_record_has_no_body_or_response_parameters():
    base = _record().__dict__.copy()
    canary = "prompt-and-key-canary"

    for forbidden in ("payload", "request_body", "response", "usage_json"):
        with pytest.raises(TypeError) as exc_info:
            CallAttemptRecord(**base, **{forbidden: canary})
        assert canary not in str(exc_info.value)


@pytest.mark.asyncio
async def test_gateway_collects_safe_success_metadata_and_usage():
    canary = "request-body-canary"
    telemetry = _context()
    attempt_id = uuid.uuid4()
    gateway = ProviderGateway(
        resolver=Resolver(),
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(
                200,
                json={
                    "usage": {"total_tokens": 19, "prompt_tokens": 11},
                    "data": {"untrusted_echo": canary},
                },
            )
        ),
    )

    response = await gateway.request(
        "https://api.example.test/v1",
        "embedding",
        {"model": EMBEDDING_MODEL, "input": canary},
        "sk-provider-secret-canary",
        time.monotonic() + 1,
        telemetry=telemetry,
        telemetry_attempt_id=attempt_id,
    )

    assert response.status_code == 200
    assert len(telemetry.records) == 1
    stored = telemetry.records[0]
    assert stored.attempt_id == attempt_id
    assert stored.status == "succeeded"
    assert stored.token_usage == 19
    assert stored.usage_estimated is False
    serialized = json.dumps(stored.__dict__, default=str, sort_keys=True)
    assert canary not in serialized
    assert "sk-provider-secret-canary" not in serialized
    assert "usage_json" not in serialized


@pytest.mark.asyncio
async def test_gateway_classifies_rejection_and_timeout_without_canary():
    canary = "upstream-response-canary"
    gateway_rejected_telemetry = _context()
    gateway_rejected = ProviderGateway(
        resolver=Resolver(),
        transport=httpx.MockTransport(lambda _request: pytest.fail("must not dispatch")),
    )
    with pytest.raises(BusinessError) as rejection:
        await gateway_rejected.request(
            "https://api.example.test/v1",
            "embedding",
            {"model": EMBEDDING_MODEL, "input": canary},
            "sk-provider-secret-canary",
            time.monotonic() + 1,
            api_path="/../admin",
            telemetry=gateway_rejected_telemetry,
            telemetry_attempt_id=uuid.uuid4(),
        )
    assert rejection.value.code is ErrorCode.VALIDATION_ERROR
    assert gateway_rejected_telemetry.records[0].status == "gateway_rejected"
    assert canary not in str(rejection.value)

    upstream_telemetry = _context()
    upstream_rejected = ProviderGateway(
        resolver=Resolver(),
        transport=httpx.MockTransport(
            lambda _request: httpx.Response(401, json={"error": canary})
        ),
    )

    rejected_probe = await upstream_rejected.probe(
        api_url="https://api.example.test/v1",
        api_key="sk-provider-secret-canary",
        telemetry=upstream_telemetry,
        telemetry_attempt_id=uuid.uuid4(),
    )

    assert rejected_probe.status == "failed"
    assert rejected_probe.failure_reason == "http_401"
    assert upstream_telemetry.records[0].status == "upstream_http_4xx"
    assert canary not in json.dumps(upstream_telemetry.records[0].__dict__, default=str)

    async def slow_handler(_request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(0.05)
        return httpx.Response(200, json={"data": []})

    timeout_telemetry = _context()
    timed_out = ProviderGateway(
        resolver=Resolver(),
        transport=httpx.MockTransport(slow_handler),
        total_timeout=0.01,
    )
    timeout_probe = await timed_out.probe(
        api_url="https://api.example.test/v1",
        api_key="sk-provider-secret-canary",
        telemetry=timeout_telemetry,
        telemetry_attempt_id=uuid.uuid4(),
    )

    assert timeout_probe.status == "failed"
    assert timeout_probe.failure_reason == "timeout"
    assert timeout_telemetry.records[0].status == "upstream_timeout"


@pytest.mark.asyncio
async def test_logical_call_and_attempt_counts_are_distinct(db_session):
    logical_call_id = uuid.uuid4()
    telemetry = _context(logical_call_id=logical_call_id)
    telemetry.record(
        attempt_id=uuid.uuid4(),
        status="upstream_network_error",
        duration_ms=4,
        token_usage=None,
        usage_estimated=True,
    )
    telemetry.record(
        attempt_id=uuid.uuid4(),
        status="succeeded",
        duration_ms=8,
        token_usage=23,
        usage_estimated=False,
    )

    await persist_attempt_records(db_session, telemetry)

    attempts = await db_session.scalar(
        select(func.count())
        .select_from(ModelCallAttempt)
        .where(ModelCallAttempt.logical_call_id == logical_call_id)
    )
    logical_calls = await db_session.scalar(
        select(func.count(func.distinct(ModelCallAttempt.logical_call_id))).where(
            ModelCallAttempt.logical_call_id == logical_call_id
        )
    )
    assert (logical_calls, attempts, telemetry.records) == (1, 2, ())


async def _seed_provider_for_service_test(db_session, *, encryption_key: str) -> ModelProvider:
    provider = ModelProvider(
        display_name=f"telemetry-provider-{uuid.uuid4()}",
        provider_type="siliconflow",
        api_base_url="https://api.example.test/v1",
        api_key_ciphertext=encrypt_secret(
            "sk-service-secret-canary",
            encryption_key=encryption_key,
        ),
        api_key_mask="****nary",
        is_enabled=True,
        created_by=uuid.uuid4(),
        updated_by=uuid.uuid4(),
    )
    db_session.add(provider)
    await db_session.flush()
    db_session.add(
        ModelProviderRevision(
            provider_id=provider.id,
            provider_version=provider.version,
            provider_type=provider.provider_type,
            api_base_url=provider.api_base_url,
            api_key_ciphertext=provider.api_key_ciphertext,
            api_key_mask=provider.api_key_mask,
            created_by=provider.updated_by,
        )
    )
    await db_session.commit()
    return provider


@pytest.mark.asyncio
async def test_provider_config_audit_and_telemetry_share_the_config_transaction(
    db_session,
    monkeypatch,
):
    from app.config import settings

    encryption_key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", encryption_key)
    provider = await _seed_provider_for_service_test(
        db_session,
        encryption_key=encryption_key,
    )
    provider_id = provider.id

    class Gateway:
        async def probe(self, *, telemetry, telemetry_attempt_id, **_kwargs):
            telemetry.record(
                attempt_id=telemetry_attempt_id,
                status="succeeded",
                duration_ms=1,
                token_usage=7,
                usage_estimated=False,
            )
            return type("Probe", (), {
                "status": "success",
                "latency_ms": 1,
                "tested_at": datetime.now(timezone.utc),
                "failure_reason": None,
            })()

    result = await run_model_provider_test(
        db_session,
        provider_id=provider_id,
        expected_version=provider.version,
        actor=Identity(user_id=uuid.uuid4(), role=UserRole.admin),
        gateway=Gateway(),
    )

    assert result.status == "success"
    outcome = await db_session.scalar(select(ModelCallOutcome).where(ModelCallOutcome.operation == "provider_test"))
    assert outcome is not None and outcome.status == "succeeded"
    assert db_session.in_transaction()
    assert await db_session.scalar(
        select(ModelCallAttempt).where(ModelCallAttempt.revision_id.is_not(None))
    ) is not None
    assert await db_session.scalar(
        select(AuditEvent).where(AuditEvent.action == "model_provider.connection_tested")
    ) is not None
    await db_session.rollback()

    async with db_session.bind.connect() as connection:
        remaining_attempts = await connection.scalar(
            select(func.count()).select_from(ModelCallAttempt)
        )
        provider_status = await connection.scalar(
            select(ModelProvider.connection_status).where(ModelProvider.id == provider_id)
        )
    assert remaining_attempts == 0
    assert provider_status is None


@pytest.mark.asyncio
async def test_telemetry_failure_rolls_back_provider_config_change(db_session, monkeypatch):
    from app.config import settings
    from app.services.settings import model_providers

    encryption_key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", encryption_key)
    provider = await _seed_provider_for_service_test(
        db_session,
        encryption_key=encryption_key,
    )
    provider_id = provider.id

    class Gateway:
        async def probe(self, *, telemetry, telemetry_attempt_id, **_kwargs):
            telemetry.record(
                attempt_id=telemetry_attempt_id,
                status="succeeded",
                duration_ms=1,
                token_usage=7,
                usage_estimated=False,
            )
            return type("Probe", (), {
                "status": "success",
                "latency_ms": 1,
                "tested_at": datetime.now(timezone.utc),
                "failure_reason": None,
            })()

    async def unavailable(*_args, **_kwargs) -> None:
        raise BusinessError(
            ErrorCode.CALL_TELEMETRY_UNAVAILABLE,
            "Model call telemetry dependency is unavailable",
        )

    monkeypatch.setattr(model_providers, "persist_attempt_records", unavailable)
    with pytest.raises(BusinessError) as exc_info:
        await run_model_provider_test(
            db_session,
            provider_id=provider_id,
            expected_version=provider.version,
            actor=Identity(user_id=uuid.uuid4(), role=UserRole.admin),
            gateway=Gateway(),
        )

    assert exc_info.value.code is ErrorCode.CALL_TELEMETRY_UNAVAILABLE
    assert "sk-service-secret-canary" not in exc_info.value.message
    await db_session.rollback()
    async with db_session.bind.connect() as connection:
        provider_status = await connection.scalar(
            select(ModelProvider.connection_status).where(ModelProvider.id == provider_id)
        )
        attempt_count = await connection.scalar(
            select(func.count()).select_from(ModelCallAttempt)
        )
    assert provider_status is None
    assert attempt_count == 0


def test_append_only_guards_require_a_controlled_maintenance_role(clean_business_tables):
    """迁移只定义围栏；隔离测试内验证角色权限，不改开发操作者。"""

    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    audit_id = uuid.uuid4()
    attempt_id = uuid.uuid4()
    application_role_created = False
    maintenance_role_created = False
    try:
        with engine.begin() as connection:
            connection.execute(
                text(
                    "INSERT INTO audit_events (id, entity_type, entity_id, action) "
                    "VALUES (:id, 'model_provider', :entity_id, 'model_provider.created')"
                ),
                {"id": audit_id, "entity_id": uuid.uuid4()},
            )
            connection.execute(
                text(
                    "INSERT INTO model_call_attempts ("
                    "attempt_id, logical_call_id, purpose, model, operation, status, "
                    "duration_ms, usage_estimated) VALUES ("
                    ":attempt_id, :logical_call_id, 'question_embedding', :model, "
                    "'embedding', 'succeeded', 1, TRUE)"
                ),
                {
                    "attempt_id": attempt_id,
                    "logical_call_id": uuid.uuid4(),
                    "model": EMBEDDING_MODEL,
                },
            )

        with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
            assert connection.scalar(
                text("SELECT to_regrole('math_agent_audit_application_test') IS NULL")
            )
            assert connection.scalar(
                text("SELECT to_regrole('math_agent_audit_maintenance') IS NULL")
            )
            connection.execute(text("CREATE ROLE math_agent_audit_application_test NOLOGIN"))
            application_role_created = True
            connection.execute(text("GRANT math_agent_audit_application_test TO CURRENT_USER"))
            connection.execute(text("GRANT USAGE ON SCHEMA public TO math_agent_audit_application_test"))
            connection.execute(
                text(
                    "GRANT SELECT, UPDATE, DELETE ON audit_events, model_call_attempts "
                    "TO math_agent_audit_application_test"
                )
            )
            connection.execute(text("CREATE ROLE math_agent_audit_maintenance NOLOGIN"))
            maintenance_role_created = True
            connection.execute(text("GRANT math_agent_audit_maintenance TO CURRENT_USER"))
            connection.execute(text("GRANT USAGE ON SCHEMA public TO math_agent_audit_maintenance"))
            connection.execute(
                text(
                    "GRANT SELECT, UPDATE, DELETE ON audit_events, model_call_attempts "
                    "TO math_agent_audit_maintenance"
                )
            )

        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                connection.execute(text("SET LOCAL ROLE math_agent_audit_application_test"))
                with pytest.raises(DBAPIError, match="append-only"):
                    connection.execute(
                        text("UPDATE audit_events SET action = 'model_provider.updated' WHERE id = :id"),
                        {"id": audit_id},
                    )
            finally:
                transaction.rollback()

        with engine.connect() as connection:
            transaction = connection.begin()
            try:
                connection.execute(text("SET LOCAL ROLE math_agent_audit_application_test"))
                with pytest.raises(DBAPIError, match="append-only"):
                    connection.execute(
                        text("DELETE FROM model_call_attempts WHERE attempt_id = :attempt_id"),
                        {"attempt_id": attempt_id},
                    )
            finally:
                transaction.rollback()

        with engine.begin() as connection:
            connection.execute(text("SET LOCAL ROLE math_agent_audit_maintenance"))
            connection.execute(
                text("UPDATE audit_events SET action = 'model_provider.maintained' WHERE id = :id"),
                {"id": audit_id},
            )
            connection.execute(
                text("DELETE FROM model_call_attempts WHERE attempt_id = :attempt_id"),
                {"attempt_id": attempt_id},
            )
    finally:
        if maintenance_role_created:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
                connection.execute(
                    text(
                        "REVOKE SELECT, UPDATE, DELETE ON audit_events, model_call_attempts "
                        "FROM math_agent_audit_maintenance"
                    )
                )
                connection.execute(text("REVOKE USAGE ON SCHEMA public FROM math_agent_audit_maintenance"))
                connection.execute(text("REVOKE math_agent_audit_maintenance FROM CURRENT_USER"))
                connection.execute(text("DROP ROLE math_agent_audit_maintenance"))
        if application_role_created:
            with engine.connect().execution_options(isolation_level="AUTOCOMMIT") as connection:
                connection.execute(
                    text(
                        "REVOKE SELECT, UPDATE, DELETE ON audit_events, model_call_attempts "
                        "FROM math_agent_audit_application_test"
                    )
                )
                connection.execute(
                    text("REVOKE USAGE ON SCHEMA public FROM math_agent_audit_application_test")
                )
                connection.execute(text("REVOKE math_agent_audit_application_test FROM CURRENT_USER"))
                connection.execute(text("DROP ROLE math_agent_audit_application_test"))
        engine.dispose()


def test_model_call_attempt_schema_has_no_body_or_legacy_foreign_keys(clean_business_tables):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        with engine.connect() as connection:
            columns = set(
                connection.scalars(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = 'public' AND table_name = :table_name"
                    ),
                    {"table_name": "model_call_attempts"},
                )
            )
            foreign_keys = connection.scalars(
                text(
                    "SELECT conname FROM pg_constraint "
                    "WHERE conrelid = 'model_call_attempts'::regclass AND contype = 'f'"
                )
            ).all()
    finally:
        engine.dispose()

    assert {
        "logical_call_id",
        "attempt_id",
        "purpose",
        "binding_id",
        "revision_id",
        "model",
        "operation",
        "status",
        "duration_ms",
        "token_usage",
        "usage_estimated",
        "fallback_reason",
        "task_id",
    } <= columns
    assert not {"file_id", "payload", "request_body", "response", "usage_json"} & columns
    assert foreign_keys == []
