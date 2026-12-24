import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone

import pytest
import pytest_asyncio
from sqlalchemy import func, select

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
from tests.conftest import TestSessionLocal, USER_ID
from tests.test_execution_config import seed_chat


@pytest.fixture(autouse=True)
def _no_preflight(monkeypatch):
    """这些用例验证串行准入与恢复语义，开跑前检查（登录、来源）另由 test_batch_preflight 覆盖。"""

    async def passed(*_args, **_kwargs):
        return []

    monkeypatch.setattr("app.services.imports.batch_execution.run_preflight", passed)

identity = Identity(user_id=USER_ID, role=UserRole.admin)


@pytest.fixture
def sync_factory(sync_session_factory):
    return sync_session_factory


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
        # 暂停类失败使本批停下，释放的名额才只唤醒另一批等待中的批次。
        job.error_code = "ZJW_SOURCE_RESTRICTED"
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


@pytest_asyncio.fixture
async def settings_http_client(clean_business_tables, monkeypatch):
    from httpx import ASGITransport, AsyncClient
    from app.database import get_async_session
    from app.main import app

    monkeypatch.setitem(settings.__dict__, "AUTH_BYPASS_FOR_TEST", "0")
    monkeypatch.delenv("AUTH_BYPASS_FOR_TEST", raising=False)
    monkeypatch.setattr(
        settings,
        "JWT_SECRET",
        "test-jwt-secret-at-least-64-bytes-long-for-all-hmac-algorithms-1234",
    )

    async def independent_session():
        async with TestSessionLocal() as session:
            try:
                yield session
                await session.commit()
            except Exception:
                await session.rollback()
                raise

    saved = app.dependency_overrides.get(get_async_session)
    app.dependency_overrides[get_async_session] = independent_session
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client
    finally:
        if saved is None:
            app.dependency_overrides.pop(get_async_session, None)
        else:
            app.dependency_overrides[get_async_session] = saved


def _bearer(user_id: uuid.UUID, role: str) -> dict[str, str]:
    from app.utils.security import create_jwt_token

    return {"Authorization": f"Bearer {create_jwt_token(str(user_id), role)}"}


@pytest.mark.asyncio
async def test_zjw_concurrency_settings_auth_and_validation(settings_http_client):
    admin_headers = _bearer(USER_ID, "admin")
    member_id = uuid.UUID("00000000-0000-0000-0000-000000000099")
    member_headers = _bearer(member_id, "user")

    forbidden = await settings_http_client.get(
        "/api/v1/settings/zjw-import-concurrency", headers=member_headers
    )
    assert forbidden.status_code == 403

    res = await settings_http_client.get(
        "/api/v1/settings/zjw-import-concurrency", headers=admin_headers
    )
    assert res.status_code == 200
    assert res.json() == {
        "max_concurrency": 3,
        "min_concurrency": 1,
        "max_allowed_concurrency": 4,
        "default_concurrency": 3,
        "active_running_count": 0,
        "active_queued_count": 0,
        "updated_at": None,
    }

    for invalid_value in (0, 5, True):
        bad = await settings_http_client.put(
            "/api/v1/settings/zjw-import-concurrency",
            headers=admin_headers,
            json={"max_concurrency": invalid_value},
        )
        assert bad.status_code == 422


