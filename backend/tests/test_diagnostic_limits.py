"""诊断预算账本和 Redis 分布式许可的真实依赖回归。"""

from __future__ import annotations

import asyncio
import hashlib
import os
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier, Lock

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import create_engine, select, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.api.dependencies import Identity, UserRole
from app.clients.provider_gateway import BoundedResponse, ProviderConnectionProbe
from app.config import settings
from app.llm.execution import DatabaseLlmDiagnosticAdmission, LlmCallContext
from app.models import (
    DiagnosticBudgetAttempt,
    DiagnosticBudgetCounter,
    ModelProvider,
)
from app.services.imports.llm_snapshot import LlmBindingSnapshot
from app.services.settings.diagnostic_limits import (
    GLOBAL_SUBJECT_ID,
    BudgetReservation,
    DiagnosticBudgetLimits,
    DiagnosticLimiter,
    DiagnosticPermit,
    diagnostic_receipt_hash,
    execute_diagnostic_attempt,
    mark_attempt_dispatching,
    recover_expired_reserved_attempt,
    release_reserved_attempt,
    resolve_trusted_client_ip,
    reserve_attempt,
    settle_attempt,
)
from app.utils.errors import BusinessError, ErrorCode
from app.services.secrets import encrypt_secret
from app.services.settings.model_providers import test_model_provider as run_model_provider_test
from tests.conftest import TEST_DB_SYNC_URL, TestSessionLocal, USER_ID
import app.services.settings.diagnostic_limits as diagnostic_limits_module


pytestmark = pytest.mark.usefixtures("clean_business_tables")
LIMITS = DiagnosticBudgetLimits(global_daily_units=100, actor_daily_units=80)


@pytest.fixture
def sync_session_factory(setup_database):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        engine.dispose()


@pytest.fixture
def diagnostic_limiter():
    redis_url = os.environ.get("MODEL_HUB_TEST_REDIS_URL")
    if not redis_url:
        pytest.fail("MODEL_HUB_TEST_REDIS_URL is required for diagnostic limiter tests")
    limiter = DiagnosticLimiter(
        redis_url=redis_url,
        key_prefix=f"math-agent:test:diagnostic-limits:{uuid.uuid4().hex}",
        max_concurrent=3,
        actor_per_minute=20,
        ip_per_minute=20,
        timeout_seconds=0.5,
    )
    try:
        limiter.delete_test_keys()
        yield limiter
    finally:
        try:
            limiter.delete_test_keys()
        finally:
            limiter.close()


def _digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _reserve(
    session,
    *,
    attempt_id: uuid.UUID | None = None,
    logical_call_id: uuid.UUID | None = None,
    actor_id: uuid.UUID = USER_ID,
    owner_token: uuid.UUID | None = None,
    units: int = 30,
    request_hash: str | None = None,
    permit_lease_until: datetime | None = None,
) -> BudgetReservation:
    return reserve_attempt(
        session,
        attempt_id=attempt_id or uuid.uuid4(),
        logical_call_id=logical_call_id or uuid.uuid4(),
        actor_id=actor_id,
        owner_token=owner_token or uuid.uuid4(),
        request_hash=request_hash or _digest(f"request:{uuid.uuid4()}"),
        units=units,
        permit_lease_until=permit_lease_until,
        limits=LIMITS,
    )


def _counter(
    session,
    *,
    budget_date,
    subject_type: str,
    subject_id: uuid.UUID,
) -> DiagnosticBudgetCounter:
    counter = session.get(
        DiagnosticBudgetCounter,
        (budget_date, subject_type, subject_id),
    )
    assert counter is not None
    return counter


