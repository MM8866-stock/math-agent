"""B2：冻结 LLM 快照的统一出站编排（纯单元测试）。"""

from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from app.clients.provider_gateway import BoundedResponse, ProviderHttpStatusError
from app.llm.circuit_breaker import CircuitFailure, CircuitKey, CircuitStatus, LlmCircuitBreaker
from app.llm.execution import (
    DatabaseLlmDiagnosticAdmission,
    LlmCallContext,
    LlmExecutor,
    execute_llm_sync,
)
from app.services.settings.diagnostic_limits import DiagnosticPermit
from app.services.imports.llm_snapshot import LlmBindingSnapshot, LlmFallbackSnapshot
from app.services.settings.llm_bindings import LlmExecutionTarget
from app.utils.errors import BusinessError, ErrorCode


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _parameters(**overrides: object) -> dict[str, object]:
    values: dict[str, object] = {
        "temperature": 0.1,
        "max_tokens": 512,
        "timeout_seconds": 30,
        "response_format": {"type": "json_object"},
    }
    values.update(overrides)
    return values


def _snapshot(
    *,
    purpose: str = "llm_analyzer",
    fallback: bool = True,
    revision_id: uuid.UUID | None = None,
    max_tokens: int = 512,
) -> LlmBindingSnapshot:
    revision_id = revision_id or uuid.uuid4()
    parameters = _parameters(max_tokens=max_tokens)
    fallback_snapshot = (
        LlmFallbackSnapshot(
            provider_revision_id=uuid.uuid4(),
            provider_revision_version=2,
            model="fallback-model",
            parameters=_parameters(max_tokens=max_tokens),
            prompt_version="production-split-v1",
            output_schema_version="split-v1",
        )
        if fallback
        else None
    )
    return LlmBindingSnapshot(
        purpose=purpose,  # type: ignore[arg-type]
        binding_id=uuid.uuid4(),
        config_version=1,
        provider_revision_id=revision_id,
        provider_revision_version=1,
        model="primary-model",
        parameters=parameters,
        prompt_version="production-split-v1",
        output_schema_version="split-v1",
        fallback=fallback_snapshot,
    )


def _target(snapshot: LlmBindingSnapshot, *, fallback: bool) -> LlmExecutionTarget:
    if fallback:
        assert snapshot.fallback is not None
        revision_id = snapshot.fallback.provider_revision_id
        model = snapshot.fallback.model
        parameters = snapshot.fallback.parameters
        prompt_version = snapshot.fallback.prompt_version
        output_schema_version = snapshot.fallback.output_schema_version
        provider_version = snapshot.fallback.provider_revision_version
    else:
        revision_id = snapshot.provider_revision_id
        model = snapshot.model
        parameters = snapshot.parameters
        prompt_version = snapshot.prompt_version
        output_schema_version = snapshot.output_schema_version
        provider_version = snapshot.provider_revision_version
    return LlmExecutionTarget(
        provider_id=uuid.uuid4(),
        provider_version=provider_version,
        provider_revision_id=revision_id,
        api_base_url=("https://fallback.example/v1" if fallback else "https://primary.example/v1"),
        api_key="api-key-canary",
        model_name=model,
        parameters=dict(parameters),
        prompt_version=prompt_version,
        output_schema_version=output_schema_version,
        is_fallback=fallback,
    )


class Admission:
    def __init__(self, snapshot: LlmBindingSnapshot) -> None:
        self.snapshot = snapshot
        self.load_calls: list[bool] = []
        self.persisted = []
        self.persist_error: Exception | None = None

    async def load_target(self, snapshot, *, use_fallback):
        assert snapshot is self.snapshot
        self.load_calls.append(use_fallback)
        return _target(snapshot, fallback=use_fallback)

    async def persist_telemetry(self, telemetry) -> None:
        if self.persist_error is not None:
            raise self.persist_error
        self.persisted.extend(telemetry.records)
        telemetry.mark_records_persisted(telemetry.records)