@pytest.mark.asyncio
async def test_runtime_zjw_concurrency_switch_caps_wakes_and_audits(
    settings_http_client, zjw_snapshots, sync_factory, monkeypatch
):
    from app.api import settings as settings_api
    from app.models import AuditEvent

    admin_headers = _bearer(USER_ID, "admin")
    woken_batches: list[tuple[uuid.UUID, str | None]] = []
    woken_jobs: list[tuple[uuid.UUID, str | None]] = []
    monkeypatch.setattr(
        settings_api,
        "try_advance_batch",
        lambda batch_id, *, trace_id=None: woken_batches.append((batch_id, trace_id)) or True,
    )
    monkeypatch.setattr(
        settings_api,
        "try_dispatch_import_job",
        lambda job_id, *, trace_id=None: woken_jobs.append((job_id, trace_id)) or True,
    )

    # 调低为 2 后，新建批次立刻受限于 2 个并发名额，且不唤醒等待批次。
    down = await settings_http_client.put(
        "/api/v1/settings/zjw-import-concurrency",
        headers=admin_headers,
        json={"max_concurrency": 2},
    )
    assert down.status_code == 200
    assert down.json()["max_concurrency"] == 2
    assert woken_batches == []
    assert woken_jobs == []

    batches = [
        (await _create_zjw_batch(zjw_snapshots, source_edition="annotated", order_offset=800 + i))[0]
        for i in range(5)
    ]
    for bid in batches:
        await _start(bid)

    admitted_first = [_advance(sync_factory, bid) for bid in batches]
    assert sum(1 for jid in admitted_first if jid is not None) == 2
    assert all(jid is None for jid in admitted_first[2:])

    # 运行中状态也能被统计接口准确观测到。
    with sync_factory() as db:
        first_job = db.get(ImportJob, admitted_first[0])
        assert first_job is not None
        first_job.status = ImportJobStatus.running
        db.commit()

    status_res = await settings_http_client.get(
        "/api/v1/settings/zjw-import-concurrency", headers=admin_headers
    )
    assert status_res.status_code == 200
    assert status_res.json()["active_running_count"] == 1
    assert status_res.json()["active_queued_count"] == 1

    # 调高 2 -> 4 时即时按新增名额（2）唤醒等待中的批次，并开放第 3、4 个名额。
    up = await settings_http_client.put(
        "/api/v1/settings/zjw-import-concurrency",
        headers=admin_headers,
        json={"max_concurrency": 4},
    )
    assert up.status_code == 200
    up_body = up.json()
    assert up_body["max_concurrency"] == 4
    assert up_body["updated_at"] is not None
    assert [bid for bid, _ in woken_batches] == batches[2:4]
    assert woken_jobs == []

    admitted_second = [_advance(sync_factory, bid) for bid in batches[2:]]
    assert sum(1 for jid in admitted_second if jid is not None) == 2
    assert admitted_second[2] is None

    with sync_factory() as db:
        audits = list(
            db.scalars(
                select(AuditEvent)
                .where(AuditEvent.action == "settings.zjw_import_concurrency_updated")
                .order_by(AuditEvent.created_at)
            )
        )
        assert len(audits) == 2
        assert audits[0].actor_user_id == USER_ID
        assert audits[0].changes == {"max_concurrency": {"old": 3, "new": 2}}
        assert audits[1].changes == {"max_concurrency": {"old": 2, "new": 4}}


@pytest.mark.asyncio
async def test_raising_zjw_concurrency_while_source_gate_paused_does_not_wake(
    settings_http_client, zjw_snapshots, sync_factory, monkeypatch
):
    from app.api import settings as settings_api
    from app.services.zjw import source_gate

    admin_headers = _bearer(USER_ID, "admin")
    woken_batches: list[tuple[uuid.UUID, str | None]] = []
    monkeypatch.setattr(
        settings_api,
        "try_advance_batch",
        lambda batch_id, *, trace_id=None: woken_batches.append((batch_id, trace_id)) or True,
    )

    batches = [
        (await _create_zjw_batch(zjw_snapshots, source_edition="student", order_offset=900 + i))[0]
        for i in range(4)
    ]
    for bid in batches:
        await _start(bid)
    assert all(_advance(sync_factory, bid) for bid in batches[:3])
    assert _advance(sync_factory, batches[3]) is None

    source_gate.pause()
    try:
        res = await settings_http_client.put(
            "/api/v1/settings/zjw-import-concurrency",
            headers=admin_headers,
            json={"max_concurrency": 4},
        )
        assert res.status_code == 200
        assert res.json()["max_concurrency"] == 4
        assert woken_batches == []
    finally:
        assert source_gate.resume()