def test_concurrent_reservations_are_atomic(sync_session_factory):
    barrier = Barrier(2)
    attempts = [uuid.uuid4(), uuid.uuid4()]
    actors = [uuid.uuid4(), uuid.uuid4()]

    def reserve_once(index: int):
        with sync_session_factory() as session:
            barrier.wait(timeout=5)
            try:
                reservation = _reserve(
                    session,
                    attempt_id=attempts[index],
                    actor_id=actors[index],
                    units=60,
                )
                session.commit()
                return "reserved", reservation
            except BusinessError as exc:
                session.rollback()
                return "error", exc.code

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(reserve_once, range(2)))

    successes = [result for result in results if result[0] == "reserved"]
    failures = [result for result in results if result[0] == "error"]
    assert len(successes) == 1
    assert failures == [("error", ErrorCode.RATE_LIMITED)]
    reservation = successes[0][1]
    with sync_session_factory() as session:
        global_counter = _counter(
            session,
            budget_date=reservation.budget_date,
            subject_type="global",
            subject_id=GLOBAL_SUBJECT_ID,
        )
        assert (global_counter.reserved_units, global_counter.charged_units) == (60, 0)


def test_same_attempt_cannot_dispatch_twice(sync_session_factory):
    attempt_id = uuid.uuid4()
    owner_token = uuid.uuid4()
    logical_call_id = uuid.uuid4()
    request_hash = _digest("same-attempt")
    reserve_barrier = Barrier(2)

    def reserve_same_attempt() -> BudgetReservation:
        with sync_session_factory() as session:
            reserve_barrier.wait(timeout=5)
            reservation = _reserve(
                session,
                attempt_id=attempt_id,
                logical_call_id=logical_call_id,
                owner_token=owner_token,
                request_hash=request_hash,
            )
            session.commit()
            return reservation

    with ThreadPoolExecutor(max_workers=2) as executor:
        reservations = list(executor.map(lambda _: reserve_same_attempt(), range(2)))
    assert [reservation.reserved_units for reservation in reservations] == [30, 30]
    with sync_session_factory() as session:
        global_counter = _counter(
            session,
            budget_date=reservations[0].budget_date,
            subject_type="global",
            subject_id=GLOBAL_SUBJECT_ID,
        )
        assert (global_counter.reserved_units, global_counter.charged_units) == (30, 0)

    barrier = Barrier(2)
    outbound_calls: list[uuid.UUID] = []
    outbound_lock = Lock()

    def claim_and_send() -> bool:
        with sync_session_factory() as session:
            barrier.wait(timeout=5)
            owns_dispatch = mark_attempt_dispatching(
                session,
                attempt_id=attempt_id,
                owner_token=owner_token,
            )
            session.commit()
            if owns_dispatch:
                with outbound_lock:
                    outbound_calls.append(attempt_id)
            return owns_dispatch

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: claim_and_send(), range(2)))

    assert sorted(results) == [False, True]
    assert outbound_calls == [attempt_id]
    with sync_session_factory() as session:
        attempt = session.get(DiagnosticBudgetAttempt, attempt_id)
        assert attempt is not None
        assert attempt.state == "dispatching"


def test_cancel_reserved_fences_late_sender(sync_session_factory):
    attempt_id = uuid.uuid4()
    owner_token = uuid.uuid4()
    with sync_session_factory() as session:
        reservation = _reserve(session, attempt_id=attempt_id, owner_token=owner_token)
        session.commit()

    with sync_session_factory() as session:
        assert release_reserved_attempt(
            session,
            attempt_id=attempt_id,
            owner_token=owner_token,
            reason="caller_cancelled",
        )
        session.commit()

    outbound_calls: list[uuid.UUID] = []
    with sync_session_factory() as session:
        if mark_attempt_dispatching(
            session,
            attempt_id=attempt_id,
            owner_token=owner_token,
        ):
            outbound_calls.append(attempt_id)
        session.commit()
        attempt = session.get(DiagnosticBudgetAttempt, attempt_id)
        assert attempt is not None
        assert attempt.state == "released"
        global_counter = _counter(
            session,
            budget_date=reservation.budget_date,
            subject_type="global",
            subject_id=GLOBAL_SUBJECT_ID,
        )
        actor_counter = _counter(
            session,
            budget_date=reservation.budget_date,
            subject_type="actor",
            subject_id=USER_ID,
        )
        assert (global_counter.reserved_units, actor_counter.reserved_units) == (0, 0)
    assert outbound_calls == []


