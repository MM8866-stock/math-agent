import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from sqlalchemy import create_engine, func, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.api.dependencies import Identity, UserRole
from app.models import (
    ImportBatch,
    ImportBatchDiscoveryStatus,
    ImportBatchItem,
    ImportBatchItemStatus as ItemStatus,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
)
from app.config import settings
from app.services.imports.ai_review_config import ZJW_MINERU_PROMPT_VERSION, ZJW_SOLUTION_LOCATOR
from app.services.imports.batch_execution import (
    advance_batch,
    start_batch_execution,
    sync_item_from_job,
)
from app.services.imports.embedding_snapshot import freeze_embedding_binding_snapshot
from app.services.imports.mineru_snapshot import mineru_config_snapshot
from app.services.imports.recognition import PIPELINE_MINERU_REGION, PIPELINE_ZJW_QUESTION, _freeze_binding
from app.tasks.import_pipeline import dispatcher
from tests.conftest import TEST_DB_SYNC_URL, TestSessionLocal, USER_ID
from tests.test_execution_config import seed_chat

identity = Identity(user_id=USER_ID, role=UserRole.admin)


@pytest.fixture
def sync_factory():
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    yield sessionmaker(engine, expire_on_commit=False)
    engine.dispose()


@pytest_asyncio.fixture
async def zjw_snapshots(active_embedding_binding):
    async with TestSessionLocal() as db:
        await seed_chat(db)
        vision = await _freeze_binding(db, "question_extract_vision", images=True)
        vector = await freeze_embedding_binding_snapshot(db)
        await db.commit()
        return vision, vector


async def _create_zjw_batch(
    snapshots: tuple[dict, dict],
    *,
    source_edition: str,
    order_offset: int = 0,
    extra_payload: dict | None = None,
) -> tuple[uuid.UUID, uuid.UUID, uuid.UUID]:
    vision, vector = snapshots
    async with TestSessionLocal() as db:
        payload = {
            "embedding_binding_snapshot": vector,
            "pipeline_version": PIPELINE_ZJW_QUESTION,
            "recognition_mode": "vision_llm",
            "review_mode": "manual",
            "source_edition": source_edition,
            "extract_binding": vision,
            "source_request_policy": {"min_seconds": 10, "max_seconds": 20},
        }
        if extra_payload:
            payload.update(extra_payload)
        batch = ImportBatch(
            created_by=USER_ID,
            source="zjw",
            input_payload=payload,
            discovery_status=ImportBatchDiscoveryStatus.completed,
        )
        db.add(batch)
        await db.flush()
        paper = Paper(
            paper_title=f"Paper {source_edition} {order_offset}",
            subject="math",
            source_provider="zjw",
        )
        db.add(paper)
        await db.flush()
        item = ImportBatchItem(
            batch_id=batch.id,
            source_order=1,
            source_url=f"https://zujuan.xkw.com/gzsx/shijuan/{order_offset}p1.html",
            paper_id=paper.id,
        )
        db.add(item)
        await db.commit()
        return batch.id, item.id, paper.id


async def _start(batch_id: uuid.UUID):
    async with TestSessionLocal() as db:
        return await start_batch_execution(db, batch_id=batch_id, identity=identity)


def _advance(factory, batch_id: uuid.UUID) -> uuid.UUID | None:
    with factory() as db:
        return advance_batch(db, batch_id)


def _finish(factory, job_id: uuid.UUID, status: ImportJobStatus):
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
async def test_concurrent_advance_across_independent_batches_caps_at_three(zjw_snapshots, sync_factory):
    editions = ["annotated", "student", "annotated", "student", "annotated"]
    batches = [
        (await _create_zjw_batch(zjw_snapshots, source_edition=ed, order_offset=100 + i))[0]
        for i, ed in enumerate(editions)
    ]
    for bid in batches:
        await _start(bid)

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(lambda bid: _advance(sync_factory, bid), batches))

    admitted = [job_id for job_id in results if job_id is not None]
    assert len(admitted) == 3
    losing_batches = [bid for bid, jid in zip(batches, results) if jid is None]
    assert len(losing_batches) == 2

    # 超出 3 并发上限的批次保持 queued，即使已准入任务进入 running 也不创建新任务。
    for bid in losing_batches:
        assert _advance(sync_factory, bid) is None
    with sync_factory() as db:
        for winning_job_id in admitted:
            db.get(ImportJob, winning_job_id).status = ImportJobStatus.running
        db.commit()
    for bid in losing_batches:
        assert _advance(sync_factory, bid) is None

    with sync_factory() as db:
        assert db.scalar(select(func.count(ImportJob.id))) == 3
        for bid in losing_batches:
            losing_item = db.scalar(select(ImportBatchItem).where(ImportBatchItem.batch_id == bid))
            assert losing_item.status == ItemStatus.queued
            assert losing_item.job_id is None


