"""Tests for bridging ZJW paper renders into the existing import pipeline."""

from pathlib import Path
import uuid

import pytest

from app.models.import_batch import ImportBatch
from app.models.file import FileType, LicenseType, ParseStatus
from app.models.processing_task import TaskStatus, TaskType
from app.models.zjw_paper_render import ZjwPaperRender
from app.services.files.stage_state import mark_mineru_external_call_started
from app.services.zjw.file_bridge import bridge_render_to_file_and_task, compute_batch_mineru_call_budget
from app.services.zjw.url_input_service import create_submitted_url_input, link_or_create_source_paper


TENANT_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")


class FakeDispatcher:
    def __init__(self):
        self.calls: list[tuple[str, str]] = []

    def delay(self, file_id: str, task_id: str):
        self.calls.append((file_id, task_id))

        class Result:
            id = "fake-celery-id"

        return Result()


async def _create_render(
    db_session,
    tmp_path: Path,
    *,
    url: str | None = None,
    render_hash: str | None = None,
    pdf_hash: str = "p" * 64,
):
    unique_no = uuid.uuid4().int % 1_000_000_000
    url = url or f"https://zujuan.xkw.com/gzsx/shijuan/{unique_no}p1.html"
    render_hash = render_hash or (uuid.uuid4().hex * 2)
    batch = ImportBatch(
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        name="zjw-file-bridge",
        source_type="zjw",
    )
    db_session.add(batch)
    await db_session.flush()
    url_input = await create_submitted_url_input(
        db_session,
        tenant_id=TENANT_ID,
        user_id=USER_ID,
        import_batch_id=batch.id,
        submitted_url=url,
        input_mode="manual_single",
    )
    resolution = await link_or_create_source_paper(
        db_session,
        url_input=url_input,
        title="桥接试卷",
        subject="math",
        stage="高中",
        grade="高一",
    )
    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n%%EOF\n")
    render = ZjwPaperRender(
        tenant_id=TENANT_ID,
        paper_id=resolution.paper.id,
        import_batch_id=batch.id,
        origin_input_id=url_input.id,
        source_version=1,
        render_version="zjw-paper-render-v1",
        normalized_html_path=str(tmp_path / "normalized-paper.html"),
        pdf_path=str(pdf_path),
        render_hash=render_hash,
        pdf_hash=pdf_hash,
        page_count=3,
        viewport_json={},
        status="rendered",
    )
    db_session.add(render)
    await db_session.flush()
    return batch, resolution.paper, render


@pytest.mark.asyncio
async def test_file_bridge_creates_one_pdf_file_and_one_parse_task(db_session, tmp_path):
    _batch, paper, render = await _create_render(db_session, tmp_path)

    result = await bridge_render_to_file_and_task(db_session, paper=paper, render=render)
    repeated = await bridge_render_to_file_and_task(db_session, paper=paper, render=render)

    assert result.file_created is True
    assert result.task_created is True
    assert repeated.file.id == result.file.id
    assert repeated.task.id == result.task.id
    assert render.file_id == result.file.id
    assert render.processing_task_id == result.task.id
    assert result.file.file_type == FileType.pdf
    assert result.file.storage_path == render.pdf_path
    assert result.file.content_hash == render.pdf_hash
    assert result.file.import_batch_id == render.import_batch_id
    assert result.file.license_type == LicenseType.reference
    assert result.file.parse_status == ParseStatus.uploaded
    assert result.file.total_pages == 3
    assert result.task.task_type == TaskType.parse_file
    assert result.task.status == TaskStatus.queued
    assert result.task.retry_from == "mineru"
    assert result.task.target_step is None


@pytest.mark.asyncio
async def test_file_bridge_dispatches_existing_pipeline_once(db_session, tmp_path):
    _batch, paper, render = await _create_render(db_session, tmp_path)
    dispatcher = FakeDispatcher()

    first = await bridge_render_to_file_and_task(
        db_session,
        paper=paper,
        render=render,
        dispatcher_task=dispatcher,
    )
    second = await bridge_render_to_file_and_task(
        db_session,
        paper=paper,
        render=render,
        dispatcher_task=dispatcher,
    )

    assert first.dispatched is True
    assert second.dispatched is False
    assert dispatcher.calls == [(str(first.file.id), str(first.task.id))]
    assert first.task.celery_task_id == "fake-celery-id"