async def _create_zjw_batch_with_items(
    snapshots: tuple[dict, dict],
    *,
    item_count: int,
    order_offset: int,
    source_edition: str = "student",
) -> tuple[uuid.UUID, list[uuid.UUID], list[uuid.UUID]]:
    vision, vector = snapshots
    async with TestSessionLocal() as db:
        batch = ImportBatch(
            created_by=USER_ID,
            source="zjw",
            input_payload={
                "embedding_binding_snapshot": vector,
                "pipeline_version": PIPELINE_ZJW_QUESTION,
                "recognition_mode": "vision_llm",
                "review_mode": "manual",
                "source_edition": source_edition,
                "extract_binding": vision,
                "source_request_policy": {"min_seconds": 10, "max_seconds": 20},
            },
            discovery_status=ImportBatchDiscoveryStatus.completed,
        )
        db.add(batch)
        await db.flush()
        item_ids: list[uuid.UUID] = []
        paper_ids: list[uuid.UUID] = []
        for idx in range(1, item_count + 1):
            paper = Paper(
                paper_title=f"Paper {order_offset}-{idx}",
                subject="math",
                source_provider="zjw",
            )
            db.add(paper)
            await db.flush()
            item = ImportBatchItem(
                batch_id=batch.id,
                source_order=idx,
                source_url=f"https://zujuan.xkw.com/gzsx/shijuan/{order_offset}p{idx}.html",
                paper_id=paper.id,
            )
            db.add(item)
            await db.flush()
            item_ids.append(item.id)
            paper_ids.append(paper.id)
        await db.commit()
        return batch.id, item_ids, paper_ids


@pytest.mark.asyncio
async def test_single_running_batch_advance_task_still_fills_three_slots(
    zjw_snapshots, sync_factory, monkeypatch
):
    from app.tasks import batch_tasks

    batch_id, _, _ = await _create_zjw_batch_with_items(
        zjw_snapshots, item_count=5, order_offset=1001
    )
    await _start(batch_id)

    dispatched_jobs: list[uuid.UUID] = []
    woken_batches: list[str] = []
    monkeypatch.setattr(batch_tasks, "SyncSessionLocal", sync_factory)
    monkeypatch.setattr(
        batch_tasks,
        "try_dispatch_import_job",
        lambda job_id, **_kw: dispatched_jobs.append(job_id) or True,
    )
    monkeypatch.setattr(
        batch_tasks.advance_import_batch_task, "delay", woken_batches.append
    )

    batch_tasks.advance_import_batch_task(str(batch_id))

    assert len(dispatched_jobs) == 3
    assert woken_batches == []
    with sync_factory() as db:
        running = db.scalar(
            select(func.count(ImportBatchItem.id)).where(
                ImportBatchItem.batch_id == batch_id,
                ImportBatchItem.status == ItemStatus.running,
            )
        )
        queued = db.scalar(
            select(func.count(ImportBatchItem.id)).where(
                ImportBatchItem.batch_id == batch_id,
                ImportBatchItem.status == ItemStatus.queued,
            )
        )
        assert running == 3
        assert queued == 2
        assert db.scalar(select(func.count(ImportJob.id))) == 3


@pytest.mark.asyncio
async def test_terminal_job_wakes_starved_zero_running_batch_instead_of_self_feeding(
    zjw_snapshots, sync_factory, monkeypatch
):
    from app.services.zjw import source_gate
    from app.tasks import batch_tasks, parse_tasks

    batch_a, _, _ = await _create_zjw_batch_with_items(
        zjw_snapshots, item_count=4, order_offset=1101
    )
    batch_b, _, _ = await _create_zjw_batch_with_items(
        zjw_snapshots, item_count=4, order_offset=1102
    )
    batch_c, _, _ = await _create_zjw_batch_with_items(
        zjw_snapshots, item_count=4, order_offset=1103
    )
    for bid in (batch_a, batch_b, batch_c):
        await _start(bid)

    jobs_b = [_advance(sync_factory, batch_b) for _ in range(3)]
    assert all(jobs_b)
    assert _advance(sync_factory, batch_a) is None

    dispatched_batches: list[str] = []

    def succeed_stage(db, jid, stage):
        del stage
        job = db.get(ImportJob, jid)
        job.status = ImportJobStatus.succeeded
        db.commit()

    monkeypatch.setattr(parse_tasks, "SyncSessionLocal", sync_factory)
    monkeypatch.setattr(dispatcher, "_run_stage", succeed_stage)
    monkeypatch.setattr(
        batch_tasks.advance_import_batch_task, "delay", dispatched_batches.append
    )

    parse_tasks.dispatch_import_job(str(jobs_b[0]))

    # 批次 B 仍有 2 个在跑 + 1 个排队，必须把释放的名额交给 0 在跑的批次 A，不得自肥。
    assert dispatched_batches == [str(batch_a)]
    # 已终态任务重投必须保持幂等。
    parse_tasks.dispatch_import_job(str(jobs_b[0]))
    assert dispatched_batches == [str(batch_a)]

    # 全局采集暂停时，即使终态释放名额也不得唤醒新的等待批次。
    source_gate.pause()
    try:
        parse_tasks.dispatch_import_job(str(jobs_b[1]))
        assert dispatched_batches == [str(batch_a)]
    finally:
        assert source_gate.resume()