@pytest.mark.asyncio
async def test_queued_retry_zjw_item_does_not_consume_retry_while_blocked(
    zjw_snapshots, sync_factory, monkeypatch
):
    from app.pipeline.mineru_client import MinerUClient

    monkeypatch.setattr(MinerUClient, "_require_configured", lambda self: None)
    monkeypatch.setattr(settings, "MINERU_MODEL_VERSION", "vlm")
    extra = {
        "extract_prompt_version": ZJW_MINERU_PROMPT_VERSION,
        "solution_locator": ZJW_SOLUTION_LOCATOR,
        "mineru_config": mineru_config_snapshot(),
    }
    blockers = [
        (await _create_zjw_batch(zjw_snapshots, source_edition="annotated", order_offset=201, extra_payload=extra))[0],
        (await _create_zjw_batch(zjw_snapshots, source_edition="student", order_offset=202))[0],
        (await _create_zjw_batch(zjw_snapshots, source_edition="annotated", order_offset=203, extra_payload=extra))[0],
    ]
    batch_target, item_target, paper_target = await _create_zjw_batch(
        zjw_snapshots, source_edition="annotated", order_offset=204, extra_payload=extra
    )
    for bid in (*blockers, batch_target):
        await _start(bid)

    blocker_jobs = [_advance(sync_factory, bid) for bid in blockers]
    assert all(blocker_jobs)

    # 目标重试项绑定一个 retry_count=1 的失败任务并处于 queued。
    with sync_factory() as db:
        batch_row = db.get(ImportBatch, batch_target)
        from app.services.imports.batch_config_refresh import item_execution_payload
        from app.services.imports.submission import build_zjw_stage_inputs

        item_row = db.get(ImportBatchItem, item_target)
        payload = item_execution_payload(batch_row.input_payload, item_target)
        stage_inputs = build_zjw_stage_inputs(
            payload,
            paper=item_row,
            snapshot=payload["embedding_binding_snapshot"],
            source_request_policy=payload.get("source_request_policy"),
        )
        failed_job = ImportJob(
            batch_id=batch_target,
            paper_id=paper_target,
            job_type=ImportJobType.initial_import,
            source_url=item_row.source_url,
            status=ImportJobStatus.failed,
            current_stage=ImportJobStage.extracting_questions,
            retry_count=1,
            stage_inputs=stage_inputs,
            stage_states={},
            stage_outputs={},
        )
        db.add(failed_job)
        db.flush()
        item_row.job_id = failed_job.id
        item_row.status = ItemStatus.queued
        failed_job_id = failed_job.id
        db.commit()

    # 全局 3 名额已被占满：保持 queued，且不得递增 retry_count。
    assert _advance(sync_factory, batch_target) is None
    with sync_factory() as db:
        job_row = db.get(ImportJob, failed_job_id)
        item_row = db.get(ImportBatchItem, item_target)
        assert job_row.retry_count == 1
        assert job_row.status == ImportJobStatus.failed
        assert item_row.status == ItemStatus.queued

    # 释放 1 个名额后立即恢复并递增 retry_count。
    _finish(sync_factory, blocker_jobs[0], ImportJobStatus.succeeded)
    resumed_job_id = _advance(sync_factory, batch_target)
    assert resumed_job_id == failed_job_id
    with sync_factory() as db:
        job_row = db.get(ImportJob, failed_job_id)
        item_row = db.get(ImportBatchItem, item_target)
        assert job_row.retry_count == 2
        assert job_row.status == ImportJobStatus.queued
        assert item_row.status == ItemStatus.running


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "terminal_status",
    [
        ImportJobStatus.succeeded,
        ImportJobStatus.failed,
        ImportJobStatus.cancelled,
        ImportJobStatus.skipped_duplicate,
    ],
)
async def test_terminal_status_releases_zjw_slot(zjw_snapshots, sync_factory, terminal_status):
    editions = ["annotated", "student", "annotated", "student"]
    batches = [
        (await _create_zjw_batch(zjw_snapshots, source_edition=ed, order_offset=250 + i))[0]
        for i, ed in enumerate(editions)
    ]
    for bid in batches:
        await _start(bid)

    jobs = [_advance(sync_factory, bid) for bid in batches[:3]]
    assert all(jobs)
    assert _advance(sync_factory, batches[3]) is None

    _finish(sync_factory, jobs[0], terminal_status)
    job_4 = _advance(sync_factory, batches[3])
    assert job_4 is not None and job_4 not in jobs

    with sync_factory() as db:
        item_4 = db.scalar(select(ImportBatchItem).where(ImportBatchItem.batch_id == batches[3]))
        assert item_4.status == ItemStatus.running
        assert item_4.job_id == job_4


