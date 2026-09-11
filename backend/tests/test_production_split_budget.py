"""Production budgets use actual PostgreSQL transactions and isolated Redis."""

import hashlib
import asyncio
import os
import time
import uuid
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from threading import Barrier

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.models import (
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
)
from app.services.imports import split_budget as budget
from app.services.imports.llm_snapshot import LlmBindingSnapshot
from app.services.imports.split_config import SplitConfig, SplitLimits
from app.utils.errors import BusinessError
from tests.conftest import TEST_DB_SYNC_URL

pytestmark = pytest.mark.usefixtures("clean_business_tables")


@pytest.fixture
def sessions(setup_database):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False)
    finally:
        engine.dispose()


def seed_job(db, *, limits=None, batch=None, actor=None):
    actor = actor or uuid.uuid4()
    batch = batch or ImportBatch(
        created_by=actor, source="local_upload", input_payload={}
    )
    paper = Paper(paper_title="budget fixture", source_provider="local_upload")
    db.add_all([batch, paper])
    db.flush()
    config = SplitConfig(
        strategy="llm",
        limits=limits or SplitLimits(),
        authorized_by=actor,
        authorized_at=datetime.now(timezone.utc),
        llm_snapshot=LlmBindingSnapshot(
            purpose="llm_analyzer",
            binding_id=uuid.uuid4(),
            config_version=1,
            provider_revision_id=uuid.uuid4(),
            provider_revision_version=1,
            model="budget-model",
            parameters={
                "schema_version": 1,
                "temperature": 0.1,
                "max_tokens": 4096,
                "timeout_seconds": 30,
                "response_format": {"type": "json_object"},
            },
            prompt_version="model-hub-split-v1",
            output_schema_version="production-split-v1",
        ),
    )
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.running,
        current_stage=ImportJobStage.splitting,
        stage_inputs=config.to_inputs(),
        stage_states={},
        stage_outputs={},
    )
    db.add(job)
    db.flush()
    return {"job_id": job.id, "batch_id": batch.id, "actor_id": actor}


def start_window(db, scope, *, deadline_ms=30000):
    logical_id, owner = uuid.uuid4(), uuid.uuid4()
    budget.reserve_split_runtime(
        db,
        logical_call_id=logical_id,
        job_id=scope["job_id"],
        owner_token=owner,
        deadline_ms=deadline_ms,
    )
    return {
        **scope,
        "logical_call_id": logical_id,
        "owner_token": owner,
        "window_hash": "a" * 64,
    }


def reserve(db, window, *, units=30, attempt_id=None):
    return budget.reserve_split_attempt(
        db,
        **window,
        attempt_id=attempt_id or uuid.uuid4(),
        units=units,
        request_hash=hashlib.sha256(f"request:{units}".encode()).hexdigest(),
    )


def dispatch(db, window, attempt_id):
    return budget.mark_split_attempt_dispatching(
        db, attempt_id=attempt_id, owner_token=window["owner_token"]
    )


def test_one_exhausted_scope_rolls_back_all_reservations(sessions):
    with sessions() as db:
        scope = seed_job(
            db,
            limits=SplitLimits(
                job_units=100,
                batch_units=20,
                actor_daily_units=100,
                global_daily_units=100,
            ),
        )
        window = start_window(db, scope)
        db.commit()
        with pytest.raises(BusinessError) as caught:
            reserve(db, window, units=30)
        assert caught.value.code.value == "SPLIT_BUDGET_EXHAUSTED"
        db.rollback()
        balances = db.execute(
            text(
                "SELECT reserved_units, charged_units FROM production_split_budget_counters"
            )
        ).all()
        assert all(tuple(row) == (0, 0) for row in balances)
        assert db.scalar(text("SELECT count(*) FROM production_split_attempts")) == 0


