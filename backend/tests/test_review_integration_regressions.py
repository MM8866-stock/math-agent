"""本轮 review：真实冻结材料、拒绝建议版本与串行接纳回归。"""
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import uuid

import pytest
from sqlalchemy import select

from app.models import CandidateStatus, ImportJobStage, ImportJobStatus, QuestionCandidate, ProcessingArtifact, File
from app.services.imports import recognition_execution as execution
from app.services.imports.mineru_snapshot import canonical_hash
from app.services.imports.recognition_review import NAMESPACE, SCHEMA
from app.services.questions import regeneration, source_review
from app.clients.split_constants import INDEPENDENT_PURPOSE
from tests.conftest import USER_ID
from tests.test_review_api import _make_import
from tests.test_paper_review_regeneration import snapshot, reject
from tests.test_question_source_bundle import _solid_png

PNG = _solid_png(12)

pytestmark = pytest.mark.usefixtures('clean_business_tables')


async def recognition_paper(db, monkeypatch, tmp_path, origin, *, figures=False, pdf_keys=('q0001',), pdf_part_count=1):
    """走实际材料冻结/写盘/读回，不替换 current_material 或资产校验。"""
    from app.config import settings
    monkeypatch.setattr(settings, 'STORAGE_ROOT', tmp_path)
    paper, job = await _make_import(db)
    job.stage_inputs = {
        'pipeline_version': {'pdf': 'region-v1', 'mineru': 'mineru-region-v1', 'zjw': 'zjw-question-llm-v1'}[origin],
        'source_edition': 'student', 'source_url': 'https://zujuan.xkw.com/gzsx/shijuan/11p1.html',
        NAMESPACE: {'schema': SCHEMA, 'bindings': {INDEPENDENT_PURPOSE: {'model_name': 'frozen-repair'}}, 'mineru_config': {}},
    }
    job.current_stage = ImportJobStage.extracting_questions
    job.status = ImportJobStatus.running
    job.stage_states = {'extracting_questions': {'status': 'running', 'attempt_token': 'test'}}
    job.stage_outputs = {'regions': {'revision': 3}}
    await db.commit()

    def freeze(sync):
        if origin == 'mineru':
            from tests.test_question_source_bundle import _prepare, _page_pdf, _stored_draft
            from app.services.imports.question_source_bundle import confirm_question_source_bundles
            _prepare(sync, job, _page_pdf(), [PNG])
            draft = _stored_draft(sync, job, [PNG])
            requests = {draft['question_key']: [{'source_part_id': draft['parts'][0]['part_id'],
                'rect': [50, 50, 200, 150]}]} if figures else None
            confirm_question_source_bundles(sync, job, [draft], confirmed_by=str(USER_ID),
                confirmed_at=datetime.now(timezone.utc).isoformat(), figure_requests=requests)
            sync.commit()
            material = execution.source_materials(sync, job, 'test')[0]
        elif origin == 'pdf':
            from app.services.imports import question_source_bundle_io as io
            from tests.test_question_source_bundle import _page_pdf
            import json
            preview = io.persist_bytes(sync, job, PNG, suffix='.png', filename='part.png', mime='image/png',
                file_type='question_crop_preview', artifact_type='question_crop_preview',
                version=hashlib.sha256(PNG).hexdigest(), metadata={}, max_bytes=1024 * 1024)
            pdf_bytes = _page_pdf()
            pdf = io.persist_bytes(sync, job, pdf_bytes, suffix='.pdf', filename='crop.pdf', mime='application/pdf',
                file_type='question_crop_pdf', artifact_type='question_crop_pdf',
                version=hashlib.sha256(pdf_bytes).hexdigest(), metadata={}, max_bytes=1024 * 1024)
            body = {'questions': [
                {'question_key': key, 'question_no': str(order), 'source_order': order,
                 'valid': True, 'parts': [
                     {'role': 'figure' if figures else 'question', 'page_no': 1,
                      'rect': [0, 0, 1000, 1000]} for _ in range(pdf_part_count)
                 ]} for order, key in enumerate(pdf_keys, start=1)
            ]}
            manifest = io.persist_bytes(sync, job, json.dumps(body).encode(), suffix='.json', filename='manifest.json',
                mime='application/json', file_type='region_manifest', artifact_type='region_manifest',
                version=hashlib.sha256(json.dumps(body).encode()).hexdigest(), metadata={}, max_bytes=1024 * 1024)
            job.stage_outputs = {'regions': {'revision': 3, 'confirmed_revision': 3,
                'manifest_artifact_id': str(manifest.id), 'crops': {key: {
                    'pdf_artifact_id': str(pdf.id), 'preview_artifact_ids': [str(preview.id)] * pdf_part_count}
                    for key in pdf_keys}}}
            sync.commit()
            material = execution.source_materials(sync, job, 'test')[0]
        else:
            from app.services.zjw.question_llm import zjw_bundle_hash
            from app.services.imports.recognition_eval import _persist_zjw_materials
            bundle = {'source_type': 'zjw_question', 'question_key': 'q0001', 'question_no': '1',
                'region_revision': None, 'crop_pdf_sha256': None, 'parts': [{
                    'part_id': 'stem', 'role': 'question', 'page_no': None, 'rect': None,
                    'image_sha256': hashlib.sha256(PNG).hexdigest()}],
                'figure_assets': [], 'answer_state': 'source_absent', 'solution_state': 'source_absent'}
            assets = []
            if figures:
                bundle['figure_assets'] = [{'figure_id': 'figure-1', 'source_part_id': 'stem',
                    'kind': 'content_asset', 'sha256': hashlib.sha256(PNG).hexdigest()}]
                assets = [{**bundle['figure_assets'][0], 'image': PNG}]
            bundle['bundle_hash'] = zjw_bundle_hash(bundle)
            original, _ = _persist_zjw_materials(sync, job, 'q0001', {'bundle': bundle, 'images': [PNG], 'assets': assets})
            material = {**original, 'origin': 'zjw', 'origin_hash': original['bundle_hash'],
                'source_order': 1, 'source_edition': 'student', 'source_url': job.stage_inputs['source_url'],
                'parts': [{**p, 'asset': {'artifact_id': p['image_artifact_id'], 'sha256': p['image_sha256']}} for p in original['parts']]}
            material.pop('bundle_hash')
            material['bundle_hash'] = canonical_hash(material)
            execution.save_material(sync, job, 'test', material)
        execution.write_candidate(sync, job, material,
            {'stem_markdown': '原始题干', 'options': [], 'answer': '', 'solution': ''}, 'a', {})
        job.status = ImportJobStatus.succeeded
        job.stage_states = {'extracting_questions': {'status': 'succeeded'}}
        job.stage_outputs = {**job.stage_outputs, 'question_review': {'status': 'pending'}}
        paper.current_result_job_id = job.id
        sync.commit()
        return sync.scalar(select(QuestionCandidate).where(QuestionCandidate.import_job_id == job.id)), material
    row, material = await db.run_sync(freeze)
    # Dispatch is a mock; no broker/network can be reached.
    from app.api import reviews
    monkeypatch.setattr(reviews, 'dispatch_regeneration', lambda *_: None)
    monkeypatch.setattr(reviews, 'try_dispatch_embedding_refresh', lambda *_args, **_kwargs: True)
    return paper, job, row, material