def test_expired_reserved_lease_is_released_and_fences_late_sender(sync_session_factory):
    """崩溃前只提交预留时，过期恢复只能释放该未发送尝试。"""

    attempt_id = uuid.uuid4()
    owner_token = uuid.uuid4()
    with sync_session_factory() as session:
        reservation = _reserve(
            session,
            attempt_id=attempt_id,
            owner_token=owner_token,
            permit_lease_until=datetime.now(timezone.utc) - timedelta(seconds=1),
        )
        session.commit()

    with sync_session_factory() as session:
        # 即使恢复器尚未来得及运行，过期租约本身也不能领取发送权。
        assert mark_attempt_dispatching(
            session,
            attempt_id=attempt_id,
            owner_token=owner_token,
        ) is False
        session.commit()

    with sync_session_factory() as session:
        assert recover_expired_reserved_attempt(session, attempt_id=attempt_id) is True
        # 恢复事务先把状态围栏为 released，原 owner 即使随后醒来亦不能发网。
        assert mark_attempt_dispatching(
            session,
            attempt_id=attempt_id,
            owner_token=owner_token,
        ) is False
        session.commit()

    with sync_session_factory() as session:
        attempt = session.get(DiagnosticBudgetAttempt, attempt_id)
        assert attempt is not None
        assert attempt.state == "released"
        assert attempt.release_reason == "permit_lease_expired"
        global_counter = _counter(
            session,
            budget_date=reservation.budget_date,
            subject_type="global",
            subject_id=GLOBAL_SUBJECT_ID,
        )
        actor_counter = _counter(
            session,
            budget_date=reservation.budget_date,
            subject_type="actor",
            subject_id=USER_ID,
        )
        assert (global_counter.reserved_units, actor_counter.reserved_units) == (0, 0)


def test_recovery_keeps_legacy_reserved_attempt_without_lease_fail_closed(sync_session_factory):
    """修复迁移前的 reserved 记录没有可验证租约，绝不能擅自退款。"""

    attempt_id = uuid.uuid4()
    owner_token = uuid.uuid4()
    with sync_session_factory() as session:
        reservation = _reserve(
            session,
            attempt_id=attempt_id,
            owner_token=owner_token,
        )
        session.commit()

    with sync_session_factory() as session:
        assert recover_expired_reserved_attempt(session, attempt_id=attempt_id) is False
        session.commit()

    with sync_session_factory() as session:
        attempt = session.get(DiagnosticBudgetAttempt, attempt_id)
        assert attempt is not None
        assert attempt.state == "reserved"
        assert attempt.permit_lease_until is None
        global_counter = _counter(
            session,
            budget_date=reservation.budget_date,
            subject_type="global",
            subject_id=GLOBAL_SUBJECT_ID,
        )
        assert global_counter.reserved_units == 30


def test_unknown_attempt_is_charged_once(sync_session_factory):
    attempt_id = uuid.uuid4()
    owner_token = uuid.uuid4()
    request_hash = _digest("unknown-attempt")
    receipt_hash = diagnostic_receipt_hash(request_hash, "timeout")
    with sync_session_factory() as session:
        reservation = _reserve(
            session,
            attempt_id=attempt_id,
            owner_token=owner_token,
            request_hash=request_hash,
        )
        assert mark_attempt_dispatching(
            session,
            attempt_id=attempt_id,
            owner_token=owner_token,
        )
        settled = settle_attempt(
            session,
            attempt_id=attempt_id,
            usage_units=None,
            receipt_hash=receipt_hash,
        )
        session.commit()
    assert settled.state == "unknown"
    assert settled.charged_units == 30

    with sync_session_factory() as session:
        repeated = settle_attempt(
            session,
            attempt_id=attempt_id,
            usage_units=None,
            receipt_hash=receipt_hash,
        )
        session.commit()
    assert repeated.idempotent is True

    with sync_session_factory() as session:
        _reserve(session, units=30)
        session.commit()
        actor_counter = _counter(
            session,
            budget_date=reservation.budget_date,
            subject_type="actor",
            subject_id=USER_ID,
        )
        assert (actor_counter.reserved_units, actor_counter.charged_units) == (30, 30)
        assert actor_counter.limit_units - actor_counter.reserved_units - actor_counter.charged_units == 20


