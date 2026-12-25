"""清单条目原地重试、配置变化重建及旧失败任务原子清理单元测试。"""

from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
import uuid

import pytest

from app.api.dependencies import Identity, UserRole
from app.models import (
    ImportBatchDiscoveryStatus,
    ImportBatchExecutionStatus,
    ImportBatchItemStatus,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
)
from app.services.imports import batch_execution, deletion
from app.services.imports.recognition import PIPELINE_ZJW_QUESTION
from tests.test_import_batch_execution import skip_preflight


def _stage_inputs(*, extract_model: str = "vision-v1") -> dict:
    return {
        "source_url": "https://zujuan.xkw.com/11p12345.html",
        "canonical_url": "https://zujuan.xkw.com/11p12345.html",
        "pipeline_version": PIPELINE_ZJW_QUESTION,
        "source_edition": "student",
        "embedding_binding_snapshot": {"binding_id": "emb-1"},
        "extract_binding": {"model_name": extract_model},
        "source_request_policy": {"min_seconds": 1, "max_seconds": 2},
    }


def _batch(*, creator_id: uuid.UUID, payload: dict | None = None):
    return SimpleNamespace(
        id=uuid.uuid4(),
        trace_id="batch-trace-1",
        created_by=creator_id,
        source="zjw",
        discovery_status=ImportBatchDiscoveryStatus.completed,
        execution_status=ImportBatchExecutionStatus.paused,
        paused_at=datetime.now(timezone.utc),
        completed_at=None,
        execution_error={"error_code": "ZJW_QUESTION_FAILED"},
        input_payload=payload or {
            "pipeline_version": PIPELINE_ZJW_QUESTION,
            "source_edition": "student",
            "embedding_binding_snapshot": {"binding_id": "emb-1"},
            "extract_binding": {"model_name": "vision-v1"},
            "source_request_policy": {"min_seconds": 1, "max_seconds": 2},
        },
    )


def _item(*, batch_id: uuid.UUID, paper_id: uuid.UUID, job_id: uuid.UUID | None):
    return SimpleNamespace(
        id=uuid.uuid4(),
        batch_id=batch_id,
        paper_id=paper_id,
        job_id=job_id,
        source_url="https://zujuan.xkw.com/11p12345.html",
        canonical_url="https://zujuan.xkw.com/11p12345.html",
        source_external_id="12345",
        paper_title="测试学生版试卷",
        status=ImportBatchItemStatus.failed,
        error_code="ZJW_QUESTION_FAILED",
        error_detail={"message": "识别失败"},
        updated_at=datetime(2026, 12, 15, 1, 0, 0, tzinfo=timezone.utc),
    )


def _job(
    *,
    batch_id: uuid.UUID,
    paper_id: uuid.UUID,
    stage_inputs: dict | None = None,
    status: ImportJobStatus = ImportJobStatus.failed,
    stage: ImportJobStage = ImportJobStage.extracting_questions,
):
    return SimpleNamespace(
        id=uuid.uuid4(),
        trace_id="job-trace-1",
        batch_id=batch_id,
        paper_id=paper_id,
        job_type=ImportJobType.initial_import,
        source_url="https://zujuan.xkw.com/11p12345.html",
        status=status,
        current_stage=stage,
        retry_count=0,
        cancel_requested=False,
        finished_at=datetime.now(timezone.utc),
        celery_task_id="celery-old",
        error_code="ZJW_QUESTION_FAILED" if status is ImportJobStatus.failed else None,
        error_detail={"message": "boom"} if status is ImportJobStatus.failed else None,
        stage_inputs=stage_inputs if stage_inputs is not None else _stage_inputs(),
        stage_states={"extracting_questions": {"status": "failed", "questions": {}}},
        stage_outputs={},
        parent_job_id=None,
    )


class _RetryItemDb:
    def __init__(self, *, batch, item, paper, previous):
        self.batch = batch
        self.item = item
        self.paper = paper
        self.previous = previous
        self.scalar_calls = 0
        self.added = []
        self.committed = False

    async def scalar(self, _stmt):
        self.scalar_calls += 1
        if self.scalar_calls == 1:
            return self.batch.id
        if self.scalar_calls == 2:
            return self.batch
        if self.scalar_calls == 3:
            return self.item
        return self.previous

    async def get(self, _model, _pk, **_kwargs):
        return self.paper

    async def run_sync(self, callback):
        return callback(SimpleNamespace())

    def add(self, obj):
        self.added.append(obj)

    async def flush(self):
        return None

    async def commit(self):
        self.committed = True

    async def refresh(self, _obj):
        return None


