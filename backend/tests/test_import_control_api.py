"""模块职责：后端自动化测试（backend/tests/test_import_control_api.py）。"""

def test_import_job_routes_are_registered():
    """校验导入路由已注册列表与详情两个路径。"""
    from app.api.imports import router

    paths = {route.path for route in router.routes}

    assert "/imports" in paths
    assert "/imports/{job_id}" in paths


async def test_import_list_and_detail_project_safe_job_fields(clean_business_tables, client, db_session):
    """校验导入列表与详情只返回安全字段，不泄露密钥。"""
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


async def test_cancel_and_retry_enforce_ownership_audit_and_job_id_dispatch(active_embedding_binding, client, db_session, monkeypatch):
    """校验取消与重试接口校验归属、写审计并按 job_id 派发。"""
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


async def test_admin_reprocess_validates_real_artifacts_and_dispatches_after_commit(clean_business_tables, client, db_session, monkeypatch):
    """校验管理员重处理会校验真实产物并在提交后派发。"""
    import hashlib
    import uuid
    from sqlalchemy import select, update
    from app.models import AuditEvent, File, ImportBatch, ImportBatchDiscoveryStatus, ImportJob, ImportJobStage, ImportJobStatus, ImportJobType, Paper, ProcessingArtifact

    digest = hashlib.sha256(b"asset").hexdigest()
    batch = ImportBatch(created_by=uuid.uuid4(), source="local_upload", input_payload={}, discovery_status=ImportBatchDiscoveryStatus.completed)
    paper = Paper(paper_title="重新处理", source_provider="local_upload")
    db_session.add_all([batch, paper])
    await db_session.flush()
    parent = ImportJob(batch_id=batch.id, paper_id=paper.id, job_type=ImportJobType.initial_import, status=ImportJobStatus.succeeded, current_stage=ImportJobStage.routing, stage_states={}, stage_inputs={}, stage_outputs={})
    db_session.add(parent)
    await db_session.flush()
    files = [File(storage_key=f"assets/{kind}", original_filename=f"{kind}.json", mime_type="application/octet-stream", size_bytes=5, sha256=digest, file_type="artifact") for kind in ("pdf", "markdown", "content", "raw")]
    db_session.add_all(files)
    await db_session.flush()
    db_session.add_all([
        ProcessingArtifact(import_job_id=parent.id, file_id=files[0].id, stage=ImportJobStage.preparing_pdf, artifact_type="standard_pdf", artifact_version="1", checksum=digest),
        ProcessingArtifact(import_job_id=parent.id, file_id=files[1].id, stage=ImportJobStage.mineru, artifact_type="mineru_markdown", artifact_version="v1", checksum=digest),
        ProcessingArtifact(import_job_id=parent.id, file_id=files[2].id, stage=ImportJobStage.mineru, artifact_type="mineru_content_list", artifact_version="v1", checksum=digest),
        ProcessingArtifact(import_job_id=parent.id, file_id=files[3].id, stage=ImportJobStage.mineru, artifact_type="mineru_raw_json", artifact_version="v1:raw", checksum=digest),
    ])
    await db_session.commit()
    parent_id = parent.id
    calls = []
    monkeypatch.setattr("app.api.imports.dispatch_import_job.delay", lambda job_id: calls.append(job_id))
    async def snapshot(_db, _inputs, _target, *, requested_pipeline=None, source_provider=None):
        return {"pipeline_version": "legacy_markdown", "embedding_binding_snapshot": {"embedding_version": "v-test"}}
    monkeypatch.setattr("app.services.imports.execution_config.current_config", snapshot)

    rejected = await client.post(f"/api/v1/imports/{parent_id}/reprocess", json={"mode": "reparse", "configuration_mode": "inherit"})
    assert rejected.status_code == 400 and "current" in rejected.text
    assert calls == []
    reparse = await client.post(f"/api/v1/imports/{parent_id}/reprocess", json={"mode": "reparse", "configuration_mode": "current"})
    await db_session.execute(update(ImportJob).where(ImportJob.id == reparse.json()["id"]).values(status=ImportJobStatus.failed))
    await db_session.commit()
    resplit = await client.post(f"/api/v1/imports/{parent_id}/reprocess", json={"mode": "resplit", "configuration_mode": "current", "source_job_id": str(parent_id)})
    invalid = await client.post(f"/api/v1/imports/{parent_id}/reprocess", json={"mode": "resplit", "configuration_mode": "current", "markdown_artifact_id": str(uuid.uuid4())})

    assert reparse.status_code == 202
    assert reparse.json()["stage"] == "mineru"
    assert resplit.status_code == 202
    assert resplit.json()["stage"] == "splitting"
    assert invalid.status_code == 422
    assert calls == [reparse.json()["id"], resplit.json()["id"]]
    events = (await db_session.scalars(select(AuditEvent).where(AuditEvent.action == "import.reprocess_created"))).all()
    assert {event.evidence["mode"] for event in events} == {"reparse", "resplit"}
    reparse_artifacts = (
        await db_session.scalars(
            select(ProcessingArtifact).where(
                ProcessingArtifact.import_job_id == uuid.UUID(reparse.json()["id"])
            )
        )
    ).all()
    resplit_artifacts = (
        await db_session.scalars(
            select(ProcessingArtifact).where(
                ProcessingArtifact.import_job_id == uuid.UUID(resplit.json()["id"])
            )
        )
    ).all()
    assert {(item.artifact_type, item.artifact_version) for item in reparse_artifacts} == {
        ("standard_pdf", "2")
    }
    assert {(item.artifact_type, item.artifact_version) for item in resplit_artifacts} == {
        ("mineru_markdown", "mineru-v2"),
        ("mineru_content_list", "mineru-v2"),
        ("mineru_raw_json", "mineru-v2:raw"),
    }
    resplit_job = await db_session.get(ImportJob, uuid.UUID(resplit.json()["id"]))
    assert resplit_job.stage_states["mineru"]["status"] == "succeeded"
    assert resplit_job.stage_states["mineru"]["artifact_version"] == "mineru-v2"


