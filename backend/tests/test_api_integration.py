"""
API integration tests: upload → review → publish → search → edit → delete.

Requires PostgreSQL (provided by CI). Tests are auto-skipped if DB is unreachable.
"""

import uuid
import hashlib
import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import select

TENANT_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
USER_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")


@pytest.mark.asyncio
class TestHealthCheck:
    async def test_health(self, client: AsyncClient):
        resp = await client.get("/api/v1/health")
        assert resp.status_code == 200
        assert resp.json() == {"status": "ok"}


@pytest.mark.asyncio
class TestFileAPI:
    async def test_upload_marks_file_failed_when_task_dispatch_fails(
        self, client: AsyncClient, db_session, monkeypatch
    ):
        from app.models.file import File, ParseStatus
        from app.models.processing_task import ProcessingTask, TaskStatus, TaskType
        from app.tasks.parse_tasks import dispatch_import_pipeline

        def fail_dispatch(*args, **kwargs):
            raise RuntimeError("redis unavailable")

        monkeypatch.setattr(dispatch_import_pipeline, "delay", fail_dispatch)

        resp = await client.post(
            "/api/v1/files/upload",
            files={"file": ("dispatch-failure.pdf", b"%PDF-1.4\n", "application/pdf")},
        )

        assert resp.status_code == 503
        assert resp.json()["error"]["code"] == "OCR_SERVICE_UNAVAILABLE"

        file_rec = (
            await db_session.execute(
                select(File).where(File.filename == "dispatch-failure.pdf")
            )
        ).scalar_one()
        task = (
            await db_session.execute(
                select(ProcessingTask).where(
                    ProcessingTask.file_id == file_rec.id,
                    ProcessingTask.task_type == TaskType.parse_file,
                )
            )
        ).scalar_one()

        assert file_rec.parse_status == ParseStatus.failed
        assert file_rec.error_code == "TASK_DISPATCH_FAILED"
        assert task.status == TaskStatus.failed
        assert task.error_code == "TASK_DISPATCH_FAILED"
        assert task.finished_at is not None

    async def test_retry_marks_file_failed_when_task_dispatch_fails(
        self, client: AsyncClient, db_session, seed_file: uuid.UUID, monkeypatch
    ):
        from app.models.file import File, ParseStatus
        from app.models.processing_task import ProcessingTask, TaskStatus, TaskType
        from app.tasks.parse_tasks import dispatch_import_pipeline

        file_rec = await db_session.get(File, seed_file)
        file_rec.parse_status = ParseStatus.failed
        await db_session.flush()

        def fail_dispatch(*args, **kwargs):
            raise RuntimeError("redis unavailable")

        monkeypatch.setattr(dispatch_import_pipeline, "delay", fail_dispatch)

        resp = await client.post(
            f"/api/v1/files/{seed_file}/retry",
            json={"retry_from": "preprocessing"},
        )

        assert resp.status_code == 503
        assert resp.json()["error"]["code"] == "OCR_SERVICE_UNAVAILABLE"

        await db_session.refresh(file_rec)
        task = (
            await db_session.execute(
                select(ProcessingTask).where(
                    ProcessingTask.file_id == seed_file,
                    ProcessingTask.task_type == TaskType.retry_file,
                )
            )
        ).scalar_one()

        assert file_rec.parse_status == ParseStatus.failed
        assert file_rec.error_code == "TASK_DISPATCH_FAILED"
        assert task.status == TaskStatus.failed
        assert task.error_code == "TASK_DISPATCH_FAILED"
        assert task.finished_at is not None

    async def test_get_file_info(self, client: AsyncClient, seed_file: uuid.UUID):
        resp = await client.get(f"/api/v1/files/{seed_file}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["file_id"] == str(seed_file)
        assert data["filename"] == "test_exam.pdf"
        assert data["parse_status"] == "review_pending"

    async def test_list_files_filters_by_status(
        self,
        client: AsyncClient,
        db_session,
        seed_file: uuid.UUID,
    ):
        from app.models.file import File, FileType, ParseStatus

        archived_id = uuid.uuid4()
        archived_filename = f"archived_exam_{archived_id}.pdf"
        db_session.add(
            File(
                id=archived_id,
                tenant_id=TENANT_ID,
                user_id=USER_ID,
                filename=archived_filename,
                file_type=FileType.pdf,
                storage_path=f"/tmp/{archived_filename}",
                subject="math",
                parse_status=ParseStatus.archived,
            )
        )
        await db_session.flush()

        resp = await client.get(
            "/api/v1/files",
            params={"status": "archived", "q": archived_filename},
        )
        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 1
        assert body["items"][0]["file_id"] == str(archived_id)

    async def test_upload_duplicate_archived_file_returns_existing_without_dispatch(
        self, client: AsyncClient, db_session, monkeypatch
    ):
        from app.models.file import File, FileType, ParseStatus
        from app.models.processing_task import ProcessingTask, TaskStatus
        from app.tasks.parse_tasks import dispatch_import_pipeline

        payload = b"%PDF-1.4\n"
        archived_id = uuid.uuid4()
        db_session.add(
            File(
                id=archived_id,
                tenant_id=TENANT_ID,
                user_id=USER_ID,
                filename="archived_exam.pdf",
                file_type=FileType.pdf,
                storage_path="/tmp/archived_exam.pdf",
                content_hash=hashlib.sha256(payload).hexdigest(),
                subject="math",
                parse_status=ParseStatus.archived,
            )
        )
        await db_session.flush()

        def fail_if_dispatched(*args, **kwargs):
            raise AssertionError("duplicate archived file should not be parsed again")

        monkeypatch.setattr(dispatch_import_pipeline, "delay", fail_if_dispatched)

        resp = await client.post(
            "/api/v1/files/upload",
            files={"file": ("archived_exam.pdf", payload, "application/pdf")},
        )

        assert resp.status_code == 202
        body = resp.json()
        assert body["file_id"] == str(archived_id)
        assert body["parse_status"] == "archived"

        task = (
            await db_session.execute(
                select(ProcessingTask).where(ProcessingTask.file_id == archived_id)
            )
        ).scalar_one()
        assert task.status == TaskStatus.succeeded

    async def test_upload_can_attach_file_to_import_batch(
        self, client: AsyncClient, monkeypatch
    ):
        from app.tasks.parse_tasks import dispatch_import_pipeline

        class DummyResult:
            id = "batch-upload-celery"

        monkeypatch.setattr(
            dispatch_import_pipeline,
            "delay",
            lambda *args, **kwargs: DummyResult(),
        )

        resp = await client.post(
            "/api/v1/files/upload",
            data={"batch_name": "2026-06-20 讲义导入", "subject": "math"},
            files={
                "file": (
                    "batch_exam.pdf",
                    f"%PDF-1.4\n{uuid.uuid4()}".encode("utf-8"),
                    "application/pdf",
                )
            },
        )

        assert resp.status_code == 202
        body = resp.json()
        assert body["batch_id"]
        assert body["batch_name"] == "2026-06-20 讲义导入"

        batches_resp = await client.get("/api/v1/files/batches")
        assert batches_resp.status_code == 200
        batches = batches_resp.json()
        batch = next(item for item in batches if item["batch_id"] == body["batch_id"])
        assert batch["total_count"] == 1
        assert batch["uploaded_count"] == 1

        files_resp = await client.get(f"/api/v1/files/batches/{body['batch_id']}")
        assert files_resp.status_code == 200
        files_body = files_resp.json()
        assert files_body["total"] == 1
        assert files_body["items"][0]["batch_name"] == "2026-06-20 讲义导入"

    async def test_bulk_retry_batch_creates_stage_tasks(
        self, client: AsyncClient, db_session, monkeypatch
    ):
        from app.models.file import File, FileType, ParseStatus
        from app.models.import_batch import ImportBatch
        from app.models.processing_task import ProcessingTask, TaskType
        from app.tasks.parse_tasks import dispatch_import_pipeline

        batch = ImportBatch(tenant_id=TENANT_ID, user_id=USER_ID, name="批量重试")
        db_session.add(batch)
        await db_session.flush()
        file_ids = [uuid.uuid4(), uuid.uuid4()]
        for index, file_id in enumerate(file_ids):
            db_session.add(
                File(
                    id=file_id,
                    tenant_id=TENANT_ID,
                    user_id=USER_ID,
                    import_batch_id=batch.id,
                    filename=f"retry_{index}.pdf",
                    file_type=FileType.pdf,
                    storage_path=f"/tmp/retry_{index}.pdf",
                    subject="math",
                    parse_status=ParseStatus.failed,
                )
            )
        await db_session.flush()

        class DummyResult:
            id = "bulk-retry-celery"

        monkeypatch.setattr(
            dispatch_import_pipeline,
            "delay",
            lambda *args, **kwargs: DummyResult(),
        )

        resp = await client.post(
            "/api/v1/files/bulk/retry",
            json={
                "batch_id": str(batch.id),
                "retry_from": "split",
                "target_step": "split",
            },
        )

        assert resp.status_code == 202
        body = resp.json()
        assert body["success_count"] == 2
        tasks = (
            await db_session.execute(
                select(ProcessingTask).where(
                    ProcessingTask.file_id.in_(file_ids),
                    ProcessingTask.task_type == TaskType.retry_file,
                )
            )
        ).scalars().all()
        assert len(tasks) == 2
        assert all(task.retry_from == "split" for task in tasks)
        assert all(task.target_step == "split" for task in tasks)
        assert all(task.stages["mineru"]["status"] == "succeeded" for task in tasks)
        assert all(task.stages["split"]["status"] == "queued" for task in tasks)

    async def test_bulk_cancel_selected_files_marks_them_canceled(
        self, client: AsyncClient, db_session
    ):
        from app.models.file import File, FileType, ParseStatus
        from app.models.import_batch import ImportBatch

        batch = ImportBatch(tenant_id=TENANT_ID, user_id=USER_ID, name="批量取消")
        db_session.add(batch)
        await db_session.flush()
        file_ids = [uuid.uuid4(), uuid.uuid4()]
        for index, file_id in enumerate(file_ids):
            db_session.add(
                File(
                    id=file_id,
                    tenant_id=TENANT_ID,
                    user_id=USER_ID,
                    import_batch_id=batch.id,
                    filename=f"cancel_{index}.pdf",
                    file_type=FileType.pdf,
                    storage_path=f"/tmp/cancel_{index}.pdf",
                    parse_status=ParseStatus.uploaded,
                )
            )
        await db_session.flush()

        resp = await client.post(
            "/api/v1/files/bulk/cancel",
            json={"file_ids": [str(file_ids[0])]},
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["success_count"] == 1

        canceled = await db_session.get(File, file_ids[0])
        untouched = await db_session.get(File, file_ids[1])
        assert canceled.parse_status == ParseStatus.failed
        assert canceled.error_code == "CANCELED"
        assert untouched.parse_status == ParseStatus.uploaded

    async def test_list_files_filters_by_import_batch(
        self, client: AsyncClient, db_session
    ):
        from app.models.file import File, FileType, ParseStatus
        from app.models.import_batch import ImportBatch

        batch_a = ImportBatch(tenant_id=TENANT_ID, user_id=USER_ID, name="批次 A")
        batch_b = ImportBatch(tenant_id=TENANT_ID, user_id=USER_ID, name="批次 B")
        db_session.add_all([batch_a, batch_b])
        await db_session.flush()

        file_a = uuid.uuid4()
        file_b = uuid.uuid4()
        db_session.add_all(
            [
                File(
                    id=file_a,
                    tenant_id=TENANT_ID,
                    user_id=USER_ID,
                    import_batch_id=batch_a.id,
                    filename="batch-a.pdf",
                    file_type=FileType.pdf,
                    storage_path="/tmp/batch-a.pdf",
                    parse_status=ParseStatus.uploaded,
                ),
                File(
                    id=file_b,
                    tenant_id=TENANT_ID,
                    user_id=USER_ID,
                    import_batch_id=batch_b.id,
                    filename="batch-b.pdf",
                    file_type=FileType.pdf,
                    storage_path="/tmp/batch-b.pdf",
                    parse_status=ParseStatus.uploaded,
                ),
            ]
        )
        await db_session.flush()

        resp = await client.get(
            "/api/v1/files",
            params={"batch_id": str(batch_a.id), "page_size": 100},
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["total"] == 1
        assert body["items"][0]["file_id"] == str(file_a)
        assert body["items"][0]["batch_name"] == "批次 A"

    async def test_bulk_pause_selected_files_cancels_active_tasks_only(
        self, client: AsyncClient, db_session
    ):
        from app.models.file import File, FileType, ParseStatus
        from app.models.import_batch import ImportBatch
        from app.models.processing_task import ProcessingTask, TaskStatus, TaskType

        batch = ImportBatch(tenant_id=TENANT_ID, user_id=USER_ID, name="批量暂停")
        db_session.add(batch)
        await db_session.flush()

        pause_id = uuid.uuid4()
        untouched_id = uuid.uuid4()
        db_session.add_all(
            [
                File(
                    id=pause_id,
                    tenant_id=TENANT_ID,
                    user_id=USER_ID,
                    import_batch_id=batch.id,
                    filename="pause-me.pdf",
                    file_type=FileType.pdf,
                    storage_path="/tmp/pause-me.pdf",
                    parse_status=ParseStatus.splitting,
                ),
                File(
                    id=untouched_id,
                    tenant_id=TENANT_ID,
                    user_id=USER_ID,
                    import_batch_id=batch.id,
                    filename="keep-running.pdf",
                    file_type=FileType.pdf,
                    storage_path="/tmp/keep-running.pdf",
                    parse_status=ParseStatus.splitting,
                ),
            ]
        )
        task = ProcessingTask(
            tenant_id=TENANT_ID,
            user_id=USER_ID,
            file_id=pause_id,
            task_type=TaskType.parse_file,
            status=TaskStatus.running,
            stages={
                "mineru": {"status": "succeeded", "progress": 1.0},
                "split": {"status": "running", "progress": 0.35},
                "classify": {"status": "queued", "progress": 0.0},
            },
        )
        db_session.add(task)
        await db_session.flush()

        resp = await client.post(
            "/api/v1/files/bulk/pause",
            json={"file_ids": [str(pause_id)]},
        )

        assert resp.status_code == 200
        body = resp.json()
        assert body["success_count"] == 1
        assert body["failed_count"] == 0

        paused = await db_session.get(File, pause_id)
        untouched = await db_session.get(File, untouched_id)
        await db_session.refresh(task)

        assert paused.parse_status == ParseStatus.uploaded
        assert paused.error_code == "PAUSED"
        assert task.status == TaskStatus.canceled
        assert task.error_code == "PAUSED"
        assert task.stages["split"]["status"] == "canceled"
        assert untouched.parse_status == ParseStatus.splitting

    async def test_import_batch_summary_separates_failed_paused_and_canceled(
        self, client: AsyncClient, db_session
    ):
        from app.models.file import File, FileType, ParseStatus
        from app.models.import_batch import ImportBatch

        batch = ImportBatch(tenant_id=TENANT_ID, user_id=USER_ID, name="状态统计批次")
        db_session.add(batch)
        await db_session.flush()

        rows = [
            ("waiting.pdf", ParseStatus.uploaded, None),
            ("paused.pdf", ParseStatus.uploaded, "PAUSED"),
            ("real-failed.pdf", ParseStatus.failed, "LLM_SPLIT_FAILED"),
            ("canceled.pdf", ParseStatus.failed, "CANCELED"),
            ("running.pdf", ParseStatus.splitting, None),
            ("review.pdf", ParseStatus.review_pending, None),
            ("published.pdf", ParseStatus.published, None),
        ]
        db_session.add_all(
            [
                File(
                    tenant_id=TENANT_ID,
                    user_id=USER_ID,
                    import_batch_id=batch.id,
                    filename=filename,
                    file_type=FileType.pdf,
                    storage_path=f"/tmp/{filename}",
                    parse_status=status,
                    error_code=error_code,
                )
                for filename, status, error_code in rows
            ]
        )
        await db_session.flush()

        resp = await client.get("/api/v1/files/batches")

        assert resp.status_code == 200
        summary = next(
            item for item in resp.json() if item["batch_id"] == str(batch.id)
        )
        assert summary["total_count"] == 7
        assert summary["uploaded_count"] == 1
        assert summary["paused_count"] == 1
        assert summary["failed_count"] == 1
        assert summary["canceled_count"] == 1
        assert summary["running_count"] == 1
        assert summary["review_pending_count"] == 1
        assert summary["published_count"] == 1

    async def test_get_file_info_includes_binding_quality_warning(
        self,
        client: AsyncClient,
        db_session,
        seed_file: uuid.UUID,
        seed_drafts: list[uuid.UUID],
    ):
        from app.models.question_draft import BindingStatus, QuestionDraft

        for draft_id in seed_drafts[:2]:
            draft = await db_session.get(QuestionDraft, draft_id)
            draft.binding_status = BindingStatus.failed
        await db_session.flush()

        resp = await client.get(f"/api/v1/files/{seed_file}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["quality_warnings"]
        assert "溯源绑定失败" in data["quality_warnings"][0]

    async def test_get_file_not_found(self, client: AsyncClient):
        fake_id = uuid.uuid4()
        resp = await client.get(f"/api/v1/files/{fake_id}")
        assert resp.status_code == 404

    async def test_delete_file(self, client: AsyncClient, seed_file: uuid.UUID):
        resp = await client.delete(f"/api/v1/files/{seed_file}")
        assert resp.status_code == 204

    async def test_patch_file_status(self, client: AsyncClient, seed_file: uuid.UUID):
        resp = await client.patch(
            f"/api/v1/files/{seed_file}",
            json={"parse_status": "failed", "error_message": "人工标记失败"},
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["parse_status"] == "failed"
        assert data["error"]["message"] == "人工标记失败"

    async def test_patch_file_rejects_invalid_status(
        self, client: AsyncClient, seed_file: uuid.UUID
    ):
        resp = await client.patch(
            f"/api/v1/files/{seed_file}",
            json={"parse_status": "__invalid__"},
        )
        assert resp.status_code == 400


@pytest.mark.asyncio
class TestTaskAPI:
    async def test_get_task_not_found(self, client: AsyncClient):
        fake_id = uuid.uuid4()
        resp = await client.get(f"/api/v1/tasks/{fake_id}")
        assert resp.status_code == 404

    async def test_get_task_status_includes_splitting_detail(
        self, client: AsyncClient, db_session, seed_file: uuid.UUID
    ):
        from tests.conftest import TENANT_ID, USER_ID
        from app.models.file import File
        from app.models.llm_call_log import LlmCallLog
        from app.models.processing_task import (
            ProcessingTask,
            TaskStage,
            TaskStatus,
            TaskType,
        )

        file = await db_session.get(File, seed_file)
        file.total_pages = 5
        task = ProcessingTask(
            tenant_id=TENANT_ID,
            user_id=USER_ID,
            file_id=seed_file,
            task_type=TaskType.parse_file,
            status=TaskStatus.running,
            current_stage=TaskStage.splitting,
            progress=0.69,
        )
        db_session.add(task)
        await db_session.flush()
        db_session.add_all(
            [
                LlmCallLog(file_id=seed_file, task_id=task.id, stage="splitting", page_no=1),
                LlmCallLog(file_id=seed_file, task_id=task.id, stage="splitting", page_no=2),
            ]
        )
        await db_session.flush()

        resp = await client.get(f"/api/v1/tasks/{task.id}")

        assert resp.status_code == 200
        body = resp.json()
        assert body["current_item"] == 2
        assert body["total_items"] == 5
        assert body["item_label"] == "页"
        assert body["detail_message"] == "已处理 2/5 页"
        task.status = TaskStatus.failed
        await db_session.flush()

    async def test_recovery_marks_interrupted_running_task_failed(
        self, db_session, seed_file: uuid.UUID
    ):
        from tests.conftest import TENANT_ID, USER_ID
        from app.models.file import File, ParseStatus
        from app.models.processing_task import ProcessingTask, TaskStatus, TaskType
        from app.services.task_recovery_service import (
            INTERRUPTED_ERROR_CODE,
            mark_interrupted_processing_tasks,
        )

        task = ProcessingTask(
            tenant_id=TENANT_ID,
            user_id=USER_ID,
            file_id=seed_file,
            task_type=TaskType.parse_file,
            status=TaskStatus.running,
            progress=0.65,
        )
        db_session.add(task)
        file = await db_session.get(File, seed_file)
        file.parse_status = ParseStatus.splitting
        await db_session.flush()

        def run(sync_session):
            return mark_interrupted_processing_tasks(sync_session)

        recovered = await db_session.run_sync(run)
        await db_session.refresh(task)
        await db_session.refresh(file)

        assert recovered >= 1
        assert task.status == TaskStatus.failed
        assert task.error_code == INTERRUPTED_ERROR_CODE
        assert task.finished_at is not None
        assert file.parse_status == ParseStatus.failed

    async def test_recovery_keeps_queued_task(
        self, db_session, seed_file: uuid.UUID
    ):
        from tests.conftest import TENANT_ID, USER_ID
        from app.models.processing_task import ProcessingTask, TaskStatus, TaskType
        from app.services.task_recovery_service import mark_interrupted_processing_tasks

        task = ProcessingTask(
            tenant_id=TENANT_ID,
            user_id=USER_ID,
            file_id=seed_file,
            task_type=TaskType.parse_file,
            status=TaskStatus.queued,
            progress=0,
        )
        db_session.add(task)
        await db_session.flush()

        def run(sync_session):
            return mark_interrupted_processing_tasks(sync_session)

        recovered = await db_session.run_sync(run)
        await db_session.refresh(task)

        assert recovered == 0
        assert task.status == TaskStatus.queued
        assert task.finished_at is None


@pytest.mark.asyncio
class TestDraftListAPI:
    async def test_list_drafts(
        self, client: AsyncClient, seed_file: uuid.UUID, seed_drafts: list[uuid.UUID]
    ):
        resp = await client.get(
            "/api/v1/question-drafts", params={"file_id": str(seed_file)}
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 3
        assert len(data["items"]) == 3

    async def test_list_drafts_requires_file_id(self, client: AsyncClient):
        resp = await client.get("/api/v1/question-drafts")
        assert resp.status_code == 422  # missing required query param

    async def test_list_drafts_empty_file(self, client: AsyncClient):
        fake_id = uuid.uuid4()
        resp = await client.get(
            "/api/v1/question-drafts", params={"file_id": str(fake_id)}
        )
        assert resp.status_code == 200
        assert resp.json()["total"] == 0


@pytest.mark.asyncio
class TestDraftDetailAPI:
    async def test_get_draft_detail(
        self, client: AsyncClient, seed_drafts: list[uuid.UUID]
    ):
        draft_id = seed_drafts[0]
        resp = await client.get(f"/api/v1/question-drafts/{draft_id}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["draft_id"] == str(draft_id)
        assert "集合" in data["stem_text"]
        assert data["options_json"] is not None
        assert data["answer_text"] == "A"
        assert data["confidence"] == 0.92

    async def test_get_draft_source_returns_bound_ocr_blocks(
        self,
        client: AsyncClient,
        db_session,
        seed_file: uuid.UUID,
        seed_drafts: list[uuid.UUID],
    ):
        from app.models.ocr_block import BlockType, OcrBlock
        from app.models.parsed_page import ParsedPage
        from app.models.question_draft import QuestionDraft

        draft_id = seed_drafts[0]
        linked_block_id = uuid.uuid4()
        context_block_id = uuid.uuid4()
        linked_bbox = {"x0": 10, "y0": 20, "x1": 400, "y1": 140}

        db_session.add(
            ParsedPage(
                file_id=seed_file,
                page_no=1,
                page_image_path=f"C:/tmp/{seed_file}/mineru_output/pages/page_1.png",
                markdown_path=f"C:/tmp/{seed_file}/mineru_output/full.md",
            )
        )
        db_session.add_all(
            [
                OcrBlock(
                    id=linked_block_id,
                    file_id=seed_file,
                    page_no=1,
                    block_type=BlockType.text,
                    text="已知集合 A，求交集。",
                    markdown_text="已知集合 $A$，求交集。",
                    bbox=linked_bbox,
                    reading_order=1,
                ),
                OcrBlock(
                    id=context_block_id,
                    file_id=seed_file,
                    page_no=1,
                    block_type=BlockType.text,
                    text="下一题内容。",
                    markdown_text="下一题内容。",
                    reading_order=2,
                ),
            ]
        )
        draft = await db_session.get(QuestionDraft, draft_id)
        draft.source_pages = [{"page_no": 1, "bbox": linked_bbox}]
        draft.source_bbox = linked_bbox
        draft.source_block_ids = [str(linked_block_id)]
        await db_session.flush()

        resp = await client.get(f"/api/v1/question-drafts/{draft_id}/source")
        assert resp.status_code == 200
        data = resp.json()
        assert data["draft_id"] == str(draft_id)
        assert data["file_id"] == str(seed_file)
        assert data["filename"] == "test_exam.pdf"
        assert data["source_block_ids"] == [str(linked_block_id)]
        assert data["pages"][0]["page_no"] == 1
        assert data["pages"][0]["page_image_url"].endswith("/mineru_output/pages/page_1.png")
        assert len(data["pages"][0]["blocks"]) == 2
        linked = [block for block in data["pages"][0]["blocks"] if block["linked"]]
        assert len(linked) == 1
        assert linked[0]["block_id"] == str(linked_block_id)
        assert "已知集合" in linked[0]["markdown_text"]

    async def test_get_draft_not_found(self, client: AsyncClient):
        fake_id = uuid.uuid4()
        resp = await client.get(f"/api/v1/question-drafts/{fake_id}")
        assert resp.status_code == 404


@pytest.mark.asyncio
class TestDraftPatchAPI:
    async def test_patch_draft(
        self, client: AsyncClient, seed_drafts: list[uuid.UUID]
    ):
        draft_id = seed_drafts[0]
        resp = await client.patch(
            f"/api/v1/question-drafts/{draft_id}",
            json={
                "version": 1,
                "stem_text": "Updated: 已知集合 $A=\\{1,2,3\\}$，$B=\\{2,3,4\\}$，求 $A \\cap B$ 和 $A \\cup B$。",
                "answer_text": "A, B",
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["version"] == 2
        assert data["review_status"] == "corrected"

    async def test_patch_version_conflict(
        self, client: AsyncClient, seed_drafts: list[uuid.UUID]
    ):
        draft_id = seed_drafts[0]
        # First patch succeeds
        await client.patch(
            f"/api/v1/question-drafts/{draft_id}",
            json={"version": 1, "stem_text": "v2 stem"},
        )
        # Second patch with old version should fail
        resp = await client.patch(
            f"/api/v1/question-drafts/{draft_id}",
            json={"version": 1, "stem_text": "conflict"},
        )
        assert resp.status_code == 409

    async def test_patch_tracks_human_edited_fields(
        self, client: AsyncClient, seed_drafts: list[uuid.UUID]
    ):
        draft_id = seed_drafts[0]
        resp = await client.patch(
            f"/api/v1/question-drafts/{draft_id}",
            json={"version": 1, "stem_text": "edited stem", "answer_text": "B"},
        )
        assert resp.status_code == 200

        # Verify human_edited_fields was updated
        detail_resp = await client.get(f"/api/v1/question-drafts/{draft_id}")
        detail = detail_resp.json()
        assert "stem_text" in detail["human_edited_fields"]
        assert "answer_text" in detail["human_edited_fields"]


@pytest.mark.asyncio
class TestPublishAPI:
    async def test_publish_single_draft(
        self, client: AsyncClient, seed_drafts: list[uuid.UUID]
    ):
        draft_id = seed_drafts[0]
        resp = await client.post(
            f"/api/v1/question-drafts/{draft_id}/publish",
            json={"subject": "math", "stage": "high_school", "grade": "10"},
        )
        assert resp.status_code == 201
        data = resp.json()
        assert "question_id" in data
        assert data["draft_id"] == str(draft_id)

    async def test_publish_empty_stem_fails(
        self, client: AsyncClient, db_session, seed_file: uuid.UUID
    ):
        """Create a draft with empty stem and verify it can't be published."""
        from app.models.question_draft import (
            QuestionDraft, QuestionType, ReviewStatus, BindingStatus, LlmStatus,
        )

        draft_id = uuid.uuid4()
        draft = QuestionDraft(
            id=draft_id,
            tenant_id=uuid.UUID("00000000-0000-0000-0000-000000000001"),
            file_id=seed_file,
            stem_text="",
            question_type=QuestionType.choice,
            confidence=0.5,
            binding_status=BindingStatus.failed,
            llm_status=LlmStatus.pending,
            review_status=ReviewStatus.pending,
        )
        db_session.add(draft)
        await db_session.flush()

        resp = await client.post(
            f"/api/v1/question-drafts/{draft_id}/publish",
            json={"subject": "math"},
        )
        assert resp.status_code == 422

    async def test_batch_publish(
        self, client: AsyncClient, seed_drafts: list[uuid.UUID]
    ):
        resp = await client.post(
            "/api/v1/question-drafts/batch-publish",
            json={
                "draft_ids": [str(seed_drafts[0]), str(seed_drafts[2])],
                "subject": "math",
            },
        )
        assert resp.status_code == 200
        data = resp.json()
        assert data["summary"]["total"] == 2
        assert data["summary"]["success_count"] == 2
        assert data["summary"]["failed_count"] == 0
        assert len(data["data"]["succeeded"]) == 2

    async def test_publish_already_published_fails(
        self, client: AsyncClient, seed_drafts: list[uuid.UUID]
    ):
        draft_id = seed_drafts[0]
        # First publish
        await client.post(
            f"/api/v1/question-drafts/{draft_id}/publish",
            json={"subject": "math"},
        )
        # Second publish should fail
        resp = await client.post(
            f"/api/v1/question-drafts/{draft_id}/publish",
            json={"subject": "math"},
        )
        assert resp.status_code == 422


@pytest.mark.asyncio
class TestSearchAPI:
    async def test_search_after_publish(
        self, client: AsyncClient, seed_drafts: list[uuid.UUID]
    ):
        # Publish a draft first
        await client.post(
            f"/api/v1/question-drafts/{seed_drafts[0]}/publish",
            json={"subject": "math"},
        )

        # Search for it
        resp = await client.get("/api/v1/questions/search", params={"q": "集合"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] >= 1
        assert any("集合" in item["stem_text"] for item in data["items"])

    async def test_search_with_filter(self, client: AsyncClient):
        resp = await client.get(
            "/api/v1/questions/search",
            params={"subject": "math", "question_type": "choice"},
        )
        assert resp.status_code == 200

    async def test_search_empty_query(self, client: AsyncClient):
        resp = await client.get("/api/v1/questions/search")
        assert resp.status_code == 200
        # Returns all non-deleted questions

    async def test_search_pending_metadata_includes_legacy_null(
        self, client: AsyncClient, db_session, seed_file: uuid.UUID
    ):
        from tests.conftest import TENANT_ID, USER_ID
        from app.models.question import Question, QuestionType, QualityStatus
        from app.models.question_draft import ContentStatus

        legacy_question = Question(
            tenant_id=TENANT_ID,
            subject="math",
            question_type=QuestionType.choice,
            stem_text="历史空元数据题",
            answer_text="A",
            source_file_id=seed_file,
            quality_status=QualityStatus.published,
            content_status=ContentStatus.published,
            metadata_status=None,
            created_by=USER_ID,
        )
        db_session.add(legacy_question)
        await db_session.flush()

        resp = await client.get(
            "/api/v1/questions/search",
            params={"metadata_status": "pending", "q": "历史空元数据题"},
        )

        assert resp.status_code == 200
        data = resp.json()
        assert data["total"] == 1
        assert data["items"][0]["question_id"] == str(legacy_question.id)

    async def test_search_invalid_license_type_returns_empty(self, client: AsyncClient):
        resp = await client.get(
            "/api/v1/questions/search",
            params={"license_type": "__invalid__"},
        )

        assert resp.status_code == 200
        assert resp.json()["total"] == 0

    async def test_search_sort_applies_before_pagination(
        self, client: AsyncClient, db_session, seed_file: uuid.UUID
    ):
        from datetime import datetime, timezone

        from tests.conftest import TENANT_ID, USER_ID
        from app.models.question import Question, QuestionType, QualityStatus
        from app.models.question_draft import ContentStatus

        older = Question(
            tenant_id=TENANT_ID,
            subject="math",
            question_type=QuestionType.choice,
            stem_text="排序旧题",
            answer_text=None,
            source_file_id=seed_file,
            quality_status=QualityStatus.published,
            content_status=ContentStatus.published,
            created_by=USER_ID,
            created_at=datetime(2024, 1, 1, tzinfo=timezone.utc),
        )
        newer = Question(
            tenant_id=TENANT_ID,
            subject="math",
            question_type=QuestionType.choice,
            stem_text="排序新题",
            answer_text="A",
            source_file_id=seed_file,
            quality_status=QualityStatus.published,
            content_status=ContentStatus.published,
            created_by=USER_ID,
            created_at=datetime(2025, 1, 1, tzinfo=timezone.utc),
        )
        db_session.add_all([older, newer])
        await db_session.flush()

        oldest = await client.get(
            "/api/v1/questions/search",
            params={"q": "排序", "sort": "oldest", "page_size": 1},
        )
        answer_first = await client.get(
            "/api/v1/questions/search",
            params={"q": "排序", "sort": "answer_first", "page_size": 1},
        )

        assert oldest.status_code == 200
        assert oldest.json()["items"][0]["question_id"] == str(older.id)
        assert answer_first.status_code == 200
        assert answer_first.json()["items"][0]["question_id"] == str(newer.id)


@pytest.mark.asyncio
class TestQuestionAPI:
    async def test_get_question_after_publish(
        self, client: AsyncClient, seed_drafts: list[uuid.UUID]
    ):
        # Publish first
        pub_resp = await client.post(
            f"/api/v1/question-drafts/{seed_drafts[0]}/publish",
            json={"subject": "math"},
        )
        question_id = pub_resp.json()["question_id"]

        # Get the question
        resp = await client.get(f"/api/v1/questions/{question_id}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["question_id"] == question_id
        assert "集合" in data["stem_text"]

    async def test_patch_question_with_lineage(
        self, client: AsyncClient, seed_drafts: list[uuid.UUID]
    ):
        # Publish first
        pub_resp = await client.post(
            f"/api/v1/question-drafts/{seed_drafts[0]}/publish",
            json={"subject": "math"},
        )
        question_id = pub_resp.json()["question_id"]

        # Edit the question
        resp = await client.patch(
            f"/api/v1/questions/{question_id}",
            json={"version": 1, "stem_text": "Edited stem", "subject": "physics"},
        )
        assert resp.status_code == 200
        assert resp.json()["version"] == 2

    async def test_delete_question(
        self, client: AsyncClient, seed_drafts: list[uuid.UUID]
    ):
        # Publish first
        pub_resp = await client.post(
            f"/api/v1/question-drafts/{seed_drafts[0]}/publish",
            json={"subject": "math"},
        )
        question_id = pub_resp.json()["question_id"]

        # Delete
        resp = await client.delete(f"/api/v1/questions/{question_id}")
        assert resp.status_code == 204

        # Verify it's soft-deleted (not found in get)
        resp2 = await client.get(f"/api/v1/questions/{question_id}")
        assert resp2.status_code == 404


@pytest.mark.asyncio
class TestDeleteDraftAPI:
    async def test_delete_draft(
        self, client: AsyncClient, seed_drafts: list[uuid.UUID]
    ):
        draft_id = seed_drafts[1]
        resp = await client.delete(f"/api/v1/question-drafts/{draft_id}")
        assert resp.status_code == 204

    async def test_delete_nonexistent_draft(self, client: AsyncClient):
        fake_id = uuid.uuid4()
        resp = await client.delete(f"/api/v1/question-drafts/{fake_id}")
        assert resp.status_code == 404