def test_retry_preserves_job_and_window_usage(sessions):
    with sessions() as db:
        scope = seed_job(db, limits=SplitLimits(job_units=100))
        window = start_window(db, scope)
        for units in (40, 30, 30):
            attempt = reserve(db, window, units=units)
            assert dispatch(db, window, attempt.attempt_id)
            budget.settle_split_attempt(
                db,
                attempt_id=attempt.attempt_id,
                usage_units=units,
                receipt_hash="b" * 64,
            )
            db.commit()
        budget.settle_split_runtime(
            db, logical_call_id=window["logical_call_id"], elapsed_ms=1
        )
        db.commit()
        restored = start_window(db, scope)
        with pytest.raises(BusinessError) as caught:
            reserve(db, restored, units=1)
        assert caught.value.code.value in {
            "SPLIT_ATTEMPTS_EXHAUSTED",
            "SPLIT_BUDGET_EXHAUSTED",
        }
        db.rollback()
        assert (
            db.scalar(
                text(
                    "SELECT charged_units FROM production_split_budget_counters WHERE scope = 'job'"
                )
            )
            == 100
        )
        assert (
            db.scalar(
                text(
                    "SELECT count(*) FROM production_split_attempts WHERE dispatch_started_at IS NOT NULL"
                )
            )
            == 3
        )


def test_new_utc_day_keeps_job_and_batch_totals(sessions, monkeypatch):
    clock = [datetime(2026, 9, 11, 23, 59, tzinfo=timezone.utc)]
    monkeypatch.setattr(budget, "database_utc_now", lambda _db: clock[0], raising=False)
    with sessions() as db:
        scope = seed_job(db, limits=SplitLimits(job_units=100, batch_units=100))
        first = start_window(db, scope)
        attempt = reserve(db, first, units=70)
        assert dispatch(db, first, attempt.attempt_id)
        budget.settle_split_attempt(
            db, attempt_id=attempt.attempt_id, usage_units=70, receipt_hash="c" * 64
        )
        budget.settle_split_runtime(
            db, logical_call_id=first["logical_call_id"], elapsed_ms=1
        )
        db.commit()
        clock[0] += timedelta(days=1)
        second = start_window(db, scope)
        attempt = reserve(db, second, units=30)
        assert dispatch(db, second, attempt.attempt_id)
        budget.settle_split_attempt(
            db, attempt_id=attempt.attempt_id, usage_units=None, receipt_hash="d" * 64
        )
        db.commit()
        assert (
            db.scalar(
                text(
                    "SELECT charged_units FROM production_split_budget_counters WHERE scope = 'job'"
                )
            )
            == 100
        )
        assert (
            db.scalar(
                text(
                    "SELECT charged_units FROM production_split_budget_counters WHERE scope = 'batch'"
                )
            )
            == 100
        )
        assert db.execute(
            text(
                "SELECT charged_units FROM production_split_budget_counters WHERE scope = 'global_day' ORDER BY budget_date"
            )
        ).scalars().all() == [70, 30]


def test_unknown_runtime_uses_reserved_deadline(sessions, monkeypatch):
    clock = [datetime.now(timezone.utc)]
    monkeypatch.setattr(budget, "database_utc_now", lambda _db: clock[0], raising=False)
    with sessions() as db:
        scope = seed_job(db, limits=SplitLimits(job_runtime_ms=30000))
        window = start_window(db, scope, deadline_ms=30000)
        db.commit()
        clock[0] += timedelta(seconds=40)
        budget.recover_split_execution(db, job_id=scope["job_id"])
        db.commit()
        with pytest.raises(BusinessError) as caught:
            start_window(db, scope, deadline_ms=30000)
        assert caught.value.code.value == "SPLIT_RUNTIME_EXHAUSTED"
        db.rollback()
        row = db.execute(
            text(
                "SELECT state, charged_ms FROM production_split_runtime_reservations WHERE logical_call_id = :id"
            ),
            {"id": window["logical_call_id"]},
        ).one()
        assert tuple(row) == ("unknown", 30000)


