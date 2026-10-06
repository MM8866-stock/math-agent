"""Real Celery worker + exclusive broker coverage for ZJW batch serial execution.

These tests start real ``celery worker`` processes against the dedicated test
database and the session's exclusive Redis broker. Recognition is replaced by
``tests.zjw_batch_worker_harness.recognition_double`` inside those worker
processes, so no MinerU/model call is made while the whole dispatch chain
(broker -> worker -> job -> item -> next advance) stays real.

Requires the isolated resources from the acceptance session: a dedicated
PostgreSQL container (``questionbank`` / ``questionbank_test``) and a dedicated
Redis broker. Workers are started with ``DATABASE_URL_*`` pointing at the test
database so they never touch the business database.
"""

import os
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.api.dependencies import Identity, UserRole
from app.config import settings
from app.models import (
    ImportBatch,
    ImportBatchDiscoveryStatus,
    ImportBatchExecutionStatus as Execution,
    ImportBatchItem,
    ImportBatchItemStatus as ItemStatus,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    Paper,
)
from app.services.imports import batch_execution
from app.tasks import batch_tasks
from tests.conftest import TEST_DB_SYNC_URL, TEST_DB_URL, TestSessionLocal, USER_ID
from tests.zjw_batch_worker_harness import (
    events,
    max_live,
    redis_client,
    require_isolated_resources,
    reset as reset_harness,
    unblock,
)

# Skip before fixtures can rebuild a database or start real queue consumers.
_ENABLED = os.environ.get("ZJW_BATCH_WORKER_E2E") == "1"
pytestmark = pytest.mark.skipif(
    not _ENABLED, reason="Requires exclusive worker E2E resources"
)
if _ENABLED:
    require_isolated_resources()

BACKEND_DIR = Path(__file__).resolve().parents[1]
identity = Identity(user_id=USER_ID, role=UserRole.admin)
WORKER_COUNT = 2
WORKER_CONCURRENCY = 2


@pytest.fixture
def sync_factory():
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    yield sessionmaker(engine, expire_on_commit=False)
    engine.dispose()


@pytest.fixture(scope="module")
def harness_workers(setup_database):
    """Two real Celery workers on the exclusive broker, with the double installed."""
    procs = []
    logs = []
    env = os.environ.copy()
    env["DATABASE_URL_SYNC"] = TEST_DB_SYNC_URL
    env["DATABASE_URL_ASYNC"] = TEST_DB_URL
    env["REDIS_URL"] = settings.REDIS_URL
    for index in range(1, WORKER_COUNT + 1):
        log_path = Path(os.environ.get("PI_SCRATCH_DIR", "/tmp")) / (
            f"zjw-harness-worker-{index}.log"
        )
        handle = open(log_path, "w")
        logs.append((log_path, handle))
        procs.append(
            subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "tests.zjw_batch_worker_harness",
                    "--name",
                    f"zjwh{index}",
                    "--concurrency",
                    str(WORKER_CONCURRENCY),
                    "--loglevel",
                    "INFO",
                ],
                cwd=BACKEND_DIR,
                env=env,
                stdout=handle,
                stderr=subprocess.STDOUT,
            )
        )
    try:
        deadline = time.time() + 60
        while time.time() < deadline:
            if all(
                "ready." in log_path.read_text(errors="ignore")
                for log_path, _handle in logs
            ):
                break
            time.sleep(0.5)
        else:
            for log_path, _handle in logs:
                print(log_path.read_text(errors="ignore")[-4000:])
            raise AssertionError("harness workers did not become ready")
        yield procs
    finally:
        for proc in procs:
            proc.terminate()
        for proc in procs:
            try:
                proc.wait(timeout=15)
            except subprocess.TimeoutExpired:
                proc.kill()
        for _log_path, handle in logs:
            handle.close()


@pytest.fixture(autouse=True)
def harness_state(harness_workers):
    conn = redis_client()
    reset_harness(conn, delay=0.0)
    yield conn


def wait_for(predicate, *, timeout=90, interval=0.2, message="condition"):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"timed out waiting for {message}; last={last!r}")


