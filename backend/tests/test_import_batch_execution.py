import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
import pytest_asyncio
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.api.dependencies import Identity, UserRole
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
from app.services.imports.batch_execution import (
    advance_batch,
    sync_item_from_job,
    start_batch_execution,
    resume_batch_execution,
    cancel_batch_execution,
    retry_batch_item,
)
from app.tasks.batch_tasks import reconcile_import_batch_executions
from tests.conftest import TestSessionLocal, TEST_DB_SYNC_URL, USER_ID

identity = Identity(user_id=USER_ID, role=UserRole.admin)


@pytest.fixture
def sync_factory():
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    yield sessionmaker(engine, expire_on_commit=False)
    engine.dispose()


@pytest_asyncio.fixture
async def manifest(active_embedding_binding):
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
        for order in range(1, 4):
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
                )
            )
        await db.commit()
        return batch.id


async def start(batch_id):
    async with TestSessionLocal() as db:
        return await start_batch_execution(db, batch_id=batch_id, identity=identity)


def advance(factory, batch_id):
    with factory() as db:
        return advance_batch(db, batch_id)


def finish(factory, job_id, status):
    with factory() as db:
        job = db.get(ImportJob, job_id)
        job.status = status
        if status == ImportJobStatus.failed:
            job.error_code = "RECOGNITION_REVIEW_FAILED"
            job.error_detail = {"message": "test failure"}
        db.flush()
        result = sync_item_from_job(db, job)
        db.commit()
        return result


@pytest.mark.asyncio
async def test_start_idempotent_and_serial_database_guards(manifest, sync_factory):
    await start(manifest)
    await start(manifest)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: advance(sync_factory, manifest), range(2)))
    assert sum(job_id is not None for job_id in results) == 1
    assert advance(sync_factory, manifest) is None
    with sync_factory() as db:
        assert db.scalar(select(func.count(ImportJob.id))) == 1
        item = db.scalar(
            select(ImportBatchItem).where(
                ImportBatchItem.batch_id == manifest,
                ImportBatchItem.status == ItemStatus.running,
            )
        )
        assert item.source_order == 1
        job = db.get(ImportJob, item.job_id)
        assert job.stage_inputs["source_request_policy"] == {
            "min_seconds": 10,
            "max_seconds": 20,
        }
        assert db.get(Paper, item.paper_id).created_by_job_id == job.id
        with pytest.raises(IntegrityError):
            with db.begin_nested():
                db.add(
                    ImportBatchItem(
                        batch_id=manifest,
                        source_order=99,
                        source_url="second-running",
                        status=ItemStatus.running,
                    )
                )
                db.flush()


@pytest.mark.asyncio
async def test_failure_pauses_then_resume_continues_next(manifest, sync_factory):
    await start(manifest)
    first = advance(sync_factory, manifest)
    assert finish(sync_factory, first, ImportJobStatus.failed) == (manifest, False)
    assert advance(sync_factory, manifest) is None
    with sync_factory() as db:
        batch = db.get(ImportBatch, manifest)
        assert batch.execution_status == Execution.paused
        assert batch.execution_error["error_code"] == "RECOGNITION_REVIEW_FAILED"
        calls = []
        assert (
            reconcile_import_batch_executions(db, dispatcher=calls.append)["dispatched"]
            == 0
        )
        assert calls == []
    async with TestSessionLocal() as db:
        await resume_batch_execution(db, batch_id=manifest, identity=identity)
    second = advance(sync_factory, manifest)
    assert second and second != first
    with sync_factory() as db:
        assert (
            db.scalar(
                select(ImportBatchItem.source_order).where(
                    ImportBatchItem.job_id == second
                )
            )
            == 2
        )


