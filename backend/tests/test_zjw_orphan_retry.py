"""组卷网单卷失败后删除任务，清单仍应能显式重试。"""

import asyncio
import uuid

import pytest
import pytest_asyncio
from sqlalchemy import func, select

from app.api.dependencies import Identity, UserRole
from app.config import settings
from app.models import (
    AuditEvent,
    ImportBatch,
    ImportBatchExecutionStatus as Execution,
    ImportBatchItem,
    ImportBatchItemStatus as ItemStatus,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    Paper,
    PaperQuestion,
    Question,
    QuestionType,
)
from app.services.imports import batch_execution
from app.services.imports.batch_execution import retry_batch_item
from app.services.imports.execution_config import incomplete_reason
from app.services.imports.recognition import PIPELINE_ZJW_QUESTION, freeze_region_selection
from app.tasks.batch_tasks import advance_import_batch_task
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import TestSessionLocal
from tests.test_import_batch_execution import advance, finish, identity, skip_preflight, start
from tests.test_import_batch_execution import manifest as manifest

URL = "https://zujuan.xkw.com/11p901.html"
TITLE = "单卷清单回归"


@pytest_asyncio.fixture
async def deleted_entry(manifest, sync_session_factory, client, monkeypatch, no_outbound_model_calls):
    monkeypatch.setattr(settings, "MINERU_MODEL_VERSION", "vlm")
    monkeypatch.setattr(settings, "MINERU_TOKEN", "offline-test-token")
    skip_preflight(monkeypatch)
    # 试卷级失败默认不暂停批次；这些用例验证暂停后的清单重试。
    monkeypatch.setattr(batch_execution, "ITEM_FAILURE_STREAK_LIMIT", 1)
    async with TestSessionLocal() as session:
        config = await freeze_region_selection(
            session, None, version=PIPELINE_ZJW_QUESTION, source_edition="annotated", review_mode="automatic",
        )
        assert incomplete_reason(config) is None
    with sync_session_factory() as db:
        batch = db.get(ImportBatch, manifest)
        batch.input_payload = {
            **config, "urls": [URL], "subject": "math",
            "source_request_policy": {"min_seconds": 10, "max_seconds": 20},
        }
        entry, *others = db.scalars(select(ImportBatchItem).where(
            ImportBatchItem.batch_id == manifest
        ).order_by(ImportBatchItem.source_order))
        for other in others:
            db.delete(other)
        paper = db.get(Paper, entry.paper_id)
        for row in (entry, paper):
            row.source_url = row.canonical_url = URL
            row.source_external_id = "901"
            row.paper_title = TITLE
        db.commit()
        entry_id, old_paper = entry.id, paper.id
    await start(manifest)
    job_id = advance(sync_session_factory, manifest)
    assert finish(sync_session_factory, job_id, ImportJobStatus.failed) == (manifest, False)
    with sync_session_factory() as db:
        inputs = db.get(ImportJob, job_id).stage_inputs
    deleted = await client.delete(f"/api/v1/imports/{job_id}")
    assert deleted.status_code == 200, deleted.text
    assert deleted.json()["deleted_papers"] == 1
    with sync_session_factory() as db:
        entry = db.get(ImportBatchItem, entry_id)
        assert entry.status == ItemStatus.failed and entry.paper_id is entry.job_id is None
        assert db.get(ImportBatch, manifest).execution_status == Execution.paused
    return entry_id, old_paper, job_id, inputs


@pytest.mark.asyncio
async def test_retry_deleted_entry_rebuilds_single_job(
    deleted_entry, manifest, sync_session_factory, client, monkeypatch,
):
    entry_id, old_paper, old_job, inputs = deleted_entry
    dispatched = []
    monkeypatch.setattr(advance_import_batch_task, "delay", dispatched.append)
    endpoint = f"/api/v1/imports/batch-items/{entry_id}/retry"
    assert (await client.post(endpoint)).status_code == 409
    assert not dispatched
    response = await client.post(endpoint, params={"rebuild_missing": "true"})
    assert response.status_code == 202, response.text
    assert dispatched == [str(manifest)]
    assert (await client.post(endpoint, params={"rebuild_missing": "true"})).status_code == 422
    new_job = advance(sync_session_factory, manifest)
    assert new_job is not None and new_job != old_job
    assert advance(sync_session_factory, manifest) is None
    with sync_session_factory() as db:
        entry = db.get(ImportBatchItem, entry_id)
        assert entry.status == ItemStatus.running and entry.job_id == new_job
        assert entry.paper_id != old_paper
        paper = db.get(Paper, entry.paper_id)
        assert (paper.source_provider, paper.subject, paper.paper_title) == ("zjw", "math", TITLE)
        assert (paper.source_url, paper.canonical_url, paper.source_external_id) == (URL, URL, "901")
        assert paper.created_by_job_id == new_job
        job = db.scalars(select(ImportJob).where(ImportJob.batch_id == manifest)).one()
        assert job.paper_id == paper.id and job.stage_inputs == inputs
        assert db.scalar(select(AuditEvent.id).where(
            AuditEvent.entity_id == old_job, AuditEvent.action == "import.deleted"
        ))
        restored = db.scalars(select(AuditEvent).where(
            AuditEvent.entity_id == entry_id, AuditEvent.action == "import.batch_item_paper_restored"
        )).one()
        assert restored.paper_id == paper.id
        assert restored.evidence["previous_error_code"] == "RECOGNITION_REVIEW_FAILED"
        assert restored.evidence["created"] is True


async def _retry(entry_id, actor=identity):
    async with TestSessionLocal() as db:
        return await retry_batch_item(db, item_id=entry_id, identity=actor, rebuild_missing=True)