def test_usage_above_reservation_is_charged_and_blocks_followup(sync_session_factory):
    attempt_id = uuid.uuid4()
    owner_token = uuid.uuid4()
    request_hash = _digest("usage-over-reservation")
    with sync_session_factory() as session:
        reservation = _reserve(
            session,
            attempt_id=attempt_id,
            owner_token=owner_token,
            request_hash=request_hash,
        )
        assert mark_attempt_dispatching(
            session,
            attempt_id=attempt_id,
            owner_token=owner_token,
        )
        settle_attempt(
            session,
            attempt_id=attempt_id,
            usage_units=90,
            receipt_hash=diagnostic_receipt_hash(request_hash, "success"),
        )
        session.commit()

    with sync_session_factory() as session:
        actor_counter = _counter(
            session,
            budget_date=reservation.budget_date,
            subject_type="actor",
            subject_id=USER_ID,
        )
        assert (actor_counter.reserved_units, actor_counter.charged_units) == (0, 90)
        with pytest.raises(BusinessError) as exc_info:
            _reserve(session, units=1)
        assert exc_info.value.code is ErrorCode.RATE_LIMITED
        session.rollback()


def test_settlement_uses_reservation_utc_date(sync_session_factory):
    attempt_id = uuid.uuid4()
    owner_token = uuid.uuid4()
    request_hash = _digest("utc-date")
    with sync_session_factory() as session:
        session.execute(text("SET TIME ZONE 'Pacific/Kiritimati'"))
        reservation = _reserve(
            session,
            attempt_id=attempt_id,
            owner_token=owner_token,
            request_hash=request_hash,
        )
        database_date = session.execute(
            text("SELECT (CURRENT_TIMESTAMP AT TIME ZONE 'UTC')::date")
        ).scalar_one()
        session.commit()
    assert reservation.budget_date == database_date

    with sync_session_factory() as session:
        session.execute(text("SET TIME ZONE 'America/Adak'"))
        assert mark_attempt_dispatching(
            session,
            attempt_id=attempt_id,
            owner_token=owner_token,
        )
        settle_attempt(
            session,
            attempt_id=attempt_id,
            usage_units=12,
            receipt_hash=diagnostic_receipt_hash(request_hash, "success"),
        )
        session.commit()

    with sync_session_factory() as session:
        attempt = session.get(DiagnosticBudgetAttempt, attempt_id)
        assert attempt is not None
        assert attempt.budget_date == reservation.budget_date
        global_counter = _counter(
            session,
            budget_date=reservation.budget_date,
            subject_type="global",
            subject_id=GLOBAL_SUBJECT_ID,
        )
        assert (global_counter.reserved_units, global_counter.charged_units) == (0, 12)