@pytest.mark.asyncio
@pytest.mark.parametrize(('origin', 'figures'), [
    pytest.param('pdf', False, id='pdf-question'),
    pytest.param('pdf', True, id='pdf-figure'),
    pytest.param('mineru', True, id='mineru-figure'),
    pytest.param('zjw', True, id='zjw-figure'),
])
@pytest.mark.parametrize('production_model', [False, True], ids=['extractor', 'frozen-model'])
async def test_recognition_wrapper_repair_then_real_human_approval(client, db_session, monkeypatch, tmp_path, origin, figures, production_model):
    paper, job, row, material = await recognition_paper(db_session, monkeypatch, tmp_path, origin, figures=figures)
    if figures:
        artifact = await db_session.get(ProcessingArtifact, uuid.UUID(material['figure_assets'][0]['artifact_id']))
        assert len(artifact.artifact_version) <= ProcessingArtifact.__table__.c.artifact_version.type.length
        file = await db_session.get(File, artifact.file_id)
        figure_bytes = (tmp_path / file.storage_key).read_bytes()
        assert artifact.checksum == file.sha256 == material['figure_assets'][0]['sha256'] == hashlib.sha256(figure_bytes).hexdigest()
    await reject(client, db_session, row)
    response = await client.post(f'/api/v1/reviews/papers/{paper.id}/approve', json={
        'items': [], 'rejected_items': [snapshot(row)]})
    assert response.status_code == 200, response.text
    await db_session.refresh(row)
    generation = row.split_evidence['regeneration']['id']
    seen = []
    def invoke(bundle, images, messages):
        assert bundle == material and images == [PNG]
        assert '修正分母识别' in messages[0]['content'][0]['text']
        seen.append(True)
        return {'stem_markdown': '修正后题干', 'options': [], 'answer': '不得补造', 'solution': '不得补造'}
    extractor = invoke
    if production_model:
        from app.services.imports import recognition
        model = object()
        def load(db, binding, *, images):
            assert binding == {"model_name": "frozen-repair"} and images is True
            return model
        def call(selected, messages, *, purpose, job_id):
            assert selected is model and purpose == INDEPENDENT_PURPOSE and job_id == job.id
            return invoke(material, [PNG], messages)
        monkeypatch.setattr(recognition, 'load_frozen_model', load)
        monkeypatch.setattr(execution, 'call_json', call)
        extractor = None
    result = await db_session.run_sync(lambda db: regeneration.run_regeneration(db, row.id, generation, extractor=extractor))
    assert result['status'] == 'completed', result
    assert seen == [True]
    child = await db_session.get(QuestionCandidate, uuid.UUID(result['candidate_id']))
    assert child.status is CandidateStatus.review_required and child.reviewed_by is None
    assert child.stem_text == '修正后题干' and child.answer_text is None and child.solution_text is None
    assert child.split_evidence['bundle_hash'] == material['bundle_hash']
    assert child.split_evidence['recognition_review'] and child.split_evidence['requires_human_review']
    if figures:
        assert len(child.figures) == len(child.split_evidence['figure_refs']) == 1
        figure = material['figure_assets'][0]
        assert child.figures[0]['artifact_id'] == figure['artifact_id']
        assert child.figures[0]['path'] == f"/api/v1/question-candidates/{child.id}/figures/{figure['artifact_id']}"
        assert child.split_evidence['figure_refs'][0]['sha256'] == figure['sha256']
    # Read the actual review context/materials and pass the authoritative wrapper hashes again.
    response = await client.get(f'/api/v1/question-candidates/{child.id}/review-context')
    assert response.status_code == 200, response.text
    response = await client.post(f'/api/v1/question-candidates/{child.id}/approve', json=snapshot(child))
    assert response.status_code == 200, response.text
    await db_session.refresh(child)
    assert child.status is CandidateStatus.approved and child.reviewed_by == USER_ID
    assert job.stage_inputs[NAMESPACE]['schema'] == SCHEMA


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
    assert response.status_code == 200, response.text
    assert response.json()['regeneration_queued'] == 1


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
    assert response.status_code == 422, response.text


