"""经过生产提取入口的离线适配器测试；网络和文件后端替身，不连接共享数据库。"""
from copy import deepcopy
from types import SimpleNamespace
from threading import Barrier
import base64
import hashlib
import json
import uuid

import pytest

from app.models import ImportJob, ImportJobStage, ImportJobStatus
from app.clients.split_constants import INDEPENDENT_PURPOSE, COMPARE_PURPOSE, RECHECK_PURPOSE, TEXT_PURPOSE
from app.services.imports import recognition_execution as execution
from app.services.imports import recognition_review as review
from app.services.imports import recognition_eval
from app.services.imports.stages import extract

PNG = base64.b64decode('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+aH1sAAAAASUVORK5CYII=')


def q(stem):
    return {'stem_markdown': stem, 'options': [], 'answer': '', 'solution': ''}


class DB:
    def __init__(self):
        self.job = SimpleNamespace(id=uuid.uuid4(), paper_id=uuid.uuid4(), cancel_requested=False,
            current_stage=ImportJobStage.extracting_questions, status=ImportJobStatus.queued,
            stage_inputs={'pipeline_version': 'region-v1', 'source_edition': 'student',
                'recognition_review': {'schema': review.SCHEMA, 'mineru_config': {}, 'bindings': {p: {'purpose': p} for p in (INDEPENDENT_PURPOSE, TEXT_PURPOSE, COMPARE_PURPOSE, RECHECK_PURPOSE)}}},
            stage_states={}, stage_outputs={'regions': {'revision': 1, 'confirmed_revision': 1,
                'crops': {'q1': {'preview_artifact_ids': ['original']}}}})
        self.candidates = []
        self.commits = 0
        self.assets = {}
    def get(self, model, ident, **kwargs):
        if model is ImportJob:
            return self.job
        return next((r for r in self.candidates if r.id == ident), None)
    def scalar(self, statement):
        return self.candidates[0] if self.candidates else None
    def add(self, row):
        self.candidates.append(row)
    def flush(self):
        pass
    def commit(self):
        self.commits += 1
    def rollback(self):
        pass


def install(monkeypatch, *, a='x²', b='x³', timeout=False):
    db = DB()
    calls = []
    barrier = Barrier(2, timeout=3)
    def persist(_db, job, key, name, content, suffix):
        digest = hashlib.sha256(content).hexdigest()
        ref = {'artifact_id': name + digest, 'sha256': digest}
        db.assets[ref['artifact_id']] = content
        db.commit()
        return ref
    monkeypatch.setattr(execution, 'persist', persist)
    monkeypatch.setattr(execution, 'read_asset', lambda _db, job, ref: db.assets[ref['artifact_id']])
    monkeypatch.setattr(extract, '_manifest', lambda *_: {'questions': [{'question_key': 'q1', 'source_order': 1, 'question_no': '1', 'parts': [{'page_no': 1, 'role': 'question'}]}]})
    monkeypatch.setattr(extract, '_artifact_bytes', lambda *_: PNG)
    monkeypatch.setattr(execution, 'load_frozen_model', lambda db, snapshot, images: SimpleNamespace(
        model_name=snapshot['purpose'], api_url='https://provider.invalid/v1', api_key='test', max_output_tokens=4096,
        api_path='/chat/completions', timeout_seconds=30, api_style='chat_completions', custom_headers={}))
    monkeypatch.setattr(execution, 'require_mineru_snapshot', lambda _: None)
    def mineru(key, pdf):
        calls.append(('mineru', pdf))
        assert pdf.startswith(b'%PDF')
        barrier.wait()
        return 'B only OCR', []
    monkeypatch.setattr(recognition_eval, '_mineru_markdown', mineru)
    class Gateway:
        async def chat(self, **kwargs):
            model = kwargs['model']
            calls.append((model, deepcopy(kwargs['messages'])))
            if model == INDEPENDENT_PURPOSE:
                assert db.commits >= 3  # original material is committed before network
                barrier.wait()
                raw = q(a) if a is not None else {'broken': True}
            elif model == TEXT_PURPOSE:
                text = kwargs['messages'][0]['content']
                assert isinstance(text, str) and 'B only OCR' in text
                assert 'image_url' not in text and 'x²' not in text
                raw = q(b) if b is not None else {'broken': True}
            elif model == COMPARE_PURPOSE:
                raw = {'conflicts': [{'field': 'stem_markdown', 'a': {'text': a, 'start': 0, 'end': len(a)}, 'b': {'text': b, 'start': 0, 'end': len(b)}}]}
            else:
                claim = db.job.stage_outputs['recognition_review']['questions']['q1']['recheck']
                assert claim['status'] == 'claimed' and claim['call_count'] == 1
                if timeout:
                    raise TimeoutError()
                conflict = db.job.stage_outputs['recognition_review']['questions']['q1']['comparison']['conflicts'][0]['id']
                raw = {'suggestion': q('x⁴'), 'explanations': {conflict: '原图核对'}, 'unresolved': []}
            return {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(raw)}}]}
    monkeypatch.setattr(execution, 'get_model_http_gateway', Gateway)
    return db, calls


