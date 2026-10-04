"""冻结 LLM 快照的唯一出站执行器。

旧 ``LlmClient`` 仅保留兼容的单次调用/解析能力；所有纳管快照必须经过
这里的准入、网关、有限重试、备用和熔断编排。数据库读取与尝试遥测都使用
独立短会话，因此任何 HTTP 请求都不会跨越数据库事务或锁。
"""

from __future__ import annotations

import asyncio
import json
import math
import random
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from hashlib import sha256
from typing import Any, AsyncContextManager, Awaitable, Callable, Literal, Protocol, Sequence

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.clients.provider_gateway import (
    BoundedResponse,
    ProviderGateway,
    ProviderHttpStatusError,
)
from app.database import AsyncSessionLocal
from app.llm.circuit_breaker import (
    CircuitBlocked,
    CircuitFailure,
    CircuitKey,
    CircuitStatus,
    LlmCircuitBreaker,
)
from app.llm.models import LlmCallMetrics, LlmCompletion, Message
from app.services.imports.llm_snapshot import LlmBindingSnapshot
from app.services.settings.call_telemetry import (
    CallTelemetryContext,
    observe_call,
    persist_attempt_records,
)
from app.services.settings.llm_bindings import (
    LlmExecutionTarget,
    load_llm_execution_target,
)
from app.services.settings.diagnostic_limits import (
    DiagnosticBudgetLimits,
    DiagnosticLimiter,
    DiagnosticPermit,
    diagnostic_request_hash,
    execute_diagnostic_attempt,
)
from app.utils.errors import BusinessError, ErrorCode


MAX_LLM_ATTEMPTS = 3
DEFAULT_LLM_DEADLINE_SECONDS = 30.0
MAX_LLM_INPUT_UNITS = 8_192
MAX_DIAGNOSTIC_OUTPUT_TOKENS = 2_048
_MAX_MANAGED_OUTPUT_TOKENS = 16_384
_CHAT_OPERATION = "chat"
_DIAGNOSTIC_LLM_OPERATION = "llm_playground"


@dataclass
class LlmCallContext:
    """Mutable accounting state shared by one logical LLM call.

    ``deadline`` is an absolute ``time.monotonic()`` deadline.  A persistent
    production runner restores ``attempts_used`` from its own checkpoint; the
    executor only advances it immediately before dispatch and can never reset
    it.  Budget/permit acquisition is deliberately represented explicitly
    rather than inferred from the purpose: B6 adds production reservations
    without making them consume the A5 diagnostic pool.
    """

    logical_call_id: uuid.UUID
    task_id: uuid.UUID | None = None
    diagnostic: bool = False
    deadline: float | None = None
    attempts_used: int = 0
    budget_scope: Literal["diagnostic", "production", "production_split"] = "production"
    explicit_retest: bool = False

    def __post_init__(self) -> None:
        if not isinstance(self.logical_call_id, uuid.UUID):
            raise ValueError("logical_call_id must be a UUID")
        if self.task_id is not None and not isinstance(self.task_id, uuid.UUID):
            raise ValueError("task_id must be a UUID")
        if not isinstance(self.diagnostic, bool) or not isinstance(self.explicit_retest, bool):
            raise ValueError("LLM call context flags must be boolean")
        if (
            isinstance(self.attempts_used, bool)
            or not isinstance(self.attempts_used, int)
            or not 0 <= self.attempts_used <= MAX_LLM_ATTEMPTS
        ):
            raise ValueError("attempts_used is outside the LLM attempt budget")
        if self.budget_scope not in {"diagnostic", "production", "production_split"}:
            raise ValueError("LLM budget scope is invalid")
        if self.diagnostic != (self.budget_scope == "diagnostic"):
            raise ValueError("LLM diagnostic flag and budget scope are inconsistent")
        if self.budget_scope == "production_split" and self.task_id is None:
            raise ValueError("Production split requires a task ID")
        if self.deadline is not None and (
            isinstance(self.deadline, bool)
            or not isinstance(self.deadline, (int, float))
            or not math.isfinite(self.deadline)
        ):
            raise ValueError("LLM deadline must be a finite monotonic timestamp")


class LlmExecutionAdmission(Protocol):
    """The short-session boundary around authorization and attempt telemetry."""

    async def load_target(
        self,
        snapshot: LlmBindingSnapshot,
        *,
        use_fallback: bool,
    ) -> LlmExecutionTarget:
        """Load an admitted target and release all DB state before HTTP."""

    async def persist_telemetry(self, telemetry: CallTelemetryContext) -> None:
        """Durably append one or more already-finished gateway attempts."""


class LlmDiagnosticDispatch(Protocol):
    """A5-backed dispatch capability scoped to one diagnostic logical call.

    Every real primary/retry dispatch receives an independent PostgreSQL A5
    reservation, while the Redis permit is held by the enclosing logical call.
    """

    async def dispatch(
        self,
        *,
        snapshot: LlmBindingSnapshot,
        call_context: LlmCallContext,
        input_units: int,
        max_output_tokens: int,
        attempt_id: uuid.UUID,
        invoke: Callable[[], Awaitable[BoundedResponse]],
        receipt_outcome: Callable[[BoundedResponse], str],
        usage_units: Callable[[BoundedResponse], int | None],
    ) -> BoundedResponse:
        """Reserve, dispatch and settle exactly one diagnostic attempt."""

    async def close(self) -> None:
        """Release the logical call's Redis permit or leave its bounded lease."""


class LlmDiagnosticAdmission(Protocol):
    """Trusted service factory for a diagnostic logical-call capability."""

    async def acquire(self, *, call_context: LlmCallContext) -> LlmDiagnosticDispatch:
        """Acquire one A5 permit before any diagnostic egress is admitted."""


