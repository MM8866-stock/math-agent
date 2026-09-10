"""B3：真实数据库上的沙盒纯度、诊断预算和来源验证回归。"""

from __future__ import annotations

import asyncio
import json
import os
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import func, select

from app.api.dependencies import Identity, UserRole
from app.clients.provider_gateway import BoundedResponse, ProviderHttpStatusError
from app.config import settings
from app.models import (
    AuditEvent,
    DiagnosticBudgetAttempt,
    File,
    ImportBatch,
    ImportJob,
    ModelBinding,
    ModelBindingReference,
    ModelBindingStatus,
    ModelCallAttempt,
    ModelProvider,
    ModelProviderRevision,
    ModelPurposeControl,
    Paper,
    Question,
    QuestionCandidate,
    QuestionEmbedding,
)
from app.schemas.model_hub import (
    LlmAnalyzerDraftCreate,
    LlmAuditorDraftCreate,
    LlmPlaygroundRequest,
)
from app.services.secrets import encrypt_secret
from app.services.settings.diagnostic_limits import DiagnosticLimiter, DiagnosticPermit
from app.services.settings.llm_bindings import (
    create_llm_binding_draft,
    load_llm_playground_execution_target,
    select_llm_playground_snapshot,
)
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import TestSessionLocal
import app.services.settings.playground as playground


pytestmark = pytest.mark.usefixtures("clean_business_tables")
ADMIN = Identity(
    user_id=uuid.UUID("00000000-0000-0000-0000-000000000031"), role=UserRole.admin
)
BODY_CANARY = "untrusted-split-body-canary"
KEY_CANARY = "sk-llm-playground-secret-canary"


def _document(end=3):
    return {
        "schema_version": "production-split-v1",
        "questions": [
            {
                "id": "q1",
                "question_no": "1",
                "stem_range": {
                    "start_unit_id": "u000001",
                    "start_offset": 0,
                    "end_unit_id": "u000001",
                    "end_offset": end,
                },
                "answer_range": None,
                "solution_range": None,
                "shared_context_ids": [],
                "complete": True,
            }
        ],
        "shared_contexts": [],
        "excluded_ranges": [],
        "unmatched_answer_ranges": [],
    }


class Limiter:
    """Only Redis is replaced; reservation and settlement use real PostgreSQL."""

    def __init__(self):
        self.acquired = 0
        self.released = 0
        self.before_acquire = None

    def acquire(self, *, actor_id, client_ip, deadline):
        self.acquired += 1
        if self.before_acquire:
            self.before_acquire()
        return DiagnosticPermit(
            owner_token=uuid.uuid4(), deadline=deadline, lease_until=deadline
        )

    def refresh(self, permit):
        return True

    def release(self, permit):
        self.released += 1
        return True


class Gateway:
    def __init__(self, output=None, *, finish_reason="stop", usage=17, error=None):
        self.output = json.dumps(_document()) if output is None else output
        self.finish_reason = finish_reason
        self.usage = usage
        self.error = error
        self.calls = []
        self.before_send = None

    async def request(
        self,
        target,
        operation,
        payload,
        credential,
        deadline,
        *,
        telemetry,
        telemetry_attempt_id,
        response_validator,
    ):
        assert operation == "chat"
        assert credential == KEY_CANARY
        assert 0 < deadline - time.monotonic() <= 30
        if self.before_send:
            await self.before_send()
        self.calls.append(payload)
        if self.error:
            telemetry.record(
                attempt_id=telemetry_attempt_id,
                status="upstream_http_4xx",
                duration_ms=1,
                token_usage=None,
                usage_estimated=True,
            )
            raise self.error
        body = {
            "choices": [
                {
                    "message": {"content": self.output},
                    "finish_reason": self.finish_reason,
                }
            ],
            "usage": {} if self.usage is None else {"total_tokens": self.usage},
        }
        valid = response_validator(body)
        telemetry.record(
            attempt_id=telemetry_attempt_id,
            status="succeeded" if valid else "upstream_invalid_response",
            duration_ms=1,
            token_usage=self.usage,
            usage_estimated=self.usage is None,
        )
        return BoundedResponse(200, body, len(json.dumps(body).encode()))