@pytest.mark.asyncio
@pytest.mark.parametrize('invalid', ['part-bytes', 'figure-bytes', 'owner', 'wrapper-hash', 'frozen-model', 'source-url', 'regions'])
@pytest.mark.parametrize('origin', ['pdf', 'mineru'])
async def test_wrapper_repair_refuses_changed_source_before_model(client, db_session, monkeypatch, tmp_path, invalid, origin):
    paper, job, row, material = await recognition_paper(db_session, monkeypatch, tmp_path, origin, figures=True)
    await reject(client, db_session, row)
    response = await client.post(f'/api/v1/reviews/papers/{paper.id}/approve', json={
        'items': [], 'rejected_items': [snapshot(row)]})
    assert response.status_code == 200, response.text
    await db_session.refresh(row)
    generation = row.split_evidence['regeneration']['id']
    if invalid in {'part-bytes', 'figure-bytes', 'owner'}:
        asset_id = material['figure_assets'][0]['artifact_id'] if invalid == 'figure-bytes' else material['parts'][0]['asset']['artifact_id']
        artifact = await db_session.get(ProcessingArtifact, uuid.UUID(asset_id))
        if invalid == 'owner':
            _, other_job = await _make_import(db_session)
            artifact.import_job_id = other_job.id
        else:
            file = await db_session.get(File, artifact.file_id)
            path = tmp_path / file.storage_key
            assert path.is_file()
            path.write_bytes(b'corrupted source bytes')
    else:
        inputs, outputs = deepcopy(job.stage_inputs), deepcopy(job.stage_outputs)
        if invalid == 'wrapper-hash':
            outputs[NAMESPACE]['questions']['q0001']['material']['bundle_hash'] = 'a' * 64
        elif invalid == 'frozen-model':
            inputs[NAMESPACE]['bindings'][INDEPENDENT_PURPOSE]['model_name'] = 'changed'
        elif invalid == 'source-url':
            inputs['source_url'] = 'https://zujuan.xkw.com/gzsx/shijuan/11p2.html'
        else:
            outputs['regions']['revision'] += 1
        job.stage_inputs, job.stage_outputs = inputs, outputs
    await db_session.commit()
    result = await db_session.run_sync(lambda db: regeneration.run_regeneration(
        db, row.id, generation, extractor=lambda *_: pytest.fail('changed source must not call model')))
    assert result['status'] == 'failed', result
    await db_session.refresh(row)
    assert row.status is CandidateStatus.rejected
    assert row.split_evidence['regeneration']['status'] == 'failed'
    assert len(list(await db_session.scalars(select(QuestionCandidate).where(
        QuestionCandidate.import_job_id == job.id)))) == 1