async def seed_manifest(
    *, items: int, delay: float = 0.0, stages: int = 1, duplicates=()
):
    reset_harness(redis_client(), delay=delay, stages=stages)
    async with TestSessionLocal() as db:
        batch = ImportBatch(
            created_by=USER_ID,
            source="zjw",
            input_payload={
                "pipeline_version": "zjw-question-llm-v1",
                "recognition_mode": "vision_llm",
                "review_mode": "manual",
                "source_edition": "student",
                "extract_binding": {},
                "source_request_policy": {"min_seconds": 10, "max_seconds": 20},
            },
            discovery_status=ImportBatchDiscoveryStatus.completed,
        )
        db.add(batch)
        await db.flush()
        for order in range(1, items + 1):
            paper = Paper(
                paper_title=f"Paper {order}", subject="math", source_provider="zjw"
            )
            db.add(paper)
            await db.flush()
            db.add(
                ImportBatchItem(
                    batch_id=batch.id,
                    source_order=order,
                    source_url=f"https://zujuan.xkw.com/gzsx/shijuan/{order}p1.html",
                    paper_id=paper.id,
                    status=(
                        ItemStatus.duplicate
                        if order in set(duplicates)
                        else ItemStatus.discovered
                    ),
                )
            )
        await db.commit()
        return batch.id


async def start_batch(batch_id):
    async with TestSessionLocal() as db:
        return await batch_execution.start_batch_execution(
            db, batch_id=batch_id, identity=identity
        )


def read_batch(factory, batch_id):
    with factory() as db:
        batch = db.get(ImportBatch, batch_id)
        items = list(
            db.scalars(
                select(ImportBatchItem)
                .where(ImportBatchItem.batch_id == batch_id)
                .order_by(ImportBatchItem.source_order)
            )
        )
        jobs = list(db.scalars(select(ImportJob).where(ImportJob.batch_id == batch_id)))
        return batch, items, jobs


def overlaps(intervals):
    """Return the pairs of half-open intervals that overlap."""
    ordered = sorted(intervals)
    clashes = []
    for index in range(1, len(ordered)):
        if ordered[index][0] < ordered[index - 1][1]:
            clashes.append((ordered[index - 1], ordered[index]))
    return clashes


def started_intervals(conn, batch_id):
    per_job = {}
    for event in events(conn):
        if event["batch_id"] != str(batch_id):
            continue
        if event["event"] == "start":
            per_job.setdefault(event["job_id"], []).append([event["at"], None])
        else:
            slots = per_job.get(event["job_id"]) or []
            if slots and slots[-1][1] is None:
                slots[-1][1] = event["at"]
    return [
        (slot[0], slot[1] if slot[1] is not None else slot[0] + 1e-6)
        for slots in per_job.values()
        for slot in slots
    ]


@pytest.mark.asyncio
async def test_real_workers_serial_success_chain_and_single_active_paper(
    active_embedding_binding, sync_factory, harness_state
):
    """B: continuous success advance, one active paper at a time, no approval wait."""
    batch_id = await seed_manifest(items=5, delay=0.2, stages=2)
    await start_batch(batch_id)
    batch_tasks.advance_import_batch_task.delay(str(batch_id))

    wait_for(
        lambda: (
            read_batch(sync_factory, batch_id)[0].execution_status
            == Execution.completed
        ),
        timeout=120,
        message="batch completion",
    )
    batch, items, jobs = read_batch(sync_factory, batch_id)
    assert [item.status for item in items] == [ItemStatus.awaiting_review] * 5
    assert len(jobs) == 5
    assert all(job.status == ImportJobStatus.succeeded for job in jobs)

    conn = harness_state
    starts = [
        event
        for event in events(conn)
        if event["event"] == "start" and event["batch_id"] == str(batch_id)
    ]
    # One stage-1 start per item, ordered by source_order.
    first_stage = [event for event in starts if event["stage_index"] == 1]
    assert len(first_stage) == 5
    order = {str(item.id): item.source_order for item in items}
    job_to_order = {
        str(job.id): order[str(item.id)]
        for job in jobs
        for item in items
        if item.job_id == job.id
    }
    assert [job_to_order[event["job_id"]] for event in first_stage] == [1, 2, 3, 4, 5]
    assert max_live(conn)[str(batch_id)] == 1
    assert overlaps(started_intervals(conn, batch_id)) == []