def test_split_resume_cannot_double_dispatch(sessions):
    with sessions() as db:
        window = start_window(db, seed_job(db))
        attempt = reserve(db, window)
        assert attempt is not None
        attempt_id = attempt.attempt_id
        db.commit()
    barrier = Barrier(2)

    def claim(_):
        with sessions() as db:
            barrier.wait(timeout=3)
            allowed = dispatch(db, window, attempt_id)
            db.commit()
            return allowed

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(claim, [0, 1])) == [False, True]
    with sessions() as db:
        assert not budget.mark_split_attempt_dispatching(
            db, attempt_id=attempt_id, owner_token=uuid.uuid4()
        )


def test_request_and_settlement_replays_cannot_change_accounting(sessions):
    with sessions() as db:
        window = start_window(db, seed_job(db))
        attempt_id = uuid.uuid4()
        first = reserve(db, window, attempt_id=attempt_id)
        second = reserve(db, window, attempt_id=attempt_id)
        assert first is not None and second == first
        with pytest.raises(BusinessError):
            reserve(db, window, attempt_id=attempt_id, units=31)
        assert dispatch(db, window, attempt_id)
        budget.settle_split_attempt(
            db, attempt_id=attempt_id, usage_units=None, receipt_hash="e" * 64
        )
        db.commit()
        replay = budget.settle_split_attempt(
            db, attempt_id=attempt_id, usage_units=None, receipt_hash="e" * 64
        )
        assert replay.idempotent is True
        with pytest.raises(BusinessError):
            budget.settle_split_attempt(
                db, attempt_id=attempt_id, usage_units=0, receipt_hash="e" * 64
            )
        db.rollback()


def test_lost_owner_is_fenced_before_new_runtime_and_unknown_attempt_stays_charged(
    sessions, monkeypatch
):
    clock = [datetime.now(timezone.utc)]
    monkeypatch.setattr(budget, "database_utc_now", lambda _db: clock[0], raising=False)
    with sessions() as db:
        scope = seed_job(db)
        old = start_window(db, scope)
        dispatched = reserve(db, old)
        assert dispatch(db, old, dispatched.attempt_id)
        db.commit()
        with pytest.raises(BusinessError):
            start_window(db, scope)
        db.rollback()
        clock[0] += timedelta(seconds=40)
        budget.recover_split_execution(db, job_id=scope["job_id"])
        db.commit()
        new = start_window(db, scope)
        assert new["owner_token"] != old["owner_token"]
        with pytest.raises(BusinessError):
            reserve(db, old)
        db.commit()
        assert (
            db.scalar(
                text(
                    "SELECT charged_units FROM production_split_budget_counters WHERE scope = 'job'"
                )
            )
            == 30
        )


def test_budget_migration_matches_metadata(sessions):
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    from app.database import Base

    with sessions() as db:
        assert (
            db.scalar(text("SELECT to_regclass('production_split_budget_counters')"))
            is not None
        )
        differences = compare_metadata(
            MigrationContext.configure(db.connection()), Base.metadata
        )
        assert differences == []


def test_empty_budget_migration_can_roll_back_without_losing_any_spend(sessions):
    from alembic import command
    from alembic.config import Config
    from pathlib import Path

    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", TEST_DB_SYNC_URL)
    try:
        command.downgrade(config, "0031_llm_binding_fallbacks")
        with sessions() as db:
            assert (
                db.scalar(text("SELECT to_regclass('production_split_attempts')"))
                is None
            )
    finally:
        command.upgrade(config, "head")


def test_nonempty_budget_migration_refuses_to_erase_runtime_reservation(sessions):
    from alembic import command
    from alembic.config import Config
    from pathlib import Path

    with sessions() as db:
        start_window(db, seed_job(db))
        db.commit()
    config = Config(str(Path(__file__).parents[1] / "alembic.ini"))
    config.set_main_option("sqlalchemy.url", TEST_DB_SYNC_URL)
    with pytest.raises(RuntimeError):
        command.downgrade(config, "0031_llm_binding_fallbacks")
    with sessions() as db:
        assert (
            db.scalar(
                text("SELECT count(*) FROM production_split_runtime_reservations")
            )
            == 1
        )