def recovery_gateway(monkeypatch, calls, *, b='x³'):
    """恢复场景的网关替身：B 路给出新结果，比较严格按当前请求重新定位冲突。"""
    base = execution.get_model_http_gateway
    class RecoveryGateway(base):
        async def chat(self, **kwargs):
            if kwargs['model'] == TEXT_PURPOSE:
                calls.append((TEXT_PURPOSE, deepcopy(kwargs['messages'])))
                raw = q(b)
            elif kwargs['model'] == COMPARE_PURPOSE:
                calls.append((COMPARE_PURPOSE, deepcopy(kwargs['messages'])))
                request = json.loads(kwargs['messages'][0]['content'].split('输入：', 1)[1])
                raw = {'conflicts': [{'field': field,
                    'a': {'text': request['a'][field], 'start': 0, 'end': len(request['a'][field])},
                    'b': {'text': request['b'][field], 'start': 0, 'end': len(request['b'][field])}}
                    for field in ('stem_markdown', 'answer', 'solution') if request['a'][field] != request['b'][field]]}
            else:
                # 其余用途仍走安装时的真实替身，由它自己记账一次。
                return await super().chat(**kwargs)
            return {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(raw)}}]}
    monkeypatch.setattr(execution, 'get_model_http_gateway', RecoveryGateway)


def test_production_pdf_entry_parallel_adapters_and_candidate(monkeypatch):
    db, calls = install(monkeypatch)
    extract.run_extracting_questions(db, db.job.id)
    assert db.job.current_stage == ImportJobStage.embedding, db.job.error_detail
    assert len(db.candidates) == 1
    row = db.candidates[0]
    assert row.stem_text == 'x⁴' and row.answer_text is None
    assert row.split_evidence['recognition_review']['unresolved_count'] == 0
    assert [p for p, _ in calls].count(RECHECK_PURPOSE) == 1
    assert 'recognition_evaluation' not in db.job.stage_outputs
    # Late or duplicate dispatch does not overwrite a user's changed candidate.
    row.stem_text, row.version = 'human edit', 2
    extract.run_extracting_questions(db, db.job.id)
    assert row.stem_text == 'human edit'
    assert [p for p, _ in calls].count(RECHECK_PURPOSE) == 1


def test_agreement_skips_compare_and_recheck(monkeypatch):
    db, calls = install(monkeypatch, a='same', b='same')
    extract.run_extracting_questions(db, db.job.id)
    assert db.job.current_stage == ImportJobStage.embedding
    assert db.candidates[0].split_evidence['recognition_review']['comparison_status'] == 'agreed'
    assert all(p not in {COMPARE_PURPOSE, RECHECK_PURPOSE} for p, _ in calls)


def test_both_invalid_are_editable_empty_candidate_not_placeholder(monkeypatch):
    db, calls = install(monkeypatch, a=None, b=None)
    extract.run_extracting_questions(db, db.job.id)
    assert db.job.current_stage == ImportJobStage.embedding
    assert db.candidates[0].stem_text == ''
    assert db.candidates[0].hard_gate_failed
    entry = db.job.stage_outputs['recognition_review']['questions']['q1']
    assert entry['material']['parts'][0]['asset']['artifact_id'] in db.assets
    assert entry['a']['evidence'] and entry['b']['evidence']
    assert entry['comparison']['status'] == 'incomplete'
    assert all(p != RECHECK_PURPOSE for p, _ in calls)