@pytest.mark.asyncio
async def test_cancel_and_retry_preserve_audit_job(manifest, sync_factory):
    await start(manifest)
    first = advance(sync_factory, manifest)
    finish(sync_factory, first, ImportJobStatus.failed)
    async with TestSessionLocal() as db:
        item = await db.scalar(
            select(ImportBatchItem).where(ImportBatchItem.job_id == first)
        )
        retried = await retry_batch_item(db, item_id=item.id, identity=identity)
        assert retried.job_id is None and retried.error_code is None
    retry = advance(sync_factory, manifest)
    assert retry != first
    async with TestSessionLocal() as db:
        await cancel_batch_execution(db, batch_id=manifest, identity=identity)
        await cancel_batch_execution(db, batch_id=manifest, identity=identity)
    with sync_factory() as db:
        assert db.get(ImportJob, first).status == ImportJobStatus.failed
        assert db.get(ImportJob, retry).cancel_requested
        assert (
            db.scalar(
                select(func.count(ImportBatchItem.id)).where(
                    ImportBatchItem.batch_id == manifest,
                    ImportBatchItem.status == ItemStatus.cancelled,
                )
            )
            == 2
        )
    assert finish(sync_factory, retry, ImportJobStatus.cancelled) == (manifest, False)
    assert advance(sync_factory, manifest) is None


@pytest.mark.asyncio
async def test_reconcile_terminal_orphan_and_completed(manifest, sync_factory):
    await start(manifest)
    calls = []
    with sync_factory() as db:
        assert (
            reconcile_import_batch_executions(db, dispatcher=calls.append)["dispatched"]
            == 1
        )
    assert calls == [str(manifest)]
    for _ in range(3):
        job_id = advance(sync_factory, manifest)
        with sync_factory() as db:
            assert (
                reconcile_import_batch_executions(db, dispatcher=calls.append)[
                    "dispatched"
                ]
                == 0
            )
            job = db.get(ImportJob, job_id)
            job.status = ImportJobStatus.succeeded
            db.commit()
            assert (
                reconcile_import_batch_executions(db, dispatcher=calls.append)[
                    "dispatched"
                ]
                == 1
            )
    assert advance(sync_factory, manifest) is None
    with sync_factory() as db:
        assert db.get(ImportBatch, manifest).execution_status == Execution.completed
        assert set(db.scalars(select(ImportBatchItem.status))) == {
            ItemStatus.awaiting_review
        }
        batch = db.get(ImportBatch, manifest)
        batch.execution_status = Execution.running
        item = db.scalar(select(ImportBatchItem).limit(1))
        item.status, item.job_id = ItemStatus.running, None
        db.commit()
        assert (
            reconcile_import_batch_executions(db, dispatcher=calls.append)["dispatched"]
            == 0
        )
        assert db.get(ImportBatch, manifest).execution_status == Execution.paused
        assert item.error_code == "BATCH_ITEM_ORPHANED"


@pytest.mark.asyncio
async def test_api_legacy_counts_and_list_route(
    client, db_session, clean_business_tables
):
    batch = ImportBatch(
        created_by=USER_ID,
        source="zjw",
        input_payload={},
        discovery_status=ImportBatchDiscoveryStatus.completed,
    )
    db_session.add(batch)
    await db_session.flush()
    for status in (
        ImportJobStatus.succeeded,
        ImportJobStatus.failed,
        ImportJobStatus.skipped_duplicate,
    ):
        paper = Paper(paper_title="Legacy", subject="math", source_provider="zjw")
        db_session.add(paper)
        await db_session.flush()
        db_session.add(
            ImportJob(
                batch_id=batch.id,
                paper_id=paper.id,
                status=status,
                job_type=ImportJobType.initial_import,
            )
        )
    await db_session.commit()
    response = await client.get(f"/api/v1/imports/batches/{batch.id}")
    assert response.status_code == 200
    assert response.json()["counts"] == {
        "awaiting_review": 1,
        "failed": 1,
        "skipped": 1,
    }
    assert response.json()["items"] == []
    response = await client.get("/api/v1/imports/batches")
    assert response.status_code == 200
    assert response.json()["total"] == 1