class DatabaseLlmExecutionAdmission:
    """Production admission port backed by a fresh SQLAlchemy session per step."""

    def __init__(
        self,
        *,
        session_factory: Callable[[], AsyncContextManager[AsyncSession]] = AsyncSessionLocal,
    ) -> None:
        self._session_factory = session_factory

    async def load_target(
        self,
        snapshot: LlmBindingSnapshot,
        *,
        use_fallback: bool,
    ) -> LlmExecutionTarget:
        """用独立短会话读取执行目标；该会话在返回前回滚隐式读事务，HTTP 之前关闭。"""
        # The loader rolls back its implicit SELECT transaction before return;
        # the context manager then closes the dedicated session before HTTP.
        async with self._session_factory() as session:
            return await load_llm_execution_target(
                session,
                snapshot,
                use_fallback=use_fallback,
            )

    async def persist_telemetry(self, telemetry: CallTelemetryContext) -> None:
        """用独立会话追加写入调用尝试记录并提交，与准入读取和 HTTP 调用分开事务。"""
        # A6 append-only attempt records are committed separately from both the
        # preflight admission read and the outbound HTTP call.
        async with self._session_factory() as session:
            await persist_attempt_records(session, telemetry)
            await session.commit()


class DatabaseLlmDiagnosticAdmission:
    """A5 diagnostic budget adapter used only by trusted service handlers.

    ``actor_id`` and ``client_ip`` must be derived by the server from the
    authenticated Identity and ``trusted_client_ip(request)`` respectively;
    neither belongs in a public LLM request DTO.  One Redis permit is acquired
    for the entire logical call.  Each actual HTTP attempt receives a fresh
    PostgreSQL reservation/settlement in a separate short-lived session.
    """

    def __init__(
        self,
        *,
        limiter: DiagnosticLimiter,
        actor_id: uuid.UUID,
        client_ip: str | None,
        deadline: datetime,
        operation: str = _DIAGNOSTIC_LLM_OPERATION,
        limits: DiagnosticBudgetLimits | None = None,
        session_factory: Callable[[], AsyncContextManager[AsyncSession]] = AsyncSessionLocal,
    ) -> None:
        if not isinstance(actor_id, uuid.UUID):
            raise ValueError("diagnostic actor_id must be a UUID")
        if not isinstance(deadline, datetime) or deadline.tzinfo is None:
            raise ValueError("diagnostic deadline must be timezone-aware")
        if not isinstance(operation, str) or not operation:
            raise ValueError("diagnostic operation is invalid")
        self._limiter = limiter
        self._actor_id = actor_id
        self._client_ip = client_ip
        self._deadline = deadline.astimezone(timezone.utc)
        self._operation = operation
        self._limits = limits
        self._session_factory = session_factory

    async def acquire(self, *, call_context: LlmCallContext) -> LlmDiagnosticDispatch:
        """在诊断截止时间内取一个逻辑调用许可，超时按依赖不可用返回。"""
        remaining = (self._deadline - datetime.now(timezone.utc)).total_seconds()
        if remaining <= 0:
            raise BusinessError(ErrorCode.UPSTREAM_TIMEOUT, "LLM diagnostic deadline has elapsed")
        try:
            async with asyncio.timeout(remaining):
                permit = await asyncio.to_thread(
                    self._limiter.acquire,
                    actor_id=self._actor_id,
                    client_ip=self._client_ip,
                    deadline=self._deadline,
                )
        except TimeoutError:
            raise BusinessError(
                ErrorCode.DIAGNOSTIC_DEPENDENCY_UNAVAILABLE,
                "LLM diagnostic permit could not be acquired",
            ) from None
        return _DatabaseLlmDiagnosticDispatch(
            limiter=self._limiter,
            permit=permit,
            actor_id=self._actor_id,
            client_ip=self._client_ip,
            deadline=self._deadline,
            operation=self._operation,
            limits=self._limits,
            session_factory=self._session_factory,
            logical_call_id=call_context.logical_call_id,
        )


class _PermitBoundDiagnosticLimiter:
    """Lets A5 reserve each attempt without releasing a logical-call lease."""

    def __init__(
        self,
        *,
        limiter: DiagnosticLimiter,
        permit: DiagnosticPermit,
        actor_id: uuid.UUID,
        client_ip: str | None,
        deadline: datetime,
    ) -> None:
        self._limiter = limiter
        self._permit = permit
        self._actor_id = actor_id
        self._client_ip = client_ip
        self._deadline = deadline
        self._lost = False

    def acquire(
        self,
        *,
        actor_id: uuid.UUID,
        client_ip: str | None,
        deadline: datetime,
        owner_token: uuid.UUID | None = None,
    ) -> DiagnosticPermit:
        """校验调用方作用域后返回绑定的许可；所有权丢失即按依赖不可用拒绝。"""
        if (
            actor_id != self._actor_id
            or client_ip != self._client_ip
            or owner_token is not None
            or deadline.astimezone(timezone.utc) != self._deadline
        ):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "Diagnostic permit scope is invalid")
        if self._lost or not self.refresh(self._permit):
            raise BusinessError(
                ErrorCode.DIAGNOSTIC_DEPENDENCY_UNAVAILABLE,
                "Diagnostic permit ownership was lost",
            )
        return self._permit

    def refresh(self, permit: DiagnosticPermit) -> bool:
        """续租绑定的许可；许可不匹配或已丢失时返回 False。"""
        if permit != self._permit or self._lost:
            return False
        try:
            owned = self._limiter.refresh(permit)
        except BusinessError:
            self._lost = True
            raise
        self._lost = not owned
        return owned

    def release(self, permit: DiagnosticPermit) -> bool:
        """这里始终不释放许可：逻辑调用的许可由外层 dispatch 在重试结束后释放一次。"""
        # ``execute_diagnostic_attempt`` invokes release after every attempt.
        # The outer dispatch object owns the actual logical-call lease and
        # releases it exactly once after retries/backoff have stopped.
        return False