def test_recheck_timeout_never_retried_on_production_recovery(monkeypatch):
    db, calls = install(monkeypatch, timeout=True)
    extract.run_extracting_questions(db, db.job.id)
    db.job.current_stage = ImportJobStage.extracting_questions
    db.job.stage_states['extracting_questions']['status'] = 'failed'
    db.job.status = ImportJobStatus.failed
    db.candidates[0].stem_text = 'human edit'
    extract.run_extracting_questions(db, db.job.id)
    assert [p for p, _ in calls].count(RECHECK_PURPOSE) == 1
    assert [p for p, _ in calls].count(INDEPENDENT_PURPOSE) == 1
    assert db.candidates[0].stem_text == 'human edit'
    assert db.job.stage_outputs['recognition_review']['questions']['q1']['recheck']['status'] == 'outcome_unknown'


def test_recheck_crash_after_remote_response_reuses_claim(monkeypatch):
    db, calls = install(monkeypatch)
    finish = review.finish_recheck
    monkeypatch.setattr(review, 'finish_recheck', lambda *args: (_ for _ in ()).throw(RuntimeError('crash')))
    extract.run_extracting_questions(db, db.job.id)
    assert db.job.status == ImportJobStatus.failed
    monkeypatch.setattr(review, 'finish_recheck', finish)
    extract.run_extracting_questions(db, db.job.id)
    assert [p for p, _ in calls].count(RECHECK_PURPOSE) == 1
    assert db.candidates[0].stem_text == 'x²'
    assert db.job.stage_outputs['recognition_review']['questions']['q1']['recheck']['status'] == 'outcome_unknown'


def test_recovery_rebinds_comparison_to_changed_side_results(monkeypatch):
    """A 成功、B 失败留下的 incomplete 比较，不得复用到恢复后的另一组 A/B 产物。"""
    db, calls = install(monkeypatch, a='x²', b=None)
    original_write = execution.write_candidate
    monkeypatch.setattr(execution, 'write_candidate', lambda *args: (_ for _ in ()).throw(RuntimeError('crash before candidate')))
    extract.run_extracting_questions(db, db.job.id)
    assert db.job.status == ImportJobStatus.failed and not db.candidates
    first = db.job.stage_outputs['recognition_review']['questions']['q1']
    assert first['a']['status'] == 'succeeded' and first['b']['status'] == 'failed'
    assert first['comparison']['status'] == 'incomplete'
    failed_evidence = first['b']['evidence']['artifact_id']
    monkeypatch.setattr(execution, 'write_candidate', original_write)
    monkeypatch.setattr(recognition_eval, '_mineru_markdown', lambda *_: ('B only OCR', []))
    recovery_gateway(monkeypatch, calls)
    extract.run_extracting_questions(db, db.job.id)
    assert db.job.current_stage == ImportJobStage.embedding, db.job.error_detail
    entry = db.job.stage_outputs['recognition_review']['questions']['q1']
    assert entry['a']['status'] == entry['b']['status'] == 'succeeded'
    assert entry['comparison']['status'] == 'conflicted'
    assert entry['comparison']['binding'] != first['comparison']['binding']
    assert entry['recheck']['status'] == 'succeeded' and entry['recheck']['call_count'] == 1
    assert [p for p, _ in calls].count(INDEPENDENT_PURPOSE) == 1
    assert [p for p, _ in calls].count(COMPARE_PURPOSE) == 1
    assert [p for p, _ in calls].count(RECHECK_PURPOSE) == 1
    assert db.candidates[0].stem_text == 'x⁴'
    # 历史失败证据留在产物存储里，只追加恢复后的证据引用。
    assert failed_evidence in db.assets and entry['b']['evidence']['artifact_id'] != failed_evidence