@pytest.mark.asyncio
async def test_logical_outcome_is_recorded_once_after_retry_and_fallback():
    snapshot = _snapshot()

    class ObservedAdmission(Admission):
        def __init__(self, snapshot):
            super().__init__(snapshot)
            self.outcomes = []

        async def persist_telemetry(self, telemetry):
            await super().persist_telemetry(telemetry)
            if getattr(telemetry, "outcome", None) is not None:
                self.outcomes.append(telemetry.outcome)

    admission = ObservedAdmission(snapshot)
    gateway = Gateway([OSError("private-provider-error"), OSError("private-provider-error"), _payload()])
    executor = LlmExecutor(admission=admission, gateway=gateway, sleep=lambda _: asyncio.sleep(0), jitter=lambda _: 0)
    result = await executor.execute_llm(snapshot, [{"role": "user", "content": "private-prompt"}], LlmCallContext(logical_call_id=uuid.uuid4()))
    assert result.content == '{"ok":true}'
    assert len(admission.persisted) == 3
    assert len(admission.outcomes) == 1
    outcome = admission.outcomes[0]
    assert outcome.status == "succeeded" and outcome.operation == "production_chat"
    assert outcome.model == "fallback-model" and outcome.revision_id == snapshot.fallback.provider_revision_id
    assert "private" not in repr(outcome)


@pytest.mark.asyncio
async def test_pre_admission_rejection_has_no_attempt_or_invented_success():
    snapshot = _snapshot()

    class RejectedAdmission(Admission):
        def __init__(self, snapshot):
            super().__init__(snapshot)
            self.outcomes = []

        async def load_target(self, snapshot, *, use_fallback):
            raise BusinessError(ErrorCode.CONFIG_DISABLED, "private-config")

        async def persist_telemetry(self, telemetry):
            await super().persist_telemetry(telemetry)
            if getattr(telemetry, "outcome", None) is not None:
                self.outcomes.append(telemetry.outcome)

    admission = RejectedAdmission(snapshot)
    executor = LlmExecutor(admission=admission, gateway=Gateway([]))
    with pytest.raises(BusinessError) as error:
        await executor.execute_llm(snapshot, [{"role": "user", "content": "private-prompt"}], LlmCallContext(logical_call_id=uuid.uuid4()))
    assert error.value.code is ErrorCode.CONFIG_DISABLED
    assert admission.persisted == []
    assert len(admission.outcomes) == 1
    assert admission.outcomes[0].status == "rejected"
    assert admission.outcomes[0].error_code == "CONFIG_DISABLED"


def _payload(content: str = '{"ok":true}', total_tokens: int = 17) -> BoundedResponse:
    return BoundedResponse(
        status_code=200,
        payload={
            "choices": [{"message": {"content": content}}],
            "usage": {"total_tokens": total_tokens, "prompt_tokens": 8},
        },
        response_bytes=64,
    )


class Gateway:
    def __init__(self, outcomes: list[BoundedResponse | Exception]) -> None:
        self._outcomes = outcomes
        self.calls: list[dict[str, object]] = []

    async def request(
        self,
        endpoint,
        operation,
        payload,
        credential,
        deadline,
        *,
        telemetry,
        telemetry_attempt_id,
        response_validator=None,
    ):
        # Do not retain the credential in the fake: the assertion below proves
        # attempt telemetry cannot accidentally receive it.
        self.calls.append({"endpoint": endpoint, "operation": operation, "payload": payload})
        outcome = self._outcomes[min(len(self.calls) - 1, len(self._outcomes) - 1)]
        if isinstance(outcome, Exception):
            status = "upstream_http_5xx"
            if isinstance(outcome, ProviderHttpStatusError):
                status = "upstream_http_4xx" if outcome.response.status_code < 500 else status
            elif isinstance(outcome, TimeoutError):
                status = "upstream_timeout"
            telemetry.record(
                attempt_id=telemetry_attempt_id,
                status=status,
                duration_ms=1,
                token_usage=None,
                usage_estimated=True,
            )
            raise outcome
        valid_response = True
        if response_validator is not None:
            try:
                valid_response = bool(response_validator(outcome.payload))
            except Exception:
                valid_response = False
        telemetry.record(
            attempt_id=telemetry_attempt_id,
            status="succeeded" if valid_response else "upstream_invalid_response",
            duration_ms=1,
            token_usage=17,
            usage_estimated=False,
        )
        return outcome