def test_expired_unsent_reservation_is_released_but_cannot_dispatch(
    sessions, monkeypatch
):
    clock = [datetime.now(timezone.utc)]
    monkeypatch.setattr(budget, "database_utc_now", lambda _db: clock[0])
    with sessions() as db:
        scope = seed_job(db)
        window = start_window(db, scope)
        attempt = reserve(db, window)
        db.commit()
        clock[0] += timedelta(seconds=40)
        budget.recover_split_execution(db, job_id=scope["job_id"])
        db.commit()
        assert not dispatch(db, window, attempt.attempt_id)
        assert (
            db.scalar(
                text(
                    "SELECT reserved_units + charged_units FROM production_split_budget_counters WHERE scope = 'job'"
                )
            )
            == 0
        )


def test_concurrent_jobs_cannot_overreserve_global_budget(sessions):
    with sessions() as db:
        windows = [
            start_window(db, seed_job(db, limits=SplitLimits(global_daily_units=100)))
            for _ in range(2)
        ]
        db.commit()
    barrier = Barrier(2)

    def compete(window):
        with sessions() as db:
            barrier.wait(timeout=3)
            try:
                reserve(db, window, units=60)
                db.commit()
                return True
            except BusinessError:
                db.rollback()
                return False

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(compete, windows)) == [False, True]
    with sessions() as db:
        assert (
            db.scalar(
                text(
                    "SELECT reserved_units FROM production_split_budget_counters WHERE scope = 'global_day'"
                )
            )
            == 60
        )


@pytest.fixture
def split_redis():
    import redis
    from app.services.settings.diagnostic_limits import _parse_test_redis_url

    url = os.environ["MODEL_HUB_TEST_REDIS_URL"]
    _parse_test_redis_url(url)
    prefix = f"math-agent:test:production:{uuid.uuid4().hex}"
    client = redis.Redis.from_url(url, socket_timeout=0.5, socket_connect_timeout=0.5)
    try:
        yield url, prefix, client
    finally:
        keys = list(client.scan_iter(match=f"{prefix}:*"))
        if keys:
            client.delete(*keys)
        client.close()


def test_production_and_diagnostic_pools_are_independent(split_redis):
    from app.services.settings.diagnostic_limits import DiagnosticLimiter

    url, prefix, _client = split_redis
    deadline = datetime.now(timezone.utc) + timedelta(seconds=30)
    diagnostics = DiagnosticLimiter(redis_url=url, key_prefix=f"{prefix}:diagnostic")
    production = budget.ProductionSplitLimiter(redis_url=url, key_prefix=prefix)
    try:
        for _ in range(3):
            diagnostics.acquire(
                actor_id=uuid.uuid4(), client_ip="198.51.100.1", deadline=deadline
            )
        first_job, second_job = uuid.uuid4(), uuid.uuid4()
        first = production.acquire(job_id=first_job, deadline=deadline)
        second = production.acquire(job_id=second_job, deadline=deadline)
        assert first is not None and second is not None
        with pytest.raises(BusinessError):
            production.acquire(job_id=uuid.uuid4(), deadline=deadline)
        production.release(second)
        with pytest.raises(BusinessError):
            production.acquire(job_id=first_job, deadline=deadline)
        assert production.refresh(first)
        assert production.release(first)
    finally:
        diagnostics.close()
        production.close()


def _process_acquire(args):
    url, prefix = args
    limiter = budget.ProductionSplitLimiter(redis_url=url, key_prefix=prefix)
    try:
        permit = limiter.acquire(
            job_id=uuid.uuid4(),
            deadline=datetime.now(timezone.utc) + timedelta(seconds=30),
        )
        return permit is not None
    except BusinessError:
        return False
    finally:
        limiter.close()