class _DatabaseLlmDiagnosticDispatch:
    """Permit-bound, per-egress A5 reservation adapter."""

    def __init__(
        self,
        *,
        limiter: DiagnosticLimiter,
        permit: DiagnosticPermit,
        actor_id: uuid.UUID,
        client_ip: str | None,
        deadline: datetime,
        operation: str,
        limits: DiagnosticBudgetLimits | None,
        session_factory: Callable[[], AsyncContextManager[AsyncSession]],
        logical_call_id: uuid.UUID,
    ) -> None:
        self._limiter = limiter
        self._permit = permit
        self._actor_id = actor_id
        self._client_ip = client_ip
        self._deadline = deadline
        self._operation = operation
        self._limits = limits
        self._session_factory = session_factory
        self._logical_call_id = logical_call_id
        self._attempt_limiter = _PermitBoundDiagnosticLimiter(
            limiter=limiter,
            permit=permit,
            actor_id=actor_id,
            client_ip=client_ip,
            deadline=deadline,
        )
        self._closed = False

    async def dispatch(
        self,
        *,
        snapshot: LlmBindingSnapshot,
        call_context: LlmCallContext,
        input_units: int,
        max_output_tokens: int,
        attempt_id: uuid.UUID,
        invoke: Callable[[], Awaitable[BoundedResponse]],
        receipt_outcome: Callable[[BoundedResponse], str],
        usage_units: Callable[[BoundedResponse], int | None],
    ) -> BoundedResponse:
        """用独立短会话执行一次诊断尝试的预留与结算，不跨 invoke 持有事务。"""
        if self._closed or call_context.logical_call_id != self._logical_call_id:
            raise BusinessError(
                ErrorCode.DIAGNOSTIC_DEPENDENCY_UNAVAILABLE,
                "LLM diagnostic dispatch capability is unavailable",
            )
        if not 0 < input_units <= MAX_LLM_INPUT_UNITS:
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "LLM diagnostic input is invalid")
        if not 0 < max_output_tokens <= MAX_DIAGNOSTIC_OUTPUT_TOKENS:
            raise BusinessError(
                ErrorCode.MODEL_NOT_CONFIGURED,
                "LLM diagnostic output limit is invalid",
            )
        units = input_units + max_output_tokens
        request_hash = diagnostic_request_hash(
            operation=self._operation,
            subject_id=snapshot.binding_id,
            config_version=snapshot.config_version,
            units=units,
        )
        # A5 holds no DB transaction across ``invoke``.  A separate short
        # session also prevents a Playground route's snapshot read from being
        # accidentally committed as part of the budget reservation.
        async with self._session_factory() as session:
            return await execute_diagnostic_attempt(
                session,
                limiter=self._attempt_limiter,
                actor_id=self._actor_id,
                client_ip=self._client_ip,
                logical_call_id=self._logical_call_id,
                request_hash=request_hash,
                units=units,
                deadline=self._deadline,
                invoke=invoke,
                receipt_outcome=receipt_outcome,
                usage_units=usage_units,
                attempt_id=attempt_id,
                limits=self._limits,
            )

    async def close(self) -> None:
        """幂等地释放逻辑调用许可；释放失败只保留原租约，不改变已完成的结果。"""
        if self._closed:
            return
        self._closed = True
        remaining = (self._deadline - datetime.now(timezone.utc)).total_seconds()
        if remaining <= 0:
            return
        try:
            async with asyncio.timeout(min(remaining, 1.0)):
                await asyncio.to_thread(self._limiter.release, self._permit)
        except (BusinessError, TimeoutError):
            # A failed cleanup leaves only the original bounded owner lease;
            # it must never turn a completed diagnostic result into success
            # after a failed new dispatch.
            return


class _FailureKind(StrEnum):
    RATE_LIMITED = "rate_limited"
    TEMPORARY = "temporary"
    TIMEOUT = "timeout"
    UNAUTHORIZED = "unauthorized"
    FORBIDDEN = "forbidden"
    TLS = "tls"
    OUTPUT_TRUNCATED = "output_truncated"
    REJECTED = "rejected"


class _FallbackReason(StrEnum):
    """Safe telemetry-only reason for the one approved fallback attempt."""

    PRIMARY_RATE_LIMITED = "primary_rate_limited"
    PRIMARY_TEMPORARY = "primary_temporary"
    PRIMARY_TIMEOUT = "primary_timeout"
    PRIMARY_CIRCUIT_OPEN = "primary_circuit_open"


@dataclass(frozen=True)
class _Failure:
    kind: _FailureKind
    retry_after_seconds: float | None = None

    @property
    def retry_limit(self) -> int:
        """按失败类型给出允许的重试次数：限流 2 次，临时与超时 1 次，其余 0 次。"""
        if self.kind is _FailureKind.RATE_LIMITED:
            return 2
        if self.kind in {
            _FailureKind.TEMPORARY,
            _FailureKind.TIMEOUT,
        }:
            return 1
        return 0

    @property
    def allows_fallback(self) -> bool:
        """判断该失败是否允许落到备用绑定：限流、临时与超时才允许。"""
        return self.kind in {
            _FailureKind.RATE_LIMITED,
            _FailureKind.TEMPORARY,
            _FailureKind.TIMEOUT,
        }