@pytest.mark.asyncio
async def test_file_bridge_computes_once_per_paper_mineru_budget(db_session, tmp_path):
    batch, paper, render = await _create_render(db_session, tmp_path)
    result = await bridge_render_to_file_and_task(db_session, paper=paper, render=render)

    budget_before = await compute_batch_mineru_call_budget(
        db_session,
        tenant_id=TENANT_ID,
        import_batch_id=batch.id,
    )
    stages = dict(result.task.stages or {})
    mineru_stage = dict(stages.get("mineru") or {})
    mineru_stage["status"] = TaskStatus.running.value
    stages["mineru"] = mineru_stage
    result.task.stages = mark_mineru_external_call_started(stages, batch_id="mineru-batch-budget")
    budget_after = await compute_batch_mineru_call_budget(
        db_session,
        tenant_id=TENANT_ID,
        import_batch_id=batch.id,
    )

    assert budget_before.mode == "once_per_paper"
    assert budget_before.planned_calls_known is True
    assert budget_before.planned_calls == 1
    assert budget_before.reused_calls == 0
    assert budget_before.actual_calls == 0
    assert budget_after.actual_calls == 1


@pytest.mark.asyncio
async def test_file_bridge_does_not_count_pre_submit_mineru_failure_as_actual_call(db_session, tmp_path):
    batch, paper, render = await _create_render(db_session, tmp_path)
    result = await bridge_render_to_file_and_task(db_session, paper=paper, render=render)
    retry_task = result.task.__class__(
        tenant_id=result.task.tenant_id,
        user_id=result.task.user_id,
        file_id=result.file.id,
        task_type=TaskType.retry_file,
        status=TaskStatus.failed,
        retry_from="mineru",
        stages={
            "mineru": {
                "status": TaskStatus.failed.value,
                "progress": 0.1,
                "celery_task_id": "retry-mineru",
                "finished_at": None,
                "error": "MinerU token is not configured",
            },
            "split": {"status": "queued", "progress": 0.0, "celery_task_id": None, "finished_at": None, "error": None},
            "classify": {"status": "queued", "progress": 0.0, "celery_task_id": None, "finished_at": None, "error": None},
        },
    )
    db_session.add(retry_task)
    await db_session.flush()
    render.processing_task_id = retry_task.id

    budget = await compute_batch_mineru_call_budget(
        db_session,
        tenant_id=TENANT_ID,
        import_batch_id=batch.id,
    )

    assert budget.planned_calls == 1
    assert budget.actual_calls == 0


@pytest.mark.asyncio
async def test_file_bridge_counts_retry_task_with_mineru_batch_id_as_actual_call(db_session, tmp_path):
    batch, paper, render = await _create_render(db_session, tmp_path)
    result = await bridge_render_to_file_and_task(db_session, paper=paper, render=render)
    retry_stages = mark_mineru_external_call_started(
        {
            "mineru": {
                "status": TaskStatus.failed.value,
                "progress": 0.7,
                "celery_task_id": "retry-mineru",
                "finished_at": None,
                "error": "MinerU parse failed",
            },
            "split": {"status": "queued", "progress": 0.0, "celery_task_id": None, "finished_at": None, "error": None},
            "classify": {"status": "queued", "progress": 0.0, "celery_task_id": None, "finished_at": None, "error": None},
        },
        batch_id="mineru-retry-batch",
    )
    retry_task = result.task.__class__(
        tenant_id=result.task.tenant_id,
        user_id=result.task.user_id,
        file_id=result.file.id,
        task_type=TaskType.retry_file,
        status=TaskStatus.failed,
        retry_from="mineru",
        stages=retry_stages,
    )
    db_session.add(retry_task)
    await db_session.flush()
    render.processing_task_id = retry_task.id

    budget = await compute_batch_mineru_call_budget(
        db_session,
        tenant_id=TENANT_ID,
        import_batch_id=batch.id,
    )

    assert budget.planned_calls == 1
    assert budget.actual_calls == 1


@pytest.mark.asyncio
async def test_file_bridge_counts_cross_batch_pdf_reuse_as_reused_call(db_session, tmp_path):
    _batch, paper, render = await _create_render(db_session, tmp_path)
    first = await bridge_render_to_file_and_task(db_session, paper=paper, render=render)
    first.task.status = TaskStatus.succeeded
    first.task.stages["mineru"]["status"] = TaskStatus.succeeded.value

    reused_batch, reused_paper, reused_render = await _create_render(
        db_session,
        tmp_path,
        url="https://zujuan.xkw.com/gzsx/shijuan/10002p1.html",
        render_hash="s" * 64,
        pdf_hash=render.pdf_hash,
    )
    reused = await bridge_render_to_file_and_task(
        db_session,
        paper=reused_paper,
        render=reused_render,
    )

    budget = await compute_batch_mineru_call_budget(
        db_session,
        tenant_id=TENANT_ID,
        import_batch_id=reused_batch.id,
    )

    assert reused.file.id == first.file.id
    assert reused.task.id != first.task.id
    assert reused.task.retry_from == "split"
    assert reused.task.stages["mineru"]["status"] == TaskStatus.succeeded.value
    assert reused_render.processing_task_id == reused.task.id
    assert budget.planned_calls == 0
    assert budget.reused_calls == 1
    assert budget.actual_calls == 0