def test_recovery_recomputes_comparison_lost_before_it_was_written(monkeypatch):
    """两路都已成功但比较写入前崩溃：恢复必须按当前产物重算，不能复用上一轮 incomplete。"""
    db, calls = install(monkeypatch, a='x²', b=None)
    original_write = execution.write_candidate
    monkeypatch.setattr(execution, 'write_candidate', lambda *args: (_ for _ in ()).throw(RuntimeError('crash before candidate')))
    extract.run_extracting_questions(db, db.job.id)
    assert db.job.status == ImportJobStatus.failed and not db.candidates
    stale = db.job.stage_outputs['recognition_review']['questions']['q1']
    assert stale['a']['status'] == 'succeeded' and stale['b']['status'] == 'failed'
    assert stale['comparison']['status'] == 'incomplete'
    monkeypatch.setattr(execution, 'write_candidate', original_write)
    # 恢复时 B 路重跑成功，但在比较写回前崩溃：A/B 已定稿而比较仍停在上一轮。
    monkeypatch.setattr(recognition_eval, '_mineru_markdown', lambda *_: ('B only OCR', []))
    recovery_gateway(monkeypatch, calls)
    monkeypatch.setattr(execution, 'comparison_result', lambda *args: (_ for _ in ()).throw(RuntimeError('crash before comparison')))
    extract.run_extracting_questions(db, db.job.id)
    assert db.job.status == ImportJobStatus.failed and not db.candidates
    staged = db.job.stage_outputs['recognition_review']['questions']['q1']
    assert staged['b']['status'] == 'succeeded'
    assert staged['comparison']['status'] == 'incomplete'  # 旧比较仍在，且不属于当前 A/B
    assert staged['comparison']['binding'] == stale['comparison']['binding']
    monkeypatch.setattr(execution, 'comparison_result', review.comparison_result)
    extract.run_extracting_questions(db, db.job.id)
    assert db.job.current_stage == ImportJobStage.embedding, db.job.error_detail
    entry = db.job.stage_outputs['recognition_review']['questions']['q1']
    assert entry['comparison']['status'] == 'conflicted'
    assert entry['recheck']['status'] == 'succeeded' and entry['recheck']['call_count'] == 1
    assert [p for p, _ in calls].count(COMPARE_PURPOSE) == 1
    assert [p for p, _ in calls].count(RECHECK_PURPOSE) == 1
    assert db.candidates[0].stem_text == 'x⁴'


def test_authoritative_revision_change_rejects_late_candidate(monkeypatch):
    db, _ = install(monkeypatch)
    original = execution.network_a
    def changing(value):
        result = original(value)
        db.job.stage_outputs['regions']['revision'] = 2
        return result
    monkeypatch.setattr(execution, 'network_a', changing)
    extract.run_extracting_questions(db, db.job.id)
    assert db.job.status == ImportJobStatus.failed
    assert not db.candidates


def test_production_zjw_entry_uses_frozen_materials_on_recovery(monkeypatch):
    from app.services.zjw import question_llm as zjw
    db, calls = install(monkeypatch)
    db.job.stage_inputs.update(pipeline_version='zjw-question-llm-v1', source_url='https://zujuan.xkw.com/test', source_request_policy={'min_seconds': 0, 'max_seconds': 0})
    fetches = []
    monkeypatch.setattr(zjw, '_fetch_page', lambda *args: fetches.append(args) or '<html/>')
    monkeypatch.setattr(zjw, '_ensure_not_restricted', lambda *_: None)
    monkeypatch.setattr(zjw, '_questions', lambda *_: [{'question_key': 'q1', 'source_order': 1, 'question_no': '1'}])
    prepared = {'bundle': {'question_key': 'q1', 'question_no': '1', 'source_type': 'zjw_question',
        'parts': [{'part_id': 'p1', 'role': 'question', 'image_sha256': hashlib.sha256(PNG).hexdigest()}],
        'figure_assets': [], 'bundle_hash': 'original', 'answer_state': 'source_absent', 'solution_state': 'source_absent'}, 'images': [PNG], 'assets': []}
    monkeypatch.setattr(zjw, '_prepare_question', lambda *args, **kwargs: deepcopy(prepared))
    def persist_source(_db, job, key, prepared):
        bundle = deepcopy(prepared['bundle'])
        ref = execution.persist(db, job, key, 'original', PNG, '.png')
        bundle['parts'][0]['image_artifact_id'] = ref['artifact_id']
        return bundle, []
    monkeypatch.setattr(recognition_eval, '_persist_zjw_materials', persist_source)
    zjw.run_zjw_question_extract(db, db.job.id)
    assert db.job.current_stage == ImportJobStage.embedding
    assert len(fetches) == 1 and len(db.candidates) == 1
    db.job.current_stage = ImportJobStage.extracting_questions
    db.job.stage_states['extracting_questions']['status'] = 'failed'
    zjw.run_zjw_question_extract(db, db.job.id)
    assert len(fetches) == 1
    assert [p for p, _ in calls].count(RECHECK_PURPOSE) == 1