@pytest.mark.asyncio
async def test_fair_selector_prioritizes_queued_retry_and_ignores_reconcile_batch_updated_at(
    zjw_snapshots, sync_factory
):
    from sqlalchemy import update

    from app.services.imports.zjw_admission import find_waiting_zjw_batches
    from app.tasks.batch_tasks import reconcile_import_batch_executions

    now = datetime.now(timezone.utc)
    batch_later_ran, later_items, later_papers = await _create_zjw_batch_with_items(
        zjw_snapshots, item_count=2, order_offset=1201
    )
    batch_old_fresh, _, _ = await _create_zjw_batch_with_items(
        zjw_snapshots, item_count=2, order_offset=1202
    )
    batch_earlier_ran, earlier_items, earlier_papers = await _create_zjw_batch_with_items(
        zjw_snapshots, item_count=2, order_offset=1203
    )
    batch_retry, retry_items, retry_papers = await _create_zjw_batch_with_items(
        zjw_snapshots, item_count=2, order_offset=1204
    )
    for bid in (batch_later_ran, batch_old_fresh, batch_earlier_ran, batch_retry):
        await _start(bid)

    with sync_factory() as db:
        # 1. batch_retry 创建最晚，但有 1 条排队重试项（queued 且 job_id 非空），应排第 1。
        retry_job = ImportJob(
            batch_id=batch_retry,
            paper_id=retry_papers[0],
            job_type=ImportJobType.initial_import,
            source_url="https://zujuan.xkw.com/gzsx/shijuan/1204p1.html",
            status=ImportJobStatus.failed,
            current_stage=ImportJobStage.extracting_questions,
            stage_inputs={"pipeline_version": PIPELINE_ZJW_QUESTION},
            stage_states={},
            stage_outputs={},
        )
        # 2. batch_earlier_ran 上次执行在 t-25m，应排在未跑过的 batch_old_fresh (t-20m) 前面。
        earlier_job = ImportJob(
            batch_id=batch_earlier_ran,
            paper_id=earlier_papers[0],
            job_type=ImportJobType.initial_import,
            source_url="https://zujuan.xkw.com/gzsx/shijuan/1203p1.html",
            status=ImportJobStatus.succeeded,
            current_stage=ImportJobStage.routing,
            stage_inputs={"pipeline_version": PIPELINE_ZJW_QUESTION},
            stage_states={},
            stage_outputs={},
        )
        # 3. batch_later_ran 创建最早 (t-40m)，但刚刚在 t-2m 执行过，应排在最后。
        later_job = ImportJob(
            batch_id=batch_later_ran,
            paper_id=later_papers[0],
            job_type=ImportJobType.initial_import,
            source_url="https://zujuan.xkw.com/gzsx/shijuan/1201p1.html",
            status=ImportJobStatus.succeeded,
            current_stage=ImportJobStage.routing,
            stage_inputs={"pipeline_version": PIPELINE_ZJW_QUESTION},
            stage_states={},
            stage_outputs={},
        )
        db.add_all([retry_job, earlier_job, later_job])
        db.flush()

        db.execute(
            update(ImportBatchItem)
            .where(ImportBatchItem.id == retry_items[0])
            .values(
                job_id=retry_job.id,
                status=ItemStatus.queued,
                updated_at=now - timedelta(minutes=1),
            )
        )
        db.execute(
            update(ImportBatchItem)
            .where(ImportBatchItem.id == earlier_items[0])
            .values(
                job_id=earlier_job.id,
                status=ItemStatus.awaiting_review,
                updated_at=now - timedelta(minutes=25),
            )
        )
        db.execute(
            update(ImportBatchItem)
            .where(ImportBatchItem.id == later_items[0])
            .values(
                job_id=later_job.id,
                status=ItemStatus.awaiting_review,
                updated_at=now - timedelta(minutes=2),
            )
        )
        # 故意把 batch_old_fresh 的 batch.updated_at 刷到最晚，验证不受对账刷新污染。
        for bid, created_at, updated_at in (
            (batch_later_ran, now - timedelta(minutes=40), now - timedelta(minutes=40)),
            (batch_old_fresh, now - timedelta(minutes=20), now + timedelta(minutes=10)),
            (batch_earlier_ran, now - timedelta(minutes=8), now - timedelta(minutes=8)),
            (batch_retry, now - timedelta(minutes=5), now - timedelta(minutes=5)),
        ):
            db.execute(
                update(ImportBatch)
                .where(ImportBatch.id == bid)
                .values(created_at=created_at, updated_at=updated_at)
            )
        db.commit()

        expected_order = [
            batch_retry,
            batch_earlier_ran,
            batch_old_fresh,
            batch_later_ran,
        ]
        selected = [bid for bid, _ in find_waiting_zjw_batches(db, limit=4)]
        assert selected == expected_order

        reconcile_calls: list[str] = []
        result = reconcile_import_batch_executions(db, dispatcher=reconcile_calls.append)
        assert result["dispatched"] == 4
        assert reconcile_calls == [str(bid) for bid in expected_order]