@pytest.mark.asyncio
async def test_worker_contention_queued_zjw_jobs_caps_at_three(
    zjw_snapshots, sync_factory, monkeypatch
):
    job_ids = []
    with sync_factory() as db:
        pass
    for idx in range(5):
        ed = "annotated" if idx % 2 == 0 else "student"
        batch_id, _, paper_id = await _create_zjw_batch(
            zjw_snapshots, source_edition=ed, order_offset=301 + idx
        )
        await _start(batch_id)
        with sync_factory() as db:
            job = ImportJob(
                batch_id=batch_id,
                paper_id=paper_id,
                job_type=ImportJobType.initial_import,
                source_url=f"https://zujuan.xkw.com/gzsx/shijuan/{301 + idx}p1.html",
                status=ImportJobStatus.queued,
                current_stage=ImportJobStage.extracting_questions,
                stage_inputs={"pipeline_version": PIPELINE_ZJW_QUESTION, "source_edition": ed},
                stage_states={},
                stage_outputs={},
            )
            db.add(job)
            db.commit()
            job_ids.append(job.id)

    executed = []

    def fake_run_stage(db, jid, stage):
        executed.append((jid, stage))
        job = db.get(ImportJob, jid)
        job.current_stage = ImportJobStage.embedding
        db.commit()

    monkeypatch.setattr(dispatcher, "_run_stage", fake_run_stage)

    def run_worker(jid):
        with sync_factory() as db:
            return dispatcher.run_import_job(db, jid)

    with ThreadPoolExecutor(max_workers=5) as pool:
        results = list(pool.map(run_worker, job_ids))

    assert len(executed) == 3
    assert sum(bool(r) for r in results) == 3
    with sync_factory() as db:
        statuses = {jid: db.get(ImportJob, jid).status for jid in job_ids}
        assert list(statuses.values()).count(ImportJobStatus.running) == 3
        assert list(statuses.values()).count(ImportJobStatus.queued) == 2


@pytest.mark.asyncio
async def test_legacy_multiple_running_zjw_jobs_only_oldest_three_advance(
    zjw_snapshots, sync_factory, monkeypatch
):
    now = datetime.now(timezone.utc)
    ids = []
    for idx in range(4):
        ed = "annotated" if idx % 2 == 0 else "student"
        batch_id, _, paper_id = await _create_zjw_batch(
            zjw_snapshots, source_edition=ed, order_offset=401 + idx
        )
        with sync_factory() as db:
            job = ImportJob(
                batch_id=batch_id,
                paper_id=paper_id,
                job_type=ImportJobType.initial_import,
                source_url=f"https://zujuan.xkw.com/gzsx/shijuan/{401 + idx}p1.html",
                status=ImportJobStatus.running,
                current_stage=ImportJobStage.extracting_questions,
                stage_inputs={"pipeline_version": PIPELINE_ZJW_QUESTION, "source_edition": ed},
                stage_states={},
                stage_outputs={},
                created_at=now - timedelta(minutes=10 - idx),
            )
            db.add(job)
            db.commit()
            ids.append(job.id)

    executed = []

    def fake_run_stage(db, jid, stage):
        executed.append((jid, stage))
        job = db.get(ImportJob, jid)
        job.current_stage = ImportJobStage.embedding
        db.commit()

    monkeypatch.setattr(dispatcher, "_run_stage", fake_run_stage)

    with sync_factory() as db:
        assert dispatcher.run_import_job(db, ids[3]) is False
    assert executed == []

    for oldest_id in ids[:3]:
        with sync_factory() as db:
            assert dispatcher.run_import_job(db, oldest_id) is True
    assert executed == [(jid, "extracting_questions") for jid in ids[:3]]