@pytest.mark.parametrize('status', [429, 500, 503])
def test_actual_http_gateway_one_attempt_on_retryable_status(monkeypatch, status):
    import httpx
    from app.services.settings import model_providers
    from app.services.imports.recognition_review import run_recheck_once
    from tests.test_recognition_review import setup_claim
    db, identity, comparison = setup_claim()
    requests = []
    async def resolve(*args, **kwargs):
        return SimpleNamespace(api_url='https://provider.invalid/v1')
    async def handler(request):
        requests.append(request)
        return httpx.Response(status, json={'error': 'retryable'})
    monkeypatch.setattr(model_providers, 'validate_provider_target', resolve)
    monkeypatch.setattr(execution, 'get_model_http_gateway', lambda: model_providers.ModelProviderHttpGateway(transport=httpx.MockTransport(handler)))
    model = SimpleNamespace(api_url='https://provider.invalid/v1', api_key='test', model_name='only-model',
        max_output_tokens=4096, api_path='/chat/completions', timeout_seconds=30, api_style='chat_completions', custom_headers={})
    def invoke(_):
        return execution.call_json(model, [{'role': 'user', 'content': 'test'}])
    result = run_recheck_once(db, identity, invoke=invoke, request={'comparison': comparison}, student=False)
    assert result['status'] == 'outcome_unknown'
    assert run_recheck_once(db, identity, invoke=invoke, request={}, student=False) is None
    assert len(requests) == 1
    assert json.loads(requests[0].content)['model'] == 'only-model'


@pytest.mark.asyncio
async def test_review_http_detail_authorizes_and_reads_committed_evidence(monkeypatch):
    # Run sync production stage outside the async request loop.
    import asyncio
    from app.api import reviews
    from app.utils.errors import BusinessError, ErrorCode
    db, _ = install(monkeypatch)
    await asyncio.to_thread(extract.run_extracting_questions, db, db.job.id)
    candidate = db.candidates[0]
    identity = object()
    authorized = []
    async def authorize(_db, candidate_id, actor):
        assert candidate_id == candidate.id and actor is identity
        authorized.append(actor)
        return candidate
    class AsyncDB:
        async def run_sync(self, fn):
            return fn(db)
    monkeypatch.setattr(reviews, 'candidate_for_mutation', authorize)
    detail = await reviews.recognition_review_detail(candidate.id, identity, AsyncDB())
    assert authorized == [identity]
    assert detail['a']['original']['raw']['stem_markdown'] == 'x²'
    assert detail['b']['original']['markdown'] == 'B only OCR'
    assert 'claim_token' not in detail['recheck']
    assert detail['source']['parts'][0]['image_path'].endswith('/source-materials/parts/p01')
    assert reviews._candidate(candidate)['recognition_review']['comparison_status'] == 'conflicted'
    async def denied(*args):
        raise BusinessError(ErrorCode.PERMISSION_DENIED, 'denied')
    monkeypatch.setattr(reviews, 'candidate_for_mutation', denied)
    with pytest.raises(BusinessError):
        await reviews.recognition_review_detail(candidate.id, identity, AsyncDB())


@pytest.mark.asyncio
async def test_creation_freeze_and_field_copy_do_not_follow_later_settings(monkeypatch):
    from app.services.imports import recognition, submission, embedding_snapshot
    from unittest.mock import AsyncMock
    monkeypatch.setattr(recognition.settings, 'MINERU_TOKEN', 'offline-configured')
    # 新单路默认的冻结形态：带识别策略标识与视觉绑定，不带双路/复用字段。
    base = {
        'pipeline_version': 'mineru-region-v1', 'recognition_mode': 'vision_llm',
        'recognition_strategy': 'single-vision-v1', 'review_mode': 'manual',
        'review_policy': 'two-human-gates-v1',
        'layout_binding': {'model_name': 'frozen-layout'}, 'extract_binding': {'model_name': 'frozen-extract'},
        'mineru_config': {'config_ref': 'application_mineru'}, 'layout_config': {'label_schema_version': 'question-block-labels-v4'},
    }
    monkeypatch.setattr(recognition, '_freeze_region_selection', AsyncMock(return_value=base))
    db = SimpleNamespace(scalar=AsyncMock(return_value=None))
    embedding = {'model_name': 'frozen-embedding'}
    monkeypatch.setattr(embedding_snapshot, 'freeze_embedding_binding_snapshot', AsyncMock(return_value=embedding))
    selected = await submission.freeze_region_selection(db, 'vision_llm', version='mineru-region-v1')
    # 新建入口不再拼装双路识别快照，识别策略标识原样保留。
    assert 'recognition_review' not in selected
    assert selected['recognition_strategy'] == 'single-vision-v1'
    assert selected['execution_config_schema'] == 'execution-config-v1'
    assert selected['review_policy_snapshot']['version'] == 0
    db.scalar.assert_awaited_once()
    copied = recognition.recognition_fields(selected)
    base['extract_binding']['model_name'] = 'later'
    embedding['model_name'] = 'later-embedding'
    assert selected['extract_binding']['model_name'] == 'frozen-extract'
    assert copied['extract_binding']['model_name'] == 'frozen-extract'
    assert copied['recognition_strategy'] == 'single-vision-v1'
    assert copied['embedding_binding_snapshot']['model_name'] == 'frozen-embedding'
    assert copied['review_mode'] == 'manual'
    old = recognition.recognition_fields({'pipeline_version': 'region-v1', 'recognition_mode': 'vision_llm'})
    assert 'recognition_review' not in old