def test_production_pool_is_shared_across_processes(split_redis):
    import multiprocessing

    url, prefix, _client = split_redis
    with ProcessPoolExecutor(
        max_workers=4, mp_context=multiprocessing.get_context("spawn")
    ) as pool:
        assert sum(pool.map(_process_acquire, [(url, prefix)] * 4)) == 2


def test_production_settings_do_not_depend_on_diagnostic_prefix(
    split_redis, monkeypatch
):
    from app.config import settings

    _url, prefix, _client = split_redis
    monkeypatch.setattr(settings, "ENV", "development")
    monkeypatch.setattr(
        settings, "MODEL_HUB_DIAGNOSTIC_REDIS_PREFIX", "invalid diagnostic prefix"
    )
    monkeypatch.setattr(settings, "MODEL_HUB_SPLIT_REDIS_PREFIX", prefix)
    limiter = budget.ProductionSplitLimiter.from_settings()
    try:
        permit = limiter.acquire(
            job_id=uuid.uuid4(),
            deadline=datetime.now(timezone.utc) + timedelta(seconds=10),
        )
        assert permit is not None
    finally:
        limiter.close()


def test_runtime_db_backstop_does_not_forget_global_concurrency(sessions):
    with sessions() as db:
        first, second, third = [seed_job(db) for _ in range(3)]
        start_window(db, first)
        db.commit()
        start_window(db, second)
        db.commit()
        with pytest.raises(BusinessError) as caught:
            start_window(db, third)
        assert caught.value.code.value == "RATE_LIMITED"


@pytest.mark.asyncio
@pytest.mark.parametrize("failures", [1, 2])
async def test_executor_budgets_each_retry_without_holding_database_transactions(
    split_redis,
    failures,
):
    from dataclasses import replace
    from app.services.imports.llm_snapshot import LlmFallbackSnapshot
    from app.llm.execution import LlmCallContext, LlmExecutor
    from tests.conftest import TestSessionLocal
    from tests.test_llm_execution import Admission, Gateway, _payload
    from app.services.imports.split_config import restore_split_config

    url, prefix, _client = split_redis
    limiter = budget.ProductionSplitLimiter(redis_url=url, key_prefix=prefix)
    async with TestSessionLocal() as db:
        scope = await db.run_sync(seed_job)
        job = await db.get(ImportJob, scope["job_id"])
        config = restore_split_config(job.stage_inputs)
        snapshot = config.llm_snapshot
        if failures == 2:
            snapshot = replace(
                snapshot,
                fallback=LlmFallbackSnapshot(
                    provider_revision_id=uuid.uuid4(),
                    provider_revision_version=1,
                    model="fallback-model",
                    parameters=snapshot.parameters,
                    prompt_version=snapshot.prompt_version,
                    output_schema_version=snapshot.output_schema_version,
                ),
            )
            job.stage_inputs = replace(config, llm_snapshot=snapshot).to_inputs()
        await db.commit()
    sessions_opened = []

    def session_factory():
        session = TestSessionLocal()
        sessions_opened.append(session)
        return session

    class ObservingGateway(Gateway):
        async def request(self, *args, **kwargs):
            assert all(not db.in_transaction() for db in sessions_opened)
            return await super().request(*args, **kwargs)

    gateway = ObservingGateway([TimeoutError() for _ in range(failures)] + [_payload()])
    executor = LlmExecutor(
        admission=Admission(snapshot), gateway=gateway, jitter=lambda _: 0
    )
    context = LlmCallContext(
        logical_call_id=uuid.uuid4(),
        task_id=scope["job_id"],
        budget_scope="production_split",
        deadline=time.monotonic() + 10,
    )
    admission = budget.DatabaseProductionSplitAdmission(
        job_id=scope["job_id"],
        window_hash="a" * 64,
        limiter=limiter,
        session_factory=session_factory,
    )
    try:
        result = await executor.execute_llm_production_split(
            snapshot,
            [{"role": "user", "content": "private-body-canary"}],
            context,
            split_admission=admission,
        )
        assert result.content == '{"ok":true}'
        assert len(gateway.calls) == failures + 1
        if failures == 2:
            assert gateway.calls[-1]["endpoint"] == "https://fallback.example/v1"
        async with TestSessionLocal() as db:
            states = (
                (
                    await db.execute(
                        text(
                            "SELECT state FROM production_split_attempts ORDER BY created_at, attempt_id"
                        )
                    )
                )
                .scalars()
                .all()
            )
            assert states == ["unknown"] * failures + ["settled"]
            assert (
                await db.scalar(
                    text("SELECT count(*) FROM production_split_runtime_reservations")
                )
                == 1
            )
            serialized = await db.scalar(
                text("SELECT jsonb_agg(to_jsonb(t)) FROM production_split_attempts t")
            )
            assert "private-body-canary" not in str(serialized)
            assert "api-key-canary" not in str(serialized)
    finally:
        limiter.close()


