import contextlib
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio
from sqlalchemy import create_engine, func, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.api.dependencies import Identity, UserRole, get_current_identity
from app.database import get_async_session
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
from app.services.imports import batch_execution, deletion
from app.services.imports.batch_execution import (
    advance_batch,
    sync_item_from_job,
    start_batch_execution,
    resume_batch_execution,
    cancel_batch_execution,
    retry_batch_item,
)
from app.services.imports.submission import persist_zjw_discovered_papers
from app.services.imports.zjw_discovery import DiscoveredPaper
from app.tasks import batch_tasks, parse_tasks
from app.tasks.batch_tasks import reconcile_import_batch_executions
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.conftest import TEST_DB_SYNC_URL, TestSessionLocal, USER_ID, _make_session_override

identity = Identity(user_id=USER_ID, role=UserRole.admin)


def skip_preflight(monkeypatch):
    """开跑前检查由 test_batch_preflight.py 覆盖；不验证它的用例无需配置组卷网登录态。"""
    async def passed(_db, _batch):
        return []

    monkeypatch.setattr(batch_execution, "run_preflight", passed)


@pytest.fixture
def sync_factory():
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    yield sessionmaker(engine, expire_on_commit=False)
    engine.dispose()


@pytest_asyncio.fixture
async def manifest(active_embedding_binding):
    async with TestSessionLocal() as db:
        from app.services.imports.embedding_snapshot import freeze_embedding_binding_snapshot
        from tests.test_execution_config import seed_chat
        from app.services.imports.recognition import _freeze_binding

        await seed_chat(db)
        vision = await _freeze_binding(db, "question_extract_vision", images=True)
        vector = await freeze_embedding_binding_snapshot(db)
        batch = ImportBatch(
            created_by=USER_ID,
            source="zjw",
            input_payload={
                "embedding_binding_snapshot": vector,
                "pipeline_version": "zjw-question-llm-v1",
                "recognition_mode": "vision_llm",
                "review_mode": "manual",
                "source_edition": "student",
                "extract_binding": vision,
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


def finish(factory, job_id, status, code="RECOGNITION_REVIEW_FAILED"):
    with factory() as db:
        job = db.get(ImportJob, job_id)
        job.status = status
        if status == ImportJobStatus.failed:
            job.error_code = code
            job.error_detail = {"message": "test failure"}
        db.flush()
        result = sync_item_from_job(db, job)
        db.commit()
        return result


@pytest.mark.asyncio
async def test_start_idempotent_and_three_concurrent_slots_in_batch(manifest, sync_factory):
    with sync_factory() as db:
        paper_4 = Paper(paper_title="Paper 4", subject="math", source_provider="zjw")
        db.add(paper_4)
        db.flush()
        db.add(
            ImportBatchItem(
                batch_id=manifest,
                source_order=4,
                source_url="https://zujuan.xkw.com/gzsx/shijuan/4p1.html",
                paper_id=paper_4.id,
                status=ItemStatus.discovered,
            )
        )
        db.commit()

    await start(manifest)
    await start(manifest)
    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(lambda _: advance(sync_factory, manifest), range(5)))
    admitted = [job_id for job_id in results if job_id is not None]
    assert len(admitted) == 3
    assert advance(sync_factory, manifest) is None
    with sync_factory() as db:
        assert db.scalar(select(func.count(ImportJob.id))) == 3
        running_items = list(
            db.scalars(
                select(ImportBatchItem)
                .where(
                    ImportBatchItem.batch_id == manifest,
                    ImportBatchItem.status == ItemStatus.running,
                )
                .order_by(ImportBatchItem.source_order)
            )
        )
        assert [item.source_order for item in running_items] == [1, 2, 3]
        for item in running_items:
            job = db.get(ImportJob, item.job_id)
            assert job.stage_inputs["source_request_policy"] == {
                "min_seconds": 10,
                "max_seconds": 20,
            }
            assert db.get(Paper, item.paper_id).created_by_job_id == job.id
        fourth_item = db.scalar(
            select(ImportBatchItem).where(
                ImportBatchItem.batch_id == manifest,
                ImportBatchItem.source_order == 4,
            )
        )
        assert fourth_item.status == ItemStatus.queued and fourth_item.job_id is None
        fourth_item.status = ItemStatus.skipped
        db.commit()

    # 第 1、2 题完成而第 3 题仍在运行且已无待排队项时，绝不能提前将批次标为 completed。
    for running_job_id in admitted[:2]:
        finish(sync_factory, running_job_id, ImportJobStatus.succeeded)
    assert advance(sync_factory, manifest) is None
    with sync_factory() as db:
        assert db.get(ImportBatch, manifest).execution_status == Execution.running

    # 第 3 题完成后，再推进即刻将批次收尾为 completed。
    finish(sync_factory, admitted[2], ImportJobStatus.succeeded)
    assert advance(sync_factory, manifest) is None
    with sync_factory() as db:
        assert db.get(ImportBatch, manifest).execution_status == Execution.completed


@pytest.mark.asyncio
async def test_failure_pauses_then_resume_continues_next(manifest, sync_factory):
    await start(manifest)
    first = advance(sync_factory, manifest)
    assert finish(sync_factory, first, ImportJobStatus.failed, code="ZJW_SOURCE_RESTRICTED") == (manifest, False)
    assert advance(sync_factory, manifest) is None
    with sync_factory() as db:
        batch = db.get(ImportBatch, manifest)
        assert batch.execution_status == Execution.paused
        assert batch.execution_error["error_code"] == "ZJW_SOURCE_RESTRICTED"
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
async def test_paper_level_failure_does_not_pause_and_next_paper_runs(manifest, sync_factory):
    await start(manifest)
    first = advance(sync_factory, manifest)
    # 试卷级失败：标记该条目，批次继续，并通知调度器立即推进下一份。
    assert finish(sync_factory, first, ImportJobStatus.failed) == (manifest, True)
    with sync_factory() as db:
        batch = db.get(ImportBatch, manifest)
        assert batch.execution_status == Execution.running and batch.execution_error is None
        failed = db.scalar(select(ImportBatchItem).where(ImportBatchItem.job_id == first))
        assert failed.status == ItemStatus.failed and failed.error_code == "RECOGNITION_REVIEW_FAILED"
    second = advance(sync_factory, manifest)
    assert second and second != first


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
        assert retried.job_id == first and retried.error_code is None
    retry = advance(sync_factory, manifest)
    assert retry == first
    async with TestSessionLocal() as db:
        await cancel_batch_execution(db, batch_id=manifest, identity=identity)
        await cancel_batch_execution(db, batch_id=manifest, identity=identity)
    with sync_factory() as db:
        reused = db.get(ImportJob, first)
        assert reused.status == ImportJobStatus.queued
        assert reused.retry_count == 1
        assert reused.cancel_requested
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

    # 仅 1 项运行且仍有 queued 时，对账仍会补位派发。
    job_1 = advance(sync_factory, manifest)
    assert job_1 is not None
    with sync_factory() as db:
        assert (
            reconcile_import_batch_executions(db, dispatcher=calls.append)["dispatched"]
            == 1
        )

    # 满 3 项并行运行时不再空转派发。
    job_2 = advance(sync_factory, manifest)
    job_3 = advance(sync_factory, manifest)
    assert job_2 is not None and job_3 is not None
    with sync_factory() as db:
        assert (
            reconcile_import_batch_executions(db, dispatcher=calls.append)["dispatched"]
            == 0
        )

    # 先终态前 2 项（仍有 1 项运行且无待办），既不空转派发也不提前 completed。
    with sync_factory() as db:
        for finished_id in (job_1, job_2):
            db.get(ImportJob, finished_id).status = ImportJobStatus.succeeded
        db.commit()
        assert (
            reconcile_import_batch_executions(db, dispatcher=calls.append)["dispatched"]
            == 0
        )
        assert db.get(ImportBatch, manifest).execution_status == Execution.running

        # 第 3 项也终态后，对账调度收尾并置 completed。
        db.get(ImportJob, job_3).status = ImportJobStatus.succeeded
        db.commit()
        assert (
            reconcile_import_batch_executions(db, dispatcher=calls.append)["dispatched"]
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
        items = list(
            db.scalars(
                select(ImportBatchItem)
                .where(ImportBatchItem.batch_id == manifest)
                .order_by(ImportBatchItem.source_order)
            )
        )
        items[0].status, items[0].job_id = ItemStatus.running, None
        items[1].status = ItemStatus.running
        db.commit()
        assert (
            reconcile_import_batch_executions(db, dispatcher=calls.append)["dispatched"]
            == 0
        )
        assert db.get(ImportBatch, manifest).execution_status == Execution.paused
        assert items[0].error_code == "BATCH_ITEM_ORPHANED"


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
    # 失败为试卷级（无暂停类错误码），与其他终态一样唤醒批次继续推进。
    assert calls == [str(manifest)]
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


async def _recollect_failed_item(batch_id, factory, *, admit=True):
    """A 已失败，B 通过真实发现接纳同一 Paper；返回两个独立批次。"""
    from app.services.imports.submission import _persist_zjw_paper
    from app.services.imports.zjw_discovery import DiscoveredPaper
    await start(batch_id)
    old_job_id = advance(factory, batch_id)
    finish(factory, old_job_id, ImportJobStatus.failed)
    async with TestSessionLocal() as db:
        item = await db.scalar(select(ImportBatchItem).where(ImportBatchItem.job_id == old_job_id))
        paper = await db.get(Paper, item.paper_id)
        url = 'https://zujuan.xkw.com/gzsx/shijuan/11p901.html'
        paper.source_url = paper.canonical_url = url
        paper.source_external_id = '901'
        first = await db.get(ImportBatch, batch_id)
        second = ImportBatch(created_by=USER_ID, source='zjw', input_payload=dict(first.input_payload),
            discovery_status=ImportBatchDiscoveryStatus.completed)
        db.add(second)
        await db.flush()
        second_item_id = None
        if admit:
            outcome, second_item_id = await _persist_zjw_paper(db, batch_id=second.id,
                paper=DiscoveredPaper(url, url, '901', '重采集', None), source_order=1,
                subject='math', identity=identity)
            assert outcome == 'created'
        await db.commit()
        return item.id, second.id, second_item_id, paper.id


@pytest.mark.asyncio
async def test_retry_cannot_requeue_paper_already_admitted_by_recollection(manifest, sync_factory):
    from app.utils.errors import BusinessError, ErrorCode
    first_item_id, second, _second_item, paper_id = await _recollect_failed_item(manifest, sync_factory)
    async with TestSessionLocal() as db:
        with pytest.raises(BusinessError) as exc:
            await retry_batch_item(db, item_id=first_item_id, identity=identity)
        assert exc.value.code == ErrorCode.IDEMPOTENCY_CONFLICT
        await db.rollback()
    await start(second)
    job_id = advance(sync_factory, second)
    assert job_id is not None
    finish(sync_factory, job_id, ImportJobStatus.succeeded)
    with sync_factory() as db:
        item = db.get(ImportBatchItem, first_item_id)
        assert item.status == ItemStatus.failed
        assert len(list(db.scalars(select(ImportJob.id).where(ImportJob.paper_id == paper_id)))) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize('other_finished', [False, True], ids=['other-queued', 'other-succeeded'])
async def test_executor_rechecks_historical_retry_against_other_admission(manifest, sync_factory, other_finished):
    first_item_id, second, _second_item, paper_id = await _recollect_failed_item(manifest, sync_factory)
    # Simulate an already-persisted retry from the old code or a delayed control.
    with sync_factory() as db:
        item = db.get(ImportBatchItem, first_item_id)
        item.status, item.job_id = ItemStatus.queued, None
        db.get(ImportBatch, manifest).execution_status = Execution.running
        db.commit()
    if other_finished:
        # Another legitimate delivery finishes between admission and executor.
        with sync_factory() as db:
            other_item = db.scalar(select(ImportBatchItem).where(ImportBatchItem.batch_id == second))
            other_job = ImportJob(batch_id=second, paper_id=paper_id, job_type=ImportJobType.initial_import,
                status=ImportJobStatus.succeeded)
            db.add(other_job)
            db.flush()
            other_item.status, other_item.job_id = ItemStatus.awaiting_review, other_job.id
            db.commit()
    assert advance(sync_factory, manifest) is None
    with sync_factory() as db:
        item = db.get(ImportBatchItem, first_item_id)
        assert item.status == ItemStatus.duplicate and item.job_id is None
        assert db.scalar(select(func.count(ImportJob.id)).where(ImportJob.paper_id == paper_id,
            ImportJob.status.in_((ImportJobStatus.queued, ImportJobStatus.running)))) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize('winner', ['retry', 'recollect'])
async def test_retry_and_recollection_serialize_on_paper(manifest, sync_factory, monkeypatch, winner):
    import asyncio
    from sqlalchemy import event
    from app.services.imports import batch_execution, submission
    from app.services.imports.zjw_discovery import DiscoveredPaper
    from app.utils.errors import BusinessError, ErrorCode
    from tests.conftest import engine

    first_item_id, second, _, paper_id = await _recollect_failed_item(manifest, sync_factory, admit=False)
    held, release, contended = asyncio.Event(), asyncio.Event(), asyncio.Event()
    attempts = []

    def observe_lock(_conn, _cursor, statement, _parameters, _context, _many):
        if 'FROM papers' in statement and 'FOR UPDATE' in statement:
            attempts.append(statement)
            if len(attempts) == 2:
                contended.set()

    original_audit = batch_execution._audit
    original_admission = submission._zjw_paper_blocks_recollection

    async def audit(db, batch, actor, action, item=None):
        if winner == 'retry' and action == 'import.batch_item_retried':
            held.set()
            await asyncio.wait_for(release.wait(), 10)
        return await original_audit(db, batch, actor, action, item)

    async def admission(db, paper):
        if winner == 'recollect':
            held.set()
            await asyncio.wait_for(release.wait(), 10)
        return await original_admission(db, paper)

    monkeypatch.setattr(batch_execution, '_audit', audit)
    monkeypatch.setattr(submission, '_zjw_paper_blocks_recollection', admission)

    async def retry():
        async with TestSessionLocal() as db:
            try:
                await retry_batch_item(db, item_id=first_item_id, identity=identity)
                return 'retried'
            except BusinessError as exc:
                assert exc.code == ErrorCode.IDEMPOTENCY_CONFLICT
                await db.rollback()
                return 'blocked'

    async def recollect():
        async with TestSessionLocal() as db:
            # The discovery worker locks its own batch before Paper too.
            await db.get(ImportBatch, second, with_for_update=True)
            paper = await db.get(Paper, paper_id)
            outcome, _ = await submission._persist_zjw_paper(db, batch_id=second,
                paper=DiscoveredPaper(paper.source_url, paper.canonical_url, '901', '重采集', None),
                source_order=1, subject='math', identity=identity)
            await db.commit()
            return outcome

    operations = {'retry': retry, 'recollect': recollect}
    tasks = []
    event.listen(engine.sync_engine, 'before_cursor_execute', observe_lock)
    try:
        tasks.append(asyncio.create_task(operations[winner]()))
        await asyncio.wait_for(held.wait(), 10)
        tasks.append(asyncio.create_task(operations['recollect' if winner == 'retry' else 'retry']()))
        await asyncio.wait_for(contended.wait(), 10)
        assert not tasks[1].done()  # Other transaction attempted the held Paper lock.
        release.set()
        results = await asyncio.wait_for(asyncio.gather(*tasks), 10)
    finally:
        release.set()
        await asyncio.gather(*tasks, return_exceptions=True)
        event.remove(engine.sync_engine, 'before_cursor_execute', observe_lock)
    assert results == (['retried', 'skipped'] if winner == 'retry' else ['created', 'blocked'])
    with sync_factory() as db:
        pending = list(db.scalars(select(ImportBatchItem).where(
            ImportBatchItem.paper_id == paper_id,
            ImportBatchItem.status.in_((ItemStatus.discovered, ItemStatus.queued, ItemStatus.running)))))
        assert len(pending) == 1
        admitted_batch = pending[0].batch_id
    if winner == 'recollect':
        await start(admitted_batch)
    job_id = advance(sync_factory, admitted_batch)
    assert job_id is not None
    finish(sync_factory, job_id, ImportJobStatus.succeeded)
    with sync_factory() as db:
        assert db.scalar(select(func.count(ImportJob.id)).where(
            ImportJob.paper_id == paper_id, ImportJob.status != ImportJobStatus.failed)) == 1


@pytest.mark.asyncio
async def test_executor_locks_configuration_before_batch_and_paper(manifest, sync_factory):
    from sqlalchemy import event

    await start(manifest)
    locked = []
    def observe(_conn, _cursor, statement, _parameters, _context, _many):
        if 'FOR UPDATE' in statement:
            locked.append(statement)
    engine = sync_factory.kw['bind']
    event.listen(engine, 'before_cursor_execute', observe)
    try:
        assert advance(sync_factory, manifest) is not None
    finally:
        event.remove(engine, 'before_cursor_execute', observe)
    positions = {
        table: next(i for i, sql in enumerate(locked) if f'FROM {table}' in sql)
        for table in ('model_purpose_controls', 'import_batches', 'papers')
    }
    assert positions['model_purpose_controls'] < positions['import_batches'] < positions['papers']


@pytest.mark.asyncio
async def test_batch_manifest_projects_finalized_review_items_as_completed(
    client, manifest, sync_factory
):
    """验证 AI/人工定稿（question_review.status == succeeded）的批次项投影为 completed，未定稿仍为 awaiting_review。"""
    await start(manifest)
    job_ids = []
    for _ in range(3):
        job_id = advance(sync_factory, manifest)
        assert job_id is not None
        finish(sync_factory, job_id, ImportJobStatus.succeeded)
        job_ids.append(job_id)

    with sync_factory() as db:
        first_job = db.get(ImportJob, job_ids[0])
        first_job.stage_states = {"question_review": {"status": "succeeded"}}
        second_job = db.get(ImportJob, job_ids[1])
        second_job.stage_states = {"question_review": {"status": "pending"}}
        # third_job 无 question_review 标记，验证历史兼容数据继续投影为 awaiting_review
        db.commit()

    detail_resp = await client.get(f"/api/v1/imports/batches/{manifest}")
    assert detail_resp.status_code == 200
    detail = detail_resp.json()
    assert detail["counts"] == {"completed": 1, "awaiting_review": 2}
    assert [item["status"] for item in detail["items"]] == [
        "completed",
        "awaiting_review",
        "awaiting_review",
    ]

    list_resp = await client.get("/api/v1/imports/batches")
    assert list_resp.status_code == 200
    matched = [row for row in list_resp.json()["items"] if row["batch_id"] == str(manifest)]
    assert len(matched) == 1
    assert matched[0]["counts"] == {"completed": 1, "awaiting_review": 2}


@pytest.mark.asyncio
async def test_rejected_retry_requires_current_failure_ack(manifest, sync_factory):
    from app.models import AuditEvent
    from app.utils.errors import BusinessError, ErrorCode

    await start(manifest)
    first = advance(sync_factory, manifest)
    assert finish(sync_factory, first, ImportJobStatus.failed) == (manifest, True)
    with sync_factory() as db:
        item = db.scalar(select(ImportBatchItem).where(ImportBatchItem.job_id == first))
        item.error_code = "ZJW_ASSET_UNAVAILABLE"
        item.error_detail = {"message": "test", "retryable": False}
        db.commit()
        item_id, observed = item.id, item.updated_at
    async with TestSessionLocal() as db:
        with pytest.raises(BusinessError) as err:
            await retry_batch_item(db, item_id=item_id, identity=identity)
        assert err.value.code == ErrorCode.TASK_NOT_RETRYABLE
        await db.rollback()
        item = await retry_batch_item(db, item_id=item_id, identity=identity, acknowledged_failure_at=observed)
        assert item.status == ItemStatus.queued
        evidence = await db.scalar(select(AuditEvent).where(
            AuditEvent.action == "import.batch_item_failure_acknowledged", AuditEvent.entity_id == item.id,
        ))
        assert evidence is not None and evidence.evidence["error_code"] == "ZJW_ASSET_UNAVAILABLE"


@pytest.mark.asyncio
async def test_manifest_persists_order_duplicate_and_no_jobs(committed_case):
    del committed_case
    papers = [
        DiscoveredPaper(
            source_url=f"https://zujuan.xkw.com/gzsx/shijuan/{n}p1.html",
            canonical_url=f"https://zujuan.xkw.com/gzsx/shijuan/{n}p1.html",
            source_external_id=str(n),
            source_title=f"Paper {n}",
            discovered_from_url=None,
        )
        for n in (880001, 880002)
    ]
    async with TestSessionLocal() as db:
        first = ImportBatch(created_by=USER_ID, source="zjw", input_payload={})
        db.add(first)
        await db.flush()
        summary = await persist_zjw_discovered_papers(
            db,
            batch_id=first.id,
            papers=papers,
            normalized_subject="math",
            identity=None,
        )
        assert len(summary.created_item_ids) == 2
        again = await persist_zjw_discovered_papers(
            db,
            batch_id=first.id,
            papers=papers,
            normalized_subject="math",
            identity=None,
        )
        assert again.already_recorded_count == 2
        second = ImportBatch(created_by=USER_ID, source="zjw", input_payload={})
        db.add(second)
        await db.flush()
        duplicate = await persist_zjw_discovered_papers(
            db,
            batch_id=second.id,
            papers=papers,
            normalized_subject="math",
            identity=None,
        )
        assert duplicate.skipped_count == 2
        items = list(
            await db.scalars(
                select(ImportBatchItem)
                .where(ImportBatchItem.batch_id == first.id)
                .order_by(ImportBatchItem.source_order)
            )
        )
        assert [item.source_order for item in items] == [1, 2]
        assert all(
            item.job_id is None and item.status == ItemStatus.discovered
            for item in items
        )
        assert await db.scalar(select(func.count(ImportJob.id))) == 0
        assert all(
            paper.created_by_job_id is None for paper in await db.scalars(select(Paper))
        )
        assert set(
            await db.scalars(
                select(ImportBatchItem.status).where(
                    ImportBatchItem.batch_id == second.id
                )
            )
        ) == {ItemStatus.duplicate}
        with pytest.raises(IntegrityError):
            async with db.begin_nested():
                db.add(
                    ImportBatchItem(
                        batch_id=first.id,
                        source_order=1,
                        source_url="duplicate-order",
                        status=ItemStatus.restricted,
                    )
                )
                await db.flush()
        db.add(
            ImportBatchItem(
                batch_id=first.id,
                source_order=3,
                source_url="restricted",
                status=ItemStatus.restricted,
                error_code="access_restricted",
            )
        )
        await db.commit()
        assert await db.scalar(select(func.count(ImportJob.id))) == 0


_PERM_OTHER_ID = uuid.UUID("00000000-0000-0000-0000-0000000000aa")
_PERM_OWNER = Identity(user_id=USER_ID, role=UserRole.user)
_PERM_ADMIN = Identity(user_id=USER_ID, role=UserRole.admin)
_PERM_STRANGER = Identity(user_id=_PERM_OTHER_ID, role=UserRole.user)


@contextlib.asynccontextmanager
async def _batch_client_as(db_session, actor):
    from app.main import app

    app.dependency_overrides[get_async_session] = _make_session_override(db_session)
    app.dependency_overrides[get_current_identity] = lambda: actor
    transport = ASGITransport(app=app)
    try:
        async with AsyncClient(transport=transport, base_url="http://test") as client:
            yield client
    finally:
        app.dependency_overrides.clear()


async def _seed_two_permission_batches():
    async with TestSessionLocal() as db:
        batch_ids = {}
        for label, created_by, item_status in (
            ("mine", USER_ID, ItemStatus.failed),
            ("theirs", _PERM_OTHER_ID, ItemStatus.failed),
        ):
            batch = ImportBatch(
                created_by=created_by,
                source="zjw",
                input_payload={},
                discovery_status=ImportBatchDiscoveryStatus.completed,
            )
            db.add(batch)
            await db.flush()
            for order in range(1, 3):
                paper = Paper(
                    paper_title=f"{label}-{order}",
                    subject="math",
                    source_provider="zjw",
                )
                db.add(paper)
                await db.flush()
                db.add(
                    ImportBatchItem(
                        batch_id=batch.id,
                        source_order=order,
                        source_url=f"https://zujuan.xkw.com/gzsx/shijuan/{order}p1.html",
                        paper_id=paper.id,
                        status=item_status,
                    )
                )
            batch_ids[label] = batch.id
        await db.commit()
        return batch_ids


@pytest.mark.asyncio
async def test_read_scope_for_owner_admin_and_stranger(
    committed_case, db_session
):
    del committed_case
    batch_ids = await _seed_two_permission_batches()
    async with TestSessionLocal() as db:
        item_id = await db.scalar(
            select(ImportBatchItem.id).where(
                ImportBatchItem.batch_id == batch_ids["theirs"]
            )
        )

    async with _batch_client_as(db_session, _PERM_OWNER) as client:
        listed = await client.get("/api/v1/imports/batches")
        assert listed.status_code == 200
        assert {row["batch_id"] for row in listed.json()["items"]} == {
            str(batch_ids["mine"])
        }
        assert (
            await client.get(f"/api/v1/imports/batches/{batch_ids['mine']}")
        ).status_code == 200
        assert (
            await client.get(f"/api/v1/imports/batches/{batch_ids['theirs']}")
        ).status_code == 404
        assert (
            await client.post(f"/api/v1/imports/batches/{batch_ids['theirs']}/start")
        ).status_code == 403
        assert (
            await client.post(f"/api/v1/imports/batches/{batch_ids['theirs']}/resume")
        ).status_code == 403
        assert (
            await client.post(
                f"/api/v1/imports/batches/{batch_ids['theirs']}/cancel-execution"
            )
        ).status_code == 403
        assert (
            await client.post(f"/api/v1/imports/batch-items/{item_id}/retry")
        ).status_code == 403

    async with _batch_client_as(db_session, _PERM_ADMIN) as client:
        listed = await client.get("/api/v1/imports/batches")
        assert {row["batch_id"] for row in listed.json()["items"]} == {
            str(batch_ids["mine"]),
            str(batch_ids["theirs"]),
        }
        assert (
            await client.get(f"/api/v1/imports/batches/{batch_ids['theirs']}")
        ).status_code == 200
        started = await client.post(
            f"/api/v1/imports/batches/{batch_ids['theirs']}/start"
        )
        assert started.status_code == 202, started.text
        assert started.json()["execution_status"] == "running"
        resumed = await client.post(
            f"/api/v1/imports/batches/{batch_ids['theirs']}/resume"
        )
        assert resumed.status_code == 202
        retried = await client.post(f"/api/v1/imports/batch-items/{item_id}/retry")
        assert retried.status_code == 202, retried.text
        cancelled = await client.post(
            f"/api/v1/imports/batches/{batch_ids['theirs']}/cancel-execution"
        )
        assert cancelled.status_code == 200
        assert cancelled.json()["execution_status"] == "cancelled"

    async with _batch_client_as(db_session, _PERM_STRANGER) as client:
        assert (
            await client.get(f"/api/v1/imports/batches/{batch_ids['mine']}")
        ).status_code == 404


@pytest.mark.asyncio
async def test_legacy_batch_without_manifest_still_reads_and_controls(
    committed_case, db_session
):
    del committed_case
    async with TestSessionLocal() as db:
        batch = ImportBatch(
            created_by=USER_ID,
            source="zjw",
            input_payload={},
            discovery_status=ImportBatchDiscoveryStatus.completed,
        )
        paper = Paper(paper_title="legacy", subject="math", source_provider="zjw")
        db.add_all([batch, paper])
        await db.flush()
        db.add(
            ImportJob(
                batch_id=batch.id,
                paper_id=paper.id,
                job_type=ImportJobType.initial_import,
                status=ImportJobStatus.succeeded,
            )
        )
        await db.commit()
        batch_id = batch.id

    async with _batch_client_as(db_session, _PERM_OWNER) as client:
        response = await client.get(f"/api/v1/imports/batches/{batch_id}")
        assert response.status_code == 200
        body = response.json()
        assert body["items"] == []
        assert body["counts"] == {"awaiting_review": 1}
        assert body["execution_status"] == "idle"
        listed = await client.get("/api/v1/imports/batches")
        assert listed.status_code == 200
        assert str(batch_id) in {row["batch_id"] for row in listed.json()["items"]}


@pytest.mark.asyncio
async def test_fix1_late_failed_and_superseded_delivery_never_runs(
    manifest, sync_factory, monkeypatch
):
    await start(manifest)
    old = advance(sync_factory, manifest)
    calls = []
    monkeypatch.setattr(parse_tasks, "SyncSessionLocal", sync_factory)
    monkeypatch.setattr(
        parse_tasks, "run_import_job", lambda db, job_id: calls.append(job_id)
    )
    with sync_factory() as db:
        late = db.get(ImportJob, old)
        late.status = ImportJobStatus.failed
        late.error_code = "MODEL_NOT_CONFIGURED"
        db.commit()
    parse_tasks.dispatch_import_job(str(old))
    assert calls == []
    with sync_factory() as db:
        assert db.get(ImportBatch, manifest).execution_status == Execution.paused
        item_id = db.scalar(
            select(ImportBatchItem.id).where(ImportBatchItem.job_id == old)
        )
    async with TestSessionLocal() as db:
        await batch_execution.retry_batch_item(db, item_id=item_id, identity=identity)
    reused = advance(sync_factory, manifest)
    assert reused == old
    parse_tasks.dispatch_import_job(str(reused))
    assert calls == [old]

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
        assert db.get(ImportJob, old) is None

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
    committed_case, sync_factory, monkeypatch
):
    del committed_case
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


def _items(db, batch_id):
    return list(db.scalars(
        select(ImportBatchItem).where(ImportBatchItem.batch_id == batch_id).order_by(ImportBatchItem.source_order)
    ))


@pytest.mark.asyncio
async def test_failure_streak_follows_finish_order_not_transaction_start(manifest, sync_factory):
    """并发收尾时事务开始得早不代表结束得早，连续失败要按真实完成顺序判断。"""
    with sync_factory() as early:
        early.execute(select(1))  # 先开事务，最后才收尾
        with sync_factory() as later:
            success = _items(later, manifest)[0]
            batch_execution.mark_item_finished(success, ItemStatus.awaiting_review)
            later.commit()
        failed = _items(early, manifest)[1]
        batch_execution.mark_item_finished(failed, ItemStatus.failed)
        early.commit()
    with sync_factory() as db:
        first, second = _items(db, manifest)[:2]
        assert second.updated_at > first.updated_at


@pytest.mark.asyncio
async def test_skipped_duplicate_does_not_break_the_failure_streak(manifest, sync_factory):
    with sync_factory() as db:
        template = _items(db, manifest)[0]
        for order in range(10, 14):
            db.add(ImportBatchItem(batch_id=manifest, source_order=order, source_url=template.source_url,
                                   status=ItemStatus.queued))
        db.commit()
    with sync_factory() as db:
        batch = db.get(ImportBatch, manifest)
        rows = [row for row in _items(db, manifest) if row.source_order >= 10]
        for row, status in zip(rows, (ItemStatus.failed, ItemStatus.failed, ItemStatus.duplicate, ItemStatus.failed)):
            row.error_code = "AI_REVIEW_FAILED" if status is ItemStatus.failed else None
            batch_execution.mark_item_finished(row, status)
            db.flush()
        assert batch_execution._failure_pauses_batch(db, batch, rows[-1]) is True


@pytest.mark.asyncio
async def test_preflight_guards_retry_but_not_repeated_start_of_a_running_batch(manifest, sync_factory, monkeypatch):
    from app.services.imports.batch_preflight import PreflightCheck
    from app.utils.errors import BusinessError

    async def failing(*_args, **_kwargs):
        return [PreflightCheck("source_gate", "fail", "来源已暂停")]

    await start(manifest)
    first = advance(sync_factory, manifest)
    finish(sync_factory, first, ImportJobStatus.failed, code="ZJW_SOURCE_RESTRICTED")
    with sync_factory() as db:
        item_id = db.scalar(select(ImportBatchItem.id).where(ImportBatchItem.job_id == first))
        observed = db.get(ImportBatchItem, item_id).updated_at
    monkeypatch.setattr(batch_execution, "run_preflight", failing)
    async with TestSessionLocal() as db:
        with pytest.raises(BusinessError, match="来源已暂停"):
            await batch_execution.retry_batch_item(db, item_id=item_id, identity=identity, acknowledged_failure_at=observed)
        await db.rollback()
    with sync_factory() as db:
        assert db.get(ImportBatch, manifest).execution_status == Execution.paused
        assert db.get(ImportBatchItem, item_id).status == ItemStatus.failed
        db.get(ImportBatch, manifest).execution_status = Execution.running
        db.commit()
    # 已在运行的批次重复点启动或恢复保持幂等，不因检查失败而报错。
    await start(manifest)
    async with TestSessionLocal() as db:
        await resume_batch_execution(db, batch_id=manifest, identity=identity)
