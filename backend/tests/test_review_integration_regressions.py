"""历史材料可读取、人工决定可保存，退役的模型配置不能再派发修复。"""
from copy import deepcopy
import hashlib
import uuid

import pytest

from app.config import settings
from app.models import File, ImportJobStage, ImportJobStatus, ProcessingArtifact
from app.services.imports import recognition_execution as execution
from app.services.imports.mineru_snapshot import canonical_hash
from app.services.imports.question_source_bundle_io import persist_bytes
from app.services.imports.recognition_review import NAMESPACE, SCHEMA
from app.services.questions import source_review
from app.utils.errors import BusinessError
from tests.test_paper_review_regeneration import reject, snapshot
from tests.test_question_source_bundle import _solid_png
from tests.test_review_api import _make_candidate, _make_import

PNG = _solid_png(12)
pytestmark = pytest.mark.usefixtures("clean_business_tables")


async def recognition_paper(db, monkeypatch, tmp_path, origin):
    """构造已归档的材料与候选，只调用现行存储层，验证真实所有者与摘要。"""
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    paper, job, row = await _make_candidate(db)
    job.stage_inputs = {
        "pipeline_version": "region-v1" if origin == "pdf" else "zjw-question-llm-v1",
        "source_edition": "student", "source_url": "https://example.invalid/paper",
        NAMESPACE: {"schema": SCHEMA, "bindings": {}},
    }
    digest = hashlib.sha256(PNG).hexdigest()
    artifact = await db.run_sync(lambda sync: persist_bytes(
        sync, job, PNG, suffix=".png", filename="part.png", mime="image/png",
        file_type="question_crop_preview", artifact_type="question_crop_preview",
        version=digest, metadata={}, max_bytes=1024 * 1024,
    ))
    ref = {"artifact_id": str(artifact.id), "sha256": digest}
    crop = {"preview_artifact_ids": [str(artifact.id)]}
    material = {
        "origin": origin, "source_edition": "student", "source_url": job.stage_inputs["source_url"],
        "question_key": "q0001", "question_no": "1", "source_order": 1,
        "region_revision": 3 if origin == "pdf" else None, "origin_crop": crop,
        "parts": [{"part_id": "p01", "role": "question", "page_no": 1, "rect": [0, 0, 100, 100],
                   "asset": ref, "image_sha256": digest}], "figure_assets": [],
        "answer_state": "source_absent", "solution_state": "source_absent",
    }
    material["bundle_hash"] = canonical_hash(material)
    job.status = ImportJobStatus.succeeded
    job.current_stage = ImportJobStage.routing
    job.stage_states = {"extracting_questions": {"status": "succeeded"}}
    job.stage_outputs = {
        "regions": {"revision": 3, "confirmed_revision": 3, "crops": {"q0001": crop}},
        "question_review": {"status": "pending"},
        NAMESPACE: {"questions": {"q0001": {
            "material": material, "model_snapshot_hash": canonical_hash(job.stage_inputs[NAMESPACE]),
        }}},
    }
    paper.current_result_job_id = job.id
    row.split_evidence = {
        "recognition_review": {"comparison_status": "incomplete", "recheck_status": "not_needed",
                               "unresolved_count": 0, "suggestion_source": "a",
                               "evidence_path": f"/api/v1/question-candidates/{row.id}/recognition-review"},
        "review_policy": "two-human-gates-v1", "pipeline_version": job.stage_inputs["pipeline_version"],
        "question_key": "q0001", "bundle_hash": material["bundle_hash"],
        "region_revision": material["region_revision"], "bound_region_revision": material["region_revision"],
        "materials": {"image_sha256": [digest]}, "problems": [], "figure_refs": [],
        "content_hash": source_review.content_hash_of(row),
    }
    await db.commit()
    return paper, job, row, material


@pytest.mark.parametrize("origin", ["pdf", "zjw"])
async def test_archived_result_can_be_read_without_resolving_a_model(db_session, monkeypatch, tmp_path, origin):
    _, job, _, material = await recognition_paper(db_session, monkeypatch, tmp_path, origin)
    stored = await db_session.run_sync(lambda db: execution.current_material(db, job, "q0001"))
    assert stored == material
    ref = stored["parts"][0]["asset"]
    assert await db_session.run_sync(lambda db: execution.read_asset(db, job, ref)) == PNG