class DiagnosticAdmission:
    """Pure-test stand-in for the service-owned A5 dispatch capability."""

    def __init__(self, *, deny: BusinessError | None = None) -> None:
        self.acquires = 0
        self.closes = 0
        self.calls: list[dict[str, object]] = []
        self.receipts: list[str] = []
        self.usages: list[int | None] = []
        self.deny = deny

    async def acquire(self, *, call_context):
        del call_context
        self.acquires += 1
        if self.deny is not None:
            raise self.deny
        return self

    async def close(self) -> None:
        self.closes += 1

    async def dispatch(
        self,
        *,
        snapshot,
        call_context,
        input_units,
        max_output_tokens,
        attempt_id,
        invoke,
        receipt_outcome,
        usage_units,
    ):
        del snapshot, call_context, attempt_id
        self.calls.append({
            "input_units": input_units,
            "max_output_tokens": max_output_tokens,
        })
        response = await invoke()
        self.receipts.append(receipt_outcome(response))
        self.usages.append(usage_units(response))
        return response


def _context(clock: Clock, **overrides: object) -> LlmCallContext:
    values: dict[str, object] = {
        "logical_call_id": uuid.uuid4(),
        "deadline": clock() + 30,
    }
    values.update(overrides)
    return LlmCallContext(**values)  # type: ignore[arg-type]


def _executor(admission, gateway, clock, sleeps: list[float], *, breaker=None) -> LlmExecutor:
    async def sleep(seconds: float) -> None:
        sleeps.append(seconds)
        clock.advance(seconds)

    return LlmExecutor(
        admission=admission,
        gateway=gateway,  # type: ignore[arg-type]
        circuit_breaker=breaker or LlmCircuitBreaker(clock=clock),
        clock=clock,
        sleep=sleep,
        jitter=lambda _upper: 0.0,
    )


@pytest.mark.asyncio
async def test_primary_retry_then_single_approved_fallback_shares_three_attempt_budget():
    clock = Clock()
    snapshot = _snapshot()
    admission, sleeps = Admission(snapshot), []
    gateway = Gateway([
        ProviderHttpStatusError(503, method="POST", retry_after_seconds=None),
        ProviderHttpStatusError(503, method="POST", retry_after_seconds=None),
        _payload(),
    ])
    context = _context(clock)

    completion = await _executor(admission, gateway, clock, sleeps).execute_llm(
        snapshot,
        [{"role": "user", "content": "private-input-canary"}],
        context,
    )

    assert completion.content == '{"ok":true}'
    assert context.attempts_used == 3
    assert admission.load_calls == [False, False, True]
    assert [call["endpoint"] for call in gateway.calls] == [
        "https://primary.example/v1",
        "https://primary.example/v1",
        "https://fallback.example/v1",
    ]
    assert sleeps == [0.5]
    assert admission.persisted[-1].fallback_reason == "primary_temporary"
    serialized = json.dumps([record.__dict__ for record in admission.persisted], default=str)
    assert "private-input-canary" not in serialized
    assert "api-key-canary" not in serialized


@pytest.mark.asyncio
async def test_429_waits_at_least_retry_after_before_retrying_same_target():
    clock = Clock()
    snapshot = _snapshot(fallback=False)
    admission, sleeps = Admission(snapshot), []
    gateway = Gateway([
        ProviderHttpStatusError(429, method="POST", retry_after_seconds=9.0),
        _payload(),
    ])

    completion = await _executor(admission, gateway, clock, sleeps).execute_llm(
        snapshot,
        [{"role": "user", "content": "hello"}],
        _context(clock),
    )

    assert completion.metrics.total_tokens == 17
    assert sleeps == [9.0]
    assert admission.load_calls == [False, False]
    assert len(gateway.calls) == 2


@pytest.mark.asyncio
async def test_retry_after_beyond_deadline_uses_approved_fallback_without_early_retry():
    clock = Clock()
    snapshot = _snapshot()
    admission, sleeps = Admission(snapshot), []
    gateway = Gateway([
        ProviderHttpStatusError(429, method="POST", retry_after_seconds=9.0),
        _payload(),
    ])
    context = _context(clock, deadline=clock() + 5)

    await _executor(admission, gateway, clock, sleeps).execute_llm(
        snapshot,
        [{"role": "user", "content": "hello"}],
        context,
    )

    assert sleeps == []
    assert admission.load_calls == [False, True]
    assert context.attempts_used == 2
    assert admission.persisted[-1].fallback_reason == "primary_rate_limited"


