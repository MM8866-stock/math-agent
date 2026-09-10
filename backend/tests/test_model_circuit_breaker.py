from __future__ import annotations

import pytest

from app.llm.circuit_breaker import (
    CircuitBlocked,
    CircuitFailure,
    CircuitKey,
    CircuitStatus,
    LlmCircuitBreaker,
)


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def _key(*, revision: str = "provider-revision-1", operation: str = "chat", model: str = "gpt") -> CircuitKey:
    return CircuitKey(revision, operation, model)


def test_transient_failures_open_then_allow_exactly_one_half_open_probe():
    clock = Clock()
    breaker = LlmCircuitBreaker(clock=clock)
    key = _key()

    for _ in range(5):
        breaker.record_failure(breaker.acquire(key), CircuitFailure.TRANSIENT)

    assert breaker.snapshot(key).status is CircuitStatus.OPEN
    with pytest.raises(CircuitBlocked) as blocked:
        breaker.acquire(key)
    assert blocked.value.retry_after_seconds == 30.0

    clock.advance(30)
    probe = breaker.acquire(key)
    assert probe.probe is True
    assert breaker.snapshot(key).status is CircuitStatus.HALF_OPEN
    with pytest.raises(CircuitBlocked) as half_open:
        breaker.acquire(key)
    assert half_open.value.status is CircuitStatus.HALF_OPEN

    breaker.record_success(probe)
    assert breaker.snapshot(key).status is CircuitStatus.CLOSED


def test_failed_half_open_probe_reopens_for_another_full_window():
    clock = Clock()
    breaker = LlmCircuitBreaker(clock=clock)
    key = _key()
    for _ in range(5):
        breaker.record_failure(breaker.acquire(key), CircuitFailure.TRANSIENT)
    clock.advance(30)

    breaker.record_failure(breaker.acquire(key), CircuitFailure.TRANSIENT)

    assert breaker.snapshot(key).status is CircuitStatus.OPEN
    assert breaker.snapshot(key).retry_after_seconds == 30.0


def test_unauthorized_blocks_every_operation_for_same_credential_revision_only():
    breaker = LlmCircuitBreaker(clock=Clock())
    first = _key(operation="split")
    other_operation = _key(operation="audit")

    breaker.record_failure(
        breaker.acquire(first, credential_revision_id="credential-v1"),
        CircuitFailure.UNAUTHORIZED,
    )

    with pytest.raises(CircuitBlocked) as blocked:
        breaker.acquire(other_operation, credential_revision_id="credential-v1")
    assert blocked.value.status is CircuitStatus.BLOCKED
    # A credential update creates a different scope even under the same provider revision.
    assert breaker.acquire(other_operation, credential_revision_id="credential-v2")


def test_forbidden_blocks_only_its_operation_and_model_not_credential_scope():
    breaker = LlmCircuitBreaker(clock=Clock())
    key = _key()
    breaker.record_failure(
        breaker.acquire(key, credential_revision_id="credential-v1"), CircuitFailure.FORBIDDEN,
    )

    with pytest.raises(CircuitBlocked):
        breaker.acquire(key, credential_revision_id="credential-v2")
    assert breaker.acquire(_key(operation="other"), credential_revision_id="credential-v2")
    assert breaker.acquire(_key(model="other-model"), credential_revision_id="credential-v2")


@pytest.mark.parametrize("failure", [CircuitFailure.UNAUTHORIZED, CircuitFailure.FORBIDDEN])
def test_permanent_auth_blocks_need_explicit_successful_retest_to_recover(failure: CircuitFailure):
    breaker = LlmCircuitBreaker(clock=Clock())
    key = _key()
    credential = "credential-v1"
    permit = breaker.acquire(key, credential_revision_id=credential)
    breaker.record_failure(permit, failure)

    with pytest.raises(CircuitBlocked):
        breaker.acquire(key, credential_revision_id=credential)
    retest = breaker.acquire(key, credential_revision_id=credential, explicit_retest=True)
    assert retest.probe is True
    breaker.record_success(retest)
    assert breaker.acquire(key, credential_revision_id=credential)


def test_tls_is_not_time_based_recovery_and_needs_explicit_retest():
    clock = Clock()
    breaker = LlmCircuitBreaker(clock=clock)
    key = _key()
    breaker.record_failure(breaker.acquire(key), CircuitFailure.TLS)

    clock.advance(3600)
    with pytest.raises(CircuitBlocked) as blocked:
        breaker.acquire(key)
    assert blocked.value.status is CircuitStatus.BLOCKED
    retest = breaker.acquire(key, explicit_retest=True)
    breaker.record_success(retest)
    assert breaker.acquire(key)


def test_unauthorized_half_open_probe_does_not_leave_operation_stuck():
    clock = Clock()
    breaker = LlmCircuitBreaker(clock=clock)
    key = _key()
    credential = "credential-v1"

    for _ in range(5):
        breaker.record_failure(
            breaker.acquire(key, credential_revision_id=credential),
            CircuitFailure.TRANSIENT,
        )
    clock.advance(30)
    probe = breaker.acquire(key, credential_revision_id=credential)
    breaker.record_failure(probe, CircuitFailure.UNAUTHORIZED)

    assert breaker.snapshot(key).status is CircuitStatus.CLOSED
    retest = breaker.acquire(
        key, credential_revision_id=credential, explicit_retest=True,
    )
    breaker.record_success(retest)
    assert breaker.acquire(key, credential_revision_id=credential)


@pytest.mark.parametrize("failure", [CircuitFailure.FORBIDDEN, CircuitFailure.TLS])
def test_permanent_failure_during_credential_retest_releases_its_probe(failure):
    breaker = LlmCircuitBreaker(clock=Clock())
    key = _key()
    credential = "credential-v1"
    breaker.record_failure(
        breaker.acquire(key, credential_revision_id=credential),
        CircuitFailure.UNAUTHORIZED,
    )
    retest = breaker.acquire(
        key,
        credential_revision_id=credential,
        explicit_retest=True,
    )
    breaker.record_failure(retest, failure)

    # The original credential remains blocked, but its prior retest must not
    # occupy the only explicit probe forever.
    next_retest = breaker.acquire(
        key,
        credential_revision_id=credential,
        explicit_retest=True,
    )
    assert next_retest.probe is True


def test_late_old_revision_failure_cannot_pollute_new_revision():
    breaker = LlmCircuitBreaker(clock=Clock())
    old_permit = breaker.acquire(_key(revision="provider-revision-1"))
    new_key = _key(revision="provider-revision-2")

    breaker.record_failure(old_permit, CircuitFailure.FORBIDDEN)

    assert breaker.snapshot(old_permit.key).status is CircuitStatus.BLOCKED
    assert breaker.acquire(new_key)


def test_unauthorized_failure_requires_credential_revision():
    breaker = LlmCircuitBreaker(clock=Clock())
    permit = breaker.acquire(_key())

    with pytest.raises(ValueError, match="credential_revision_id"):
        breaker.record_failure(permit, CircuitFailure.UNAUTHORIZED)