async def _seed(db, monkeypatch, *, purpose="llm_analyzer", fallback=False):
    monkeypatch.setattr(
        settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode()
    )
    provider = ModelProvider(
        display_name="B3 provider",
        provider_type="openai_compatible",
        api_base_url="https://b3.example.test/v1",
        api_key_ciphertext=encrypt_secret(KEY_CANARY),
        api_key_mask="****nary",
        is_enabled=True,
        created_by=ADMIN.user_id,
        updated_by=ADMIN.user_id,
    )
    db.add(provider)
    await db.flush()
    db.add(
        ModelProviderRevision(
            provider_id=provider.id,
            provider_version=provider.version,
            provider_type=provider.provider_type,
            api_base_url=provider.api_base_url,
            api_key_ciphertext=provider.api_key_ciphertext,
            api_key_mask=provider.api_key_mask,
            created_by=ADMIN.user_id,
        )
    )
    await db.flush()
    values = {"provider_id": provider.id, "model_name": "primary-model"}
    if fallback:
        values.update(
            fallback={"provider_id": provider.id, "model_name": "backup-model"},
            fallback_data_transfer_authorized=True,
        )
    model = (
        LlmAnalyzerDraftCreate if purpose == "llm_analyzer" else LlmAuditorDraftCreate
    )
    draft = await create_llm_binding_draft(
        db, purpose=purpose, body=model.model_validate(values), actor=ADMIN
    )
    await db.commit()
    return draft


def _service(**kwargs):
    assert hasattr(playground, "LlmPlaygroundService"), "B3 service is not implemented"
    return playground.LlmPlaygroundService(session_factory=TestSessionLocal, **kwargs)


async def _evaluate(
    db, binding_id, *, gateway=None, content="1.A", limiter=None, service=None
):
    return await (service or _service()).evaluate_split(
        db,
        body=LlmPlaygroundRequest(binding_id=binding_id, content=content),
        actor=ADMIN,
        gateway=gateway or Gateway(),
        diagnostic_limiter=limiter or Limiter(),
        client_ip="203.0.113.8",
    )


async def _business_counts(db):
    models = (
        Question,
        QuestionCandidate,
        QuestionEmbedding,
        Paper,
        File,
        ImportJob,
        ImportBatch,
        ModelBindingReference,
        AuditEvent,
    )
    return tuple(
        [await db.scalar(select(func.count()).select_from(model)) for model in models]
    )