@pytest.mark.asyncio
async def test_open_primary_circuit_records_safe_fallback_reason():
    clock = Clock()
    snapshot = _snapshot()
    admission, sleeps = Admission(snapshot), []
    breaker = LlmCircuitBreaker(clock=clock)
    key = CircuitKey(str(snapshot.provider_revision_id), "chat", snapshot.model)
    for _ in range(5):
        permit = breaker.acquire(key, credential_revision_id=str(snapshot.provider_revision_id))
        breaker.record_failure(permit, CircuitFailure.TRANSIENT)
    gateway = Gateway([_payload()])

    await _executor(admission, gateway, clock, sleeps, breaker=breaker).execute_llm(
        snapshot,
        [{"role": "user", "content": "hello"}],
        _context(clock),
    )

    assert admission.load_calls == [False, True]
    assert [call["endpoint"] for call in gateway.calls] == ["https://fallback.example/v1"]
    assert admission.persisted[0].fallback_reason == "primary_circuit_open"


@pytest.mark.asyncio
async def test_diagnostic_and_auditor_never_fallback():
    clock = Clock()
    snapshot = _snapshot()
    admission, sleeps = Admission(snapshot), []
    gateway = Gateway([
        ProviderHttpStatusError(503, method="POST", retry_after_seconds=None),
        ProviderHttpStatusError(503, method="POST", retry_after_seconds=None),
    ])

    diagnostic = DiagnosticAdmission()
    with pytest.raises(BusinessError) as raised:
        await _executor(admission, gateway, clock, sleeps).execute_llm_diagnostic(
            snapshot,
            [{"role": "user", "content": "hello"}],
            _context(clock, diagnostic=True, budget_scope="diagnostic"),
            diagnostic_admission=diagnostic,
        )

    assert raised.value.code is ErrorCode.UPSTREAM_ERROR
    assert admission.load_calls == [False, False]
    assert all(call["endpoint"] == "https://primary.example/v1" for call in gateway.calls)
    assert len(diagnostic.calls) == 2

    auditor_snapshot = _snapshot(purpose="llm_auditor", fallback=False)
    auditor_admission = Admission(auditor_snapshot)
    auditor_gateway = Gateway([ProviderHttpStatusError(503, method="POST", retry_after_seconds=None)])
    with pytest.raises(BusinessError):
        await _executor(auditor_admission, auditor_gateway, clock, []).execute_llm(
            auditor_snapshot,
            [{"role": "user", "content": "hello"}],
            _context(clock),
        )
    assert auditor_admission.load_calls == [False, False]


@pytest.mark.asyncio
async def test_public_production_entry_rejects_self_reported_diagnostic_scope_before_egress():
    clock = Clock()
    snapshot = _snapshot(fallback=False)
    admission, sleeps = Admission(snapshot), []
    gateway = Gateway([_payload()])

    with pytest.raises(BusinessError) as raised:
        await _executor(admission, gateway, clock, sleeps).execute_llm(
            snapshot,
            [{"role": "user", "content": "hello"}],
            _context(clock, diagnostic=True, budget_scope="diagnostic"),
        )

    assert raised.value.code is ErrorCode.VALIDATION_ERROR
    assert admission.load_calls == []
    assert gateway.calls == []


@pytest.mark.asyncio
async def test_diagnostic_entry_requires_a5_admission_before_egress():
    clock = Clock()
    snapshot = _snapshot(fallback=False)
    admission, sleeps = Admission(snapshot), []
    gateway = Gateway([_payload()])
    denied = DiagnosticAdmission(
        deny=BusinessError(ErrorCode.RATE_LIMITED, "diagnostic permit is unavailable"),
    )

    with pytest.raises(BusinessError) as raised:
        await _executor(admission, gateway, clock, sleeps).execute_llm_diagnostic(
            snapshot,
            [{"role": "user", "content": "hello"}],
            _context(clock, diagnostic=True, budget_scope="diagnostic"),
            diagnostic_admission=denied,
        )

    assert raised.value.code is ErrorCode.RATE_LIMITED
    assert denied.acquires == 1
    assert denied.calls == []
    assert admission.load_calls == []
    assert gateway.calls == []
    assert admission.persisted == []