@pytest.mark.asyncio
async def test_database_connection_failure_is_redacted_and_releases_redis_permit(
    split_redis,
):
    from contextlib import asynccontextmanager
    from sqlalchemy.exc import SQLAlchemyError
    from app.llm.execution import LlmCallContext

    url, prefix, client = split_redis
    limiter = budget.ProductionSplitLimiter(redis_url=url, key_prefix=prefix)

    @asynccontextmanager
    async def broken_session():
        raise SQLAlchemyError("private-db-url-canary")
        yield  # pragma: no cover - async context manager protocol

    context = LlmCallContext(
        logical_call_id=uuid.uuid4(),
        task_id=uuid.uuid4(),
        budget_scope="production_split",
        deadline=time.monotonic() + 10,
    )
    admission = budget.DatabaseProductionSplitAdmission(
        job_id=context.task_id,
        window_hash="f" * 64,
        limiter=limiter,
        session_factory=broken_session,
    )
    try:
        with pytest.raises(BusinessError) as caught:
            await admission.acquire(call_context=context)
        assert caught.value.code.value == "SPLIT_DEPENDENCY_UNAVAILABLE"
        assert "canary" not in str(caught.value)
        assert client.zcard(f"{limiter.key_prefix}:permits") == 0
    finally:
        limiter.close()


@pytest.mark.asyncio
async def test_lost_permit_stops_inflight_and_keeps_unknown_charge(split_redis):
    from app.llm.execution import LlmCallContext
    from tests.conftest import TestSessionLocal
    from app.services.imports.split_config import restore_split_config
    from tests.test_llm_execution import _payload

    url, prefix, client = split_redis
    limiter = budget.ProductionSplitLimiter(redis_url=url, key_prefix=prefix)
    async with TestSessionLocal() as db:
        scope = await db.run_sync(seed_job)
        job = await db.get(ImportJob, scope["job_id"])
        snapshot = restore_split_config(job.stage_inputs).llm_snapshot
        await db.commit()
    context = LlmCallContext(
        logical_call_id=uuid.uuid4(),
        task_id=scope["job_id"],
        budget_scope="production_split",
        deadline=time.monotonic() + 10,
    )
    admission = budget.DatabaseProductionSplitAdmission(
        job_id=context.task_id,
        window_hash="f" * 64,
        limiter=limiter,
        session_factory=TestSessionLocal,
    )
    capability = await admission.acquire(call_context=context)
    started, cancelled = asyncio.Event(), asyncio.Event()

    async def invoke():
        started.set()
        try:
            await asyncio.Event().wait()
            return _payload()
        finally:
            cancelled.set()

    pending = asyncio.create_task(
        capability.dispatch(
            snapshot=snapshot,
            call_context=context,
            input_units=10,
            max_output_tokens=256,
            attempt_id=uuid.uuid4(),
            invoke=invoke,
            receipt_outcome=lambda _: "succeeded",
            usage_units=lambda _: 12,
        )
    )
    try:
        await asyncio.wait_for(started.wait(), 3)
        client.delete(f"{limiter.key_prefix}:job:{context.task_id}")
        with pytest.raises(BusinessError):
            await asyncio.wait_for(pending, 3)
        assert cancelled.is_set()
        async with TestSessionLocal() as db:
            assert (
                await db.scalar(
                    text("SELECT charged_units FROM production_split_attempts")
                )
                == 266
            )
            assert (
                await db.scalar(text("SELECT state FROM production_split_attempts"))
                == "unknown"
            )
    finally:
        if not pending.done():
            pending.cancel()
        await asyncio.gather(pending, return_exceptions=True)
        await capability.close()
        limiter.close()