@pytest.mark.asyncio
@pytest.mark.parametrize("config_changed", [False, True])
async def test_retry_batch_item_keeps_job_inplace_unless_config_changed(monkeypatch, config_changed):
    creator_id = uuid.uuid4()
    identity = Identity(user_id=creator_id, role=UserRole.user)
    paper_id = uuid.uuid4()
    batch = _batch(creator_id=creator_id)
    prev_inputs = _stage_inputs(extract_model="vision-old" if config_changed else "vision-v1")
    previous = _job(batch_id=batch.id, paper_id=paper_id, stage_inputs=prev_inputs)
    item = _item(batch_id=batch.id, paper_id=paper_id, job_id=previous.id)
    paper = SimpleNamespace(id=paper_id, subject="math", created_by_job_id=previous.id, current_result_job_id=None)

    async def no_refresh(_db, inputs, **_kwargs):
        return dict(inputs), []

    monkeypatch.setattr(batch_execution, "restore_import_trace", lambda _sync, rec: rec.trace_id)
    monkeypatch.setattr(batch_execution, "_batch_execution_error", lambda _p: None)
    monkeypatch.setattr(batch_execution, "zjw_paper_blocks_admission", lambda _sync, _pid, **_kw: False)
    monkeypatch.setattr(batch_execution, "refresh_chat_model_snapshots", no_refresh)
    monkeypatch.setattr(batch_execution, "require_zjw_solution_locator", lambda _inputs: None)
    monkeypatch.setattr(
        batch_execution,
        "build_zjw_stage_inputs",
        lambda payload, **_kwargs: _stage_inputs(extract_model=payload["extract_binding"]["model_name"]),
    )

    async def fake_audit_event(*_args, **_kwargs):
        return None

    monkeypatch.setattr(batch_execution, "append_audit_event", fake_audit_event)

    skip_preflight(monkeypatch)

    db = _RetryItemDb(batch=batch, item=item, paper=paper, previous=previous)
    retried = await batch_execution.retry_batch_item(
        db,
        item_id=item.id,
        identity=identity,
        expected_job_id=previous.id,
    )

    assert db.committed is True
    assert retried.status == ImportBatchItemStatus.queued
    if config_changed:
        assert retried.job_id is None
    else:
        assert retried.job_id == previous.id


class _ScalarResult:
    def __init__(self, items):
        self._items = list(items)

    def __iter__(self):
        return iter(self._items)

    def all(self):
        return list(self._items)


class _FakeAdvanceSession:
    def __init__(self, *, batch, item, paper, existing_job=None):
        self.batch = batch
        self.item = item
        self.paper = paper
        self.existing_job = existing_job
        self.added = []
        self.committed = False
        self.rolled_back = False
        self.scalar_calls = 0

    def get(self, model, pk, **_kwargs):
        if model is batch_execution.ImportBatch and pk == self.batch.id:
            return self.batch
        if model is Paper and pk == self.paper.id:
            return self.paper
        return None

    def scalar(self, _stmt):
        self.scalar_calls += 1
        # 1: 是否有 running 条目 -> None
        if self.scalar_calls == 1:
            return None
        # 2: queued 条目 -> self.item
        if self.scalar_calls == 2:
            return self.item
        # 3: 若 item.job_id 非空，锁定既有 ImportJob
        if self.scalar_calls == 3 and self.existing_job is not None:
            return self.existing_job
        return None

    def add(self, obj):
        if getattr(obj, "id", None) is None:
            obj.id = uuid.uuid4()
        self.added.append(obj)

    def flush(self):
        return None

    def execute(self, _stmt):
        return SimpleNamespace(rowcount=1)

    def commit(self):
        self.committed = True

    def rollback(self):
        self.rolled_back = True


@pytest.mark.parametrize("reuse_existing", [True, False])
def test_advance_locked_batch_reuses_job_or_prunes_old_on_create(monkeypatch, reuse_existing):
    creator_id = uuid.uuid4()
    paper_id = uuid.uuid4()
    batch = _batch(creator_id=creator_id)
    batch.execution_status = ImportBatchExecutionStatus.running
    paper = SimpleNamespace(id=paper_id, subject="math", created_by_job_id=None, current_result_job_id=None)
    existing_job = _job(batch_id=batch.id, paper_id=paper_id) if reuse_existing else None
    item = _item(
        batch_id=batch.id,
        paper_id=paper_id,
        job_id=existing_job.id if existing_job is not None else None,
    )
    item.status = ImportBatchItemStatus.queued

    session = _FakeAdvanceSession(batch=batch, item=item, paper=paper, existing_job=existing_job)

    monkeypatch.setattr(batch_execution, "zjw_paper_blocks_admission", lambda *_a, **_kw: False)
    monkeypatch.setattr("app.services.settings.binding_references.lock_snapshot_scopes", lambda *_a, **_kw: None)
    monkeypatch.setattr(batch_execution, "_batch_execution_error", lambda _p: None)
    monkeypatch.setattr(batch_execution, "build_zjw_stage_inputs", lambda *_a, **_kw: _stage_inputs())
    monkeypatch.setattr(batch_execution, "get_zjw_import_max_concurrency", lambda _db: 3)
    monkeypatch.setattr(batch_execution, "admit_zjw_import", lambda *_a, **_kw: True)
    monkeypatch.setattr(batch_execution, "require_zjw_solution_locator", lambda _inputs: None)
    monkeypatch.setattr(batch_execution, "ensure_entity_trace", lambda *_a, **_kw: None)

    prune_calls = []

    def fake_prune(db, *, paper_id, keep_job_id, supersede_batch_items=True, delete_empty_batches=True, skip_locked_jobs=False):
        prune_calls.append({
            "db": db,
            "paper_id": paper_id,
            "keep_job_id": keep_job_id,
            "supersede_batch_items": supersede_batch_items,
            "delete_empty_batches": delete_empty_batches,
            "skip_locked_jobs": skip_locked_jobs,
        })
        return deletion.DeletionSummary()

    monkeypatch.setattr(deletion, "prune_superseded_failed_jobs_sync", fake_prune)

    returned_job_id = batch_execution._advance_locked_batch(session, batch.id, batch)

    assert session.committed is True
    assert session.rolled_back is False
    if reuse_existing:
        assert returned_job_id == existing_job.id
        assert existing_job.retry_count == 1
        assert existing_job.status == ImportJobStatus.queued
        assert existing_job.error_code is None
        assert existing_job.error_detail is None
        assert existing_job.finished_at is None
        assert existing_job.celery_task_id is None
    else:
        assert returned_job_id is not None
        assert any(isinstance(obj, ImportJob) and obj.id == returned_job_id for obj in session.added)

    assert prune_calls == [
        {
            "db": session,
            "paper_id": paper.id,
            "keep_job_id": returned_job_id,
            "supersede_batch_items": False,
            "delete_empty_batches": False,
            "skip_locked_jobs": True,
        }
    ]