@pytest.mark.asyncio
async def test_duplicate_messages_and_concurrent_start_create_one_job_per_item(
    active_embedding_binding, sync_factory, harness_state
):
    """E: duplicate broker messages and concurrent start requests stay idempotent."""
    batch_id = await seed_manifest(items=3, delay=0.1)

    def start_once():
        import asyncio

        return asyncio.run(start_batch(batch_id))

    with ThreadPoolExecutor(max_workers=2) as pool:
        list(pool.map(lambda _: start_once(), range(2)))
    for _ in range(6):
        batch_tasks.advance_import_batch_task.delay(str(batch_id))

    wait_for(
        lambda: (
            read_batch(sync_factory, batch_id)[0].execution_status
            == Execution.completed
        ),
        timeout=120,
        message="batch completion",
    )
    _batch, items, jobs = read_batch(sync_factory, batch_id)
    assert len(jobs) == 3
    assert [item.status for item in items] == [ItemStatus.awaiting_review] * 3
    conn = harness_state
    assert max_live(conn)[str(batch_id)] == 1
    stage_counts = conn.hgetall("zjw:harness:stage_count")
    assert len(stage_counts) == 3
    assert all(int(value) == 1 for value in stage_counts.values())


@pytest.mark.asyncio
async def test_commit_survives_broker_dispatch_failure_then_reconciles(
    client, active_embedding_binding, sync_factory, harness_state, monkeypatch
):
    """E: DB commit succeeds even when the broker dispatch raises; reconcile recovers."""
    batch_id = await seed_manifest(items=2, delay=0.0)

    def boom(*_args, **_kwargs):
        raise ConnectionError("broker unavailable")

    monkeypatch.setattr(batch_tasks.advance_import_batch_task, "delay", boom)
    response = await client.post(f"/api/v1/imports/batches/{batch_id}/start")
    assert response.status_code == 202, response.text

    batch, items, jobs = read_batch(sync_factory, batch_id)
    assert batch.execution_status == Execution.running
    assert [item.status for item in items] == [ItemStatus.queued] * 2
    assert jobs == []

    monkeypatch.undo()
    with sync_factory() as db:
        result = batch_tasks.reconcile_import_batch_executions(db)
    assert result["dispatched"] == 1
    wait_for(
        lambda: (
            read_batch(sync_factory, batch_id)[0].execution_status
            == Execution.completed
        ),
        timeout=120,
        message="batch completion after reconciliation",
    )
    _batch, items, jobs = read_batch(sync_factory, batch_id)
    assert [item.status for item in items] == [ItemStatus.awaiting_review] * 2
    assert len(jobs) == 2


@pytest.mark.asyncio
async def test_worker_killed_mid_job_recovers_without_duplicate_success(
    active_embedding_binding, sync_factory, harness_state
):
    """E: a worker killed mid-recognition is re-delivered and the batch finishes."""
    batch_id = await seed_manifest(items=2, delay=0.0)
    await start_batch(batch_id)
    with sync_factory() as db:
        first_job = batch_execution.advance_batch(db, batch_id)
    assert first_job is not None

    conn = harness_state
    conn.sadd("zjw:harness:hang", str(first_job))
    from app.tasks.parse_tasks import dispatch_import_job

    dispatch_import_job.delay(str(first_job))
    start_event = wait_for(
        lambda: next(
            (
                event
                for event in events(conn)
                if event["event"] == "start" and event["job_id"] == str(first_job)
            ),
            None,
        ),
        timeout=60,
        message="first attempt start",
    )
    os.kill(start_event["pid"], 9)
    conn.hdel("zjw:harness:live", str(batch_id))  # killed process cannot decrement
    unblock(conn, first_job)

    wait_for(
        lambda: (
            read_batch(sync_factory, batch_id)[0].execution_status
            == Execution.completed
        ),
        timeout=180,
        message="batch completion after worker loss",
    )
    _batch, items, jobs = read_batch(sync_factory, batch_id)
    assert [item.status for item in items] == [ItemStatus.awaiting_review] * 2
    assert len(jobs) == 2
    attempts = [
        event
        for event in events(conn)
        if event["event"] == "start" and event["job_id"] == str(first_job)
    ]
    assert len(attempts) >= 2, "the lost task must be re-delivered"
    assert attempts[0]["pid"] != attempts[1]["pid"]