@pytest.mark.asyncio
async def test_elapsed_deadline_never_starts_an_outbound_request(split_redis):
    from app.llm.execution import LlmCallContext
    from tests.conftest import TestSessionLocal
    from app.services.imports.split_config import restore_split_config
    from tests.test_llm_execution import _payload

    url, prefix, _client = split_redis
    limiter = budget.ProductionSplitLimiter(redis_url=url, key_prefix=prefix)
    async with TestSessionLocal() as db:
        scope = await db.run_sync(seed_job)
        job = await db.get(ImportJob, scope["job_id"])
        snapshot = restore_split_config(job.stage_inputs).llm_snapshot
        await db.commit()
    context = LlmCallContext(
        logical_call_id=uuid.uuid4(),
        task_id=scope["job_id"],
        budget_scope="production_split",
        deadline=time.monotonic() + 10,
    )
    admission = budget.DatabaseProductionSplitAdmission(
        job_id=context.task_id,
        window_hash="f" * 64,
        limiter=limiter,
        session_factory=TestSessionLocal,
    )
    capability = await admission.acquire(call_context=context)
    calls = []

    async def invoke():
        calls.append("request")
        return _payload()

    context.deadline = time.monotonic() - 1
    try:
        try:
            await capability.dispatch(
                snapshot=snapshot,
                call_context=context,
                input_units=10,
                max_output_tokens=256,
                attempt_id=uuid.uuid4(),
                invoke=invoke,
                receipt_outcome=lambda _: "succeeded",
                usage_units=lambda _: 12,
            )
        except (BusinessError, TimeoutError):
            pass
        assert calls == []
    finally:
        await capability.close()
        limiter.close()


@pytest.mark.asyncio
async def test_exhausted_window_does_not_allocate_another_runtime(split_redis):
    from app.llm.execution import LlmCallContext
    from tests.conftest import TestSessionLocal

    url, prefix, _client = split_redis
    limiter = budget.ProductionSplitLimiter(redis_url=url, key_prefix=prefix)
    async with TestSessionLocal() as db:

        def seed_exhausted(session):
            scope = seed_job(session)
            window = start_window(session, scope)
            for _ in range(3):
                attempt = reserve(session, window, units=10)
                assert dispatch(session, window, attempt.attempt_id)
                budget.settle_split_attempt(
                    session,
                    attempt_id=attempt.attempt_id,
                    usage_units=10,
                    receipt_hash="a" * 64,
                )
            budget.settle_split_runtime(
                session, logical_call_id=window["logical_call_id"], elapsed_ms=1
            )
            return scope

        scope = await db.run_sync(seed_exhausted)
        await db.commit()
    context = LlmCallContext(
        logical_call_id=uuid.uuid4(),
        task_id=scope["job_id"],
        budget_scope="production_split",
        deadline=time.monotonic() + 10,
    )
    admission = budget.DatabaseProductionSplitAdmission(
        job_id=context.task_id,
        window_hash="a" * 64,
        limiter=limiter,
        session_factory=TestSessionLocal,
    )
    try:
        with pytest.raises(BusinessError) as caught:
            await admission.acquire(call_context=context)
        assert caught.value.code.value == "SPLIT_ATTEMPTS_EXHAUSTED"
        async with TestSessionLocal() as db:
            assert (
                await db.scalar(
                    text("SELECT count(*) FROM production_split_runtime_reservations")
                )
                == 1
            )
    finally:
        limiter.close()