@pytest.mark.asyncio
async def test_draft_trial_reconstructs_source_without_business_writes_or_activation(
    db_session, monkeypatch, caplog
):
    draft = await _seed(db_session, monkeypatch, fallback=True)
    before = await _business_counts(db_session)
    await db_session.rollback()
    content = "1." + BODY_CANARY
    gateway = Gateway(json.dumps(_document(len(content))))
    limiter = Limiter()

    result = await _evaluate(
        db_session, draft.id, content=content, gateway=gateway, limiter=limiter
    )

    assert result.json_valid and result.schema_valid and result.evaluation_only
    assert (result.binding_id, result.revision_id, result.config_version) == (
        draft.id,
        draft.provider_revision_id,
        draft.config_version,
    )
    assert result.prompt_version == "model-hub-split-v1"
    assert result.output_schema_version == "production-split-v1"
    question = result.parsed_json["questions"][0]
    assert question["stem"] == BODY_CANARY
    assert question["source_page_ids"] == question["source_block_ids"] == []
    assert result.parsed_json["source_unit_version"] == "source-unit-v1"
    assert result.tokens_used == 17
    assert 0 <= result.duration_ms < 30_000
    assert len(gateway.calls) == 1
    sent = gateway.calls[0]
    assert sent["model"] == "primary-model" and sent["max_tokens"] == 2048
    assert "tools" not in sent and "tool_choice" not in sent
    assert sent["messages"][0]["role"] == "system"
    assert BODY_CANARY not in sent["messages"][0]["content"]
    assert BODY_CANARY in sent["messages"][-1]["content"]
    assert "start_unit_id" in json.dumps(sent["messages"])
    assert limiter.acquired == limiter.released == 1
    assert await _business_counts(db_session) == before
    binding = await db_session.get(ModelBinding, draft.id, populate_existing=True)
    assert binding.status == ModelBindingStatus.draft
    attempts = (await db_session.scalars(select(DiagnosticBudgetAttempt))).all()
    assert len(attempts) == 1 and attempts[0].state == "settled"
    assert attempts[0].charged_units == 17
    records = (await db_session.scalars(select(ModelCallAttempt))).all()
    assert len(records) == 1 and records[0].revision_id == draft.provider_revision_id
    for canary in (BODY_CANARY, KEY_CANARY):
        assert canary not in caplog.text
        assert canary not in str([record.__dict__ for record in [*attempts, *records]])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "output,json_valid",
    [
        ('{"questions":[]}', True),
        ("not-json", False),
        ('{"questions":NaN}', False),
        ("{} trailing", False),
    ],
)
async def test_schema_validity_is_not_json_validity(
    db_session, monkeypatch, output, json_valid
):
    draft = await _seed(db_session, monkeypatch)
    gateway = Gateway(output)
    result = await _evaluate(db_session, draft.id, gateway=gateway)
    assert result.json_valid is json_valid
    assert result.schema_valid is False
    assert result.parsed_json is None
    assert result.error_code == "SPLIT_SCHEMA_INVALID"
    assert len(gateway.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault,code",
    [
        ("empty", "SPLIT_SCHEMA_INVALID"),
        ("invented_body", "SPLIT_SCHEMA_INVALID"),
        ("offset_bool", "SPLIT_SCHEMA_INVALID"),
        ("unknown_unit", "SPLIT_SOURCE_INVALID"),
        ("gap", "SPLIT_COVERAGE_GAP"),
        ("overlap", "SPLIT_SOURCE_INVALID"),
        ("orphan_shared", "SPLIT_SOURCE_INVALID"),
        ("incomplete", "SPLIT_BOUNDARY_INCOMPLETE"),
    ],
)
async def test_invalid_source_is_not_repaired_retried_or_persisted(
    db_session, monkeypatch, fault, code
):
    draft = await _seed(db_session, monkeypatch, fallback=True)
    document = _document()
    question = document["questions"][0]
    if fault == "empty":
        document["questions"] = []
    elif fault == "invented_body":
        question["stem"] = BODY_CANARY
    elif fault == "offset_bool":
        question["stem_range"]["start_offset"] = True
    elif fault == "unknown_unit":
        question["stem_range"]["start_unit_id"] = "u999999"
    elif fault == "gap":
        question["stem_range"]["end_offset"] = 2
    elif fault == "overlap":
        document["questions"].append({**question, "id": "q2"})
    elif fault == "orphan_shared":
        document["shared_contexts"] = [
            {"id": "c", "range": dict(question["stem_range"])}
        ]
        question["stem_range"].update(start_offset=4, end_offset=7)
    else:
        question["complete"] = False
    gateway = Gateway(json.dumps(document))
    result = await _evaluate(
        db_session,
        draft.id,
        gateway=gateway,
        content="1.A 2.B" if fault == "orphan_shared" else "1.A",
    )
    assert result.json_valid and not result.schema_valid
    assert result.error_code == code and result.parsed_json is None
    assert len(gateway.calls) == 1
    assert (
        await db_session.scalar(select(func.count()).select_from(QuestionCandidate))
        == 0
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("output", [None, '{"questions":'])
async def test_length_finish_keeps_bounded_preview_but_never_reports_success(
    db_session, monkeypatch, output
):
    draft = await _seed(db_session, monkeypatch)
    gateway = Gateway(output, finish_reason="length")
    result = await _evaluate(db_session, draft.id, gateway=gateway)
    assert result.output == gateway.output
    assert result.output_truncated and not result.schema_valid
    assert result.error_code == "OUTPUT_TRUNCATED"
    assert result.parsed_json is None
    assert len(gateway.calls) == 1


@pytest.mark.asyncio
async def test_oversized_gateway_response_returns_truncation_without_retry(
    db_session, monkeypatch
):
    draft = await _seed(db_session, monkeypatch)
    gateway = Gateway(error=ValueError("response_too_large"))
    result = await _evaluate(db_session, draft.id, gateway=gateway)
    assert result.error_code == "OUTPUT_TRUNCATED" and result.output_truncated
    assert not result.schema_valid and len(result.output.encode()) <= 1024 * 1024
    assert len(gateway.calls) == 1


@pytest.mark.asyncio
async def test_missing_usage_keeps_the_full_reservation(db_session, monkeypatch):
    draft = await _seed(db_session, monkeypatch)
    result = await _evaluate(db_session, draft.id, gateway=Gateway(usage=None))
    assert result.tokens_used is None
    attempt = await db_session.scalar(select(DiagnosticBudgetAttempt))
    assert (
        attempt.charged_units == attempt.reserved_units and attempt.state == "unknown"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fault", ["auditor", "disabled_purpose", "disabled_provider", "revoked", "failed"]
)
async def test_unavailable_binding_never_reaches_gateway(
    db_session, monkeypatch, fault
):
    draft = await _seed(
        db_session,
        monkeypatch,
        purpose="llm_auditor" if fault == "auditor" else "llm_analyzer",
    )
    if fault == "disabled_purpose":
        control = await db_session.get(ModelPurposeControl, "llm_analyzer")
        control.mode = "disabled"
    elif fault == "disabled_provider":
        provider = await db_session.get(ModelProvider, draft.provider_id)
        provider.is_enabled = False
    elif fault == "revoked":
        revision = await db_session.get(
            ModelProviderRevision, draft.provider_revision_id
        )
        revision.revoked_at = datetime.now(timezone.utc)
    elif fault == "failed":
        binding = await db_session.get(ModelBinding, draft.id)
        binding.status = ModelBindingStatus.failed
    await db_session.commit()
    gateway = Gateway()
    with pytest.raises(BusinessError):
        await _evaluate(db_session, draft.id, gateway=gateway)
    assert gateway.calls == []
    assert (
        await db_session.scalar(
            select(func.count()).select_from(DiagnosticBudgetAttempt)
        )
        == 0
    )


@pytest.mark.asyncio
async def test_service_requires_admin_and_a5_even_when_called_directly(
    db_session, monkeypatch
):
    draft = await _seed(db_session, monkeypatch)
    gateway = Gateway()
    for actor, limiter, code in [
        (ADMIN, None, ErrorCode.DIAGNOSTIC_DEPENDENCY_UNAVAILABLE),
        (
            Identity(ADMIN.user_id, UserRole.user),
            Limiter(),
            ErrorCode.PERMISSION_DENIED,
        ),
    ]:
        with pytest.raises(BusinessError) as rejected:
            await _service().evaluate_split(
                db_session,
                body=LlmPlaygroundRequest(binding_id=draft.id, content="1.A"),
                actor=actor,
                gateway=gateway,
                diagnostic_limiter=limiter,
                client_ip=None,
            )
        assert rejected.value.code is code
    assert gateway.calls == []


@pytest.mark.asyncio
async def test_input_budget_includes_schema_prompt_and_source_before_any_permit(
    db_session, monkeypatch
):
    draft = await _seed(db_session, monkeypatch)
    limiter, gateway = Limiter(), Gateway()
    with pytest.raises(BusinessError) as rejected:
        await _evaluate(
            db_session, draft.id, content="中" * 3000, gateway=gateway, limiter=limiter
        )
    assert rejected.value.code is ErrorCode.VALIDATION_ERROR
    assert gateway.calls == [] and limiter.acquired == 0


@pytest.mark.asyncio
async def test_no_database_transaction_survives_into_http(db_session, monkeypatch):
    draft = await _seed(db_session, monkeypatch)
    sessions = []

    @asynccontextmanager
    async def tracked_factory():
        async with TestSessionLocal() as session:
            sessions.append(session)
            yield session

    async def before_send():
        assert not db_session.in_transaction()
        assert sessions and all(not session.in_transaction() for session in sessions)

    gateway = Gateway()
    gateway.before_send = before_send
    service_type = type(_service())
    result = await _evaluate(
        db_session,
        draft.id,
        gateway=gateway,
        service=service_type(session_factory=tracked_factory),
    )
    assert result.schema_valid


@pytest.mark.asyncio
async def test_diagnostic_does_not_use_approved_fallback(db_session, monkeypatch):
    draft = await _seed(db_session, monkeypatch, fallback=True)
    gateway = Gateway(
        error=ProviderHttpStatusError(429, method="POST", retry_after_seconds=60)
    )
    with pytest.raises(BusinessError):
        await _evaluate(db_session, draft.id, gateway=gateway)
    assert [call["model"] for call in gateway.calls] == ["primary-model"]


@pytest.mark.asyncio
async def test_whole_request_deadline_covers_snapshot_selection(
    db_session, monkeypatch
):
    draft = await _seed(db_session, monkeypatch)
    service = _service()

    async def stalled_snapshot(*args, **kwargs):
        await asyncio.Event().wait()

    monkeypatch.setattr(playground, "_LLM_PLAYGROUND_TOTAL_TIMEOUT_SECONDS", 0.05)
    monkeypatch.setattr(playground, "_load_llm_playground_snapshot", stalled_snapshot)
    gateway = Gateway()
    with pytest.raises(BusinessError) as timed_out:
        await _evaluate(db_session, draft.id, gateway=gateway, service=service)
    assert timed_out.value.code is ErrorCode.UPSTREAM_TIMEOUT and gateway.calls == []


@pytest.mark.asyncio
async def test_api_uses_safe_envelopes_and_rejects_untrusted_parameters(
    client, db_session, monkeypatch
):
    from app.main import app
    from app.services.settings.diagnostic_limits import get_diagnostic_limiter
    from app.services.settings.model_providers import get_model_http_gateway

    draft = await _seed(db_session, monkeypatch)
    service = _service()
    gateway = Gateway()
    app.dependency_overrides[playground.get_llm_playground_service] = lambda: service
    app.dependency_overrides[get_diagnostic_limiter] = Limiter
    app.dependency_overrides[get_model_http_gateway] = lambda: gateway
    url = "/api/v1/settings/playground/llm-test"
    body = {"binding_id": str(draft.id), "content": "1.A", "mode": "split"}
    response = await client.post(url, json=body)
    assert response.status_code == 200 and response.json()["schema_valid"] is True
    for extra in (
        {"content": BODY_CANARY * 8000},
        {"api_key": KEY_CANARY},
        {"mode": "tool"},
        {"content": 7},
        {"content": " "},
        {"content": "\ud800"},
        {BODY_CANARY: KEY_CANARY},
    ):
        rejected = await client.post(
            url,
            content=json.dumps({**body, **extra}),
            headers={"Content-Type": "application/json"},
        )
        assert rejected.status_code == 422
        assert (
            "error" in rejected.json()
            and rejected.json()["error"]["retryable"] is False
        )
        assert BODY_CANARY not in rejected.text and KEY_CANARY not in rejected.text
    malformed = await client.post(
        url,
        content='{"content":"' + BODY_CANARY,
        headers={"Content-Type": "application/json"},
    )
    assert malformed.status_code == 422 and BODY_CANARY not in malformed.text
    assert len(gateway.calls) == 1


@pytest.fixture
def real_limiter():
    redis_url = os.environ.get("MODEL_HUB_TEST_REDIS_URL")
    if not redis_url:
        pytest.fail("MODEL_HUB_TEST_REDIS_URL is required")
    limiter = DiagnosticLimiter(
        redis_url=redis_url,
        key_prefix=f"math-agent:test:b3-playground:{uuid.uuid4().hex}",
    )
    try:
        yield limiter
    finally:
        limiter.delete_test_keys()
        limiter.close()


@pytest.mark.asyncio
async def test_playground_obeys_shared_three_call_redis_pool(
    db_session, monkeypatch, real_limiter
):
    draft = await _seed(db_session, monkeypatch)
    deadline = datetime.now(timezone.utc) + timedelta(seconds=30)
    permits = [
        real_limiter.acquire(
            actor_id=uuid.uuid4(), client_ip=f"203.0.113.{i + 20}", deadline=deadline
        )
        for i in range(3)
    ]
    gateway = Gateway()
    try:
        with pytest.raises(BusinessError) as rejected:
            await _evaluate(db_session, draft.id, gateway=gateway, limiter=real_limiter)
        assert rejected.value.code is ErrorCode.RATE_LIMITED and gateway.calls == []
        real_limiter.release(permits.pop())
        assert (
            await _evaluate(db_session, draft.id, gateway=gateway, limiter=real_limiter)
        ).schema_valid
    finally:
        for permit in permits:
            real_limiter.release(permit)


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", ["actor", "ip"])
async def test_twenty_per_minute_limit_applies_to_actor_and_ip(
    db_session, monkeypatch, real_limiter, scope
):
    draft = await _seed(db_session, monkeypatch)
    deadline = datetime.now(timezone.utc) + timedelta(seconds=30)
    for index in range(20):
        permit = real_limiter.acquire(
            actor_id=ADMIN.user_id if scope == "actor" else uuid.uuid4(),
            client_ip="203.0.113.8" if scope == "ip" else f"203.0.113.{index + 20}",
            deadline=deadline,
        )
        real_limiter.release(permit)
    gateway = Gateway()
    with pytest.raises(BusinessError) as rejected:
        await _evaluate(db_session, draft.id, gateway=gateway, limiter=real_limiter)
    assert rejected.value.code is ErrorCode.RATE_LIMITED and gateway.calls == []


@pytest.mark.asyncio
async def test_daily_budget_denial_prevents_any_gateway_call(db_session, monkeypatch):
    draft = await _seed(db_session, monkeypatch)
    monkeypatch.setattr(settings, "MODEL_HUB_DIAGNOSTIC_ACTOR_DAILY_UNITS", 1)
    gateway = Gateway()
    with pytest.raises(BusinessError) as rejected:
        await _evaluate(db_session, draft.id, gateway=gateway)
    assert rejected.value.code is ErrorCode.RATE_LIMITED and gateway.calls == []
    assert (
        await db_session.scalar(
            select(func.count()).select_from(DiagnosticBudgetAttempt)
        )
        == 0
    )


@pytest.mark.asyncio
async def test_revocation_between_attempts_stops_retries(db_session, monkeypatch):
    draft = await _seed(db_session, monkeypatch)
    gateway = Gateway(
        error=ProviderHttpStatusError(503, method="POST", retry_after_seconds=None)
    )

    async def revoke_after_admission():
        async with TestSessionLocal() as session:
            revision = await session.get(
                ModelProviderRevision, draft.provider_revision_id
            )
            revision.revoked_at = datetime.now(timezone.utc)
            await session.commit()

    gateway.before_send = revoke_after_admission
    with pytest.raises(BusinessError) as rejected:
        await _evaluate(db_session, draft.id, gateway=gateway)
    assert rejected.value.code is ErrorCode.CONFIG_DISABLED
    assert len(gateway.calls) == 1


@pytest.mark.asyncio
async def test_api_auth_uses_real_signed_roles(unauthenticated_client, monkeypatch):
    from app.main import app
    from app.services.settings.diagnostic_limits import get_diagnostic_limiter
    from app.services.settings.model_providers import get_model_http_gateway
    from app.utils.security import create_jwt_token

    monkeypatch.setenv("AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.setattr(
        settings, "JWT_SECRET", "b3-test-signing-key-not-a-production-secret"
    )
    limiter, gateway = Limiter(), Gateway()
    app.dependency_overrides[get_diagnostic_limiter] = lambda: limiter
    app.dependency_overrides[get_model_http_gateway] = lambda: gateway
    body = {"binding_id": str(uuid.uuid4()), "content": BODY_CANARY}
    anonymous = await unauthenticated_client.post(
        "/api/v1/settings/playground/llm-test", json=body
    )
    token = create_jwt_token(str(ADMIN.user_id), "user")
    regular = await unauthenticated_client.post(
        "/api/v1/settings/playground/llm-test",
        json=body,
        headers={"Authorization": f"Bearer {token}"},
    )
    assert anonymous.status_code == 401 and regular.status_code == 403
    assert gateway.calls == [] and limiter.acquired == 0
    assert BODY_CANARY not in anonymous.text and BODY_CANARY not in regular.text


@pytest.mark.asyncio
async def test_provider_unpaired_unicode_is_invalid_not_silently_rewritten(
    db_session, monkeypatch
):
    draft = await _seed(db_session, monkeypatch)
    document = _document()
    document["questions"][0]["question_no"] = "\ud800"
    result = await _evaluate(
        db_session, draft.id, gateway=Gateway(json.dumps(document, ensure_ascii=False))
    )
    assert not result.schema_valid and result.error_code == "SPLIT_SCHEMA_INVALID"
    assert result.parsed_json is None


@pytest.mark.asyncio
async def test_public_empty_credential_is_rejected_by_draft_admission(
    db_session, monkeypatch
):
    draft = await _seed(db_session, monkeypatch)
    revision = await db_session.get(ModelProviderRevision, draft.provider_revision_id)
    revision.api_key_ciphertext = encrypt_secret("")
    await db_session.commit()
    snapshot = await db_session.run_sync(
        lambda session: select_llm_playground_snapshot(session, draft.id)
    )
    await db_session.rollback()
    async with TestSessionLocal() as session:
        with pytest.raises(BusinessError) as rejected:
            await load_llm_playground_execution_target(session, snapshot)
        assert rejected.value.code is ErrorCode.MODEL_NOT_CONFIGURED
        assert not session.in_transaction()


@pytest.mark.asyncio
async def test_draft_admission_checks_exact_frozen_revision(db_session, monkeypatch):
    draft = await _seed(db_session, monkeypatch)
    snapshot = await db_session.run_sync(
        lambda session: select_llm_playground_snapshot(session, draft.id)
    )
    await db_session.rollback()
    second = ModelProviderRevision(
        provider_id=draft.provider_id,
        provider_version=2,
        provider_type="openai_compatible",
        api_base_url="https://b3.example.test/v1",
        api_key_ciphertext=encrypt_secret(KEY_CANARY),
        api_key_mask="****nary",
        created_by=ADMIN.user_id,
    )
    db_session.add(second)
    await db_session.flush()
    binding = await db_session.get(ModelBinding, draft.id)
    binding.provider_revision_id = second.id
    await db_session.commit()
    async with TestSessionLocal() as session:
        with pytest.raises(BusinessError) as rejected:
            await load_llm_playground_execution_target(session, snapshot)
        assert rejected.value.code is ErrorCode.CONFIG_DISABLED
        assert not session.in_transaction()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [401, 403, 400, 422, "tls", "invalid_chat"])