@pytest.mark.asyncio
async def test_pdf_figure_identity_is_distinct_and_stable_on_resume(db_session, monkeypatch, tmp_path):
    """相同图片的四个来源位置独立入库；恢复执行复用原配图，而非重复或串图。"""
    _, job, _, _ = await recognition_paper(
        db_session, monkeypatch, tmp_path, 'pdf', figures=True,
        pdf_keys=('q0001', 'q0002'), pdf_part_count=2,
    )
    saved = deepcopy(job.stage_outputs[NAMESPACE]['questions'])
    refs = [figure for entry in saved.values() for figure in entry['material']['figure_assets']]
    assert len(refs) == 4 and len({ref['artifact_id'] for ref in refs}) == 4
    query = select(ProcessingArtifact).where(
        ProcessingArtifact.import_job_id == job.id,
        ProcessingArtifact.artifact_type == 'question_figure',
    )
    artifacts = list(await db_session.scalars(query))
    assert len(artifacts) == len({artifact.artifact_version for artifact in artifacts}) == 4
    assert all(len(artifact.artifact_version) == 64 for artifact in artifacts)
    assert {artifact.checksum for artifact in artifacts} == {hashlib.sha256(PNG).hexdigest()}
    assert {(artifact.artifact_metadata['question_key'], artifact.artifact_metadata['source_part_id'])
            for artifact in artifacts} == {(key, part) for key in ('q0001', 'q0002') for part in ('p01', 'p02')}
    resumed = await db_session.run_sync(lambda db: execution.source_materials(db, job, 'test'))
    assert resumed == [entry['material'] for entry in saved.values()]
    assert {artifact.id for artifact in await db_session.scalars(query)} == {artifact.id for artifact in artifacts}
    for ref in refs:
        assert await db_session.run_sync(lambda db: execution.read_asset(db, job, ref)) == PNG