@pytest.mark.asyncio
async def test_pdf_import_unaffected_by_three_running_zjw_jobs(
    zjw_snapshots, sync_factory, monkeypatch
):
    editions = ["annotated", "student", "annotated"]
    zjw_batches = [
        (await _create_zjw_batch(zjw_snapshots, source_edition=ed, order_offset=501 + i))[0]
        for i, ed in enumerate(editions)
    ]
    blocked_batch, _, _ = await _create_zjw_batch(zjw_snapshots, source_edition="student", order_offset=504)
    for bid in (*zjw_batches, blocked_batch):
        await _start(bid)

    zjw_jobs = [_advance(sync_factory, bid) for bid in zjw_batches]
    assert all(zjw_jobs)
    with sync_factory() as db:
        for jid in zjw_jobs:
            db.get(ImportJob, jid).status = ImportJobStatus.running
        db.commit()

    # 第 4 份组卷网任务（即便是普通版）也被全局 3 并发上限拦住；但非组卷网 PDF 不受影响。
    assert _advance(sync_factory, blocked_batch) is None

    with sync_factory() as db:
        pdf_paper = Paper(paper_title="PDF Paper", subject="math", source_provider="pdf")
        db.add(pdf_paper)
        db.flush()
        pdf_job = ImportJob(
            paper_id=pdf_paper.id,
            job_type=ImportJobType.initial_import,
            status=ImportJobStatus.queued,
            current_stage=ImportJobStage.embedding,
            stage_inputs={"pipeline_version": PIPELINE_MINERU_REGION},
            stage_states={},
            stage_outputs={},
        )
        db.add(pdf_job)
        db.commit()
        pdf_job_id = pdf_job.id

    executed = []

    def fake_run_stage(db, jid, stage):
        executed.append((jid, stage))
        job = db.get(ImportJob, jid)
        job.current_stage = ImportJobStage.embedding
        db.commit()

    monkeypatch.setattr(dispatcher, "_run_stage", fake_run_stage)

    with sync_factory() as db:
        dispatcher.run_import_job(db, pdf_job_id)

    assert executed == [(pdf_job_id, "embedding")]


@pytest.mark.asyncio
async def test_failed_zjw_job_freeing_slot_wakes_another_pending_running_batch(
    zjw_snapshots, sync_factory, monkeypatch
):
    from app.tasks import batch_tasks, parse_tasks

    batches = [
        (await _create_zjw_batch(zjw_snapshots, source_edition="student", order_offset=601 + i))[0]
        for i in range(4)
    ]
    for bid in batches:
        await _start(bid)

    jobs = [_advance(sync_factory, bid) for bid in batches[:3]]
    assert all(jobs)
    assert _advance(sync_factory, batches[3]) is None

    dispatched_batches = []

    def fail_stage(db, jid, stage):
        del stage
        job = db.get(ImportJob, jid)
        job.status = ImportJobStatus.failed
        job.error_code = "RECOGNITION_REVIEW_FAILED"
        job.error_detail = {"message": "test failure"}
        db.commit()

    monkeypatch.setattr(parse_tasks, "SyncSessionLocal", sync_factory)
    monkeypatch.setattr(dispatcher, "_run_stage", fail_stage)
    monkeypatch.setattr(batch_tasks.advance_import_batch_task, "delay", dispatched_batches.append)

    parse_tasks.dispatch_import_job(str(jobs[0]))

    assert dispatched_batches == [str(batches[3])]

    # 对同一已终态任务再次投递必须保持幂等无操作，不得重复唤醒批次。
    parse_tasks.dispatch_import_job(str(jobs[0]))
    assert dispatched_batches == [str(batches[3])]


@pytest.mark.asyncio
async def test_succeeded_single_item_batch_immediately_wakes_next_pending_batch(
    zjw_snapshots, sync_factory, monkeypatch
):
    from app.tasks import batch_tasks, parse_tasks

    batches = [
        (await _create_zjw_batch(zjw_snapshots, source_edition="student", order_offset=701 + i))[0]
        for i in range(4)
    ]
    for bid in batches:
        await _start(bid)

    jobs = [_advance(sync_factory, bid) for bid in batches[:3]]
    assert all(jobs)
    assert _advance(sync_factory, batches[3]) is None

    dispatched_batches = []

    def succeed_stage(db, jid, stage):
        del stage
        job = db.get(ImportJob, jid)
        job.status = ImportJobStatus.succeeded
        db.commit()

    monkeypatch.setattr(parse_tasks, "SyncSessionLocal", sync_factory)
    monkeypatch.setattr(dispatcher, "_run_stage", succeed_stage)
    monkeypatch.setattr(batch_tasks.advance_import_batch_task, "delay", dispatched_batches.append)

    parse_tasks.dispatch_import_job(str(jobs[0]))

    assert dispatched_batches == [str(batches[0]), str(batches[3])]

    # 已同步终态的重复投递必须严格幂等无操作。
    parse_tasks.dispatch_import_job(str(jobs[0]))
    assert dispatched_batches == [str(batches[0]), str(batches[3])]
