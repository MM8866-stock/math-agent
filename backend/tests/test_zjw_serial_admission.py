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


@pytest_asyncio.fixture
async def annotated_pair(zjw_snapshots):
    batch_a, item_a, paper_a = await _create_zjw_batch(zjw_snapshots, source_edition="annotated", order_offset=101)
    batch_b, item_b, paper_b = await _create_zjw_batch(zjw_snapshots, source_edition="annotated", order_offset=102)
    return (batch_a, item_a, paper_a), (batch_b, item_b, paper_b)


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
async def test_concurrent_advance_across_independent_batches_admits_only_one(annotated_pair, sync_factory):
    (batch_a, _, _), (batch_b, _, _) = annotated_pair
    await _start(batch_a)
    await _start(batch_b)

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda bid: _advance(sync_factory, bid), [batch_a, batch_b]))

    admitted = [job_id for job_id in results if job_id is not None]
    assert len(admitted) == 1
    winning_job_id = admitted[0]
    losing_batch_id = batch_b if results[0] is not None else batch_a

    # Losing batch stays queued and does not create a job even when re-advanced while queued/running.
    assert _advance(sync_factory, losing_batch_id) is None
    with sync_factory() as db:
        db.get(ImportJob, winning_job_id).status = ImportJobStatus.running
        db.commit()
    assert _advance(sync_factory, losing_batch_id) is None

    with sync_factory() as db:
        assert db.scalar(select(func.count(ImportJob.id))) == 1
        losing_item = db.scalar(select(ImportBatchItem).where(ImportBatchItem.batch_id == losing_batch_id))
        assert losing_item.status == ItemStatus.queued
        assert losing_item.job_id is None


@pytest.mark.asyncio
async def test_queued_retry_annotated_item_does_not_consume_retry_while_blocked(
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
    batch_a, _, _ = await _create_zjw_batch(zjw_snapshots, source_edition="annotated", order_offset=201, extra_payload=extra)
    batch_b, item_b, paper_b = await _create_zjw_batch(zjw_snapshots, source_edition="annotated", order_offset=202, extra_payload=extra)
    await _start(batch_a)
    await _start(batch_b)

    job_a = _advance(sync_factory, batch_a)
    assert job_a is not None

    # Put batch B's item into a retried-queued state pointing at a failed job with retry_count=1.
    with sync_factory() as db:
        batch_b_row = db.get(ImportBatch, batch_b)
        from app.services.imports.batch_config_refresh import item_execution_payload
        from app.services.imports.submission import build_zjw_stage_inputs

        item_b_row = db.get(ImportBatchItem, item_b)
        payload = item_execution_payload(batch_b_row.input_payload, item_b)
        stage_inputs = build_zjw_stage_inputs(
            payload,
            paper=item_b_row,
            snapshot=payload["embedding_binding_snapshot"],
            source_request_policy=payload.get("source_request_policy"),
        )
        failed_job = ImportJob(
            batch_id=batch_b,
            paper_id=paper_b,
            job_type=ImportJobType.initial_import,
            source_url=item_b_row.source_url,
            status=ImportJobStatus.failed,
            current_stage=ImportJobStage.extracting_questions,
            retry_count=1,
            stage_inputs=stage_inputs,
            stage_states={},
            stage_outputs={},
        )
        db.add(failed_job)
        db.flush()
        item_b_row.job_id = failed_job.id
        item_b_row.status = ItemStatus.queued
        failed_job_id = failed_job.id
        db.commit()

    # Blocked by batch A: must stay queued and NOT consume retry_count.
    assert _advance(sync_factory, batch_b) is None
    with sync_factory() as db:
        job_b_row = db.get(ImportJob, failed_job_id)
        item_b_row = db.get(ImportBatchItem, item_b)
        assert job_b_row.retry_count == 1
        assert job_b_row.status == ImportJobStatus.failed
        assert item_b_row.status == ItemStatus.queued

    # Once batch A reaches terminal state, batch B resumes and increments retry_count.
    _finish(sync_factory, job_a, ImportJobStatus.succeeded)
    resumed_job_id = _advance(sync_factory, batch_b)
    assert resumed_job_id == failed_job_id
    with sync_factory() as db:
        job_b_row = db.get(ImportJob, failed_job_id)
        item_b_row = db.get(ImportBatchItem, item_b)
        assert job_b_row.retry_count == 2
        assert job_b_row.status == ImportJobStatus.queued
        assert item_b_row.status == ItemStatus.running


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
async def test_terminal_status_releases_annotated_slot(annotated_pair, sync_factory, terminal_status):
    (batch_a, _, _), (batch_b, _, _) = annotated_pair
    await _start(batch_a)
    await _start(batch_b)

    job_a = _advance(sync_factory, batch_a)
    assert job_a is not None
    assert _advance(sync_factory, batch_b) is None

    _finish(sync_factory, job_a, terminal_status)
    job_b = _advance(sync_factory, batch_b)
    assert job_b is not None and job_b != job_a

    with sync_factory() as db:
        item_b = db.scalar(select(ImportBatchItem).where(ImportBatchItem.batch_id == batch_b))
        assert item_b.status == ItemStatus.running
        assert item_b.job_id == job_b


@pytest.mark.asyncio
async def test_worker_contention_queued_annotated_jobs_admits_only_one(
    annotated_pair, sync_factory, monkeypatch
):
    (batch_a, _, paper_a), (batch_b, _, paper_b) = annotated_pair
    await _start(batch_a)
    await _start(batch_b)

    # Simulate two queued annotated jobs (e.g., direct reparse entries) competing in workers.
    with sync_factory() as db:
        job_1 = ImportJob(
            batch_id=batch_a,
            paper_id=paper_a,
            job_type=ImportJobType.initial_import,
            source_url="https://zujuan.xkw.com/gzsx/shijuan/301p1.html",
            status=ImportJobStatus.queued,
            current_stage=ImportJobStage.extracting_questions,
            stage_inputs={"pipeline_version": PIPELINE_ZJW_QUESTION, "source_edition": "annotated"},
            stage_states={},
            stage_outputs={},
        )
        job_2 = ImportJob(
            batch_id=batch_b,
            paper_id=paper_b,
            job_type=ImportJobType.initial_import,
            source_url="https://zujuan.xkw.com/gzsx/shijuan/302p1.html",
            status=ImportJobStatus.queued,
            current_stage=ImportJobStage.extracting_questions,
            stage_inputs={"pipeline_version": PIPELINE_ZJW_QUESTION, "source_edition": "annotated"},
            stage_states={},
            stage_outputs={},
        )
        db.add_all([job_1, job_2])
        db.commit()
        job_ids = [job_1.id, job_2.id]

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

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(run_worker, job_ids))

    assert len(executed) == 1
    assert sum(bool(r) for r in results) == 1
    with sync_factory() as db:
        statuses = {jid: db.get(ImportJob, jid).status for jid in job_ids}
        assert list(statuses.values()).count(ImportJobStatus.running) == 1
        assert list(statuses.values()).count(ImportJobStatus.queued) == 1