@pytest.mark.asyncio
async def test_multi_batch_advance_task_yields_and_balances_one_slot_per_batch(
    zjw_snapshots, sync_factory, monkeypatch
):
    from app.tasks import batch_tasks

    batch_a, _, _ = await _create_zjw_batch_with_items(
        zjw_snapshots, item_count=3, order_offset=1301
    )
    batch_b, _, _ = await _create_zjw_batch_with_items(
        zjw_snapshots, item_count=3, order_offset=1302
    )
    batch_c, _, _ = await _create_zjw_batch_with_items(
        zjw_snapshots, item_count=3, order_offset=1303
    )
    for bid in (batch_a, batch_b, batch_c):
        await _start(bid)

    dispatched_jobs: list[uuid.UUID] = []
    wake_queue: list[str] = []
    monkeypatch.setattr(batch_tasks, "SyncSessionLocal", sync_factory)
    monkeypatch.setattr(
        batch_tasks,
        "try_dispatch_import_job",
        lambda job_id, **_kw: dispatched_jobs.append(job_id) or True,
    )
    monkeypatch.setattr(
        batch_tasks.advance_import_batch_task, "delay", wake_queue.append
    )

    executed_batches = [str(batch_a)]
    batch_tasks.advance_import_batch_task(str(batch_a))
    # 批次 A 推进 1 份后发现更饥饿的批次 B，必须让位并唤醒 B，而非贪心吃光 3 个名额。
    assert len(dispatched_jobs) == 1
    assert wake_queue == [str(batch_b)]

    while wake_queue and len(executed_batches) < 10:
        next_batch_id = wake_queue.pop(0)
        executed_batches.append(next_batch_id)
        batch_tasks.advance_import_batch_task(next_batch_id)

    assert wake_queue == []
    assert executed_batches == [str(batch_a), str(batch_b), str(batch_c)]
    assert len(dispatched_jobs) == 3

    with sync_factory() as db:
        running_by_batch = {
            bid: db.scalar(
                select(func.count(ImportBatchItem.id)).where(
                    ImportBatchItem.batch_id == bid,
                    ImportBatchItem.status == ItemStatus.running,
                )
            )
            for bid in (batch_a, batch_b, batch_c)
        }
        assert running_by_batch == {batch_a: 1, batch_b: 1, batch_c: 1}


