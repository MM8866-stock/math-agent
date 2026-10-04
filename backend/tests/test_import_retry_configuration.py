"""模块职责：后端自动化测试（backend/tests/test_import_retry_configuration.py）。"""

from __future__ import annotations

from decimal import Decimal
import uuid

import pytest

from app.models import (
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    ModelBinding,
    ModelBindingStatus,
    ModelProvider,
    ModelProviderRevision,
    Paper,
)
from app.services.imports.embedding_snapshot import freeze_embedding_binding_snapshot
from tests.conftest import USER_ID


pytestmark = pytest.mark.asyncio


async def _failed_job(db, snapshot):
    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(paper_title="重试配置切换", source_provider="local_upload")
    db.add_all([batch, paper])
    await db.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.failed,
        current_stage=ImportJobStage.routing,
        progress=Decimal("0.72"),
        error_code="ROUTING_FAILED",
        error_detail={"message": "failed"},
        stage_inputs={
            "embedding_binding_snapshot": snapshot,
            "review_policy_snapshot": {"version": 1},
            "source_file_id": str(uuid.uuid4()),
        },
        stage_states={
            "preparing_pdf": {"status": "succeeded"},
            "mineru": {"status": "succeeded", "artifact_version": "1"},
            "splitting": {"status": "succeeded"},
            "embedding": {"status": "succeeded", "binding_snapshot": snapshot},
            "deduplicating": {"status": "succeeded"},
            "routing": {"status": "failed", "attempt_token": "old-attempt"},
        },
        stage_outputs={
            "mineru": {"artifact_version": "1"},
            "splitting": {"candidate_count": 2},
            "embedding": {"embedding_version": snapshot["embedding_version"]},
            "deduplicating": {"completed": True},
            "routing": {"candidate_count": 2},
        },
    )
    db.add(job)
    await db.commit()
    return job


@pytest.mark.parametrize("change", ["provider", "binding"])
async def test_retry_adopts_current_configuration_and_rewinds_only_vector_stages(
    active_embedding_binding, db_session, client, monkeypatch, change
):
    """校验重试采用当前配置，只回退向量相关阶段。"""
    original_snapshot = await freeze_embedding_binding_snapshot(db_session)
    job = await _failed_job(db_session, original_snapshot)
    original_inputs = dict(job.stage_inputs)
    binding = await db_session.get(ModelBinding, active_embedding_binding)
    provider = await db_session.get(ModelProvider, binding.provider_id)
    if change == "provider":
        provider.api_base_url = "https://replacement.example/v1"
        provider.api_key_ciphertext = b"replacement-ciphertext"
        await db_session.flush()
        db_session.add(ModelProviderRevision(
            provider_id=provider.id,
            provider_version=provider.version,
            provider_type=provider.provider_type,
            api_base_url=provider.api_base_url,
            api_key_ciphertext=provider.api_key_ciphertext,
            api_key_mask=provider.api_key_mask,
            created_by=USER_ID,
        ))
    else:
        binding.status = ModelBindingStatus.retired
        await db_session.flush()
        db_session.add(ModelBinding(
            purpose="question_embedding",
            provider_id=provider.id,
            model_name="BAAI/bge-m3",
            parameters={**binding.parameters, "batch_size": 4},
            config_version=2,
            status=ModelBindingStatus.active,
            created_by=USER_ID,
            updated_by=USER_ID,
        ))
    await db_session.commit()
    calls = []
    monkeypatch.setattr("app.api.imports.dispatch_import_job.delay", calls.append)

    response = await client.post(f"/api/v1/imports/{job.id}/retry")

    assert response.status_code == 202
    await db_session.refresh(job)
    current_snapshot = job.stage_inputs["embedding_binding_snapshot"]
    assert current_snapshot != original_snapshot
    assert job.current_stage == ImportJobStage.embedding
    assert job.status == ImportJobStatus.queued
    assert job.retry_count == 1
    assert job.progress == Decimal("0.5")
    assert job.error_code is None and job.error_detail is None
    assert set(job.stage_states) == {"preparing_pdf", "mineru", "splitting"}
    assert set(job.stage_outputs) == {"mineru", "splitting"}
    assert job.stage_inputs["source_file_id"] == original_inputs["source_file_id"]
    assert job.stage_inputs["review_policy_snapshot"] == {"version": 1}
    assert all("key" not in key and "url" not in key for key in current_snapshot)
    assert calls == [str(job.id)]
    if change == "provider":
        assert current_snapshot["binding_id"] == original_snapshot["binding_id"]
        assert current_snapshot["provider_revision_id"] != original_snapshot["provider_revision_id"]
    else:
        assert current_snapshot["binding_id"] != original_snapshot["binding_id"]
        assert current_snapshot["model_name"] == "BAAI/bge-m3"