@pytest.mark.asyncio
async def test_rejection_advice_carries_only_valid_current_decision(client, db_session, monkeypatch, tmp_path):
    paper, _job, row, _ = await recognition_paper(db_session, monkeypatch, tmp_path, 'pdf')
    await reject(client, db_session, row)
    version = row.version
    response = await client.patch(f'/api/v1/question-candidates/{row.id}/rejection',
        json={'version': version, 'reason': '新审核建议'})
    assert response.status_code == 200, response.text
    await db_session.refresh(row)
    assert row.version == version + 1
    assert row.split_evidence['human_approval']['result_version'] == row.version
    stale = await client.patch(f'/api/v1/question-candidates/{row.id}/rejection', json={'version': version, 'reason': '迟到'})
    assert stale.status_code == 409
    await db_session.refresh(paper)
    await db_session.refresh(row)
    response = await client.post(f'/api/v1/reviews/papers/{paper.id}/approve', json={
        'items': [], 'rejected_items': [snapshot(row)]})
    assert response.status_code >= 400
    assert '退役' in response.text


@pytest.mark.asyncio
@pytest.mark.parametrize('invalid', ['stale-version', 'actor', 'decision', 'content', 'bundle', 'edited-content'])
async def test_rejection_advice_does_not_launder_invalid_approval(client, db_session, monkeypatch, tmp_path, invalid):
    paper, _job, row, _ = await recognition_paper(db_session, monkeypatch, tmp_path, 'pdf')
    await reject(client, db_session, row)
    evidence = deepcopy(row.split_evidence)
    if invalid == 'edited-content':
        row.stem_text = '内容被改动'
        evidence['content_hash'] = source_review.content_hash_of(row)
    else:
        field, value = {'stale-version': ('result_version', 1), 'actor': ('actor_user_id', str(uuid.uuid4())),
            'decision': ('decision', 'approve'), 'content': ('content_hash', 'a' * 64), 'bundle': ('bundle_hash', 'a' * 64)}[invalid]
        evidence['human_approval'][field] = value
    row.split_evidence = evidence
    await db_session.commit()
    approval = deepcopy(row.split_evidence['human_approval'])
    response = await client.patch(f'/api/v1/question-candidates/{row.id}/rejection',
        json={'version': row.version, 'reason': '保存不应修复无效审核'})
    assert response.status_code == 200, response.text
    await db_session.refresh(row)
    assert row.split_evidence['human_approval'] == approval
    response = await client.post(f'/api/v1/reviews/papers/{paper.id}/approve', json={
        'items': [], 'rejected_items': [snapshot(row)]})
    assert 400 <= response.status_code < 500, response.text
    await db_session.refresh(row)
    assert 'regeneration' not in row.split_evidence



@pytest.mark.parametrize("invalid", ["part-bytes", "owner", "wrapper-hash", "frozen-model", "source-url", "regions"])
async def test_archived_result_rejects_changed_sources(db_session, monkeypatch, tmp_path, invalid):
    _, job, _, material = await recognition_paper(db_session, monkeypatch, tmp_path, "pdf")
    ref = material["parts"][0]["asset"]
    if invalid in {"part-bytes", "owner"}:
        artifact = await db_session.get(ProcessingArtifact, uuid.UUID(ref["artifact_id"]))
        if invalid == "owner":
            _, other_job = await _make_import(db_session)
            artifact.import_job_id = other_job.id
        else:
            file = await db_session.get(File, artifact.file_id)
            (tmp_path / file.storage_key).write_bytes(b"changed")
        await db_session.flush()
        with pytest.raises(BusinessError):
            await db_session.run_sync(lambda db: execution.read_asset(db, job, ref))
    else:
        inputs, outputs = deepcopy(job.stage_inputs), deepcopy(job.stage_outputs)
        if invalid == "wrapper-hash":
            outputs[NAMESPACE]["questions"]["q0001"]["material"]["bundle_hash"] = "a" * 64
        elif invalid == "frozen-model":
            inputs[NAMESPACE]["bindings"] = {"unknown": {}}
        elif invalid == "source-url":
            inputs["source_url"] += "/other"
        else:
            outputs["regions"]["revision"] += 1
        job.stage_inputs, job.stage_outputs = inputs, outputs
        with pytest.raises(ValueError):
            await db_session.run_sync(lambda db: execution.current_material(db, job, "q0001"))
