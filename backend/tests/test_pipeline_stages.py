import uuid

import pytest
from sqlalchemy import select

from tests.conftest import TENANT_ID, USER_ID


@pytest.mark.asyncio
class TestPipelineStages:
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
        from app.tasks.parse_tasks import parse_mineru_task

        file_rec = await db_session.get(File, seed_file)
        file_rec.parse_status = ParseStatus.failed
        await db_session.flush()

        class DummyResult:
            id = "celery-retry-1"

        def fake_delay(*args, **kwargs):
            return DummyResult()

        monkeypatch.setattr(parse_mineru_task, "delay", fake_delay)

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
        from app.tasks.parse_tasks import parse_mineru_task

        file_rec = await db_session.get(File, seed_file)
        file_rec.parse_status = ParseStatus.failed
        await db_session.flush()

        class DummyResult:
            id = "celery-retry-2"

        def fake_delay(*args, **kwargs):
            return DummyResult()

        monkeypatch.setattr(parse_mineru_task, "delay", fake_delay)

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
