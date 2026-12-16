"""Regression coverage for review FIX-1 through FIX-7."""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select, text

from app.models import ImportBatch, ImportBatchItem, ImportJob, ImportJobStatus
from app.services.imports import batch_execution, deletion
from app.tasks import batch_tasks, parse_tasks
from tests.conftest import TestSessionLocal, USER_ID
from tests.test_import_batch_execution import (
    manifest as manifest,
    sync_factory as sync_factory,
    start,
    advance,
    finish,
    identity,
    Execution,
    ItemStatus,
)


@pytest.mark.asyncio
async def test_fix1_late_failed_and_superseded_delivery_never_runs(
    manifest, sync_factory, monkeypatch
):
    from app.models import ImportJobType

    await start(manifest)
    old = advance(sync_factory, manifest)
    calls = []
    monkeypatch.setattr(parse_tasks, "SyncSessionLocal", sync_factory)
    monkeypatch.setattr(
        parse_tasks, "run_import_job", lambda db, job_id: calls.append(job_id)
    )
    with sync_factory() as db:
        db.get(ImportJob, old).status = ImportJobStatus.failed
        db.commit()
    # Failed job still owns the item: do not run, but do synchronize its failure.
    parse_tasks.dispatch_import_job(str(old))
    assert calls == []
    with sync_factory() as db:
        assert db.get(ImportBatch, manifest).execution_status == Execution.paused
        item_id = db.scalar(
            select(ImportBatchItem.id).where(ImportBatchItem.job_id == old)
        )
    # 05efbeb0: 配置未变化时重试优先原地复用原任务，派发当前任务正常执行。
    async with TestSessionLocal() as db:
        await batch_execution.retry_batch_item(db, item_id=item_id, identity=identity)
    reused = advance(sync_factory, manifest)
    assert reused == old
    parse_tasks.dispatch_import_job(str(reused))
    assert calls == [old]

    # 当原失败任务配置已漂移无法原地复用时，重试生成替代任务（current != old），
    # 旧任务与任何已被替代的滞留任务的迟到投递仍必须被彻底拦截。
    calls.clear()
    with sync_factory() as db:
        old_job = db.get(ImportJob, old)
        old_job.status = ImportJobStatus.failed
        old_job.stage_inputs = {**(old_job.stage_inputs or {}), "legacy_marker": True}
        paper_id = old_job.paper_id
        db.commit()
    parse_tasks.dispatch_import_job(str(old))
    assert calls == []
    async with TestSessionLocal() as db:
        await batch_execution.retry_batch_item(db, item_id=item_id, identity=identity)
    current = advance(sync_factory, manifest)
    assert current is not None and current != old
    with sync_factory() as db:
        # 05efbeb0: 新建替代任务时顺带清理已被取代的旧失败记录。
        assert db.get(ImportJob, old) is None

    # 即使同批次同试卷上仍残留已被替代的旧失败/取消任务（例如 prune 时因行锁跳过），迟到投递仍被彻底拦截。
    for stale_status in (ImportJobStatus.failed, ImportJobStatus.cancelled):
        with sync_factory() as db:
            stale_superseded = ImportJob(
                batch_id=manifest,
                paper_id=paper_id,
                job_type=ImportJobType.initial_import,
                status=stale_status,
            )
            db.add(stale_superseded)
            db.commit()
            stale_id = stale_superseded.id
        parse_tasks.dispatch_import_job(str(stale_id))
    assert calls == []
    with sync_factory() as db:
        assert (
            db.scalar(
                select(ImportBatchItem.job_id).where(
                    ImportBatchItem.status == ItemStatus.running
                )
            )
            == current
        )


@pytest.mark.asyncio
async def test_fix2_deleting_only_job_keeps_manifest(manifest, sync_factory):
    await start(manifest)
    job_id = advance(sync_factory, manifest)
    finish(sync_factory, job_id, ImportJobStatus.failed)
    async with TestSessionLocal() as db:
        await deletion.delete_import(db, job_id, actor=identity)
    with sync_factory() as db:
        assert db.get(ImportBatch, manifest) is not None
        assert (
            db.scalar(
                select(func.count(ImportBatchItem.id)).where(
                    ImportBatchItem.batch_id == manifest
                )
            )
            == 3
        )
        assert db.get(ImportJob, job_id) is None


@pytest.mark.asyncio
async def test_fix3_deleted_result_releases_slot_and_pauses(manifest, sync_factory):
    await start(manifest)
    job_id = advance(sync_factory, manifest)
    # Finalization committed, but worker died before item synchronization.
    with sync_factory() as db:
        db.get(ImportJob, job_id).status = ImportJobStatus.succeeded
        db.commit()
    async with TestSessionLocal() as db:
        await deletion.delete_job_result(db, job_id, actor=identity)
    with sync_factory() as db:
        assert db.get(ImportJob, job_id).status == ImportJobStatus.result_deleted
        calls = []
        batch_tasks.reconcile_import_batch_executions(db, dispatcher=calls.append)
        item = db.scalar(
            select(ImportBatchItem).where(ImportBatchItem.job_id == job_id)
        )
        assert item.status == ItemStatus.failed
        assert item.error_code == "BATCH_ITEM_UNEXPECTED_JOB_STATUS"
        assert db.get(ImportBatch, manifest).execution_status == Execution.paused
        assert calls == []