@pytest.mark.parametrize('mutation', [None, 'actor', 'version', 'revision'])
def test_produced_candidate_final_publication_requires_current_human_evidence(monkeypatch, mutation):
    from tests.test_mineru_region_publish import PublishedDatabase
    from app.services.questions.source_review import finalize_reviewed_import
    from app.utils.errors import BusinessError
    db, _ = install(monkeypatch)
    extract.run_extracting_questions(db, db.job.id)
    row = db.candidates[0]
    published = PublishedDatabase(row)
    published.job = db.job
    published.job.stage_outputs['question_review'] = {'status': 'pending'}
    # Model the version_id_col update caused by persisting the approval.
    row.version += 1
    approval = row.split_evidence['human_approval']
    approval['actor_user_id'] = str(row.reviewed_by)
    approval['bundle_hash'] = row.split_evidence['bundle_hash']
    approval['content_hash'] = row.split_evidence['content_hash']
    before = published.paper.current_result_job_id
    published.paper.current_result_job_id = uuid.uuid4()
    if mutation == 'actor':
        approval['actor_user_id'] = 'system'
    elif mutation == 'version':
        row.version += 1
    elif mutation == 'revision':
        published.job.stage_outputs['regions']['revision'] = 2
    if mutation:
        with pytest.raises(BusinessError):
            finalize_reviewed_import(published, db.job.id)
        assert not published.deleted
        assert published.paper.current_result_job_id != before
    else:
        result = finalize_reviewed_import(published, db.job.id)
        assert result['status'] == 'finalized'
        assert published.paper.current_result_job_id == db.job.id


def test_production_mineru_confirmed_bundle_entry(monkeypatch):
    db, calls = install(monkeypatch, a='same', b='same')
    db.job.stage_inputs['pipeline_version'] = 'mineru-region-v1'
    bundle = {'question_key': 'q1', 'question_no': '1', 'bundle_hash': 'confirmed-origin', 'parts': [{'part_id': 'p1', 'role': 'question', 'page_no': 1}], 'figure_assets': []}
    monkeypatch.setattr(extract, '_bundle_index', lambda *_: [('q1', 'confirmed-origin', 1)])
    verified = []
    def load(_db, job, key, digest):
        assert digest == 'confirmed-origin'
        verified.append(key)
        return deepcopy(bundle)
    monkeypatch.setattr(extract, '_load_confirmed_bundle', load)
    from app.services.imports import question_source_bundle
    monkeypatch.setattr(question_source_bundle, 'read_bundle_materials', lambda *_: (b'unused text layer', [PNG]))
    extract.run_extracting_questions(db, db.job.id)
    assert db.job.current_stage == ImportJobStage.embedding
    assert db.candidates[0].question_no == '1'
    assert len(verified) > 2  # source identity rechecked at write boundaries
    pdf = next(value for purpose, value in calls if purpose == 'mineru')
    assert b'unused text layer' not in pdf


def test_source_assets_not_formula_images_are_programmatically_preserved(monkeypatch):
    db, _ = install(monkeypatch, a='same', b='same')
    extract.run_extracting_questions(db, db.job.id)
    material = deepcopy(db.job.stage_outputs['recognition_review']['questions']['q1']['material'])
    material['figure_assets'] = [
        {'figure_id': 'formula', 'source_part_id': 'p01', 'artifact_id': str(uuid.uuid4()), 'kind': 'formula_asset'},
        {'figure_id': 'figure', 'source_part_id': 'p01', 'artifact_id': str(uuid.uuid4()), 'kind': 'content_asset'},
    ]
    db.candidates = []
    execution.write_candidate(db, db.job, material, q('formula already in stem'), 'a', {})
    row = db.candidates[0]
    assert row.formulas is None
    assert len(row.figures) == 1
    assert row.figures[0]['artifact_id'] == material['figure_assets'][1]['artifact_id']
    assert row.figures[0]['role'] == 'stem'