def _fallback_reason_for(failure: _Failure) -> str:
    if failure.kind is _FailureKind.RATE_LIMITED:
        return _FallbackReason.PRIMARY_RATE_LIMITED.value
    if failure.kind is _FailureKind.TIMEOUT:
        return _FallbackReason.PRIMARY_TIMEOUT.value
    return _FallbackReason.PRIMARY_TEMPORARY.value


def _failure_from_status(status_code: int, retry_after_seconds: float | None = None) -> _Failure:
    if status_code == 401:
        return _Failure(_FailureKind.UNAUTHORIZED)
    if status_code == 403:
        return _Failure(_FailureKind.FORBIDDEN)
    if status_code == 429:
        return _Failure(_FailureKind.RATE_LIMITED, retry_after_seconds)
    if status_code == 408 or 500 <= status_code <= 599:
        return _Failure(_FailureKind.TEMPORARY)
    return _Failure(_FailureKind.REJECTED)


def _classify_failure(error: Exception) -> _Failure:
    """Classify only safe error metadata; never examine provider bodies."""

    if isinstance(error, ProviderHttpStatusError):
        return _failure_from_status(error.response.status_code, error.retry_after_seconds)
    if isinstance(error, httpx.HTTPStatusError):
        return _failure_from_status(error.response.status_code)
    if isinstance(error, (TimeoutError, httpx.TimeoutException)):
        return _Failure(_FailureKind.TIMEOUT)
    if isinstance(error, ValueError) and str(error) == "tls_error":
        return _Failure(_FailureKind.TLS)
    if isinstance(error, ValueError) and str(error) == "response_too_large":
        return _Failure(_FailureKind.OUTPUT_TRUNCATED)
    if isinstance(error, (httpx.NetworkError, httpx.TransportError, OSError)):
        return _Failure(_FailureKind.TEMPORARY)
    return _Failure(_FailureKind.REJECTED)


def _record_circuit_failure(
    breaker: LlmCircuitBreaker,
    permit,
    failure: _Failure,
) -> None:
    if failure.kind in {
        _FailureKind.RATE_LIMITED,
        _FailureKind.TEMPORARY,
        _FailureKind.TIMEOUT,
    }:
        breaker.record_failure(permit, CircuitFailure.TRANSIENT)
    elif failure.kind is _FailureKind.UNAUTHORIZED:
        breaker.record_failure(permit, CircuitFailure.UNAUTHORIZED)
    elif failure.kind is _FailureKind.FORBIDDEN:
        breaker.record_failure(permit, CircuitFailure.FORBIDDEN)
    elif failure.kind is _FailureKind.TLS:
        breaker.record_failure(permit, CircuitFailure.TLS)


def _safe_execution_error(failure: _Failure) -> BusinessError:
    details: dict[str, object] = {
        "retryable": failure.kind in {
            _FailureKind.TIMEOUT, _FailureKind.RATE_LIMITED, _FailureKind.TEMPORARY,
        },
    }
    if failure.retry_after_seconds is not None:
        details["retry_after_ms"] = max(0, math.ceil(failure.retry_after_seconds * 1000))
    if failure.kind is _FailureKind.TIMEOUT:
        return BusinessError(ErrorCode.UPSTREAM_TIMEOUT, "LLM provider request timed out", details=details)
    if failure.kind is _FailureKind.RATE_LIMITED:
        return BusinessError(ErrorCode.LLM_SERVICE_UNAVAILABLE, "LLM provider rate limit is active", details=details)
    if failure.kind is _FailureKind.UNAUTHORIZED:
        return BusinessError(ErrorCode.LLM_SERVICE_UNAVAILABLE, "LLM provider authentication failed", details=details)
    if failure.kind is _FailureKind.FORBIDDEN:
        return BusinessError(ErrorCode.LLM_SERVICE_UNAVAILABLE, "LLM provider operation was rejected", details=details)
    if failure.kind is _FailureKind.TLS:
        return BusinessError(ErrorCode.LLM_SERVICE_UNAVAILABLE, "LLM provider TLS verification failed", details=details)
    if failure.kind is _FailureKind.OUTPUT_TRUNCATED:
        return BusinessError(
            ErrorCode.OUTPUT_TRUNCATED,
            "LLM provider response exceeded the bounded output limit",
            details=details,
        )
    if failure.kind is _FailureKind.REJECTED:
        return BusinessError(ErrorCode.UPSTREAM_ERROR, "LLM provider rejected the request", details=details)
    return BusinessError(ErrorCode.UPSTREAM_ERROR, "LLM provider is temporarily unavailable", details=details)


def _validated_messages(messages: Sequence[Message]) -> list[Message]:
    if not isinstance(messages, Sequence) or isinstance(messages, (str, bytes)):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "LLM messages are invalid")
    validated: list[Message] = []
    for message in messages:
        if not isinstance(message, dict):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "LLM messages are invalid")
        role, content = message.get("role"), message.get("content")
        if not isinstance(role, str) or not isinstance(content, str):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "LLM messages are invalid")
        validated.append({"role": role, "content": content})
    if not validated:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "LLM messages are empty")
    return validated


def _input_units(prompt_repr: str) -> int:
    """Conservative UTF-8 accounting when no provider tokenizer is trusted."""

    units = len(prompt_repr.encode("utf-8"))
    if units > MAX_LLM_INPUT_UNITS:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "LLM input exceeds the managed context limit",
        )
    return units