async def test_permanent_upstream_failures_are_not_advertised_as_retryable(
    client,
    db_session,
    monkeypatch,
    failure,
):
    from app.main import app
    from app.services.settings.diagnostic_limits import get_diagnostic_limiter
    from app.services.settings.model_providers import get_model_http_gateway

    draft = await _seed(db_session, monkeypatch)
    error = (
        ValueError("tls_error")
        if failure == "tls"
        else ProviderHttpStatusError(failure, method="POST", retry_after_seconds=None)
        if isinstance(failure, int)
        else None
    )
    gateway = Gateway(output=7, error=error)
    service = _service()
    app.dependency_overrides[playground.get_llm_playground_service] = lambda: service
    app.dependency_overrides[get_diagnostic_limiter] = Limiter
    app.dependency_overrides[get_model_http_gateway] = lambda: gateway
    response = await client.post(
        "/api/v1/settings/playground/llm-test",
        json={"binding_id": str(draft.id), "content": "1.A"},
    )
    assert response.status_code in {502, 503}
    assert response.json()["error"]["retryable"] is False
    assert len(gateway.calls) == 1


@pytest.mark.asyncio
async def test_upstream_rate_limit_preserves_safe_retry_after(
    client, db_session, monkeypatch
):
    from app.main import app
    from app.services.settings.diagnostic_limits import get_diagnostic_limiter
    from app.services.settings.model_providers import get_model_http_gateway

    draft = await _seed(db_session, monkeypatch)
    gateway = Gateway(
        error=ProviderHttpStatusError(429, method="POST", retry_after_seconds=60)
    )
    service = _service()
    app.dependency_overrides[playground.get_llm_playground_service] = lambda: service
    app.dependency_overrides[get_diagnostic_limiter] = Limiter
    app.dependency_overrides[get_model_http_gateway] = lambda: gateway
    response = await client.post(
        "/api/v1/settings/playground/llm-test",
        json={"binding_id": str(draft.id), "content": "1.A"},
    )
    assert response.status_code == 503
    error = response.json()["error"]
    assert error["retryable"] is True and error["retry_after_ms"] == 60_000
    assert len(gateway.calls) == 1


@pytest.mark.asyncio
async def test_ambiguous_direct_answer_remains_visible_in_sandbox_preview(
    db_session, monkeypatch
):
    draft = await _seed(db_session, monkeypatch)
    document = _document()
    first = document["questions"][0]
    second = json.loads(json.dumps(first))
    second["id"] = "q2"
    second["stem_range"].update(start_offset=4, end_offset=7)
    document["questions"].append(second)
    first["answer_range"] = {
        "start_unit_id": "u000001",
        "start_offset": 8,
        "end_unit_id": "u000001",
        "end_offset": 12,
    }
    result = await _evaluate(
        db_session,
        draft.id,
        content="1.A 1.B Ans1",
        gateway=Gateway(json.dumps(document)),
    )
    assert result.json_valid and result.schema_valid
    assert [item["answer"] for item in result.parsed_json["questions"]] == [None, None]
    assert result.parsed_json["unmatched_answer_ranges"] == [
        {
            "start": 8,
            "end": 12,
            "unit_ids": ["u000001"],
            "text": "Ans1",
            "number": "1",
        }
    ]