@pytest.mark.asyncio
async def test_legacy_multiple_running_annotated_jobs_only_oldest_advances(
    annotated_pair, sync_factory, monkeypatch
):
    (batch_a, _, paper_a), (batch_b, _, paper_b) = annotated_pair
    now = datetime.now(timezone.utc)
    with sync_factory() as db:
        older = ImportJob(
            batch_id=batch_a,
            paper_id=paper_a,
            job_type=ImportJobType.initial_import,
            source_url="https://zujuan.xkw.com/gzsx/shijuan/401p1.html",
            status=ImportJobStatus.running,
            current_stage=ImportJobStage.extracting_questions,
            stage_inputs={"pipeline_version": PIPELINE_ZJW_QUESTION, "source_edition": "annotated"},
            stage_states={},
            stage_outputs={},
            created_at=now - timedelta(minutes=5),
        )
        newer = ImportJob(
            batch_id=batch_b,
            paper_id=paper_b,
            job_type=ImportJobType.initial_import,
            source_url="https://zujuan.xkw.com/gzsx/shijuan/402p1.html",
            status=ImportJobStatus.running,
            current_stage=ImportJobStage.extracting_questions,
            stage_inputs={"pipeline_version": PIPELINE_ZJW_QUESTION, "source_edition": "annotated"},
            stage_states={},
            stage_outputs={},
            created_at=now,
        )
        db.add_all([older, newer])
        db.commit()
        older_id, newer_id = older.id, newer.id

    executed = []

    def fake_run_stage(db, jid, stage):
        executed.append((jid, stage))
        job = db.get(ImportJob, jid)
        job.current_stage = ImportJobStage.embedding
        db.commit()

    monkeypatch.setattr(dispatcher, "_run_stage", fake_run_stage)

    with sync_factory() as db:
        assert dispatcher.run_import_job(db, newer_id) is False
    assert executed == []

    with sync_factory() as db:
        assert dispatcher.run_import_job(db, older_id) is True
    assert executed == [(older_id, "extracting_questions")]


@pytest.mark.asyncio
async def test_student_edition_and_pdf_unaffected_by_running_annotated_job(
    zjw_snapshots, sync_factory, monkeypatch
):
    batch_ann, _, _ = await _create_zjw_batch(zjw_snapshots, source_edition="annotated", order_offset=501)
    batch_stu, _, _ = await _create_zjw_batch(zjw_snapshots, source_edition="student", order_offset=502)
    await _start(batch_ann)
    await _start(batch_stu)

    job_ann = _advance(sync_factory, batch_ann)
    assert job_ann is not None
    with sync_factory() as db:
        db.get(ImportJob, job_ann).status = ImportJobStatus.running
        db.commit()

    # Student edition batch advances and runs normally despite running annotated job.
    job_stu = _advance(sync_factory, batch_stu)
    assert job_stu is not None and job_stu != job_ann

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
        dispatcher.run_import_job(db, job_stu)
    with sync_factory() as db:
        dispatcher.run_import_job(db, pdf_job_id)

    assert executed == [
        (job_stu, "extracting_questions"),
        (pdf_job_id, "embedding"),
    ]