def _chat_response_is_valid(payload: object) -> bool:
    """Validate only the minimal chat contract without retaining its body."""

    try:
        choices = payload["choices"] if isinstance(payload, dict) else None
        message = choices[0]["message"] if isinstance(choices, list) else None
        content = message["content"] if isinstance(message, dict) else None
    except (IndexError, KeyError, TypeError):
        return False
    return isinstance(content, str)


def _response_usage_units(response: BoundedResponse) -> int | None:
    payload = response.payload
    usage = payload.get("usage") if isinstance(payload, dict) else None
    total_tokens = usage.get("total_tokens") if isinstance(usage, dict) else None
    if isinstance(total_tokens, int) and not isinstance(total_tokens, bool) and total_tokens >= 0:
        return total_tokens
    return None


def _diagnostic_receipt_outcome(response: BoundedResponse) -> str:
    return "succeeded" if _chat_response_is_valid(response.payload) else "upstream_invalid_response"


def _request_payload(
    target: LlmExecutionTarget,
    messages: list[Message],
    *,
    diagnostic: bool,
) -> tuple[dict[str, object], int]:
    parameters = target.parameters
    temperature = parameters.get("temperature")
    max_tokens = parameters.get("max_tokens")
    timeout_seconds = parameters.get("timeout_seconds")
    response_format = parameters.get("response_format")
    if (
        isinstance(temperature, bool)
        or not isinstance(temperature, (int, float))
        or not math.isfinite(float(temperature))
        or not 0 <= float(temperature) <= 2
        or isinstance(max_tokens, bool)
        or not isinstance(max_tokens, int)
        or not 1 <= max_tokens <= _MAX_MANAGED_OUTPUT_TOKENS
        or isinstance(timeout_seconds, bool)
        or not isinstance(timeout_seconds, int)
        or timeout_seconds < 1
        or response_format != {"type": "json_object"}
    ):
        raise BusinessError(
            ErrorCode.MODEL_NOT_CONFIGURED,
            "Frozen LLM parameters are invalid",
        )
    effective_max_tokens = min(max_tokens, MAX_DIAGNOSTIC_OUTPUT_TOKENS) if diagnostic else max_tokens
    return {
        "model": target.model,
        "messages": messages,
        "temperature": float(temperature),
        "max_tokens": effective_max_tokens,
        "response_format": {"type": "json_object"},
    }, timeout_seconds


def _prompt_metrics(
    *,
    snapshot: LlmBindingSnapshot,
    target: LlmExecutionTarget,
    prompt_repr: str,
    duration_ms: float,
    response: BoundedResponse,
) -> LlmCallMetrics:
    payload = response.payload
    usage = payload.get("usage") if isinstance(payload, dict) else None
    usage = usage if isinstance(usage, dict) else {}

    def usage_integer(name: str) -> int | None:
        value = usage.get(name)
        return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None

    cached_tokens = None
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict):
        value = details.get("cached_tokens")
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            cached_tokens = value
    return LlmCallMetrics(
        role=snapshot.purpose,
        model=target.model,
        prompt_version=target.prompt_version,
        prompt_hash=sha256(prompt_repr.encode("utf-8")).hexdigest(),
        prompt_chars=len(prompt_repr),
        status_code=response.status_code,
        duration_ms=max(0.0, duration_ms),
        prompt_tokens=usage_integer("prompt_tokens"),
        completion_tokens=usage_integer("completion_tokens"),
        total_tokens=usage_integer("total_tokens"),
        cached_tokens=cached_tokens,
        # A6 is the durable telemetry contract.  Do not revive usage JSON or
        # provider identifiers in legacy-style call-log payloads.
        usage_json=None,
    )


def _completion_from_response(
    *,
    snapshot: LlmBindingSnapshot,
    target: LlmExecutionTarget,
    prompt_repr: str,
    started_at: float,
    now: Callable[[], float],
    response: BoundedResponse,
) -> LlmCompletion:
    payload = response.payload
    if not _chat_response_is_valid(payload):
        raise BusinessError(
            ErrorCode.UPSTREAM_ERROR,
            "LLM provider response did not match the chat completion contract",
            details={"retryable": False},
        )
    # The validator above established the nested mapping/list/string contract;
    # repeat only the trusted indexing required to return the in-memory value.
    content = payload["choices"][0]["message"]["content"]
    assert isinstance(content, str)
    return LlmCompletion(
        content=content,
        output_truncated=payload["choices"][0].get("finish_reason") == "length",
        metrics=_prompt_metrics(
            snapshot=snapshot,
            target=target,
            prompt_repr=prompt_repr,
            duration_ms=(now() - started_at) * 1000,
            response=response,
        ),
    )


def _retry_delay(
    failure: _Failure,
    *,
    retry_index: int,
    jitter: Callable[[float], float],
) -> float:
    # Exponential backoff with bounded jitter.  Retry-After is a lower bound,
    # never an opaque header propagated outside the gateway.
    base = min(4.0, 0.5 * (2 ** retry_index))
    jitter_seconds = jitter(base * 0.1)
    if not isinstance(jitter_seconds, (int, float)) or not math.isfinite(jitter_seconds):
        jitter_seconds = 0.0
    delay = max(0.0, base + max(0.0, float(jitter_seconds)))
    if failure.retry_after_seconds is not None:
        delay = max(delay, failure.retry_after_seconds)
    return delay


def _fallback_allowed(snapshot: LlmBindingSnapshot, call_context: LlmCallContext) -> bool:
    return (
        snapshot.purpose == "llm_analyzer"
        and snapshot.fallback is not None
        and not call_context.diagnostic
        and call_context.budget_scope != "diagnostic"
    )