def test_conflicting_receipt_is_rejected(sync_session_factory):
    attempt_id = uuid.uuid4()
    owner_token = uuid.uuid4()
    request_hash = _digest("conflicting-receipt")
    first_receipt = diagnostic_receipt_hash(request_hash, "success")
    with sync_session_factory() as session:
        reservation = _reserve(
            session,
            attempt_id=attempt_id,
            owner_token=owner_token,
            request_hash=request_hash,
        )
        assert mark_attempt_dispatching(
            session,
            attempt_id=attempt_id,
            owner_token=owner_token,
        )
        settle_attempt(
            session,
            attempt_id=attempt_id,
            usage_units=12,
            receipt_hash=first_receipt,
        )
        session.commit()

    with sync_session_factory() as session:
        with pytest.raises(BusinessError) as exc_info:
            settle_attempt(
                session,
                attempt_id=attempt_id,
                usage_units=12,
                receipt_hash=diagnostic_receipt_hash(request_hash, "different"),
            )
        assert exc_info.value.code is ErrorCode.IDEMPOTENCY_CONFLICT
        session.rollback()

    with sync_session_factory() as session:
        actor_counter = _counter(
            session,
            budget_date=reservation.budget_date,
            subject_type="actor",
            subject_id=USER_ID,
        )
        assert (actor_counter.reserved_units, actor_counter.charged_units) == (0, 12)


def test_redis_owner_cannot_release_other_permit(diagnostic_limiter):
    deadline = datetime.now(timezone.utc) + timedelta(seconds=10)
    first = diagnostic_limiter.acquire(
        actor_id=uuid.uuid4(),
        client_ip="198.51.100.10",
        deadline=deadline,
    )
    second = diagnostic_limiter.acquire(
        actor_id=uuid.uuid4(),
        client_ip="198.51.100.11",
        deadline=deadline,
    )
    attacker = DiagnosticPermit(
        owner_token=uuid.uuid4(),
        deadline=deadline,
        lease_until=deadline + timedelta(seconds=5),
    )

    assert diagnostic_limiter.release(attacker) is False
    assert diagnostic_limiter.release(first) is True
    assert diagnostic_limiter.refresh(second) is True
    assert diagnostic_limiter.release(second) is True


def test_redis_enforces_three_global_permits(diagnostic_limiter):
    deadline = datetime.now(timezone.utc) + timedelta(seconds=10)
    permits = [
        diagnostic_limiter.acquire(
            actor_id=uuid.uuid4(),
            client_ip=f"198.51.100.{index}",
            deadline=deadline,
        )
        for index in range(1, 4)
    ]
    try:
        with pytest.raises(BusinessError) as exc_info:
            diagnostic_limiter.acquire(
                actor_id=uuid.uuid4(),
                client_ip="198.51.100.4",
                deadline=deadline,
            )
        assert exc_info.value.code is ErrorCode.RATE_LIMITED
    finally:
        for permit in permits:
            diagnostic_limiter.release(permit)


def test_redis_rate_limits_actor_and_client_ip():
    redis_url = os.environ["MODEL_HUB_TEST_REDIS_URL"]
    limiter = DiagnosticLimiter(
        redis_url=redis_url,
        key_prefix=f"math-agent:test:diagnostic-rate:{uuid.uuid4().hex}",
        max_concurrent=3,
        actor_per_minute=1,
        ip_per_minute=1,
    )
    deadline = datetime.now(timezone.utc) + timedelta(seconds=10)
    actor_id = uuid.uuid4()
    try:
        permit = limiter.acquire(
            actor_id=actor_id,
            client_ip="198.51.100.40",
            deadline=deadline,
        )
        assert limiter.release(permit) is True
        with pytest.raises(BusinessError) as actor_exc:
            limiter.acquire(
                actor_id=actor_id,
                client_ip="198.51.100.41",
                deadline=deadline,
            )
        assert actor_exc.value.code is ErrorCode.RATE_LIMITED
        with pytest.raises(BusinessError) as ip_exc:
            limiter.acquire(
                actor_id=uuid.uuid4(),
                client_ip="198.51.100.40",
                deadline=deadline,
            )
        assert ip_exc.value.code is ErrorCode.RATE_LIMITED
    finally:
        try:
            limiter.delete_test_keys()
        finally:
            limiter.close()


