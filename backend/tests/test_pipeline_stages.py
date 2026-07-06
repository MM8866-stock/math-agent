import asyncio
import uuid

import pytest
from sqlalchemy import select
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from tests.conftest import TENANT_ID, USER_ID


def test_resolve_import_file_path_accepts_wsl_backslash_path(tmp_path):
    from app.tasks.import_pipeline.mineru_stage import _resolve_import_file_path

    pdf_path = tmp_path / "paper.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n%%EOF\n")
    raw_path = str(pdf_path).replace("/", "\\")

    assert _resolve_import_file_path(raw_path) == pdf_path


@pytest.mark.asyncio
class TestPipelineStages:
    @pytest.fixture
    def sync_test_session_factory(self):
        from app.config import settings

        sync_test_url = settings.DATABASE_URL_SYNC.replace("/questionbank", "/questionbank_test")
        engine = create_engine(sync_test_url)
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        try:
            yield factory
        finally:
            engine.dispose()

    async def test_task_status_response_includes_steps_and_current_step(
        self, client, db_session, seed_file: uuid.UUID
    ):
        from app.models.processing_task import ProcessingTask, TaskStage, TaskStatus, TaskType

        task = ProcessingTask(
            tenant_id=TENANT_ID,
            user_id=USER_ID,
            file_id=seed_file,
            task_type=TaskType.parse_file,
            status=TaskStatus.running,
            current_stage=TaskStage.splitting,
            progress=0.58,
            stages={
                "mineru": {
                    "status": "succeeded",
                    "progress": 1.0,
                    "celery_task_id": "celery-mineru",
                    "finished_at": None,
                    "error": None,
                },
                "split": {
                    "status": "running",
                    "progress": 0.45,
                    "celery_task_id": "celery-split",
                    "finished_at": None,
                    "error": None,
                },
                "classify": {
                    "status": "queued",
                    "progress": 0.0,
                    "celery_task_id": None,
                    "finished_at": None,
                    "error": None,
                },
            },
        )
        db_session.add(task)
        await db_session.flush()

        resp = await client.get(f"/api/v1/tasks/{task.id}")

        assert resp.status_code == 200
        body = resp.json()
        assert body["current_step"] == "split"
        assert [step["step"] for step in body["steps"]] == ["mineru", "split", "classify"]
        assert body["steps"][0]["status"] == "succeeded"
        assert body["steps"][1]["status"] == "running"
        assert body["steps"][1]["progress"] == 0.45
        assert body["steps"][2]["status"] == "queued"

    async def test_retry_alias_preprocessing_maps_to_mineru(
        self, client, db_session, seed_file: uuid.UUID, monkeypatch
    ):
        from app.models.file import File, ParseStatus
        from app.models.processing_task import ProcessingTask, TaskType
        from app.tasks.parse_tasks import dispatch_import_pipeline

        file_rec = await db_session.get(File, seed_file)
        file_rec.parse_status = ParseStatus.failed
        await db_session.flush()

        class DummyResult:
            id = "celery-retry-1"

        def fake_delay(*args, **kwargs):
            return DummyResult()

        monkeypatch.setattr(dispatch_import_pipeline, "delay", fake_delay)

        resp = await client.post(
            f"/api/v1/files/{seed_file}/retry",
            json={"retry_from": "preprocessing"},
        )

        assert resp.status_code == 202

        task = (
            await db_session.execute(
                select(ProcessingTask).where(
                    ProcessingTask.file_id == seed_file,
                    ProcessingTask.task_type == TaskType.retry_file,
                )
            )
        ).scalar_one()
        assert task.retry_from == "mineru"
        assert task.stages["mineru"]["status"] == "queued"
        assert task.stages["split"]["status"] == "queued"
        assert task.stages["classify"]["status"] == "queued"

    async def test_retry_alias_classifying_maps_to_classify_and_keeps_prior_steps_succeeded(
        self, client, db_session, seed_file: uuid.UUID, monkeypatch
    ):
        from app.models.file import File, ParseStatus
        from app.models.processing_task import ProcessingTask, TaskType
        from app.tasks.parse_tasks import dispatch_import_pipeline

        file_rec = await db_session.get(File, seed_file)
        file_rec.parse_status = ParseStatus.failed
        await db_session.flush()

        class DummyResult:
            id = "celery-retry-2"

        def fake_delay(*args, **kwargs):
            return DummyResult()

        monkeypatch.setattr(dispatch_import_pipeline, "delay", fake_delay)

        resp = await client.post(
            f"/api/v1/files/{seed_file}/retry",
            json={"retry_from": "classifying"},
        )

        assert resp.status_code == 202

        task = (
            await db_session.execute(
                select(ProcessingTask).where(
                    ProcessingTask.file_id == seed_file,
                    ProcessingTask.task_type == TaskType.retry_file,
                )
            )
        ).scalar_one()
        assert task.retry_from == "classify"
        assert task.stages["mineru"]["status"] == "succeeded"
        assert task.stages["mineru"]["progress"] == 1.0
        assert task.stages["split"]["status"] == "succeeded"
        assert task.stages["split"]["progress"] == 1.0
        assert task.stages["classify"]["status"] == "queued"

    async def test_retry_allows_resuming_from_intermediate_parse_status(
        self, client, db_session, seed_file: uuid.UUID, monkeypatch
    ):
        from app.models.file import File, ParseStatus
        from app.models.processing_task import ProcessingTask, TaskType
        from app.tasks.parse_tasks import dispatch_import_pipeline

        file_rec = await db_session.get(File, seed_file)
        file_rec.parse_status = ParseStatus.splitting
        await db_session.flush()

        class DummyResult:
            id = "celery-retry-intermediate"

        def fake_delay(*args, **kwargs):
            return DummyResult()

        monkeypatch.setattr(dispatch_import_pipeline, "delay", fake_delay)

        resp = await client.post(
            f"/api/v1/files/{seed_file}/retry",
            json={"retry_from": "classify", "target_step": "classify"},
        )

        assert resp.status_code == 202

        task = (
            await db_session.execute(
                select(ProcessingTask).where(
                    ProcessingTask.file_id == seed_file,
                    ProcessingTask.task_type == TaskType.retry_file,
                )
            )
        ).scalar_one()
        assert task.retry_from == "classify"
        assert task.target_step == "classify"
        assert task.stages["mineru"]["status"] == "succeeded"
        assert task.stages["split"]["status"] == "succeeded"
        assert task.stages["classify"]["status"] == "queued"

    async def test_dispatcher_queues_mineru_for_fresh_task(
        self, db_session, seed_file: uuid.UUID, monkeypatch, sync_test_session_factory
    ):
        from app.models.processing_task import ProcessingTask, TaskStatus, TaskType
        from app.tasks import parse_tasks

        task = ProcessingTask(
            tenant_id=TENANT_ID,
            user_id=USER_ID,
            file_id=seed_file,
            task_type=TaskType.parse_file,
            status=TaskStatus.queued,
            stages={
                "mineru": {"status": "queued", "progress": 0.0, "celery_task_id": None, "finished_at": None, "error": None},
                "split": {"status": "queued", "progress": 0.0, "celery_task_id": None, "finished_at": None, "error": None},
                "classify": {"status": "queued", "progress": 0.0, "celery_task_id": None, "finished_at": None, "error": None},
            },
        )
        db_session.add(task)
        await db_session.flush()

        class DummyResult:
            id = "mineru-celery-id"

        monkeypatch.setattr(parse_tasks.parse_mineru_task, "delay", lambda *args, **kwargs: DummyResult())
        monkeypatch.setattr(parse_tasks, "SyncSessionLocal", sync_test_session_factory)
        await db_session.commit()

        parse_tasks.dispatch_import_pipeline.run(str(seed_file), str(task.id))

        await db_session.refresh(task)
        assert task.celery_task_id == "mineru-celery-id"
        assert task.stages["mineru"]["status"] == "queued"
        assert task.stages["mineru"]["celery_task_id"] == "mineru-celery-id"

    async def test_dispatcher_queues_split_for_retry_from_split_when_mineru_artifacts_exist(
        self, db_session, seed_file: uuid.UUID, monkeypatch, sync_test_session_factory
    ):
        from app.models.file import File
        from app.models.ocr_block import BlockType, OcrBlock
        from app.models.parsed_page import ParsedPage
        from app.models.processing_task import ProcessingTask, TaskStatus, TaskType
        from app.tasks import parse_tasks

        await db_session.get(File, seed_file)
        db_session.add(
            OcrBlock(
                file_id=seed_file,
                page_no=1,
                source_block_id="b1",
                block_type=BlockType.text,
                text="题目",
                markdown_text="题目",
                reading_order=0,
            )
        )
        db_session.add(
            ParsedPage(
                file_id=seed_file,
                page_no=1,
                markdown_path="/tmp/full.md",
                raw_markdown="题目",
            )
        )
        task = ProcessingTask(
            tenant_id=TENANT_ID,
            user_id=USER_ID,
            file_id=seed_file,
            task_type=TaskType.retry_file,
            status=TaskStatus.queued,
            retry_from="split",
            stages={
                "mineru": {"status": "succeeded", "progress": 1.0, "celery_task_id": None, "finished_at": None, "error": None},
                "split": {"status": "queued", "progress": 0.0, "celery_task_id": None, "finished_at": None, "error": None},
                "classify": {"status": "queued", "progress": 0.0, "celery_task_id": None, "finished_at": None, "error": None},
            },
        )
        db_session.add(task)
        await db_session.flush()

        class DummyResult:
            id = "split-celery-id"

        monkeypatch.setattr(parse_tasks.split_questions_task, "delay", lambda *args, **kwargs: DummyResult())
        monkeypatch.setattr(parse_tasks, "SyncSessionLocal", sync_test_session_factory)
        await db_session.commit()

        parse_tasks.dispatch_import_pipeline.run(str(seed_file), str(task.id))

        await db_session.refresh(task)
        assert task.celery_task_id == "split-celery-id"
        assert task.stages["split"]["status"] == "queued"
        assert task.stages["split"]["celery_task_id"] == "split-celery-id"

    async def test_parse_mineru_task_queues_dispatcher_after_success(
        self, db_session, seed_file: uuid.UUID, monkeypatch, sync_test_session_factory
    ):
        from app.models.processing_task import ProcessingTask, TaskStatus, TaskType
        from app.tasks import parse_tasks

        task = ProcessingTask(
            tenant_id=TENANT_ID,
            user_id=USER_ID,
            file_id=seed_file,
            task_type=TaskType.parse_file,
            status=TaskStatus.queued,
            stages={
                "mineru": {"status": "queued", "progress": 0.0, "celery_task_id": None, "finished_at": None, "error": None},
                "split": {"status": "queued", "progress": 0.0, "celery_task_id": None, "finished_at": None, "error": None},
                "classify": {"status": "queued", "progress": 0.0, "celery_task_id": None, "finished_at": None, "error": None},
            },
        )
        db_session.add(task)
        await db_session.flush()

        def fake_run_mineru_stage(session, *, file_uuid, task, file):
            parse_tasks._set_stage(
                session,
                task,
                parse_tasks.PipelineStep.mineru,
                status=parse_tasks.TaskStatus.succeeded,
                progress=1.0,
            )
            session.commit()

        class DummyResult:
            id = "dispatcher-next-id"

        monkeypatch.setattr(parse_tasks, "_run_mineru_stage", fake_run_mineru_stage)
        monkeypatch.setattr(parse_tasks.dispatch_import_pipeline, "delay", lambda *args, **kwargs: DummyResult())
        monkeypatch.setattr(parse_tasks, "SyncSessionLocal", sync_test_session_factory)
        monkeypatch.setattr(
            parse_tasks,
            "_mark_task_running",
            lambda session, task, *, step, celery_task_id=None: None,
        )
        await db_session.commit()
        parse_tasks.parse_mineru_task.run(str(seed_file), str(task.id))

        await db_session.refresh(task)
        assert task.celery_task_id == "dispatcher-next-id"
        assert task.stages["mineru"]["status"] == "succeeded"

    async def test_run_mineru_parse_records_external_call_marker(
        self, db_session, seed_file: uuid.UUID, tmp_path, monkeypatch, sync_test_session_factory
    ):
        from app.models.file import File
        from app.models.processing_task import ProcessingTask, TaskStatus, TaskType
        from app.pipeline.mineru_client import MinerUResult
        from app.services.files.stage_state import (
            has_mineru_external_call_started,
            stage_template,
        )
        from app.tasks.import_pipeline.mineru_stage import run_mineru_parse

        file_path = tmp_path / "paper.pdf"
        file_path.write_bytes(b"%PDF-1.4\n%%EOF\n")
        file_rec = await db_session.get(File, seed_file)
        file_rec.storage_path = str(file_path)
        task = ProcessingTask(
            tenant_id=TENANT_ID,
            user_id=USER_ID,
            file_id=seed_file,
            task_type=TaskType.parse_file,
            status=TaskStatus.queued,
            stages=stage_template(),
        )
        db_session.add(task)
        await db_session.flush()
        task_id = task.id
        await db_session.commit()

        class FakeMinerUClient:
            async def submit_file(self, submitted_path):
                assert submitted_path == file_path
                return "mineru-stage-batch"

            async def poll_result(self, batch_id, output_dir):
                assert batch_id == "mineru-stage-batch"
                return MinerUResult(batch_id=batch_id, asset_dir=output_dir, total_pages=1)

        import app.pipeline.mineru_client as mineru_client_module

        monkeypatch.setattr(mineru_client_module, "MinerUClient", FakeMinerUClient)

        def run_sync_parse():
            sync_session = sync_test_session_factory()
            try:
                sync_task = sync_session.get(ProcessingTask, task_id)
                sync_file = sync_session.get(File, seed_file)
                result = run_mineru_parse(
                    sync_session,
                    sync_task,
                    sync_file,
                    file_path,
                    tmp_path / "mineru_output",
                )
                sync_session.refresh(sync_task)
                return sync_task.stages, result.batch_id
            finally:
                sync_session.close()

        stages, batch_id = await asyncio.to_thread(run_sync_parse)

        assert batch_id == "mineru-stage-batch"
        assert has_mineru_external_call_started(stages) is True
        assert stages["mineru"]["mineru_batch_id"] == "mineru-stage-batch"

    async def test_parse_mineru_task_stops_when_target_step_is_mineru(
        self, db_session, seed_file: uuid.UUID, monkeypatch, sync_test_session_factory
    ):
        from app.models.processing_task import ProcessingTask, TaskStatus, TaskType
        from app.tasks import parse_tasks

        task = ProcessingTask(
            tenant_id=TENANT_ID,
            user_id=USER_ID,
            file_id=seed_file,
            task_type=TaskType.parse_file,
            status=TaskStatus.queued,
            retry_from="mineru",
            target_step="mineru",
            stages={
                "mineru": {"status": "queued", "progress": 0.0, "celery_task_id": None, "finished_at": None, "error": None},
                "split": {"status": "queued", "progress": 0.0, "celery_task_id": None, "finished_at": None, "error": None},
                "classify": {"status": "queued", "progress": 0.0, "celery_task_id": None, "finished_at": None, "error": None},
            },
        )
        db_session.add(task)
        await db_session.flush()

        def fake_run_mineru_stage(session, *, file_uuid, task, file):
            parse_tasks._set_stage(
                session,
                task,
                parse_tasks.PipelineStep.mineru,
                status=parse_tasks.TaskStatus.succeeded,
                progress=1.0,
            )
            session.commit()

        dispatcher_calls: list[tuple[str, str]] = []

        monkeypatch.setattr(parse_tasks, "_run_mineru_stage", fake_run_mineru_stage)
        monkeypatch.setattr(
            parse_tasks.dispatch_import_pipeline,
            "delay",
            lambda *args, **kwargs: dispatcher_calls.append((args[0], args[1])),
        )
        monkeypatch.setattr(parse_tasks, "SyncSessionLocal", sync_test_session_factory)
        monkeypatch.setattr(
            parse_tasks,
            "_mark_task_running",
            lambda session, task, *, step, celery_task_id=None: None,
        )
        await db_session.commit()
        parse_tasks.parse_mineru_task.run(str(seed_file), str(task.id))

        await db_session.refresh(task)
        assert task.stages["mineru"]["status"] == "succeeded"
        assert dispatcher_calls == []

    async def test_dispatcher_queues_classify_for_retry_from_classify_when_drafts_exist(
        self, db_session, seed_file: uuid.UUID, seed_drafts: list[uuid.UUID], monkeypatch, sync_test_session_factory
    ):
        from app.models.file import File
        from app.models.ocr_block import BlockType, OcrBlock
        from app.models.parsed_page import ParsedPage
        from app.models.processing_task import ProcessingTask, TaskStatus, TaskType
        from app.tasks import parse_tasks

        await db_session.get(File, seed_file)
        db_session.add(
            OcrBlock(
                file_id=seed_file,
                page_no=1,
                source_block_id="b1",
                block_type=BlockType.text,
                text="题目",
                markdown_text="题目",
                reading_order=0,
            )
        )
        db_session.add(
            ParsedPage(
                file_id=seed_file,
                page_no=1,
                markdown_path="/tmp/full.md",
                raw_markdown="题目",
            )
        )
        task = ProcessingTask(
            tenant_id=TENANT_ID,
            user_id=USER_ID,
            file_id=seed_file,
            task_type=TaskType.retry_file,
            status=TaskStatus.queued,
            retry_from="classify",
            stages={
                "mineru": {"status": "succeeded", "progress": 1.0, "celery_task_id": None, "finished_at": None, "error": None},
                "split": {"status": "succeeded", "progress": 1.0, "celery_task_id": None, "finished_at": None, "error": None},
                "classify": {"status": "queued", "progress": 0.0, "celery_task_id": None, "finished_at": None, "error": None},
            },
        )
        db_session.add(task)
        await db_session.flush()

        class DummyResult:
            id = "classify-celery-id"

        monkeypatch.setattr(parse_tasks.classify_drafts_task, "delay", lambda *args, **kwargs: DummyResult())
        monkeypatch.setattr(parse_tasks, "SyncSessionLocal", sync_test_session_factory)
        await db_session.commit()

        parse_tasks.dispatch_import_pipeline.run(str(seed_file), str(task.id))

        await db_session.refresh(task)
        assert task.stages["classify"]["status"] == "queued"
        assert task.stages["classify"]["celery_task_id"] == "classify-celery-id"
        assert task.celery_task_id == "classify-celery-id"

    async def test_split_questions_task_queues_dispatcher_after_success(
        self, db_session, seed_file: uuid.UUID, monkeypatch, sync_test_session_factory
    ):
        from app.models.processing_task import ProcessingTask, TaskStatus, TaskType
        from app.tasks import parse_tasks

        task = ProcessingTask(
            tenant_id=TENANT_ID,
            user_id=USER_ID,
            file_id=seed_file,
            task_type=TaskType.parse_file,
            status=TaskStatus.queued,
            stages={
                "mineru": {"status": "succeeded", "progress": 1.0, "celery_task_id": None, "finished_at": None, "error": None},
                "split": {"status": "queued", "progress": 0.0, "celery_task_id": None, "finished_at": None, "error": None},
                "classify": {"status": "queued", "progress": 0.0, "celery_task_id": None, "finished_at": None, "error": None},
            },
        )
        db_session.add(task)
        await db_session.flush()

        draft_ids = [uuid.uuid4(), uuid.uuid4()]

        def fake_run_split_stage(session, *, file_uuid, task_uuid, task, file):
            parse_tasks._set_stage(
                session,
                task,
                parse_tasks.PipelineStep.split,
                status=parse_tasks.TaskStatus.succeeded,
                progress=1.0,
            )
            session.commit()
            return [type("Draft", (), {"id": draft_id})() for draft_id in draft_ids]

        class DummyResult:
            id = "dispatcher-next-id"

        monkeypatch.setattr(parse_tasks, "_run_split_stage", fake_run_split_stage)
        monkeypatch.setattr(parse_tasks.dispatch_import_pipeline, "delay", lambda *args, **kwargs: DummyResult())
        monkeypatch.setattr(parse_tasks, "SyncSessionLocal", sync_test_session_factory)
        monkeypatch.setattr(
            parse_tasks,
            "_mark_task_running",
            lambda session, task, *, step, celery_task_id=None: None,
        )
        await db_session.commit()
        parse_tasks.split_questions_task.run(str(seed_file), str(task.id))

        await db_session.refresh(task)
        assert task.stages["split"]["status"] == "succeeded"
        assert task.celery_task_id == "dispatcher-next-id"

    async def test_split_questions_task_stops_when_target_step_is_split(
        self, db_session, seed_file: uuid.UUID, monkeypatch, sync_test_session_factory
    ):
        from app.models.processing_task import ProcessingTask, TaskStatus, TaskType
        from app.tasks import parse_tasks

        task = ProcessingTask(
            tenant_id=TENANT_ID,
            user_id=USER_ID,
            file_id=seed_file,
            task_type=TaskType.retry_file,
            status=TaskStatus.queued,
            retry_from="split",
            target_step="split",
            stages={
                "mineru": {"status": "succeeded", "progress": 1.0, "celery_task_id": None, "finished_at": None, "error": None},
                "split": {"status": "queued", "progress": 0.0, "celery_task_id": None, "finished_at": None, "error": None},
                "classify": {"status": "queued", "progress": 0.0, "celery_task_id": None, "finished_at": None, "error": None},
            },
        )
        db_session.add(task)
        await db_session.flush()

        def fake_run_split_stage(session, *, file_uuid, task_uuid, task, file):
            parse_tasks._set_stage(
                session,
                task,
                parse_tasks.PipelineStep.split,
                status=parse_tasks.TaskStatus.succeeded,
                progress=1.0,
            )
            session.commit()
            return []

        dispatcher_calls: list[tuple[str, str]] = []

        monkeypatch.setattr(parse_tasks, "_run_split_stage", fake_run_split_stage)
        monkeypatch.setattr(
            parse_tasks.dispatch_import_pipeline,
            "delay",
            lambda *args, **kwargs: dispatcher_calls.append((args[0], args[1])),
        )
        monkeypatch.setattr(parse_tasks, "SyncSessionLocal", sync_test_session_factory)
        monkeypatch.setattr(
            parse_tasks,
            "_mark_task_running",
            lambda session, task, *, step, celery_task_id=None: None,
        )
        await db_session.commit()
        parse_tasks.split_questions_task.run(str(seed_file), str(task.id))

        await db_session.refresh(task)
        assert task.stages["split"]["status"] == "succeeded"
        assert task.progress == 1.0
        assert dispatcher_calls == []

    async def test_classify_drafts_task_finishes_umbrella_success(
        self, db_session, seed_file: uuid.UUID, monkeypatch, sync_test_session_factory
    ):
        from app.models.file import File, ParseStatus
        from app.models.processing_task import ProcessingTask, TaskStatus, TaskType
        from app.tasks import parse_tasks

        file_rec = await db_session.get(File, seed_file)
        file_rec.error_code = "PAUSED"
        file_rec.error_message = "阶段已暂停，可稍后继续执行。"
        task = ProcessingTask(
            tenant_id=TENANT_ID,
            user_id=USER_ID,
            file_id=seed_file,
            task_type=TaskType.parse_file,
            status=TaskStatus.queued,
            stages={
                "mineru": {"status": "succeeded", "progress": 1.0, "celery_task_id": None, "finished_at": None, "error": None},
                "split": {"status": "succeeded", "progress": 1.0, "celery_task_id": None, "finished_at": None, "error": None},
                "classify": {"status": "queued", "progress": 0.0, "celery_task_id": None, "finished_at": None, "error": None},
            },
        )
        db_session.add(task)
        await db_session.flush()

        monkeypatch.setattr(
            parse_tasks,
            "_load_classification_draft_ids",
            lambda session, *, task, file_uuid: ["d1", "d2"],
        )

        def fake_run_classify_stage(session, *, file_uuid, task_uuid, task, file, draft_ids):
            assert draft_ids == ["d1", "d2"]
            file.parse_status = ParseStatus.review_pending
            file.error_code = None
            file.error_message = None
            parse_tasks._set_stage(
                session,
                task,
                parse_tasks.PipelineStep.classify,
                status=parse_tasks.TaskStatus.succeeded,
                progress=1.0,
            )
            task.status = parse_tasks.TaskStatus.succeeded
            task.current_stage = parse_tasks.TaskStage.classifying
            task.progress = 1.0
            session.commit()

        monkeypatch.setattr(parse_tasks, "_run_classify_stage", fake_run_classify_stage)
        monkeypatch.setattr(parse_tasks, "SyncSessionLocal", sync_test_session_factory)
        monkeypatch.setattr(
            parse_tasks,
            "_mark_task_running",
            lambda session, task, *, step, celery_task_id=None: None,
        )
        await db_session.commit()
        parse_tasks.classify_drafts_task.run(str(seed_file), str(task.id))

        await db_session.refresh(task)
        await db_session.refresh(file_rec)
        assert task.status == TaskStatus.succeeded
        assert task.progress == 1.0
        assert task.stages["classify"]["status"] == "succeeded"
        assert file_rec.parse_status == ParseStatus.review_pending
        assert file_rec.error_code is None
        assert file_rec.error_message is None