_DEFAULT_CIRCUIT_BREAKER = LlmCircuitBreaker()


class LlmExecutor:
    """State-free orchestration around a pluggable safe admission port."""

    def __init__(
        self,
        *,
        admission: LlmExecutionAdmission | None = None,
        gateway: ProviderGateway | None = None,
        circuit_breaker: LlmCircuitBreaker | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Any] = asyncio.sleep,
        jitter: Callable[[float], float] | None = None,
    ) -> None:
        self._admission = admission or DatabaseLlmExecutionAdmission()
        self._gateway = gateway or ProviderGateway()
        self._circuit_breaker = circuit_breaker or _DEFAULT_CIRCUIT_BREAKER
        self._clock = clock
        self._sleep = sleep
        self._jitter = jitter or (lambda upper: random.uniform(0.0, upper))

    def _deadline(self, call_context: LlmCallContext) -> float:
        deadline = call_context.deadline
        if deadline is None:
            # Interactive callers get the documented LLM hard cap; durable
            # workers should still pass their pre-reserved absolute deadline.
            deadline = self._clock() + DEFAULT_LLM_DEADLINE_SECONDS
            call_context.deadline = deadline
        if deadline <= self._clock():
            raise BusinessError(ErrorCode.UPSTREAM_TIMEOUT, "LLM call deadline has elapsed")
        return deadline

    async def _load_target(
        self,
        snapshot: LlmBindingSnapshot,
        *,
        use_fallback: bool,
        deadline: float,
    ) -> LlmExecutionTarget:
        remaining = deadline - self._clock()
        if remaining <= 0:
            raise BusinessError(ErrorCode.UPSTREAM_TIMEOUT, "LLM call deadline has elapsed")
        try:
            async with asyncio.timeout(remaining):
                target = await self._admission.load_target(
                    snapshot,
                    use_fallback=use_fallback,
                )
        except TimeoutError:
            # DB admission timing out is not an upstream failure eligible for a
            # backup request.  Fail closed before the first egress.
            raise BusinessError(
                ErrorCode.CONFIG_UNAVAILABLE,
                "LLM execution admission timed out",
            ) from None
        if target.is_fallback is not use_fallback:
            raise BusinessError(
                ErrorCode.CONFIG_UNAVAILABLE,
                "LLM execution target selection is inconsistent",
            )
        return target

    async def _dispatch_attempt(
        self,
        *,
        snapshot: LlmBindingSnapshot,
        target: LlmExecutionTarget,
        payload: dict[str, object],
        target_timeout_seconds: int,
        call_context: LlmCallContext,
        deadline: float,
        permit,
        input_units: int,
        fallback_reason: str | None,
        diagnostic_dispatch: LlmDiagnosticDispatch | None,
        logical_telemetry: CallTelemetryContext,
    ) -> BoundedResponse:
        attempt_deadline = min(deadline, self._clock() + target_timeout_seconds)
        if attempt_deadline <= self._clock():
            raise BusinessError(ErrorCode.UPSTREAM_TIMEOUT, "LLM call deadline has elapsed")
        max_output_tokens = payload.get("max_tokens")
        if isinstance(max_output_tokens, bool) or not isinstance(max_output_tokens, int):
            raise BusinessError(ErrorCode.MODEL_NOT_CONFIGURED, "Frozen LLM parameters are invalid")
        telemetry = CallTelemetryContext(
            logical_call_id=call_context.logical_call_id,
            purpose=snapshot.purpose,
            binding_id=snapshot.binding_id,
            revision_id=target.provider_revision_id,
            model=target.model,
            operation=(
                "production_split"
                if call_context.budget_scope == "production_split"
                else "llm_playground" if call_context.diagnostic else "production_chat"
            ),
            fallback_reason=fallback_reason if target.is_fallback else None,
            task_id=call_context.task_id,
        )
        attempt_id = uuid.uuid4()
        gateway_error: Exception | None = None
        response: BoundedResponse | None = None

        async def invoke_gateway() -> BoundedResponse:
            # Advance immediately before the actual gateway dispatch.  An A5
            # limit/ledger denial is not an egress attempt; cancellation after
            # this point can still have an unknown provider outcome and never
            # creates a free retry.
            call_context.attempts_used += 1
            return await self._gateway.request(
                target.endpoint,
                _CHAT_OPERATION,
                payload,
                target.api_key,
                attempt_deadline,
                telemetry=telemetry,
                telemetry_attempt_id=attempt_id,
                response_validator=_chat_response_is_valid,
            )

        try:
            if diagnostic_dispatch is None:
                response = await invoke_gateway()
            else:
                response = await diagnostic_dispatch.dispatch(
                    snapshot=snapshot,
                    call_context=call_context,
                    input_units=input_units,
                    max_output_tokens=max_output_tokens,
                    attempt_id=attempt_id,
                    invoke=invoke_gateway,
                    receipt_outcome=_diagnostic_receipt_outcome,
                    usage_units=_response_usage_units,
                )
        except Exception as exc:  # Gateway has already redacted upstream data.
            gateway_error = exc
            if not isinstance(exc, BusinessError):
                _record_circuit_failure(
                    self._circuit_breaker,
                    permit,
                    _classify_failure(exc),
                )
        else:
            # A completed HTTP exchange closes a temporary circuit even if the
            # caller subsequently rejects the response contract.
            self._circuit_breaker.record_success(permit)
        finally:
            logical_telemetry.attempts_recorded += telemetry.attempts_recorded
            if telemetry.attempts_recorded:
                logical_telemetry.model = telemetry.model
                logical_telemetry.revision_id = telemetry.revision_id
                logical_telemetry.fallback_reason = telemetry.fallback_reason
            try:
                await self._admission.persist_telemetry(telemetry)
            except BusinessError:
                raise
            except Exception:
                # Telemetry is part of the security/audit contract; never make
                # a real egress appear successful when its record is missing.
                raise BusinessError(
                    ErrorCode.CALL_TELEMETRY_UNAVAILABLE,
                    "LLM call telemetry could not be persisted",
                ) from None
        if gateway_error is not None:
            raise gateway_error
        assert response is not None
        return response

    async def execute_llm(
        self,
        snapshot: LlmBindingSnapshot,
        messages: Sequence[Message],
        call_context: LlmCallContext,
    ) -> LlmCompletion:
        """Execute one production snapshot with a shared deadline/attempt cap."""

        return await self._observe(
            snapshot, call_context,
            lambda telemetry: self._execute(snapshot, messages, call_context, diagnostic_dispatch=None, logical_telemetry=telemetry),
        )

    async def _observe(self, snapshot, call_context, invoke):
        if not isinstance(snapshot, LlmBindingSnapshot) or not isinstance(call_context, LlmCallContext):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "LLM call context is invalid")
        telemetry = CallTelemetryContext(
            logical_call_id=call_context.logical_call_id, purpose=snapshot.purpose,
            model=snapshot.model, binding_id=snapshot.binding_id, revision_id=snapshot.provider_revision_id,
            task_id=call_context.task_id,
            operation="production_split" if call_context.budget_scope == "production_split" else "llm_playground" if call_context.diagnostic else "production_chat",
        )
        async def persist(value):
            try:
                await self._admission.persist_telemetry(value)
            except BusinessError:
                raise
            except Exception:
                raise BusinessError(ErrorCode.CALL_TELEMETRY_UNAVAILABLE, "LLM call telemetry could not be persisted") from None
        return await observe_call(telemetry, lambda: invoke(telemetry), persist, clock=self._clock)

    async def execute_llm_diagnostic(
        self,
        snapshot: LlmBindingSnapshot,
        messages: Sequence[Message],
        call_context: LlmCallContext,
        *,
        diagnostic_admission: LlmDiagnosticAdmission,
    ) -> LlmCompletion:
        """Execute a service-owned diagnostic call through A5 per attempt."""

        if diagnostic_admission is None:
            raise BusinessError(
                ErrorCode.DIAGNOSTIC_DEPENDENCY_UNAVAILABLE,
                "LLM diagnostic admission is required",
            )
        if not isinstance(call_context, LlmCallContext):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "LLM call context is invalid")
        if not call_context.diagnostic or call_context.budget_scope != "diagnostic":
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR,
                "LLM diagnostic context is inconsistent",
            )
        async def invoke(telemetry):
            diagnostic_dispatch = await diagnostic_admission.acquire(call_context=call_context)
            try:
                return await self._execute(
                    snapshot, messages, call_context,
                    diagnostic_dispatch=diagnostic_dispatch, logical_telemetry=telemetry,
                )
            finally:
                await diagnostic_dispatch.close()
        return await self._observe(snapshot, call_context, invoke)

    async def execute_llm_production_split(
        self, snapshot, messages, call_context, *, split_admission
    ):
        """Only durable split jobs can supply this separate budget capability."""
        if (
            not isinstance(call_context, LlmCallContext)
            or call_context.budget_scope != "production_split"
            or call_context.diagnostic
        ):
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR, "Production split context is inconsistent"
            )
        if split_admission is None:
            raise BusinessError(
                ErrorCode.SPLIT_DEPENDENCY_UNAVAILABLE,
                "Production split budget admission is required",
            )
        async def invoke(telemetry):
            self._deadline(call_context)
            dispatch = await split_admission.acquire(call_context=call_context)
            try:
                return await self._execute(
                    snapshot, messages, call_context, diagnostic_dispatch=dispatch, logical_telemetry=telemetry,
                )
            finally:
                await dispatch.close()
        return await self._observe(snapshot, call_context, invoke)

    async def _execute(
        self,
        snapshot: LlmBindingSnapshot,
        messages: Sequence[Message],
        call_context: LlmCallContext,
        *,
        diagnostic_dispatch: LlmDiagnosticDispatch | None,
        logical_telemetry: CallTelemetryContext,
    ) -> LlmCompletion:
        """Shared orchestration; diagnostic dispatch is A5-gated per attempt."""

        if not isinstance(snapshot, LlmBindingSnapshot):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "LLM snapshot is invalid")
        if not isinstance(call_context, LlmCallContext):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "LLM call context is invalid")
        if diagnostic_dispatch is None:
            if call_context.diagnostic or call_context.budget_scope != "production":
                raise BusinessError(
                    ErrorCode.VALIDATION_ERROR,
                    "Diagnostic LLM calls require the dedicated A5 entrypoint",
                )
        elif call_context.budget_scope not in {"diagnostic", "production_split"}:
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR,
                "LLM diagnostic context is inconsistent",
            )
        deadline = self._deadline(call_context)
        validated_messages = _validated_messages(messages)
        prompt_repr = json.dumps(validated_messages, ensure_ascii=False, separators=(",", ":"))
        input_units = _input_units(prompt_repr)
        started_at = self._clock()
        use_fallback = False
        retries_on_target = 0
        fallback_reason: str | None = None

        while call_context.attempts_used < MAX_LLM_ATTEMPTS:
            deadline = self._deadline(call_context)
            target = await self._load_target(
                snapshot,
                use_fallback=use_fallback,
                deadline=deadline,
            )
            payload, target_timeout_seconds = _request_payload(
                target,
                validated_messages,
                diagnostic=call_context.diagnostic,
            )
            if call_context.budget_scope == "production_split":
                output_limit = getattr(diagnostic_dispatch, "output_limit", None)
                if type(output_limit) is not int or not 0 < output_limit <= 4096:
                    raise BusinessError(
                        ErrorCode.SPLIT_DEPENDENCY_UNAVAILABLE,
                        "Production output budget is unavailable",
                    )
                payload["max_tokens"] = min(payload["max_tokens"], output_limit)
            circuit_key = CircuitKey(
                str(target.provider_revision_id),
                _CHAT_OPERATION,
                target.model,
            )
            try:
                permit = self._circuit_breaker.acquire(
                    circuit_key,
                    credential_revision_id=str(target.provider_revision_id),
                    explicit_retest=call_context.explicit_retest,
                )
            except CircuitBlocked as blocked:
                temporary_block = blocked.status in {CircuitStatus.OPEN, CircuitStatus.HALF_OPEN}
                if (
                    temporary_block
                    and not use_fallback
                    and _fallback_allowed(snapshot, call_context)
                ):
                    use_fallback = True
                    retries_on_target = 0
                    fallback_reason = _FallbackReason.PRIMARY_CIRCUIT_OPEN.value
                    continue
                details = {"retryable": temporary_block}
                if blocked.retry_after_seconds is not None:
                    details["retry_after_ms"] = max(0, math.ceil(blocked.retry_after_seconds * 1000))
                raise BusinessError(
                    ErrorCode.LLM_SERVICE_UNAVAILABLE,
                    "LLM provider circuit is unavailable",
                    details=details,
                ) from None

            try:
                response = await self._dispatch_attempt(
                    snapshot=snapshot,
                    target=target,
                    payload=payload,
                    target_timeout_seconds=target_timeout_seconds,
                    call_context=call_context,
                    deadline=deadline,
                    permit=permit,
                    input_units=input_units,
                    fallback_reason=fallback_reason,
                    diagnostic_dispatch=diagnostic_dispatch,
                    logical_telemetry=logical_telemetry,
                )
            except BusinessError:
                # Admission, safety-gateway and telemetry errors are local
                # fail-closed conditions, never a reason to use a backup.
                raise
            except Exception as exc:
                failure = _classify_failure(exc)
                can_retry = (
                    not use_fallback
                    and retries_on_target < failure.retry_limit
                    and call_context.attempts_used < MAX_LLM_ATTEMPTS
                )
                if can_retry:
                    delay = _retry_delay(
                        failure,
                        retry_index=retries_on_target,
                        jitter=self._jitter,
                    )
                    if self._clock() + delay < deadline:
                        retries_on_target += 1
                        await self._sleep(delay)
                        continue
                if (
                    not use_fallback
                    and failure.allows_fallback
                    and _fallback_allowed(snapshot, call_context)
                    and call_context.attempts_used < MAX_LLM_ATTEMPTS
                ):
                    use_fallback = True
                    retries_on_target = 0
                    fallback_reason = _fallback_reason_for(failure)
                    continue
                raise _safe_execution_error(failure) from None

            return _completion_from_response(
                snapshot=snapshot,
                target=target,
                prompt_repr=prompt_repr,
                started_at=started_at,
                now=self._clock,
                response=response,
            )

        raise BusinessError(
            ErrorCode.LLM_SERVICE_UNAVAILABLE,
            "LLM call attempt budget is exhausted",
        )