def test_forwarded_client_address_requires_a_trusted_proxy_peer():
    trusted = ["10.0.0.0/8"]
    assert resolve_trusted_client_ip(
        peer_ip="203.0.113.20",
        forwarded_for="198.51.100.50",
        trusted_proxy_cidrs=trusted,
    ) == "203.0.113.20"
    assert resolve_trusted_client_ip(
        peer_ip="10.1.2.3",
        forwarded_for="198.51.100.50, 10.2.3.4",
        trusted_proxy_cidrs=trusted,
    ) == "198.51.100.50"


@pytest.mark.asyncio
async def test_execute_diagnostic_attempt_commits_before_http_and_settles_usage(
    diagnostic_limiter,
):
    calls: list[str] = []
    deadline = datetime.now(timezone.utc) + timedelta(seconds=10)
    request_hash = _digest("orchestration")
    async with TestSessionLocal() as db:

        async def invoke() -> str:
            assert db.in_transaction() is False
            calls.append("http")
            return "response"

        result = await execute_diagnostic_attempt(
            db,
            limiter=diagnostic_limiter,
            actor_id=USER_ID,
            client_ip="198.51.100.20",
            logical_call_id=uuid.uuid4(),
            request_hash=request_hash,
            units=30,
            deadline=deadline,
            invoke=invoke,
            receipt_outcome=lambda _: "success",
            usage_units=lambda _: 12,
            limits=LIMITS,
        )
        assert result == "response"
        assert calls == ["http"]
        attempt = (
            await db.scalars(select(DiagnosticBudgetAttempt).limit(1))
        ).one()
        actor_counter = await db.get(
            DiagnosticBudgetCounter,
            (attempt.budget_date, "actor", USER_ID),
        )
        assert actor_counter is not None
        assert (actor_counter.reserved_units, actor_counter.charged_units) == (0, 12)
        assert actor_counter.limit_units - actor_counter.charged_units == 68


@pytest.mark.asyncio
async def test_llm_diagnostic_dispatch_holds_one_permit_and_budgets_each_egress(
    diagnostic_limiter,
):
    """B2 adapter must preserve A5's logical permit and per-attempt ledger."""

    deadline = datetime.now(timezone.utc) + timedelta(seconds=10)
    snapshot = LlmBindingSnapshot(
        purpose="llm_analyzer",
        binding_id=uuid.uuid4(),
        config_version=1,
        provider_revision_id=uuid.uuid4(),
        provider_revision_version=1,
        model="diagnostic-model",
        parameters={
            "temperature": 0.1,
            "max_tokens": 512,
            "timeout_seconds": 30,
            "response_format": {"type": "json_object"},
        },
        prompt_version="production-split-v1",
        output_schema_version="split-v1",
    )
    context = LlmCallContext(
        logical_call_id=uuid.uuid4(),
        diagnostic=True,
        budget_scope="diagnostic",
    )
    admission = DatabaseLlmDiagnosticAdmission(
        limiter=diagnostic_limiter,
        actor_id=USER_ID,
        client_ip="198.51.100.26",
        deadline=deadline,
        limits=LIMITS,
        session_factory=TestSessionLocal,
    )
    dispatch = await admission.acquire(call_context=context)

    async def invoke() -> BoundedResponse:
        return BoundedResponse(
            status_code=200,
            payload={"choices": [{"message": {"content": "{}"}}]},
            response_bytes=32,
        )

    try:
        response = await dispatch.dispatch(
            snapshot=snapshot,
            call_context=context,
            input_units=30,
            max_output_tokens=40,
            attempt_id=uuid.uuid4(),
            invoke=invoke,
            receipt_outcome=lambda _: "succeeded",
            usage_units=lambda _: 12,
        )
    finally:
        await dispatch.close()

    assert response.status_code == 200
    async with TestSessionLocal() as db:
        attempt = (await db.scalars(select(DiagnosticBudgetAttempt))).one()
        actor_counter = await db.get(
            DiagnosticBudgetCounter,
            (attempt.budget_date, "actor", USER_ID),
        )
        assert actor_counter is not None
        assert attempt.logical_call_id == context.logical_call_id
        assert attempt.state == "settled"
        assert attempt.reserved_units == 70
        assert (actor_counter.reserved_units, actor_counter.charged_units) == (0, 12)


