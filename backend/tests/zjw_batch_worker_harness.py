"""Real-Celery worker harness for ZJW batch serial-execution tests.

This module is test support, not production code: pytest does not collect it
(no ``test_`` prefix). It serves two purposes:

1. ``recognition_double`` replaces ``app.tasks.parse_tasks.run_import_job``
   inside a real Celery worker process, so a real worker/broker/beat chain can
   be exercised without calling MinerU or any recognition model. The outcome of
   each "recognition" is driven by Redis keys and every start/end is recorded
   there, which lets the test compute the real per-batch concurrency.

2. ``python -m tests.zjw_batch_worker_harness`` starts a real Celery worker
   with that double installed before the worker forks.
"""

from __future__ import annotations

import argparse
import json
import os
import time
import uuid
from datetime import datetime, timezone

KEY_EVENTS = "zjw:harness:events"
KEY_HANG = "zjw:harness:hang"
KEY_FAIL = "zjw:harness:fail"
KEY_DELAY = "zjw:harness:delay"
KEY_STAGES = "zjw:harness:stages"
KEY_LIVE = "zjw:harness:live"
KEY_MAXLIVE = "zjw:harness:maxlive"
KEY_STAGE_COUNT = "zjw:harness:stage_count"
KEY_FAIL_ORDER = "zjw:harness:fail_order"

# Atomically bump the live counter and remember the per-batch high-water mark.
_MAXLIVE_LUA = """
local live = redis.call('HINCRBY', KEYS[1], ARGV[1], 1)
local max = redis.call('HGET', KEYS[2], ARGV[1])
if (not max) or tonumber(max) < live then
  redis.call('HSET', KEYS[2], ARGV[1], live)
end
return live
"""


def require_isolated_resources() -> None:
    """Require explicit opt-in and non-shared loopback endpoints before any I/O."""
    from urllib.parse import urlsplit

    if os.environ.get("ZJW_BATCH_WORKER_E2E") != "1":
        raise RuntimeError("Real worker tests require ZJW_BATCH_WORKER_E2E=1")
    endpoints = []
    for name in ("DATABASE_URL_SYNC", "DATABASE_URL_ASYNC", "REDIS_URL"):
        raw = os.environ.get(name)
        if not raw:
            raise RuntimeError(f"Real worker tests require explicit {name}")
        endpoint = urlsplit(raw)
        if endpoint.query or endpoint.fragment:
            raise RuntimeError(
                f"{name} exclusive endpoints must not include query or fragment"
            )
        shared_ports = {6379} if name == "REDIS_URL" else {5432, 55433}
        if (
            endpoint.hostname not in {"127.0.0.1", "localhost", "::1"}
            or endpoint.port is None
            or endpoint.port in shared_ports
        ):
            raise RuntimeError(f"{name} must use an exclusive non-shared loopback port")
        if name != "REDIS_URL":
            if endpoint.path not in {"/questionbank", "/questionbank_test"}:
                raise RuntimeError("Worker tests require the dedicated test database")
            endpoints.append((endpoint.hostname, endpoint.port, endpoint.path))
    if endpoints[0] != endpoints[1]:
        raise RuntimeError("Worker test database endpoints must match")


def redis_client():
    import redis

    from app.config import settings

    return redis.Redis.from_url(settings.REDIS_URL)


def reset(
    conn, *, delay: float = 0.0, stages: int = 1, fail=(), hang=(), fail_order=()
) -> None:
    """Reset harness state for one test."""
    pipe = conn.pipeline()
    pipe.delete(
        KEY_EVENTS,
        KEY_HANG,
        KEY_FAIL,
        KEY_LIVE,
        KEY_MAXLIVE,
        KEY_STAGE_COUNT,
        KEY_FAIL_ORDER,
    )
    pipe.set(KEY_DELAY, str(delay))
    pipe.set(KEY_STAGES, str(stages))
    if fail:
        pipe.sadd(KEY_FAIL, *[str(item) for item in fail])
    if hang:
        pipe.sadd(KEY_HANG, *[str(item) for item in hang])
    if fail_order:
        pipe.sadd(KEY_FAIL_ORDER, *[str(item) for item in fail_order])
    pipe.execute()


def unblock(conn, *job_ids) -> None:
    conn.srem(KEY_HANG, *[str(job_id) for job_id in job_ids])


def events(conn) -> list[dict]:
    return [json.loads(raw) for raw in conn.lrange(KEY_EVENTS, 0, -1)]


def max_live(conn) -> dict[str, int]:
    return {
        key.decode(): int(value) for key, value in conn.hgetall(KEY_MAXLIVE).items()
    }