def test_human_result_version_matches_actual_sqlalchemy_version_flush():
    """仅内存 SQLite 验证实际 mapper 的 version_id_col；不替代 PostgreSQL 并发测试。"""
    from sqlalchemy import create_engine
    from sqlalchemy.orm import Session
    from app.models import QuestionCandidate, QuestionType, CandidateStatus
    from app.services.questions.source_review import remember_human_decision, human_approval_payload, content_hash_of
    engine = create_engine('sqlite:///:memory:')
    columns = [f'"{column.name}" ' + ('INTEGER' if column.name == 'version' else 'TEXT') + (' PRIMARY KEY' if column.name == 'id' else '') for column in QuestionCandidate.__table__.columns]
    with engine.begin() as connection:
        connection.exec_driver_sql('CREATE TABLE question_candidates (' + ','.join(columns) + ')')
    with Session(engine) as session:
        row = QuestionCandidate(id=uuid.uuid4(), import_job_id=uuid.uuid4(), source_order=1,
            question_type=QuestionType.subjective, stem_text='original', content_fingerprint='a'*64,
            status=CandidateStatus.review_required, hard_gate_failed=False,
            split_evidence={'recognition_review': {}, 'bundle_hash': 'b'*64})
        session.add(row)
        session.flush()
        actor = uuid.uuid4()
        approval = human_approval_payload(row, actor_user_id=actor, decision='approve', bundle_hash='b'*64, content_hash=content_hash_of(row))
        remember_human_decision(row, approval)
        row.status = CandidateStatus.approved
        row.reviewed_by = actor
        session.flush()
        assert row.split_evidence['human_approval']['result_version'] == row.version
        row.stem_text = 'later edit'
        session.flush()
        assert row.split_evidence['human_approval']['result_version'] != row.version
    engine.dispose()


def test_comparison_locations_cannot_hide_second_change_in_same_field():
    from app.services.imports.recognition_compare import validate_comparison
    a, b = q('x=1;y=2'), q('x=3;y=4')
    result = validate_comparison({'conflicts': [{'field': 'stem_markdown',
        'a': {'text': '1', 'start': 2, 'end': 3}, 'b': {'text': '3', 'start': 2, 'end': 3}}]}, a, b)
    conflict = result['conflicts'][0]
    assert conflict['a']['text'] == 'x=1;y=2'
    assert conflict['b']['text'] == 'x=3;y=4'
    assert conflict['locations'][0]['a']['text'] == '1'


@pytest.mark.parametrize('finish,content', [('length', '{"stem_markdown":"partial"}'), ('stop', 'not-json')])
def test_invalid_wire_response_is_committed_evidence(monkeypatch, finish, content):
    db, _ = install(monkeypatch)
    class Gateway:
        async def chat(self, **kwargs):
            assert kwargs['usage'].purpose == kwargs['model']
            return {'choices': [{'finish_reason': finish, 'message': {'content': content}}]}
    monkeypatch.setattr(execution, 'get_model_http_gateway', Gateway)
    monkeypatch.setattr(recognition_eval, '_mineru_markdown', lambda *_: ('OCR', []))
    extract.run_extracting_questions(db, db.job.id)
    entry = db.job.stage_outputs['recognition_review']['questions']['q1']
    for name in ('a', 'b'):
        assert entry[name]['status'] == 'failed'
        raw = json.loads(db.assets[entry[name]['evidence']['artifact_id']])
        assert raw['raw']['invalid_response']['choices'][0]['message']['content'] == content
    assert db.candidates[0].stem_text == ''