async def test_non_admin_cannot_control_admin_reprocess_job(clean_business_tables, client, db_session):
    """校验非管理员不能操作管理员重处理任务。"""
    import uuid

    from app.api.dependencies import Identity, UserRole, get_current_identity
    from app.main import app
    from app.models import (
        ImportBatch,
        ImportBatchDiscoveryStatus,
        ImportJob,
        ImportJobStage,
        ImportJobStatus,
        ImportJobType,
        Paper,
    )

    owner = uuid.uuid4()
    batch = ImportBatch(
        created_by=owner,
        source="local_upload",
        input_payload={},
        discovery_status=ImportBatchDiscoveryStatus.completed,
    )
    paper = Paper(paper_title="管理员重新处理", source_provider="local_upload")
    retry_paper = Paper(
        paper_title="管理员重新解析重试",
        source_provider="local_upload",
    )
    db_session.add_all([batch, paper, retry_paper])
    await db_session.flush()
    running = ImportJob(
        batch_id=batch.id,
        paper_id=retry_paper.id,
        job_type=ImportJobType.resplit,
        status=ImportJobStatus.running,
        current_stage=ImportJobStage.splitting,
        stage_inputs={},
        stage_states={},
        stage_outputs={},
    )
    failed = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.reparse,
        status=ImportJobStatus.failed,
        current_stage=ImportJobStage.mineru,
        stage_inputs={},
        stage_states={},
        stage_outputs={},
    )
    db_session.add_all([running, failed])
    await db_session.commit()
    running_id, failed_id = running.id, failed.id
    app.dependency_overrides[get_current_identity] = lambda: Identity(
        user_id=owner,
        role=UserRole.user,
    )

    cancel = await client.post(f"/api/v1/imports/{running_id}/cancel")
    retry = await client.post(f"/api/v1/imports/{failed_id}/retry")

    assert cancel.status_code == 403
    assert retry.status_code == 403