@pytest.mark.asyncio
async def test_fix4_cancel_releases_batch_before_job_phase(
    manifest, sync_factory, monkeypatch
):
    await start(manifest)
    advance(sync_factory, manifest)
    original = batch_execution.finish_batch_cancellation
    checked = []

    async def phase_two(db, batch_id):
        with sync_factory() as other:
            other.execute(text("SET LOCAL lock_timeout = '500ms'"))
            batch = other.get(ImportBatch, batch_id, with_for_update=True)
            assert batch.execution_status == Execution.cancelled
            checked.append(True)
        await original(db, batch_id)

    monkeypatch.setattr(batch_execution, "finish_batch_cancellation", phase_two)
    async with TestSessionLocal() as db:
        await batch_execution.cancel_batch_execution(
            db, batch_id=manifest, identity=identity
        )
        await batch_execution.cancel_batch_execution(
            db, batch_id=manifest, identity=identity
        )
    assert checked == [True, True]


@pytest.mark.asyncio
async def test_fix5_reconciler_rotates_beyond_fifty_active_batches(
    manifest, sync_factory
):
    await start(manifest)
    job_id = advance(sync_factory, manifest)
    old = datetime.now(timezone.utc) - timedelta(days=1)
    with sync_factory() as db:
        # Fifty long-running entries formerly monopolized every scan.
        for n in range(50):
            batch = ImportBatch(
                created_by=USER_ID,
                source="zjw",
                input_payload={},
                execution_status=Execution.running,
                updated_at=old,
            )
            db.add(batch)
            db.flush()
            db.add(
                ImportBatchItem(
                    batch_id=batch.id,
                    source_order=1,
                    source_url=f"active-{n}",
                    status=ItemStatus.running,
                    job_id=job_id,
                )
            )
        db.commit()
        calls = []
        batch_tasks.reconcile_import_batch_executions(db, dispatcher=calls.append)
        first_touch = db.get(ImportBatch, manifest).updated_at
        batch_tasks.reconcile_import_batch_executions(db, dispatcher=calls.append)
        db.refresh(db.get(ImportBatch, manifest))
        assert db.get(ImportBatch, manifest).updated_at > first_touch


@pytest.mark.asyncio
async def test_fix6_failed_item_beyond_window_is_current(
    client, manifest, sync_factory
):
    with sync_factory() as db:
        failed_id = uuid.uuid4()
        for n in range(4, 202):
            db.add(
                ImportBatchItem(
                    id=failed_id if n == 201 else uuid.uuid4(),
                    batch_id=manifest,
                    source_order=n,
                    source_url=str(n),
                    status=ItemStatus.failed if n == 201 else ItemStatus.duplicate,
                )
            )
        batch = db.get(ImportBatch, manifest)
        batch.execution_status = Execution.paused
        batch.execution_error = {"item_id": str(failed_id)}
        db.commit()
    response = await client.get(f"/api/v1/imports/batches/{manifest}")
    assert response.status_code == 200
    assert response.json()["items_truncated"]
    assert response.json()["current_item"]["id"] == str(failed_id)


@pytest.mark.asyncio
@pytest.mark.parametrize("recover", [False, True])
async def test_fix7_cancel_waiting_review_and_recover_interrupted_phase(
    manifest, sync_factory, recover
):
    await start(manifest)
    job_id = advance(sync_factory, manifest)
    with sync_factory() as db:
        db.get(ImportJob, job_id).status = ImportJobStatus.awaiting_region_review
        if recover:
            db.get(ImportBatch, manifest).execution_status = Execution.cancelled
        db.commit()
    if recover:
        with sync_factory() as db:
            batch_tasks.reconcile_import_batch_executions(
                db, dispatcher=lambda _: pytest.fail("must not advance")
            )
    else:
        async with TestSessionLocal() as db:
            await batch_execution.cancel_batch_execution(
                db, batch_id=manifest, identity=identity
            )
    with sync_factory() as db:
        assert db.get(ImportJob, job_id).status == ImportJobStatus.cancelled
        assert db.get(ImportJob, job_id).finished_at is not None
        assert (
            db.scalar(
                select(ImportBatchItem.status).where(ImportBatchItem.job_id == job_id)
            )
            == ItemStatus.cancelled
        )


@pytest.mark.asyncio
async def test_fix1_unclaimed_queued_job_rejected_but_reprocess_unaffected(
    manifest, sync_factory, monkeypatch
):
    from app.models import ImportJobType

    await start(manifest)
    job_id = advance(sync_factory, manifest)
    calls = []
    monkeypatch.setattr(parse_tasks, "SyncSessionLocal", sync_factory)
    monkeypatch.setattr(
        parse_tasks, "run_import_job", lambda db, job_id: calls.append(job_id)
    )
    with sync_factory() as db:
        item = db.scalar(
            select(ImportBatchItem).where(ImportBatchItem.job_id == job_id)
        )
        item.status = ItemStatus.queued
        db.commit()
    parse_tasks.dispatch_import_job(str(job_id))
    assert calls == []
    with sync_factory() as db:
        job = db.get(ImportJob, job_id)
        job.job_type = next(
            value for value in ImportJobType if value != ImportJobType.initial_import
        )
        db.commit()
    parse_tasks.dispatch_import_job(str(job_id))
    assert calls == [job_id]


@pytest.mark.asyncio
async def test_fix1_historical_failed_job_keeps_original_dispatch(
    clean_business_tables, sync_factory, monkeypatch
):
    from app.models import ImportJobType, Paper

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
            status=ImportJobStatus.failed,
        )
        db.add(job)
        db.commit()
        job_id = job.id
    calls = []
    monkeypatch.setattr(parse_tasks, "SyncSessionLocal", sync_factory)
    monkeypatch.setattr(
        parse_tasks, "run_import_job", lambda db, job_id: calls.append(job_id)
    )
    parse_tasks.dispatch_import_job(str(job_id))
    assert calls == [job_id]