def live(conn) -> dict[str, int]:
    return {key.decode(): int(value) for key, value in conn.hgetall(KEY_LIVE).items()}


def _record(conn, kind: str, job, *, stage_index: int) -> None:
    conn.rpush(
        KEY_EVENTS,
        json.dumps(
            {
                "event": kind,
                "job_id": str(job.id),
                "batch_id": str(job.batch_id) if job.batch_id else None,
                "status": job.status.value if job.status else None,
                "pid": os.getpid(),
                "stage_index": stage_index,
                "at": time.time(),
            }
        ),
    )


def self_should_fail(conn, db, job, batch_key: str) -> bool:
    """Fail this job when it is listed by id or by (batch, source_order)."""
    from sqlalchemy import select

    from app.models import ImportBatchItem

    if str(job.id) in {value.decode() for value in conn.smembers(KEY_FAIL)}:
        return True
    orders = {value.decode() for value in conn.smembers(KEY_FAIL_ORDER)}
    if not orders:
        return False
    order = db.scalar(
        select(ImportBatchItem.source_order).where(ImportBatchItem.job_id == job.id)
    )
    return order is not None and f"{batch_key}:{order}" in orders


def recognition_double(db, job_id: uuid.UUID) -> bool:
    """Deterministic stand-in for ``run_import_job`` inside a worker process.

    Returns ``True`` while more stages remain (the dispatcher then re-queues the
    same job), ``False`` once the job reached a terminal status.
    """
    from app.models import ImportJob, ImportJobStatus

    conn = redis_client()
    job = db.get(ImportJob, job_id)
    if job is None:
        db.commit()
        return False
    if job.status in (
        ImportJobStatus.succeeded,
        ImportJobStatus.cancelled,
        ImportJobStatus.skipped_duplicate,
        ImportJobStatus.failed,
    ):
        db.commit()
        return False

    batch_key = str(job.batch_id) if job.batch_id else "<none>"
    stages = int(conn.get(KEY_STAGES) or 1)
    stage_index = int(conn.hincrby(KEY_STAGE_COUNT, str(job_id), 1))
    _record(conn, "start", job, stage_index=stage_index)
    conn.eval(_MAXLIVE_LUA, 2, KEY_LIVE, KEY_MAXLIVE, batch_key)
    try:
        # run_import_job commits before running a stage, so the job row is free
        # for controls and reconciliation while recognition is in flight.
        db.commit()
        if conn.sismember(KEY_HANG, str(job_id)):
            deadline = time.time() + 120
            while time.time() < deadline and conn.sismember(KEY_HANG, str(job_id)):
                time.sleep(0.05)
        delay = float(conn.get(KEY_DELAY) or 0)
        if delay:
            time.sleep(delay)
        db.commit()
        job = db.get(ImportJob, job_id, populate_existing=True)
        if job is None:
            return False
        # Cancellation is collaborative in production: honour the flag instead
        # of finishing the recognition.
        if job.cancel_requested:
            job.status = ImportJobStatus.cancelled
            job.finished_at = datetime.now(timezone.utc)
        elif stage_index < stages:
            db.commit()
            return True
        elif self_should_fail(conn, db, job, batch_key):
            job.status = ImportJobStatus.failed
            job.error_code = "RECOGNITION_REVIEW_FAILED"
            job.error_detail = {"message": "harness recognition failure"}
        else:
            job.status = ImportJobStatus.succeeded
        db.commit()
        return False
    finally:
        conn.hincrby(KEY_LIVE, batch_key, -1)
        _record(conn, "end", job, stage_index=stage_index)


def _install_double() -> None:
    import app.tasks.parse_tasks as parse_tasks

    parse_tasks.run_import_job = recognition_double


def main() -> None:
    require_isolated_resources()
    parser = argparse.ArgumentParser()
    parser.add_argument("--name", default="zjw-harness-worker")
    parser.add_argument("--concurrency", type=int, default=2)
    parser.add_argument("--loglevel", default="WARNING")
    args, _extra = parser.parse_known_args()

    from app.tasks.celery_app import celery_app
    from celery.signals import worker_process_init

    _install_double()

    @worker_process_init.connect
    def _install_in_child(**_kwargs):  # pragma: no cover - worker side
        _install_double()

    celery_app.worker_main(
        [
            "worker",
            "-n",
            args.name,
            "-c",
            str(args.concurrency),
            "-l",
            args.loglevel,
            "--without-gossip",
            "--without-mingle",
        ]
    )


if __name__ == "__main__":  # pragma: no cover - worker entry point
    main()
