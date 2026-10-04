"""LLM 出站调用的进程内熔断器。

状态只按不可变的 provider revision 归属。因此旧配置中迟到的失败只会写回
旧 revision 的状态，不能影响已切换到新 revision 的请求。该对象不持久化，
多进程一致性由调用方的配置/准入检查保障。
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from enum import StrEnum
from typing import Callable


class CircuitFailure(StrEnum):
    """调用方归类后的、不会携带上游响应内容的失败类型。"""

    TRANSIENT = "transient"
    UNAUTHORIZED = "unauthorized"
    FORBIDDEN = "forbidden"
    TLS = "tls"


class CircuitStatus(StrEnum):
    """熔断状态枚举：关闭/打开/半开/阻断。"""
    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"
    BLOCKED = "blocked"


@dataclass(frozen=True)
class CircuitKey:
    """一个模型出站操作的稳定熔断键。"""

    provider_revision_id: str
    operation: str
    model: str

    def __post_init__(self) -> None:
        if not all((self.provider_revision_id, self.operation, self.model)):
            raise ValueError("CircuitKey fields must not be empty")


@dataclass(frozen=True)
class CircuitPermit:
    """``acquire`` 成功后的调用许可，必须原样交给结果记录方法。"""

    key: CircuitKey
    credential_revision_id: str | None
    scope: tuple[str, ...]
    generation: int
    probe: bool
    explicit_retest: bool


@dataclass(frozen=True)
class CircuitSnapshot:
    """供诊断和单测使用的最小状态视图。"""

    status: CircuitStatus
    consecutive_failures: int
    retry_after_seconds: float | None


class CircuitBlocked(RuntimeError):
    """当前调用不应出站；不会包含凭据或上游错误详情。"""

    def __init__(self, status: CircuitStatus, retry_after_seconds: float | None = None) -> None:
        self.status = status
        self.retry_after_seconds = retry_after_seconds
        super().__init__(f"LLM circuit is {status.value}")


@dataclass
class _State:
    status: CircuitStatus = CircuitStatus.CLOSED
    consecutive_failures: int = 0
    opened_until: float | None = None
    probe_in_flight: bool = False
    generation: int = 0


class LlmCircuitBreaker:
    """小型、可注入时钟的 LLM 熔断器。

    临时失败以 ``(provider revision, operation, model)`` 计数；401 以
    credential revision 计数，403/TLS 则以 operation/model 计数。401、403
    和 TLS 均不会因时间流逝自动恢复，只有 ``explicit_retest=True`` 的成功
    调用（或使用新的 revision 键）才能恢复。
    """

    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        failure_threshold: int = 5,
        open_seconds: float = 30.0,
    ) -> None:
        if failure_threshold < 1:
            raise ValueError("failure_threshold must be positive")
        if open_seconds <= 0:
            raise ValueError("open_seconds must be positive")
        self._clock = clock
        self._failure_threshold = failure_threshold
        self._open_seconds = open_seconds
        self._states: dict[tuple[str, ...], _State] = {}

    @staticmethod
    def _operation_scope(key: CircuitKey) -> tuple[str, ...]:
        return ("operation", key.provider_revision_id, key.operation, key.model)

    @staticmethod
    def _credential_scope(key: CircuitKey, credential_revision_id: str) -> tuple[str, ...]:
        return ("credential", key.provider_revision_id, credential_revision_id)

    def _state(self, scope: tuple[str, ...]) -> _State:
        return self._states.setdefault(scope, _State())

    def acquire(
        self,
        key: CircuitKey,
        *,
        credential_revision_id: str | None = None,
        explicit_retest: bool = False,
    ) -> CircuitPermit:
        """领取一次出站许可，熔断时抛出 :class:`CircuitBlocked`。

        管理端受控重测传 ``explicit_retest=True``。它可以尝试被 401/403/TLS
        阻断的目标，但同一阻断范围仍只允许一个探针。
        """

        credential_scope = (
            self._credential_scope(key, credential_revision_id)
            if credential_revision_id is not None
            else None
        )
        credential_state = self._states.get(credential_scope) if credential_scope is not None else None
        if credential_scope is not None and credential_state is not None and credential_state.status is not CircuitStatus.CLOSED:
            permit = self._acquire_scope(
                key, credential_revision_id, credential_scope, explicit_retest,
            )
            if permit is not None:
                return permit
        return self._acquire_scope(
            key, credential_revision_id, self._operation_scope(key), explicit_retest,
        ) or self._unreachable()

    @staticmethod
    def _unreachable() -> CircuitPermit:
        raise RuntimeError("Circuit acquisition unexpectedly returned no permit")

    def _acquire_scope(
        self,
        key: CircuitKey,
        credential_revision_id: str | None,
        scope: tuple[str, ...],
        explicit_retest: bool,
    ) -> CircuitPermit | None:
        state = self._state(scope)
        now = self._clock()
        if state.status is CircuitStatus.OPEN:
            assert state.opened_until is not None
            if now < state.opened_until:
                raise CircuitBlocked(CircuitStatus.OPEN, state.opened_until - now)
            if state.probe_in_flight:
                raise CircuitBlocked(CircuitStatus.HALF_OPEN)
            state.status = CircuitStatus.HALF_OPEN
            state.probe_in_flight = True
            state.generation += 1
            return CircuitPermit(key, credential_revision_id, scope, state.generation, True, False)
        if state.status is CircuitStatus.HALF_OPEN:
            raise CircuitBlocked(CircuitStatus.HALF_OPEN)
        if state.status is CircuitStatus.BLOCKED:
            if not explicit_retest:
                raise CircuitBlocked(CircuitStatus.BLOCKED)
            if state.probe_in_flight:
                raise CircuitBlocked(CircuitStatus.BLOCKED)
            state.probe_in_flight = True
            state.generation += 1
            return CircuitPermit(key, credential_revision_id, scope, state.generation, True, True)
        return CircuitPermit(key, credential_revision_id, scope, state.generation, False, False)

    def record_success(self, permit: CircuitPermit) -> None:
        """记录成功；永久阻断只会由显式重测的成功结果解除。"""

        state = self._states.get(permit.scope)
        if state is None or state.generation != permit.generation:
            return
        if state.status is CircuitStatus.BLOCKED:
            if not permit.explicit_retest:
                return
            state.status = CircuitStatus.CLOSED
            state.consecutive_failures = 0
            state.opened_until = None
            state.probe_in_flight = False
            state.generation += 1
            return
        if state.status is CircuitStatus.HALF_OPEN:
            if not permit.probe:
                return
            state.status = CircuitStatus.CLOSED
            state.consecutive_failures = 0
            state.opened_until = None
            state.probe_in_flight = False
            state.generation += 1
            return
        if state.status is CircuitStatus.CLOSED:
            state.consecutive_failures = 0

    def record_failure(self, permit: CircuitPermit, failure: CircuitFailure) -> None:
        """记录已归类失败；迟到许可或旧 revision 的结果会被忽略。"""

        if failure is CircuitFailure.UNAUTHORIZED:
            if permit.credential_revision_id is None:
                raise ValueError("credential_revision_id is required for unauthorized failures")
            # A 401 from an operation probe must also release the operation's
            # half-open slot.  The credential scope is blocked below, but the
            # operation scope is otherwise unrelated and would remain stuck
            # in HALF_OPEN after the credential retest succeeds.
            self._cancel_half_open_probe(permit)
            scope = self._credential_scope(permit.key, permit.credential_revision_id)
            self._block(scope)
            return
        if failure in {CircuitFailure.FORBIDDEN, CircuitFailure.TLS}:
            # An explicit credential retest can itself reveal a narrower 403
            # or TLS problem.  Preserve its credential block, but release the
            # in-flight credential probe so a later explicitly authorized
            # retest is possible instead of leaving that scope stuck forever.
            self._release_blocked_probe(permit)
            self._block(self._operation_scope(permit.key))
            return
        self._record_transient(permit)

    def _cancel_half_open_probe(self, permit: CircuitPermit) -> None:
        """Release a matching probe without treating its failure as transient.

        Permanent failures are recorded in their broader block scope.  When a
        probe was acquired from a narrower scope (for example the operation
        scope for a 401), that broader scope must not retain an in-flight
        marker after the result is handled.
        """

        state = self._states.get(permit.scope)
        if state is None or state.generation != permit.generation:
            return
        if state.status is not CircuitStatus.HALF_OPEN or not permit.probe:
            return
        state.status = CircuitStatus.CLOSED
        state.consecutive_failures = 0
        state.opened_until = None
        state.probe_in_flight = False
        state.generation += 1

    def _release_blocked_probe(self, permit: CircuitPermit) -> None:
        """Release an explicit permanent-failure probe without closing its block."""

        state = self._states.get(permit.scope)
        if state is None or state.generation != permit.generation:
            return
        if state.status is CircuitStatus.BLOCKED and permit.explicit_retest:
            state.probe_in_flight = False
            state.generation += 1

    def _block(self, scope: tuple[str, ...]) -> None:
        state = self._state(scope)
        state.status = CircuitStatus.BLOCKED
        state.consecutive_failures = 0
        state.opened_until = None
        state.probe_in_flight = False
        state.generation += 1

    def _record_transient(self, permit: CircuitPermit) -> None:
        state = self._states.get(permit.scope)
        if state is None or state.generation != permit.generation:
            return
        now = self._clock()
        if state.status is CircuitStatus.HALF_OPEN:
            if not permit.probe:
                return
            self._open(state, now)
            return
        if state.status is not CircuitStatus.CLOSED:
            return
        state.consecutive_failures += 1
        if state.consecutive_failures >= self._failure_threshold:
            self._open(state, now)

    def _open(self, state: _State, now: float) -> None:
        state.status = CircuitStatus.OPEN
        state.opened_until = now + self._open_seconds
        state.probe_in_flight = False
        state.generation += 1

    def snapshot(
        self,
        key: CircuitKey,
        *,
        credential_revision_id: str | None = None,
    ) -> CircuitSnapshot:
        """返回当前可观测状态；优先呈现 credential 级 401 阻断。"""

        scopes = [self._operation_scope(key)]
        if credential_revision_id is not None:
            scopes.insert(0, self._credential_scope(key, credential_revision_id))
        now = self._clock()
        for scope in scopes:
            state = self._states.get(scope)
            if state is None or state.status is CircuitStatus.CLOSED:
                continue
            retry_after = (
                max(0.0, state.opened_until - now)
                if state.status is CircuitStatus.OPEN and state.opened_until is not None
                else None
            )
            return CircuitSnapshot(state.status, state.consecutive_failures, retry_after)
        return CircuitSnapshot(CircuitStatus.CLOSED, 0, None)