def test_empty_candidate_passes_embedding_and_routing_without_models(monkeypatch):
    from app.models import ImportJobType
    from app.services.imports.stages import embed, route
    db, _ = install(monkeypatch, a=None, b=None)
    extract.run_extracting_questions(db, db.job.id)
    rows = list(db.candidates)
    db.job.job_type = ImportJobType.initial_import
    db.scalars = lambda *_: rows
    monkeypatch.setattr(embed, '_locked_job', lambda *_: db.job)
    monkeypatch.setattr(embed, 'active_embedding_snapshot', lambda *_ , **kw: pytest.fail('empty input resolves no model'))
    assert embed.run_embedding(db, db.job.id) == []
    monkeypatch.setattr(route, '_candidates', lambda *_: rows)
    monkeypatch.setattr(route, '_policy_snapshot', lambda *_: SimpleNamespace(version='test-policy'))
    monkeypatch.setattr(route, 'assert_embedding_namespace_readable', lambda *_: pytest.fail('no namespace for empty input'))
    db.scalars = lambda *_: SimpleNamespace(all=lambda: [])
    db.add = lambda *_: None
    assert route.run_route(db, db.job.id) == rows
    assert db.job.stage_outputs['question_review']['status'] == 'pending'
    assert db.job.stage_outputs['routing']['release'] == 'pending_question_review'
    assert rows[0].stem_text == ''


@pytest.mark.parametrize('status', [429, 500, 503])
def test_production_entry_real_gateway_never_retries_recheck(monkeypatch, status):
    import httpx
    from app.services.settings import model_providers
    db, _ = install(monkeypatch)
    requests, usages = [], []
    async def resolve(*args, **kwargs):
        return SimpleNamespace(api_url='https://provider.invalid/v1')
    async def record(context, **kwargs):
        usages.append((context, kwargs))
    async def handler(request):
        body = json.loads(request.content)
        requests.append(body)
        purpose = body['model']
        if purpose == RECHECK_PURPOSE:
            claim = db.job.stage_outputs['recognition_review']['questions']['q1']['recheck']
            assert claim['status'] == 'claimed' and claim['call_count'] == 1
            return httpx.Response(status, json={'error': 'retryable'})
        if purpose == COMPARE_PURPOSE:
            raw = {'conflicts': [{'field': 'stem_markdown', 'a': {'text': 'x²', 'start': 0, 'end': 2}, 'b': {'text': 'x³', 'start': 0, 'end': 2}}]}
        else:
            raw = q('x²' if purpose == INDEPENDENT_PURPOSE else 'x³')
        return httpx.Response(200, json={'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps(raw)}}]})
    monkeypatch.setattr(recognition_eval, '_mineru_markdown', lambda *_: ('OCR only', []))
    monkeypatch.setattr(model_providers, 'validate_provider_target', resolve)
    monkeypatch.setattr(model_providers, 'record_chat_attempt_async', record)
    monkeypatch.setattr(execution, 'get_model_http_gateway', lambda: model_providers.ModelProviderHttpGateway(transport=httpx.MockTransport(handler)))
    extract.run_extracting_questions(db, db.job.id)
    entry = db.job.stage_outputs['recognition_review']['questions']['q1']
    assert entry['recheck']['status'] == 'outcome_unknown'
    assert db.candidates[0].stem_text == 'x²'
    db.job.current_stage = ImportJobStage.extracting_questions
    db.job.stage_states['extracting_questions']['status'] = 'failed'
    extract.run_extracting_questions(db, db.job.id)
    assert [r['model'] for r in requests].count(RECHECK_PURPOSE) == 1
    assert len(requests) == 4
    assert len(usages) == 4


@pytest.mark.parametrize('style,payload', [
    ('responses', {'status': 'incomplete', 'output_text': json.dumps(q('partial'))}),
    ('anthropic_messages', {'stop_reason': 'max_tokens', 'content': [{'type': 'text', 'text': json.dumps(q('partial'))}]}),
    ('gemini_generate_content', {'candidates': [{'finishReason': 'MAX_TOKENS', 'content': {'parts': [{'text': json.dumps(q('partial'))}]}}]}),
])
def test_provider_normalization_preserves_truncation_at_production_entry(monkeypatch, style, payload):
    from app.services.settings.model_providers import _normalize_chat_payload
    db, _ = install(monkeypatch)
    class Gateway:
        async def chat(self, **kwargs):
            return _normalize_chat_payload(payload, style, kwargs['model'])
    monkeypatch.setattr(execution, 'get_model_http_gateway', Gateway)
    monkeypatch.setattr(recognition_eval, '_mineru_markdown', lambda *_: ('OCR', []))
    extract.run_extracting_questions(db, db.job.id)
    assert db.candidates[0].stem_text == ''
    entry = db.job.stage_outputs['recognition_review']['questions']['q1']
    assert entry['comparison']['status'] == 'incomplete'
    assert entry['a']['status'] == entry['b']['status'] == 'failed'