async def test_retry_unchanged_configuration_keeps_vectors_but_rechecks_before_routing(
    active_embedding_binding, db_session, client, monkeypatch
):
    """校验配置未变时重试保留向量但在路由前复核。"""
    snapshot = await freeze_embedding_binding_snapshot(db_session)
    job = await _failed_job(db_session, snapshot)
    original_states = dict(job.stage_states)
    original_outputs = dict(job.stage_outputs)
    monkeypatch.setattr("app.api.imports.dispatch_import_job.delay", lambda _id: None)

    response = await client.post(f"/api/v1/imports/{job.id}/retry")

    assert response.status_code == 202
    await db_session.refresh(job)
    assert job.current_stage == ImportJobStage.embedding
    assert job.stage_states == original_states
    assert job.stage_outputs == original_outputs
    assert job.stage_inputs["embedding_binding_snapshot"] == snapshot


@pytest.mark.parametrize("unavailable", ["missing_binding", "disabled_provider", "quarantined"])
async def test_retry_does_not_fall_back_when_current_configuration_is_unavailable(
    active_embedding_binding, db_session, client, monkeypatch, unavailable
):
    """校验当前配置不可用时重试不回退到旧配置。"""
    snapshot = await freeze_embedding_binding_snapshot(db_session)
    job = await _failed_job(db_session, snapshot)
    binding = await db_session.get(ModelBinding, active_embedding_binding)
    if unavailable == "missing_binding":
        binding.status = ModelBindingStatus.retired
    elif unavailable == "disabled_provider":
        provider = await db_session.get(ModelProvider, binding.provider_id)
        provider.is_enabled = False
    else:
        binding.embedding_namespace_state = "quarantined"
    await db_session.commit()
    calls = []
    monkeypatch.setattr("app.api.imports.dispatch_import_job.delay", calls.append)

    response = await client.post(f"/api/v1/imports/{job.id}/retry")

    assert response.status_code == (503 if unavailable == "quarantined" else 422)
    await db_session.refresh(job)
    assert job.status == ImportJobStatus.failed
    assert job.retry_count == 0
    assert job.stage_inputs["embedding_binding_snapshot"] == snapshot
    assert calls == []


async def test_retry_after_routing_committed_only_finishes_publication(
    active_embedding_binding, db_session, client, monkeypatch
):
    """校验路由已提交后的重试只完成发布。"""
    snapshot = await freeze_embedding_binding_snapshot(db_session)
    job = await _failed_job(db_session, snapshot)
    job.stage_states = {**job.stage_states, "routing": {"status": "succeeded"}}
    await db_session.commit()
    monkeypatch.setattr("app.api.imports.dispatch_import_job.delay", lambda _id: None)
    monkeypatch.setattr(
        "app.services.imports.control.freeze_embedding_binding_snapshot",
        lambda _db: pytest.fail("completed routing must not be repeated"),
    )

    response = await client.post(f"/api/v1/imports/{job.id}/retry")

    assert response.status_code == 202
    await db_session.refresh(job)
    assert job.current_stage == ImportJobStage.routing
    assert job.stage_states["routing"]["status"] == "succeeded"
    assert job.stage_inputs["embedding_binding_snapshot"] == snapshot