@pytest.mark.asyncio
async def test_diagnostic_retry_consumes_a5_admission_per_real_attempt_and_clamps_output():
    clock = Clock()
    snapshot = _snapshot(fallback=False, max_tokens=4096)
    admission, sleeps = Admission(snapshot), []
    gateway = Gateway([
        ProviderHttpStatusError(503, method="POST", retry_after_seconds=None),
        _payload(),
    ])
    diagnostic = DiagnosticAdmission()

    completion = await _executor(admission, gateway, clock, sleeps).execute_llm_diagnostic(
        snapshot,
        [{"role": "system", "content": "system"}, {"role": "user", "content": "hello"}],
        _context(clock, diagnostic=True, budget_scope="diagnostic"),
        diagnostic_admission=diagnostic,
    )

    assert completion.content == '{"ok":true}'
    assert diagnostic.acquires == 1
    assert diagnostic.closes == 1
    assert len(diagnostic.calls) == 2
    assert all(call["max_output_tokens"] == 2048 for call in diagnostic.calls)
    assert all(call["payload"]["max_tokens"] == 2048 for call in gateway.calls)
    assert diagnostic.receipts == ["succeeded"]
    assert diagnostic.usages == [17]


@pytest.mark.asyncio
async def test_database_diagnostic_admission_holds_and_releases_one_logical_permit():
    actor_id = uuid.uuid4()
    deadline = datetime.now(timezone.utc) + timedelta(seconds=10)

    class Limiter:
        def __init__(self) -> None:
            self.acquires: list[dict[str, object]] = []
            self.releases: list[DiagnosticPermit] = []
            self.permit = DiagnosticPermit(
                owner_token=uuid.uuid4(),
                deadline=deadline,
                lease_until=deadline + timedelta(seconds=5),
            )

        def acquire(self, **kwargs):
            self.acquires.append(kwargs)
            return self.permit

        def refresh(self, permit):
            return permit == self.permit

        def release(self, permit):
            self.releases.append(permit)
            return permit == self.permit

    limiter = Limiter()
    admission = DatabaseLlmDiagnosticAdmission(
        limiter=limiter,  # type: ignore[arg-type]
        actor_id=actor_id,
        client_ip="198.51.100.20",
        deadline=deadline,
    )
    dispatch = await admission.acquire(
        call_context=LlmCallContext(
            logical_call_id=uuid.uuid4(),
            diagnostic=True,
            budget_scope="diagnostic",
        )
    )

    assert limiter.acquires == [{
        "actor_id": actor_id,
        "client_ip": "198.51.100.20",
        "deadline": deadline,
    }]
    await dispatch.close()
    await dispatch.close()
    assert limiter.releases == [limiter.permit]


@pytest.mark.asyncio
async def test_managed_input_limit_uses_utf8_bytes_without_silent_truncation():
    clock = Clock()
    snapshot = _snapshot(fallback=False)
    admission, sleeps = Admission(snapshot), []
    gateway = Gateway([_payload()])
    messages = [{"role": "system", "content": ""}, {"role": "user", "content": ""}]
    encoded_empty = json.dumps(messages, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    messages[-1]["content"] = "x" * (8192 - len(encoded_empty))

    await _executor(admission, gateway, clock, sleeps).execute_llm(
        snapshot,
        messages,
        _context(clock),
    )
    assert len(gateway.calls) == 1

    oversized = [{"role": "user", "content": "😀" * 3000}]
    rejected_admission, rejected_sleeps = Admission(snapshot), []
    rejected_gateway = Gateway([_payload()])
    with pytest.raises(BusinessError) as raised:
        await _executor(
            rejected_admission,
            rejected_gateway,
            clock,
            rejected_sleeps,
        ).execute_llm(snapshot, oversized, _context(clock))

    assert raised.value.code is ErrorCode.VALIDATION_ERROR
    assert rejected_admission.load_calls == []
    assert rejected_gateway.calls == []


@pytest.mark.asyncio
async def test_401_blocks_credential_revision_without_retry_or_fallback():
    clock = Clock()
    snapshot = _snapshot()
    admission, sleeps = Admission(snapshot), []
    breaker = LlmCircuitBreaker(clock=clock)
    gateway = Gateway([ProviderHttpStatusError(401, method="POST", retry_after_seconds=None)])
    executor = _executor(admission, gateway, clock, sleeps, breaker=breaker)

    with pytest.raises(BusinessError) as raised:
        await executor.execute_llm(
            snapshot,
            [{"role": "user", "content": "hello"}],
            _context(clock),
        )

    assert raised.value.code is ErrorCode.LLM_SERVICE_UNAVAILABLE
    assert admission.load_calls == [False]
    key = CircuitKey(str(snapshot.provider_revision_id), "chat", snapshot.model)
    assert breaker.snapshot(key, credential_revision_id=str(snapshot.provider_revision_id)).status is CircuitStatus.BLOCKED

    with pytest.raises(BusinessError) as blocked:
        await executor.execute_llm(
            snapshot,
            [{"role": "user", "content": "hello"}],
            _context(clock),
        )
    assert blocked.value.code is ErrorCode.LLM_SERVICE_UNAVAILABLE
    assert len(gateway.calls) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "outcome",
    [
        ProviderHttpStatusError(403, method="POST", retry_after_seconds=None),
        ValueError("tls_error"),
    ],
)
async def test_forbidden_and_tls_failures_do_not_retry_or_use_fallback(outcome):
    clock = Clock()
    snapshot = _snapshot()
    admission, sleeps = Admission(snapshot), []
    breaker = LlmCircuitBreaker(clock=clock)
    gateway = Gateway([outcome])

    with pytest.raises(BusinessError) as raised:
        await _executor(admission, gateway, clock, sleeps, breaker=breaker).execute_llm(
            snapshot,
            [{"role": "user", "content": "hello"}],
            _context(clock),
        )

    assert raised.value.code is ErrorCode.LLM_SERVICE_UNAVAILABLE
    assert admission.load_calls == [False]
    assert len(gateway.calls) == 1
    key = CircuitKey(str(snapshot.provider_revision_id), "chat", snapshot.model)
    assert breaker.snapshot(key).status is CircuitStatus.BLOCKED


