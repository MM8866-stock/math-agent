def test_import_job_routes_are_registered():
    from app.api.imports import router

    paths = {route.path for route in router.routes}

    assert "/imports" in paths
    assert "/imports/{job_id}" in paths


async def test_import_list_and_detail_project_safe_job_fields(client, db_session):
    import uuid
    from app.models import ImportBatch, ImportBatchDiscoveryStatus, ImportJob, ImportJobStatus, ImportJobType, Paper

    batch = ImportBatch(created_by=uuid.uuid4(), source="local_upload", input_payload={"token": "secret"}, discovery_status=ImportBatchDiscoveryStatus.completed)
    paper = Paper(paper_title="2026 数学", source_provider="local_upload")
    db_session.add_all([batch, paper])
    await db_session.flush()
    job = ImportJob(batch_id=batch.id, paper_id=paper.id, job_type=ImportJobType.initial_import, status=ImportJobStatus.failed, stage_inputs={"storage_key": "private/path", "api_key": "secret"}, stage_states={}, stage_outputs={})
    db_session.add(job)
    await db_session.commit()

    listing = await client.get("/api/v1/imports", params={"status": "failed", "source": "local_upload", "title": "数学"})
    detail = await client.get(f"/api/v1/imports/{job.id}")
    missing = await client.get(f"/api/v1/imports/{uuid.uuid4()}")

    assert listing.status_code == 200
    assert listing.json()["total"] == 1
    assert listing.json()["items"][0]["paper_title"] == "2026 数学"
    assert "stage_inputs" not in detail.json()
    assert "secret" not in detail.text
    assert missing.status_code == 404


async def test_cancel_and_retry_enforce_ownership_audit_and_job_id_dispatch(client, db_session, monkeypatch):
    import uuid
    from sqlalchemy import select
    from app.api.dependencies import Identity, UserRole, get_current_identity
    from app.main import app
    from app.models import AuditEvent, ImportBatch, ImportBatchDiscoveryStatus, ImportJob, ImportJobStage, ImportJobStatus, ImportJobType, Paper

    owner = uuid.uuid4()
    batch = ImportBatch(created_by=owner, source="local_upload", input_payload={}, discovery_status=ImportBatchDiscoveryStatus.completed)
    paper = Paper(paper_title="控制测试", source_provider="local_upload")
    retry_paper = Paper(paper_title="重试测试", source_provider="local_upload")
    db_session.add_all([batch, paper, retry_paper])
    await db_session.flush()
    running = ImportJob(batch_id=batch.id, paper_id=paper.id, job_type=ImportJobType.initial_import, status=ImportJobStatus.running, current_stage=ImportJobStage.mineru, stage_states={}, stage_inputs={}, stage_outputs={})
    failed = ImportJob(batch_id=batch.id, paper_id=retry_paper.id, job_type=ImportJobType.initial_import, status=ImportJobStatus.failed, current_stage=ImportJobStage.embedding, retry_count=2, stage_states={"preparing_pdf": {"status": "succeeded"}}, stage_inputs={}, stage_outputs={})
    db_session.add_all([running, failed])
    await db_session.commit()
    running_id, failed_id = running.id, failed.id

    app.dependency_overrides[get_current_identity] = lambda: Identity(user_id=owner, role=UserRole.user)
    denied = await client.post(f"/api/v1/imports/{running_id}/cancel")
    app.dependency_overrides[get_current_identity] = lambda: Identity(user_id=uuid.uuid4(), role=UserRole.user)
    forbidden = await client.post(f"/api/v1/imports/{running_id}/cancel")
    app.dependency_overrides[get_current_identity] = lambda: Identity(user_id=owner, role=UserRole.user)
    calls = []
    monkeypatch.setattr("app.api.imports.dispatch_import_job.delay", lambda job_id: calls.append(job_id))
    retried = await client.post(f"/api/v1/imports/{failed_id}/retry")

    assert denied.status_code == 200
    assert denied.json()["cancel_requested"] is True
    assert forbidden.status_code == 403
    assert retried.status_code == 202
    assert retried.json()["retry_count"] == 3
    assert retried.json()["stage"] == "embedding"
    assert calls == [str(failed_id)]
    actions = set((await db_session.scalars(select(AuditEvent.action))).all())
    assert {"import.cancel_requested", "import.retry_requested"} <= actions
