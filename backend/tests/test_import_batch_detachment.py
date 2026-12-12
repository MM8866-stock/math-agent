"""取消批次只清理采集记录；解绑不能篡改未发布材料的归属。"""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.api.dependencies import Identity, UserRole, get_current_identity
from app.main import app
from app.models import (
    CandidateStatus,
    ImportBatch,
    ImportBatchDiscoveryStatus,
    ImportBatchExecutionStatus,
    ImportBatchItem,
    ImportBatchItemStatus,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    Paper,
    QuestionCandidate,
    QuestionType,
)
from app.services.imports.control import _assert_control_permission
from app.services.imports.region_review import _assert_job_actor
from app.services.questions.source_review import assert_mineru_actor
from app.services.settings.binding_references import _check_owner_actor
from app.utils.errors import BusinessError, ErrorCode

OWNER = Identity(uuid.uuid4(), UserRole.user)
ADMIN = Identity(uuid.uuid4(), UserRole.admin)
OTHER = Identity(uuid.uuid4(), UserRole.user)
ROOT = "/api/v1/imports"


async def _seed(db, *, status=ImportJobStatus.succeeded, kind=ImportJobType.initial_import):
    batch = ImportBatch(
        created_by=OWNER.user_id, source="zjw", input_payload={},
        discovery_status=ImportBatchDiscoveryStatus.completed,
        execution_status=ImportBatchExecutionStatus.cancelled,
    )
    paper = Paper(paper_title="权限测试", source_provider="zjw")
    db.add_all([batch, paper])
    await db.flush()
    job = ImportJob(
        batch_id=batch.id, paper_id=paper.id, job_type=kind, status=status,
        stage_inputs={"pipeline_version": "zjw-question-llm-v1"},
        stage_states={"extracting_questions": {"status": "succeeded"},
                      "question_review": {"status": "pending"}},
        stage_outputs={},
    )
    db.add(job)
    await db.flush()
    db.add(QuestionCandidate(
        import_job_id=job.id, source_order=1, question_type=QuestionType.fill_blank,
        stem_text="测试专用未发布题干", content_fingerprint="b" * 64,
        split_evidence={"pipeline_version": "zjw-question-llm-v1"},
        status=CandidateStatus.review_required,
    ))
    db.add(ImportBatchItem(
        batch_id=batch.id, source_order=1, source_url="https://example.invalid/1",
        paper_id=paper.id, job_id=job.id, status=ImportBatchItemStatus.awaiting_review,
    ))
    await db.commit()
    return batch.id, job.id


async def _assert_visibility(client, db, job_id, actor, allowed, batch_id):
    app.dependency_overrides[get_current_identity] = lambda: actor
    detail = await client.get(f"{ROOT}/{job_id}")
    assert detail.status_code == (200 if allowed else 403)
    if allowed:
        assert detail.json()["batch_id"] == (str(batch_id) if batch_id else None)
        assert "detached_batch_creator_id" not in detail.json()
    else:
        assert "stage_states" not in detail.text
    listed = await client.get(ROOT)
    assert listed.status_code == 200
    assert listed.json()["total"] == int(allowed)
    assert listed.json()["summary"]["review_pending_count"] == int(allowed)
    assert [row["id"] for row in listed.json()["items"]] == ([str(job_id)] if allowed else [])
    job = await db.get(ImportJob, job_id, populate_existing=True)
    reviews = await client.get(f"/api/v1/reviews/papers/{job.paper_id}/candidates")
    assert reviews.status_code == 200
    assert reviews.json()["total"] == int(allowed)
    if allowed:
        assert reviews.json()["items"][0]["stem_text"] == "测试专用未发布题干"
    else:
        assert reviews.json()["paper"] is None and reviews.json()["items"] == []
    reference = SimpleNamespace(owner_type="import_job", owner_id=job_id)
    for guard in (
        lambda sync: assert_mineru_actor(sync, job, actor),
        lambda sync: _assert_job_actor(sync, job, actor),
        lambda sync: _check_owner_actor(sync, reference, actor),
    ):
        if allowed:
            await db.run_sync(guard)
        else:
            with pytest.raises(BusinessError) as denied:
                await db.run_sync(guard)
            assert denied.value.code is ErrorCode.PERMISSION_DENIED
    if allowed:
        await _assert_control_permission(db, job, actor)
    else:
        with pytest.raises(BusinessError) as denied:
            await _assert_control_permission(db, job, actor)
        assert denied.value.code is ErrorCode.PERMISSION_DENIED