@pytest.mark.asyncio
async def test_cancel_interrupted_between_phases_is_recovered_by_reconciliation(
    active_embedding_binding, sync_factory, harness_state, monkeypatch
):
    """E: cancel's second phase is replayed by reconciliation and late delivery cancels."""
    batch_id = await seed_manifest(items=3, delay=0.0)
    await start_batch(batch_id)
    with sync_factory() as db:
        running_job = batch_execution.advance_batch(db, batch_id)

    async def skipped_phase_two(_db, _batch_id):
        return None

    monkeypatch.setattr(batch_execution, "finish_batch_cancellation", skipped_phase_two)
    async with TestSessionLocal() as db:
        await batch_execution.cancel_batch_execution(
            db, batch_id=batch_id, identity=identity
        )
    monkeypatch.undo()

    batch, items, jobs = read_batch(sync_factory, batch_id)
    assert batch.execution_status == Execution.cancelled
    assert [item.status for item in items] == [
        ItemStatus.running,
        ItemStatus.cancelled,
        ItemStatus.cancelled,
    ]

    batch_tasks.reconcile_import_batch_executions_task.delay()
    wait_for(
        lambda: read_batch(sync_factory, batch_id)[2][0].cancel_requested,
        timeout=60,
        message="cancel_requested recovery",
    )
    # A late/duplicate delivery of the claimed job must cancel, never succeed.
    from app.tasks.parse_tasks import dispatch_import_job

    dispatch_import_job.delay(str(running_job))
    wait_for(
        lambda: read_batch(sync_factory, batch_id)[1][0].status == ItemStatus.cancelled,
        timeout=120,
        message="late delivery synced as cancelled",
    )
    batch, items, jobs = read_batch(sync_factory, batch_id)
    assert batch.execution_status == Execution.cancelled
    assert [item.status for item in items] == [ItemStatus.cancelled] * 3
    assert len(jobs) == 1
    assert max_live(harness_state)[str(batch_id)] == 1


@pytest.mark.asyncio
async def test_late_result_of_live_worker_cannot_revive_cancelled_batch(
    active_embedding_binding, sync_factory, harness_state, monkeypatch
):
    """D/E: an interrupted cancel is repaired while a worker is mid-stage."""
    batch_id = await seed_manifest(items=3, delay=0.0)
    await start_batch(batch_id)
    with sync_factory() as db:
        running_job = batch_execution.advance_batch(db, batch_id)
    conn = harness_state
    conn.sadd("zjw:harness:hang", str(running_job))
    from app.tasks.parse_tasks import dispatch_import_job

    dispatch_import_job.delay(str(running_job))
    wait_for(
        lambda: any(
            event["event"] == "start" and event["job_id"] == str(running_job)
            for event in events(conn)
        ),
        timeout=60,
        message="running job start",
    )

    async def skipped_phase_two(_db, _batch_id):
        return None

    monkeypatch.setattr(batch_execution, "finish_batch_cancellation", skipped_phase_two)
    async with TestSessionLocal() as db:
        await batch_execution.cancel_batch_execution(
            db, batch_id=batch_id, identity=identity
        )
    monkeypatch.undo()
    batch, items, jobs = read_batch(sync_factory, batch_id)
    assert batch.execution_status == Execution.cancelled
    assert [item.status for item in items] == [
        ItemStatus.running,
        ItemStatus.cancelled,
        ItemStatus.cancelled,
    ]

    # The stage releases the job row, so reconciliation can still mark the
    # in-flight attempt for cooperative cancellation.
    batch_tasks.reconcile_import_batch_executions_task.delay()
    wait_for(
        lambda: read_batch(sync_factory, batch_id)[2][0].cancel_requested,
        timeout=60,
        message="cancel_requested on the running job",
    )
    unblock(conn, running_job)
    wait_for(
        lambda: read_batch(sync_factory, batch_id)[1][0].status == ItemStatus.cancelled,
        timeout=120,
        message="late result synced as cancelled",
    )
    time.sleep(2)
    batch, items, jobs = read_batch(sync_factory, batch_id)
    assert batch.execution_status == Execution.cancelled
    assert [item.status for item in items] == [ItemStatus.cancelled] * 3
    assert len(jobs) == 1
    assert max_live(conn)[str(batch_id)] == 1


@pytest.mark.asyncio
async def test_terminal_job_without_item_sync_is_repaired_without_rerun(
    active_embedding_binding, sync_factory, harness_state
):
    """E: job finalized but item not synced (crash window) is repaired, never re-run."""
    batch_id = await seed_manifest(items=2, delay=0.0)
    await start_batch(batch_id)
    with sync_factory() as db:
        first_job = batch_execution.advance_batch(db, batch_id)
        # Finalization committed, worker died before item synchronization.
        db.get(ImportJob, first_job).status = ImportJobStatus.succeeded
        db.commit()

    batch_tasks.reconcile_import_batch_executions_task.delay()
    wait_for(
        lambda: (
            read_batch(sync_factory, batch_id)[0].execution_status
            == Execution.completed
        ),
        timeout=120,
        message="batch completion after reconciliation",
    )
    _batch, items, jobs = read_batch(sync_factory, batch_id)
    assert [item.status for item in items] == [ItemStatus.awaiting_review] * 2
    assert len(jobs) == 2
    assert [
        event for event in events(harness_state) if event["job_id"] == str(first_job)
    ] == []