@pytest.mark.asyncio
async def test_stale_rebuild_cannot_replace_surviving_job(manifest, sync_session_factory, monkeypatch):
    from tests.test_zjw_solution_batches import _failed_manifest

    original, snapshot, retries, receipt = await _failed_manifest(manifest, sync_session_factory, monkeypatch)
    with sync_session_factory() as db:
        entry_id = db.scalar(select(ImportBatchItem.id).where(ImportBatchItem.job_id == original))
    with pytest.raises(BusinessError) as exc:
        await _retry(entry_id)
    assert exc.value.code == ErrorCode.IDEMPOTENCY_CONFLICT
    async with TestSessionLocal() as db:
        await retry_batch_item(db, item_id=entry_id, identity=identity)
    assert advance(sync_session_factory, manifest) == original
    with sync_session_factory() as db:
        job = db.get(ImportJob, original)
        assert job.stage_inputs == snapshot and job.stage_outputs == receipt
        assert job.retry_count == retries + 1


def _source_paper():
    return Paper(
        paper_title=TITLE, source_url=URL, canonical_url=URL,
        source_provider="zjw", source_external_id="901", subject="math",
    )


@pytest.mark.asyncio
async def test_already_orphaned_entry_reuses_empty_paper_once(deleted_entry, sync_session_factory, manifest):
    entry_id = deleted_entry[0]
    with sync_session_factory() as db:
        db.get(ImportBatchItem, entry_id).error_code = "BATCH_ITEM_ORPHANED"
        paper = _source_paper()
        db.add(paper)
        db.commit()

    results = await asyncio.gather(_retry(entry_id), _retry(entry_id), return_exceptions=True)
    assert sum(isinstance(result, ImportBatchItem) for result in results) == 1
    assert [result.code for result in results if isinstance(result, BusinessError)] == [ErrorCode.TASK_NOT_RETRYABLE]
    assert advance(sync_session_factory, manifest)
    with sync_session_factory() as db:
        assert db.scalars(select(ImportJob)).one().paper_id == paper.id
        restored = db.scalars(select(AuditEvent).where(
            AuditEvent.entity_id == entry_id, AuditEvent.action == "import.batch_item_paper_restored"
        )).one()
        assert restored.evidence["previous_error_code"] == "BATCH_ITEM_ORPHANED"
        assert restored.evidence["created"] is False


@pytest.mark.asyncio
@pytest.mark.parametrize("conflict", ["inflight", "succeeded", "published_without_job"])
async def test_recovery_rejects_other_import_or_published_paper(deleted_entry, sync_session_factory, conflict):
    entry_id = deleted_entry[0]
    with sync_session_factory() as db:
        paper = _source_paper()
        db.add(paper)
        db.flush()
        if conflict == "published_without_job":
            question = Question(question_type=QuestionType.subjective, stem_text="原题", content_fingerprint="a" * 64)
            db.add(question)
            db.flush()
            db.add(PaperQuestion(paper_id=paper.id, question_id=question.id, source_order=1))
        else:
            db.add(ImportJob(
                paper_id=paper.id, job_type=ImportJobType.initial_import,
                status=ImportJobStatus.running if conflict == "inflight" else ImportJobStatus.succeeded,
            ))
        db.commit()
    with pytest.raises(BusinessError) as exc:
        await _retry(entry_id)
    assert exc.value.code == ErrorCode.IDEMPOTENCY_CONFLICT
    with sync_session_factory() as db:
        assert db.get(ImportBatchItem, entry_id).paper_id is None
        assert db.scalars(select(Paper).where(Paper.source_external_id == "901")).one().id == paper.id


@pytest.mark.asyncio
@pytest.mark.parametrize("invalid", [
    "unsafe_url", "canonical", "external_id", "cancelled", "unauthorized", "snapshot", "missing_policy", "interval",
])
async def test_reject_invalid_recovery_without_side_effects(deleted_entry, manifest, sync_session_factory, invalid):
    entry_id = deleted_entry[0]
    actor = identity
    with sync_session_factory() as db:
        batch = db.get(ImportBatch, manifest)
        entry = db.get(ImportBatchItem, entry_id)
        if invalid == "unsafe_url":
            entry.source_url = entry.canonical_url = "https://127.0.0.1/11p901.html"
        elif invalid == "canonical":
            entry.canonical_url = "https://zujuan.xkw.com/11p902.html"
        elif invalid == "external_id":
            entry.source_external_id = "902"
        elif invalid == "cancelled":
            batch.execution_status = Execution.cancelled
        elif invalid == "unauthorized":
            actor = Identity(user_id=uuid.uuid4(), role=UserRole.user)
        elif invalid == "snapshot":
            batch.input_payload = {**batch.input_payload, "mineru_config": {}}
        elif invalid == "missing_policy":
            batch.input_payload = {**batch.input_payload, "review_policy_snapshot": {}}
        elif invalid == "interval":
            batch.input_payload = {
                **batch.input_payload, "source_request_policy": {"min_seconds": 20, "max_seconds": 10},
            }
        db.commit()
    with pytest.raises(BusinessError) as exc:
        await _retry(entry_id, actor)
    if invalid == "unauthorized":
        assert exc.value.code == ErrorCode.PERMISSION_DENIED
    with sync_session_factory() as db:
        assert db.get(ImportBatch, manifest).execution_status == batch.execution_status
        entry = db.get(ImportBatchItem, entry_id)
        assert entry.status == ItemStatus.failed and entry.job_id is entry.paper_id is None
        assert not db.scalar(select(func.count(Paper.id)).where(
            Paper.source_provider == "zjw", Paper.source_external_id.is_not(None)
        ))
        assert not db.scalar(select(ImportJob.id))
        assert not db.scalar(select(AuditEvent.id).where(AuditEvent.entity_id == entry_id))