class _PruneFakeDb:
    def __init__(self, *, paper, jobs, active_item_job_ids=(), artifacts_by_job=None):
        self.paper = paper
        self.jobs = list(jobs)
        self.active_item_job_ids = set(active_item_job_ids)
        self.artifacts_by_job = artifacts_by_job or {}
        self.deleted = []
        self.added = []
        self.get_batch_calls = 0

    def scalar(self, stmt):
        text = str(stmt)
        if "FROM papers" in text:
            return self.paper
        if "FROM import_batch_items" in text:
            # 保护仍被某个活动条目指向的任务
            for job_id in self.active_item_job_ids:
                if str(job_id) in str(stmt.compile().params.values()):
                    return uuid.uuid4()
            return None
        if "FROM question_candidates" in text:
            return 0
        return None

    def scalars(self, stmt):
        text = str(stmt)
        if "FROM import_jobs" in text:
            return _ScalarResult(self.jobs)
        if "FROM processing_artifacts" in text:
            params = list(stmt.compile().params.values())
            for job_id in params:
                if job_id in self.artifacts_by_job:
                    return _ScalarResult(self.artifacts_by_job[job_id])
            return _ScalarResult([])
        return _ScalarResult([])

    def execute(self, _stmt):
        return SimpleNamespace(rowcount=0)

    def flush(self):
        return None

    def delete(self, obj):
        self.deleted.append(obj)

    def get(self, _model, _pk, **_kwargs):
        self.get_batch_calls += 1
        return None

    def add(self, obj):
        self.added.append(obj)


def test_prune_superseded_failed_jobs_safe_mode_deletes_unreferenced_only(monkeypatch):
    paper_id = uuid.uuid4()
    batch_id = uuid.uuid4()
    keep_job = _job(batch_id=batch_id, paper_id=paper_id, status=ImportJobStatus.queued)
    orphan_failed = _job(batch_id=batch_id, paper_id=paper_id, status=ImportJobStatus.failed)
    referenced_failed = _job(batch_id=batch_id, paper_id=paper_id, status=ImportJobStatus.failed)

    paper = SimpleNamespace(
        id=paper_id,
        current_result_job_id=None,
        created_by_job_id=orphan_failed.id,
        source_provider="zjw",
        source_url="https://zujuan.xkw.com/11p12345.html",
    )
    fake_artifact = SimpleNamespace(id=uuid.uuid4(), import_job_id=orphan_failed.id, file_id=uuid.uuid4())
    db = _PruneFakeDb(
        paper=paper,
        jobs=[keep_job, orphan_failed, referenced_failed],
        active_item_job_ids={referenced_failed.id},
        artifacts_by_job={orphan_failed.id: [fake_artifact]},
    )

    monkeypatch.setattr(deletion, "_supersede_failed_batch_items_sync", lambda *_a, **_kw: pytest.fail("should not supersede batch items"))
    monkeypatch.setattr(deletion, "_delete_file_if_unreferenced_sync", lambda _db, _fid: 1)

    summary = deletion.prune_superseded_failed_jobs_sync(
        db,
        paper_id=paper_id,
        keep_job_id=keep_job.id,
        supersede_batch_items=False,
        delete_empty_batches=False,
        skip_locked_jobs=True,
    )

    assert summary.deleted_jobs == 1
    assert summary.deleted_artifacts == 1
    assert summary.deleted_files == 1
    assert db.deleted == [orphan_failed]
    assert paper.created_by_job_id == keep_job.id
    assert db.get_batch_calls == 0
    assert len(db.added) == 1
    assert db.added[0].evidence["cleaned_job_ids"] == [str(orphan_failed.id)]