@pytest.mark.asyncio
async def test_duplicate_items_are_skipped_without_blocking_the_order(
    active_embedding_binding, sync_factory, harness_state
):
    """B: manifest duplicates are never queued and never block later items."""
    batch_id = await seed_manifest(items=4, delay=0.0, duplicates=(1, 3))
    await start_batch(batch_id)
    batch_tasks.advance_import_batch_task.delay(str(batch_id))
    wait_for(
        lambda: (
            read_batch(sync_factory, batch_id)[0].execution_status
            == Execution.completed
        ),
        timeout=120,
        message="batch completion with duplicate items",
    )
    _batch, items, jobs = read_batch(sync_factory, batch_id)
    assert [item.status for item in items] == [
        ItemStatus.duplicate,
        ItemStatus.awaiting_review,
        ItemStatus.duplicate,
        ItemStatus.awaiting_review,
    ]
    assert len(jobs) == 2
    assert {str(item.job_id) for item in items[1::2]} == {str(job.id) for job in jobs}
    conn = harness_state
    started = sorted(
        event["at"]
        for event in events(conn)
        if event["event"] == "start" and event["batch_id"] == str(batch_id)
    )
    assert len(started) == 2
    assert max_live(conn)[str(batch_id)] == 1


@pytest.mark.asyncio
async def test_real_worker_failure_pauses_batch_and_never_starts_next_item(
    active_embedding_binding, sync_factory, harness_state
):
    """B/D: a failed item pauses the batch; the next item is never claimed."""
    batch_id = await seed_manifest(items=3, delay=0.0)
    reset_harness(harness_state, delay=0.0, fail_order=[f"{batch_id}:2"])
    await start_batch(batch_id)
    batch_tasks.advance_import_batch_task.delay(str(batch_id))

    wait_for(
        lambda: (
            read_batch(sync_factory, batch_id)[0].execution_status == Execution.paused
        ),
        timeout=120,
        message="batch pause after item failure",
    )
    time.sleep(2)
    batch, items, jobs = read_batch(sync_factory, batch_id)
    assert [item.status for item in items] == [
        ItemStatus.awaiting_review,
        ItemStatus.failed,
        ItemStatus.queued,
    ]
    assert items[1].error_code == "RECOGNITION_REVIEW_FAILED"
    assert batch.execution_error["item_id"] == str(items[1].id)
    assert len(jobs) == 2
    assert max_live(harness_state)[str(batch_id)] == 1


@pytest.mark.asyncio
async def test_lost_job_dispatch_is_recovered_by_the_import_reconciler(
    active_embedding_binding, sync_factory, harness_state
):
    """E: commit succeeds but the job message is lost; the reconciler recovers it."""
    from app.tasks import parse_tasks

    batch_id = await seed_manifest(items=2, delay=0.0)
    await start_batch(batch_id)
    with sync_factory() as db:
        first_job = batch_execution.advance_batch(db, batch_id)
    assert first_job is not None
    with sync_factory() as db:
        assert db.get(ImportJob, first_job).status == ImportJobStatus.queued
        result = parse_tasks.reconcile_import_jobs(db, minimum_age_seconds=0)
    assert result["dispatched"] == 1
    wait_for(
        lambda: (
            read_batch(sync_factory, batch_id)[0].execution_status
            == Execution.completed
        ),
        timeout=120,
        message="batch completion after job dispatch recovery",
    )
    _batch, items, jobs = read_batch(sync_factory, batch_id)
    assert [item.status for item in items] == [ItemStatus.awaiting_review] * 2
    assert len(jobs) == 2


@pytest.mark.asyncio
async def test_local_upload_job_is_not_blocked_by_manifest_gate(
    clean_business_tables, sync_factory, harness_state
):
    """F: non-manifest (local upload) jobs keep their original dispatch behavior."""
    with sync_factory() as db:
        batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
        paper = Paper(
            paper_title="local", source_provider="local_upload", subject="math"
        )
        db.add_all([batch, paper])
        db.flush()
        job = ImportJob(
            batch_id=batch.id,
            paper_id=paper.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.queued,
        )
        db.add(job)
        db.commit()
        job_id = job.id

    from app.tasks.parse_tasks import dispatch_import_job

    dispatch_import_job.delay(str(job_id))
    wait_for(
        lambda: any(
            event["job_id"] == str(job_id) and event["event"] == "end"
            for event in events(harness_state)
        ),
        timeout=60,
        message="local upload job execution",
    )
    with sync_factory() as db:
        assert db.get(ImportJob, job_id).status == ImportJobStatus.succeeded