@pytest.mark.asyncio
async def test_new_diagnostic_reclaims_expired_reserved_budget_before_dispatch(
    diagnostic_limiter,
):
    """正常的新诊断会回收已知过期、且从未 dispatch 的崩溃预留。"""

    stale_attempt_id = uuid.uuid4()
    stale_owner_token = uuid.uuid4()
    async with TestSessionLocal() as db:
        await db.run_sync(
            lambda sync_db: _reserve(
                sync_db,
                attempt_id=stale_attempt_id,
                owner_token=stale_owner_token,
                units=80,
                permit_lease_until=datetime.now(timezone.utc) - timedelta(seconds=1),
            )
        )
        await db.commit()
        calls: list[str] = []

        async def invoke() -> str:
            assert db.in_transaction() is False
            calls.append("http")
            return "response"

        result = await execute_diagnostic_attempt(
            db,
            limiter=diagnostic_limiter,
            actor_id=USER_ID,
            client_ip="198.51.100.22",
            logical_call_id=uuid.uuid4(),
            request_hash=_digest("recover-expired-reservation"),
            units=30,
            deadline=datetime.now(timezone.utc) + timedelta(seconds=10),
            invoke=invoke,
            receipt_outcome=lambda _: "success",
            usage_units=lambda _: 12,
            limits=LIMITS,
        )

        assert result == "response"
        assert calls == ["http"]
        stale_attempt = await db.get(DiagnosticBudgetAttempt, stale_attempt_id)
        assert stale_attempt is not None
        assert stale_attempt.state == "released"
        assert stale_attempt.release_reason == "permit_lease_expired"


@pytest.mark.asyncio
async def test_provider_probe_uses_diagnostic_ledger(
    diagnostic_limiter,
    monkeypatch,
):
    encryption_key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", encryption_key)
    outbound_transaction_states: list[bool] = []
    async with TestSessionLocal() as db:
        provider = ModelProvider(
            display_name=f"diagnostic-provider-{uuid.uuid4()}",
            provider_type="siliconflow",
            api_base_url="https://api.example.test/v1",
            api_key_ciphertext=encrypt_secret(
                "sk-diagnostic-provider-key",
                encryption_key=encryption_key,
            ),
            api_key_mask="****-test",
            is_enabled=True,
            created_by=USER_ID,
            updated_by=USER_ID,
        )
        db.add(provider)
        await db.commit()

        class Gateway:
            async def probe(
                self,
                *,
                api_url: str,
                api_key: str,
                telemetry,
                telemetry_attempt_id,
            ) -> ProviderConnectionProbe:
                assert api_url == provider.api_base_url
                assert api_key == "sk-diagnostic-provider-key"
                outbound_transaction_states.append(db.in_transaction())
                telemetry.record(
                    attempt_id=telemetry_attempt_id,
                    status="succeeded",
                    duration_ms=1,
                    token_usage=None,
                    usage_estimated=True,
                )
                return ProviderConnectionProbe(
                    status="success",
                    latency_ms=1,
                    tested_at=datetime.now(timezone.utc),
                )

        result = await run_model_provider_test(
            db,
            provider_id=provider.id,
            expected_version=provider.version,
            actor=Identity(user_id=USER_ID, role=UserRole.admin),
            gateway=Gateway(),
            diagnostic_limiter=diagnostic_limiter,
            client_ip="198.51.100.21",
        )
        assert result.status == "success"
        assert outbound_transaction_states == [False]
        attempt = (
            await db.scalars(select(DiagnosticBudgetAttempt).limit(1))
        ).one()
        actor_counter = await db.get(
            DiagnosticBudgetCounter,
            (attempt.budget_date, "actor", USER_ID),
        )
        assert actor_counter is not None
        assert (actor_counter.reserved_units, actor_counter.charged_units) == (0, 256)
        await db.commit()