@pytest.mark.asyncio
async def test_invalid_success_response_does_not_retry_or_fallback():
    clock = Clock()
    snapshot = _snapshot()
    admission, sleeps = Admission(snapshot), []
    gateway = Gateway([BoundedResponse(200, {"choices": []}, 16)])

    with pytest.raises(BusinessError) as raised:
        await _executor(admission, gateway, clock, sleeps).execute_llm(
            snapshot,
            [{"role": "user", "content": "hello"}],
            _context(clock),
        )

    assert raised.value.code is ErrorCode.UPSTREAM_ERROR
    assert admission.load_calls == [False]
    assert len(gateway.calls) == 1
    assert admission.persisted[0].status == "upstream_invalid_response"


@pytest.mark.asyncio
async def test_existing_attempt_count_cannot_be_reset_by_retry_or_fallback():
    clock = Clock()
    snapshot = _snapshot()
    admission, sleeps = Admission(snapshot), []
    gateway = Gateway([ProviderHttpStatusError(503, method="POST", retry_after_seconds=None)])
    context = _context(clock, attempts_used=2)

    with pytest.raises(BusinessError):
        await _executor(admission, gateway, clock, sleeps).execute_llm(
            snapshot,
            [{"role": "user", "content": "hello"}],
            context,
        )

    assert context.attempts_used == 3
    assert admission.load_calls == [False]
    assert len(gateway.calls) == 1


@pytest.mark.asyncio
async def test_telemetry_persistence_failure_fails_closed_before_a_new_attempt():
    clock = Clock()
    snapshot = _snapshot()
    admission, sleeps = Admission(snapshot), []
    admission.persist_error = BusinessError(
        ErrorCode.CALL_TELEMETRY_UNAVAILABLE,
        "telemetry unavailable",
    )
    gateway = Gateway([ProviderHttpStatusError(503, method="POST", retry_after_seconds=None)])

    with pytest.raises(BusinessError) as raised:
        await _executor(admission, gateway, clock, sleeps).execute_llm(
            snapshot,
            [{"role": "user", "content": "hello"}],
            _context(clock),
        )

    assert raised.value.code is ErrorCode.CALL_TELEMETRY_UNAVAILABLE
    assert len(gateway.calls) == 1
    assert admission.load_calls == [False]


@pytest.mark.asyncio
async def test_sync_entrypoint_refuses_to_nest_asyncio_run_in_an_event_loop():
    clock = Clock()
    snapshot = _snapshot(fallback=False)
    with pytest.raises(RuntimeError, match="Use execute_llm"):
        execute_llm_sync(
            snapshot,
            [{"role": "user", "content": "hello"}],
            _context(clock),
        )

    # Keep the test explicitly async: calling the sync entrypoint inside this
    # running loop is the scenario that previously risked nested asyncio.run.
    await asyncio.sleep(0)