@pytest.mark.asyncio
async def test_api_controls_dispatch_only_after_commit(
    client, manifest, sync_factory, monkeypatch
):
    from app.tasks.batch_tasks import advance_import_batch_task

    seen = []

    def dispatch(batch_id):
        with sync_factory() as db:
            assert (
                db.get(ImportBatch, uuid.UUID(batch_id)).execution_status
                == Execution.running
            )
        seen.append(batch_id)

    monkeypatch.setattr(advance_import_batch_task, "delay", dispatch)
    for _ in range(2):
        response = await client.post(f"/api/v1/imports/batches/{manifest}/start")
        assert response.status_code == 202, response.text
        assert response.json()["counts"] == {"queued": 3}
    assert len(seen) == 2
    job_id = advance(sync_factory, manifest)
    finish(sync_factory, job_id, ImportJobStatus.failed)
    response = await client.post(f"/api/v1/imports/batches/{manifest}/resume")
    assert response.status_code == 202
    with sync_factory() as db:
        item_id = db.scalar(
            select(ImportBatchItem.id).where(ImportBatchItem.job_id == job_id)
        )
    response = await client.post(f"/api/v1/imports/batch-items/{item_id}/retry")
    assert response.status_code == 202
    assert response.json()["counts"] == {"queued": 3}
    response = await client.post(f"/api/v1/imports/batch-items/{item_id}/retry")
    assert response.status_code == 422  # TASK_NOT_RETRYABLE，与既有 retry 端点一致
    response = await client.post(f"/api/v1/imports/batches/{manifest}/cancel-execution")
    assert response.status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "terminal",
    [
        ImportJobStatus.succeeded,
        ImportJobStatus.failed,
        ImportJobStatus.cancelled,
        ImportJobStatus.skipped_duplicate,
    ],
)
async def test_parse_wrapper_syncs_all_terminal_returns(
    manifest, sync_factory, monkeypatch, terminal
):
    from app.tasks import parse_tasks, batch_tasks

    await start(manifest)
    job_id = advance(sync_factory, manifest)
    calls = []

    def run(db, job_id):
        db.get(ImportJob, job_id).status = terminal
        db.commit()
        return False

    monkeypatch.setattr(parse_tasks, "SyncSessionLocal", sync_factory)
    monkeypatch.setattr(parse_tasks, "run_import_job", run)
    monkeypatch.setattr(batch_tasks.advance_import_batch_task, "delay", calls.append)
    parse_tasks.dispatch_import_job(str(job_id))
    with sync_factory() as db:
        assert (
            db.scalar(
                select(ImportBatchItem.status).where(ImportBatchItem.job_id == job_id)
            )
            != ItemStatus.running
        )
    assert calls == ([] if terminal == ImportJobStatus.failed else [str(manifest)])
    # Redelivery of the terminal job is an idempotent no-op.
    parse_tasks.dispatch_import_job(str(job_id))
    assert len(calls) <= 1


@pytest.mark.asyncio
async def test_permissions_and_legacy_retry_cannot_bypass_serial_gate(
    manifest, sync_factory
):
    from app.services.imports.control import retry_job
    from app.utils.errors import BusinessError, ErrorCode

    async with TestSessionLocal() as db:
        with pytest.raises(BusinessError) as exc:
            await start_batch_execution(
                db,
                batch_id=manifest,
                identity=Identity(user_id=uuid.uuid4(), role=UserRole.user),
            )
        assert exc.value.code == ErrorCode.PERMISSION_DENIED
        await db.rollback()
    await start(manifest)
    job_id = advance(sync_factory, manifest)
    finish(sync_factory, job_id, ImportJobStatus.failed)
    async with TestSessionLocal() as db:
        with pytest.raises(BusinessError) as exc:
            await retry_job(db, job_id=job_id, identity=identity)
        assert exc.value.code == ErrorCode.TASK_NOT_RETRYABLE


@pytest.mark.asyncio
async def test_detail_truncation_keeps_current_item_outside_window(
    client, manifest, sync_factory
):
    with sync_factory() as db:
        for order in range(4, 205):
            db.add(
                ImportBatchItem(
                    batch_id=manifest,
                    source_order=order,
                    source_url=f"item-{order}",
                    status=ItemStatus.running if order == 204 else ItemStatus.duplicate,
                )
            )
        db.commit()
    response = await client.get(f"/api/v1/imports/batches/{manifest}")
    assert response.status_code == 200
    body = response.json()
    assert len(body["items"]) == 200 and body["items_truncated"]
    assert body["current_item"]["source_order"] == 204
    assert sum(body["counts"].values()) == 204