@pytest.mark.asyncio
async def test_reconciler_rotates_beyond_fifty_active_batches(
    active_embedding_binding, sync_factory, harness_state
):
    """E: with more than 50 active batches, no batch is starved of reconciliation."""
    batch_id = await seed_manifest(items=1, delay=0.0)
    await start_batch(batch_id)
    with sync_factory() as db:
        job_id = batch_execution.advance_batch(db, batch_id)
    assert job_id is not None
    from datetime import datetime, timedelta, timezone

    stale = datetime.now(timezone.utc) - timedelta(days=1)
    with sync_factory() as db:
        for index in range(60):
            paper = Paper(
                paper_title=f"active-{index}",
                subject="math",
                source_provider="zjw",
            )
            batch = ImportBatch(
                created_by=USER_ID,
                source="zjw",
                input_payload={},
                execution_status=Execution.running,
                updated_at=stale,
            )
            db.add_all([paper, batch])
            db.flush()
            job = ImportJob(
                batch_id=batch.id,
                paper_id=paper.id,
                job_type=ImportJobType.initial_import,
                status=ImportJobStatus.running,
            )
            db.add(job)
            db.flush()
            db.add(
                ImportBatchItem(
                    batch_id=batch.id,
                    source_order=1,
                    source_url=f"active-{index}",
                    status=ItemStatus.running,
                    job_id=job.id,
                )
            )
        db.commit()
        assert (
            db.scalar(
                select(func.count(ImportBatch.id)).where(
                    ImportBatch.execution_status == Execution.running
                )
            )
            == 61
        )
        first = batch_tasks.reconcile_import_batch_executions(
            db, dispatcher=lambda _batch: None
        )
        second = batch_tasks.reconcile_import_batch_executions(
            db, dispatcher=lambda _batch: None
        )
        assert first["scanned"] == 50
        assert second["scanned"] == 50
        untouched = db.scalar(
            select(func.count(ImportBatch.id)).where(
                ImportBatch.execution_status == Execution.running,
                ImportBatch.updated_at
                <= datetime.now(timezone.utc) - timedelta(hours=1),
            )
        )
        assert untouched == 0


@pytest.mark.asyncio
async def test_two_batches_run_concurrently_but_each_stays_serial(
    active_embedding_binding, sync_factory, harness_state
):
    """No global slot: hold both first jobs live before letting either finish."""
    from app.tasks.parse_tasks import dispatch_import_job
    from tests.zjw_batch_worker_harness import KEY_HANG, live

    batches = [await seed_manifest(items=2) for _ in range(2)]
    first_jobs = []
    for batch_id in batches:
        await start_batch(batch_id)
        with sync_factory() as db:
            first_jobs.append(batch_execution.advance_batch(db, batch_id))
    assert all(first_jobs)
    harness_state.sadd(KEY_HANG, *(str(job_id) for job_id in first_jobs))
    for job_id in first_jobs:
        dispatch_import_job.delay(str(job_id))
    try:
        wait_for(
            lambda: all(
                live(harness_state).get(str(batch_id)) == 1 for batch_id in batches
            ),
            timeout=60,
            message="both batches concurrently executing their first item",
        )
        for batch_id in batches:
            batch, items, jobs = read_batch(sync_factory, batch_id)
            assert batch.execution_status == Execution.running
            assert [item.status for item in items] == [
                ItemStatus.running,
                ItemStatus.queued,
            ]
            assert len(jobs) == 1
        starts = [event for event in events(harness_state) if event["event"] == "start"]
        assert len({event["pid"] for event in starts}) == 2
    finally:
        unblock(harness_state, *first_jobs)
    wait_for(
        lambda: all(
            read_batch(sync_factory, batch_id)[0].execution_status
            == Execution.completed
            for batch_id in batches
        ),
        timeout=120,
        message="both batches complete independently",
    )
    for batch_id in batches:
        _, items, jobs = read_batch(sync_factory, batch_id)
        assert [item.status for item in items] == [ItemStatus.awaiting_review] * 2
        assert len(jobs) == 2
        assert max_live(harness_state)[str(batch_id)] == 1
        assert overlaps(started_intervals(harness_state, batch_id)) == []