@pytest.mark.asyncio
async def test_unknown_settlement_does_not_extend_the_dispatch_deadline(
    diagnostic_limiter,
    monkeypatch,
):
    """已 dispatch 的失败尝试宁可保守留账，也不能为结算无限等锁。"""

    original_commit_after = diagnostic_limits_module._commit_after
    commit_calls = 0
    unknown_settlement_started = asyncio.Event()
    unknown_settlement_cancelled = asyncio.Event()

    async def delayed_commit_after(db, operation, *, deadline=None):
        nonlocal commit_calls
        commit_calls += 1
        # recovery、reserve、mark-dispatching 均先完成；第四次才是失败后的
        # unknown 结算。它必须被同一 deadline 中止。
        if commit_calls == 4:
            unknown_settlement_started.set()
            try:
                # 显著超过总 deadline，确保退出来自调用方的既有 deadline，
                # 而不是短小测试窗口恰好耗尽在前置数据库提交中。
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                unknown_settlement_cancelled.set()
                raise
        return await original_commit_after(db, operation, deadline=deadline)

    monkeypatch.setattr(
        diagnostic_limits_module,
        "_commit_after",
        delayed_commit_after,
    )
    deadline = datetime.now(timezone.utc) + timedelta(seconds=3)

    async with TestSessionLocal() as db:
        async def invoke() -> str:
            raise RuntimeError("simulated dispatched failure")

        started_at = time.monotonic()
        with pytest.raises(RuntimeError, match="simulated dispatched failure"):
            await execute_diagnostic_attempt(
                db,
                limiter=diagnostic_limiter,
                actor_id=USER_ID,
                client_ip="198.51.100.23",
                logical_call_id=uuid.uuid4(),
                request_hash=_digest("bounded-unknown-settlement"),
                units=30,
                deadline=deadline,
                invoke=invoke,
                receipt_outcome=lambda _: "success",
                limits=LIMITS,
            )
        elapsed = time.monotonic() - started_at
        attempts = (await db.scalars(select(DiagnosticBudgetAttempt))).all()

    assert unknown_settlement_started.is_set()
    assert unknown_settlement_cancelled.is_set()
    # 允许 CI 的调度余量，但不得等待人为注入的 10 秒结算阻塞。
    assert elapsed < 4.5
    assert len(attempts) == 1
    assert attempts[0].state == "dispatching"


@pytest.mark.asyncio
async def test_dependency_outage_denies_diagnostic_call():
    limiter = DiagnosticLimiter(
        redis_url="redis://127.0.0.1:1/14",
        key_prefix=f"math-agent:test:diagnostic-outage:{uuid.uuid4().hex}",
        timeout_seconds=0.05,
    )
    outbound_calls: list[str] = []
    try:
        async with TestSessionLocal() as db:

            async def invoke() -> str:
                outbound_calls.append("http")
                return "unexpected"

            with pytest.raises(BusinessError) as exc_info:
                await execute_diagnostic_attempt(
                    db,
                    limiter=limiter,
                    actor_id=USER_ID,
                    client_ip="198.51.100.30",
                    logical_call_id=uuid.uuid4(),
                    request_hash=_digest("dependency-outage"),
                    units=30,
                    deadline=datetime.now(timezone.utc) + timedelta(seconds=1),
                    invoke=invoke,
                    receipt_outcome=lambda _: "success",
                    limits=LIMITS,
                )
            assert exc_info.value.code is ErrorCode.DIAGNOSTIC_DEPENDENCY_UNAVAILABLE
            assert outbound_calls == []
            assert (await db.scalars(select(DiagnosticBudgetAttempt))).all() == []
    finally:
        limiter.close()