@pytest.mark.parametrize("deleter", [OWNER, ADMIN], ids=["owner", "admin"])
async def test_delete_preserves_private_job_scope(clean_business_tables, db_session, client, deleter):
    batch_id, job_id = await _seed(db_session)
    actors = [(OWNER, True), (ADMIN, True), (OTHER, False)]
    for actor, allowed in actors:
        await _assert_visibility(client, db_session, job_id, actor, allowed, batch_id)
    url = f"{ROOT}/batches/{batch_id}"
    app.dependency_overrides[get_current_identity] = lambda: OTHER
    assert (await client.delete(url)).status_code == 403
    app.dependency_overrides[get_current_identity] = lambda: deleter
    response = await client.delete(url)
    assert response.status_code == 200
    assert response.json()["detached_jobs"] == 1
    assert response.json()["deleted_papers"] == 0
    assert (await client.get(url)).status_code == 404
    assert (await client.delete(url)).status_code == 404
    for actor, allowed in actors + [(Identity(ADMIN.user_id, UserRole.user), False)]:
        await _assert_visibility(client, db_session, job_id, actor, allowed, None)


@pytest.mark.parametrize("status", [
    ImportJobStatus.running, ImportJobStatus.queued, ImportJobStatus.awaiting_region_review,
])
async def test_cancelled_batch_waits_for_active_jobs(clean_business_tables, db_session, client, status):
    batch_id, job_id = await _seed(db_session, status=status)
    app.dependency_overrides[get_current_identity] = lambda: OWNER
    response = await client.delete(f"{ROOT}/batches/{batch_id}")
    assert response.status_code == 409
    assert response.json()["error"]["details"] == {"reason": "batch_has_active_jobs", "job_count": 1}
    assert (await db_session.get(ImportJob, job_id, populate_existing=True)).batch_id == batch_id
    assert (await client.get(f"{ROOT}/batches/{batch_id}")).status_code == 200


async def test_detached_job_without_provenance_fails_closed(clean_business_tables, db_session, client):
    _, job_id = await _seed(db_session)
    job = await db_session.get(ImportJob, job_id)
    job.batch_id = None
    job.stage_inputs = {**job.stage_inputs, "detached_batch_creator_id": str(OTHER.user_id)}
    await db_session.commit()
    for actor, allowed in ((OWNER, False), (OTHER, False), (ADMIN, True)):
        await _assert_visibility(client, db_session, job_id, actor, allowed, None)


async def test_detached_reprocessing_is_still_admin_only(clean_business_tables, db_session, client):
    batch_id, job_id = await _seed(db_session, kind=ImportJobType.reparse)
    response = await client.delete(f"{ROOT}/batches/{batch_id}")
    assert response.status_code == 200
    for actor, allowed in ((OWNER, False), (OTHER, False), (ADMIN, True)):
        await _assert_visibility(client, db_session, job_id, actor, allowed, None)


async def test_detached_failed_item_cannot_restart_cancelled_import(
    clean_business_tables, db_session, client, monkeypatch,
):
    batch_id, job_id = await _seed(db_session, status=ImportJobStatus.failed)
    monkeypatch.setattr("app.api.imports._dispatch_job", lambda *_: pytest.fail("unexpected dispatch"))
    assert (await client.delete(f"{ROOT}/batches/{batch_id}")).status_code == 200
    for actor, expected in ((OWNER, 422), (OTHER, 403), (ADMIN, 422)):
        app.dependency_overrides[get_current_identity] = lambda: actor
        response = await client.post(f"{ROOT}/{job_id}/retry")
        assert response.status_code == expected
    assert (await db_session.get(ImportJob, job_id, populate_existing=True)).status == ImportJobStatus.failed


async def test_busy_job_keeps_batch_until_writer_finishes(clean_business_tables, db_session, client):
    from tests.conftest import TestSessionLocal

    batch_id, job_id = await _seed(db_session)
    url = f"{ROOT}/batches/{batch_id}"
    async with TestSessionLocal() as writer:
        await writer.scalar(select(ImportJob).where(ImportJob.id == job_id).with_for_update())
        assert (await client.delete(url)).status_code == 409
        assert (await client.get(url)).status_code == 200
    assert (await client.delete(url)).status_code == 200


async def test_current_result_stays_shared_without_releasing_private_sources(
    clean_business_tables, db_session, client,
):
    batch_id, job_id = await _seed(db_session)
    job = await db_session.get(ImportJob, job_id)
    paper = await db_session.get(Paper, job.paper_id)
    paper.current_result_job_id = job_id
    job.stage_states = {"question_review": {"status": "succeeded"}}
    await db_session.commit()
    for detached in (False, True):
        if detached:
            app.dependency_overrides[get_current_identity] = lambda: OWNER
            assert (await client.delete(f"{ROOT}/batches/{batch_id}")).status_code == 200
        app.dependency_overrides[get_current_identity] = lambda: OTHER
        assert (await client.get(f"{ROOT}/{job_id}")).status_code == 200
        assert (await client.get(ROOT)).json()["summary"]["completed_count"] == 1
        job = await db_session.get(ImportJob, job_id, populate_existing=True)
        with pytest.raises(BusinessError) as denied:
            await db_session.run_sync(lambda sync: assert_mineru_actor(sync, job, OTHER))
        assert denied.value.code is ErrorCode.PERMISSION_DENIED