async def execute_llm(
    snapshot: LlmBindingSnapshot,
    messages: Sequence[Message],
    call_context: LlmCallContext,
    *,
    admission: LlmExecutionAdmission | None = None,
    gateway: ProviderGateway | None = None,
    circuit_breaker: LlmCircuitBreaker | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Any] = asyncio.sleep,
    jitter: Callable[[float], float] | None = None,
) -> LlmCompletion:
    """Async production entrypoint; diagnostic contexts are rejected here."""

    return await LlmExecutor(
        admission=admission,
        gateway=gateway,
        circuit_breaker=circuit_breaker,
        clock=clock,
        sleep=sleep,
        jitter=jitter,
    ).execute_llm(snapshot, messages, call_context)


async def execute_llm_diagnostic(
    snapshot: LlmBindingSnapshot,
    messages: Sequence[Message],
    call_context: LlmCallContext,
    *,
    diagnostic_admission: LlmDiagnosticAdmission,
    admission: LlmExecutionAdmission | None = None,
    gateway: ProviderGateway | None = None,
    circuit_breaker: LlmCircuitBreaker | None = None,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], Any] = asyncio.sleep,
    jitter: Callable[[float], float] | None = None,
) -> LlmCompletion:
    """A5-gated async entrypoint for a trusted diagnostic service handler."""

    return await LlmExecutor(
        admission=admission,
        gateway=gateway,
        circuit_breaker=circuit_breaker,
        clock=clock,
        sleep=sleep,
        jitter=jitter,
    ).execute_llm_diagnostic(
        snapshot,
        messages,
        call_context,
        diagnostic_admission=diagnostic_admission,
    )


# An explicit alias keeps sync-worker call sites readable without creating a
# second implementation or a second retry policy.
execute_llm_async = execute_llm


def execute_llm_sync(
    snapshot: LlmBindingSnapshot,
    messages: Sequence[Message],
    call_context: LlmCallContext,
    **kwargs: Any,
) -> LlmCompletion:
    """Synchronous convenience entrypoint for workers and CLI commands only."""

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(execute_llm(snapshot, messages, call_context, **kwargs))
    raise RuntimeError("Use execute_llm inside an asynchronous context")
