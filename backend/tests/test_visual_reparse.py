"""人工视觉重解析：隔离 DB、真实裁片、外部模型替身。"""
import asyncio
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import uuid

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select, update

from app.api import reviews as api
from app.config import settings
from app.database import Base
from app.models import (
    CandidateStatus,
    ImportJob,
    ModelBinding,
    ModelProvider,
    ModelProviderRevision,
    Paper,
    QuestionCandidate,
)
from app.schemas.candidates import ReparseCandidate
from app.services.imports.recognition import SECONDARY_REVIEW_PURPOSE, VISION_PURPOSE
from app.services.imports.stages.extract import run_extracting_questions
from app.services.imports.stages.embed import run_embedding
from app.services.imports.stages.route import run_route
from app.services.questions import regeneration
from app.services.questions.visual_reparse import check_snapshot, digest
from tests.conftest import TestSessionLocal
from tests.mineru_region_fixtures import ADMIN, _binding, ensure_provider_model, install_gateway
from tests.test_mineru_reuse_integration import Gateway, active, ready


_SESSIONS_BASELINE_MODULE: object = None
_SKIP_SNAPSHOT_TABLES = frozenset({"model_purpose_controls", "process_policies"})
_FALLBACK_FERNET_KEY = Fernet.generate_key().decode()


@dataclass
class _PreparedSnapshot:
    job_id: uuid.UUID
    vision_id: uuid.UUID
    encryption_key: str
    files: dict[str, bytes]
    table_rows: list[tuple[object, list[dict]]]
    deferred_paper_updates: list[tuple[uuid.UUID, uuid.UUID | None, uuid.UUID | None]]


_PREPARED_SNAPSHOT: _PreparedSnapshot | None = None


@pytest.fixture
def sessions(setup_database, sync_session_factory, request):
    """复用共享同步会话工厂并按模块建立一次基线、每例结束后独占清理（2N→N+1）。

    仅绑定 DB 用例；模块内纯单测不请求 ``sessions``，保持零数据库依赖。
    """
    global _SESSIONS_BASELINE_MODULE
    from tests.committed_support import _clean

    if _SESSIONS_BASELINE_MODULE is not request.module:
        _clean(setup_database, request)
        _SESSIONS_BASELINE_MODULE = request.module
    try:
        yield sync_session_factory
    finally:
        try:
            _clean(setup_database, request)
        except Exception:
            _SESSIONS_BASELINE_MODULE = None
            raise


def seed_secondary_review(session, job=None, *, source_binding=None):
    from app.models import ProcessPolicy
    from app.schemas.process_policy import parameter_defaults
    from tests.mineru_region_fixtures import ensure_provider_model

    source = source_binding or session.get(ModelBinding, uuid.UUID(job.stage_inputs['extract_binding']['binding_id']))
    assert source is not None
    existing = session.scalar(select(ModelBinding).where(ModelBinding.purpose == SECONDARY_REVIEW_PURPOSE))
    if existing is None:
        provider = session.get(ModelProvider, source.provider_id)
        revision = session.get(ModelProviderRevision, source.provider_revision_id)
        model_name = f'test/{SECONDARY_REVIEW_PURPOSE}'
        ensure_provider_model(session, provider, model_name, supports_images=True)
        configs = list(revision.model_configs or [])
        if not any(isinstance(item, dict) and item.get('id') == model_name for item in configs):
            configs.append({
                'id': model_name,
                'supports_images': True,
                'supports_chat': True,
                'max_output_tokens': 32768,
            })
            revision.model_configs = configs
        existing = _binding(provider, revision, SECONDARY_REVIEW_PURPOSE, 3400, images=True)
        session.add(existing)
    if session.scalar(select(ProcessPolicy).where(ProcessPolicy.purpose == SECONDARY_REVIEW_PURPOSE)) is None:
        session.add(ProcessPolicy(
            purpose=SECONDARY_REVIEW_PURPOSE,
            version=1,
            is_current=True,
            parameters=parameter_defaults(SECONDARY_REVIEW_PURPOSE),
            created_by=ADMIN.id,
        ))
    session.commit()
    return existing


def seed_vision(session, job):
    vision = session.get(ModelBinding, uuid.UUID(job.stage_inputs['extract_binding']['binding_id']))
    assert vision.purpose == VISION_PURPOSE
    return seed_secondary_review(session, job, source_binding=vision)


def _capture_prepared_snapshot(session, storage_root, job, vision, encryption_key: str) -> _PreparedSnapshot:
    """捕获首次完整 MinerU→定位→裁剪→转写→向量→分流后的库表与文件基线，供后续用例快速重放。"""
    files = {
        str(path.relative_to(storage_root)): path.read_bytes()
        for path in sorted(storage_root.rglob("*"))
        if path.is_file()
    }
    table_rows: list[tuple[object, list[dict]]] = []
    deferred_paper_updates: list[tuple[uuid.UUID, uuid.UUID | None, uuid.UUID | None]] = []
    for table in Base.metadata.sorted_tables:
        if table.name in _SKIP_SNAPSHOT_TABLES:
            continue
        cols = [col for col in table.columns if col.computed is None and col.identity is None]
        rows = [dict(row) for row in session.execute(select(*cols)).mappings().all()]
        if not rows:
            continue
        if table.name == "papers":
            for row in rows:
                created_by_job_id = row.get("created_by_job_id")
                current_result_job_id = row.get("current_result_job_id")
                if created_by_job_id is not None or current_result_job_id is not None:
                    deferred_paper_updates.append((row["id"], created_by_job_id, current_result_job_id))
                    row["created_by_job_id"] = None
                    row["current_result_job_id"] = None
        table_rows.append((table, rows))
    return _PreparedSnapshot(
        job_id=job.id,
        vision_id=vision.id,
        encryption_key=encryption_key,
        files=files,
        table_rows=table_rows,
        deferred_paper_updates=deferred_paper_updates,
    )


def _restore_prepared_snapshot(session, tmp_path, monkeypatch, snapshot: _PreparedSnapshot):
    """在空库上单事务回放预置库表与独立临时存储目录，避免重复执行整套 MinerU 与 PyMuPDF 裁剪。"""
    storage_root = tmp_path / "storage"
    monkeypatch.setattr(settings, "STORAGE_ROOT", storage_root)
    for rel_path, payload in snapshot.files.items():
        target = storage_root / rel_path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(payload)
    gateway = Gateway()
    install_gateway(monkeypatch, gateway)
    monkeypatch.setattr("app.services.imports.recognition_execution.get_model_http_gateway", lambda: gateway)
    monkeypatch.setattr(api, "dispatch_regeneration", lambda *a: None)
    for table, rows in snapshot.table_rows:
        session.execute(table.insert(), deepcopy(rows))
    for paper_id, created_by_job_id, current_result_job_id in snapshot.deferred_paper_updates:
        session.execute(
            update(Paper)
            .where(Paper.id == paper_id)
            .values(
                created_by_job_id=created_by_job_id,
                current_result_job_id=current_result_job_id,
            )
        )
    session.commit()
    job = session.get(ImportJob, snapshot.job_id)
    vision = session.get(ModelBinding, snapshot.vision_id)
    assert job is not None and vision is not None
    row = active(session, job)[0]
    return job, row, gateway, vision


def prepared(session, tmp_path, monkeypatch):
    global _PREPARED_SNAPSHOT
    if not (settings.MODEL_SECRET_ENCRYPTION_KEY or "").strip():
        monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", _FALLBACK_FERNET_KEY)
    current_key = settings.MODEL_SECRET_ENCRYPTION_KEY
    if (
        _PREPARED_SNAPSHOT is not None
        and _PREPARED_SNAPSHOT.encryption_key == current_key
        and session.scalar(select(ImportJob.id).limit(1)) is None
    ):
        return _restore_prepared_snapshot(session, tmp_path, monkeypatch, _PREPARED_SNAPSHOT)
    job, _, gateway, _ = ready(session, tmp_path, monkeypatch)
    vision = seed_vision(session, job)
    run_extracting_questions(session, job.id)
    run_embedding(session, job.id)
    run_route(session, job.id)
    row = active(session, job)[0]
    monkeypatch.setattr(api, 'dispatch_regeneration', lambda *a: None)
    if _PREPARED_SNAPSHOT is None:
        _PREPARED_SNAPSHOT = _capture_prepared_snapshot(
            session, tmp_path / "storage", job, vision, current_key,
        )
    return job, row, gateway, vision


def preview(candidate_id):
    async def run():
        async with TestSessionLocal() as db:
            return await api.reparse_preview(candidate_id, ADMIN, db)
    return asyncio.run(run())


def queue(row, *, operation=None, configuration_hash=None, reason='人工仅重解析本题'):
    body = ReparseCandidate(version=row.version, bundle_hash=row.split_evidence['bundle_hash'],
        content_hash=row.split_evidence['content_hash'], operation_id=operation or uuid.uuid4(),
        configuration_hash=configuration_hash or preview(row.id)['configuration_hash'], reason=reason)
    async def run():
        async with TestSessionLocal() as db:
            return await api.reparse_candidate(row.id, body, ADMIN, db)
    return asyncio.run(run()), str(body.operation_id)


def test_manual_vision_single_call_frozen_evidence_and_successor(sessions, tmp_path, monkeypatch):
    with sessions() as db:
        job, row, gateway, vision = prepared(db, tmp_path, monkeypatch)
        before = deepcopy(job.stage_inputs)
        p = preview(row.id)
        assert p['available'] and p['purpose'] == SECONDARY_REVIEW_PURPOSE
        assert p['model_name'] == vision.model_name and len(p['configuration_hash']) == 64
        assert p['parameters']['max_attempts'] == 1
        _, operation = queue(row)
        db.refresh(row)
        request = row.split_evidence['regeneration']
        assert request['kind'] == 'vision_reparse'
        assert request['configuration_hash'] == p['configuration_hash']
        assert request['outbound']['used'] is False
        original_id, original_stem = row.id, row.stem_text
        text_calls = len(gateway.text_calls)
        from app.services.imports import mineru_reuse
        monkeypatch.setattr(mineru_reuse, 'reparse_content', lambda *a, **k: pytest.fail('manual called MinerU'))
        monkeypatch.setattr(mineru_reuse, 'structure', lambda *a, **k: pytest.fail('manual called text'))
        outcome = regeneration.run_regeneration(db, row.id, operation)
        assert outcome['status'] == 'completed', outcome
        assert gateway.vision_calls == 1 and len(gateway.text_calls) == text_calls
        child = db.get(QuestionCandidate, uuid.UUID(outcome['candidate_id']))
        assert child.status == CandidateStatus.review_required
        assert child.split_evidence['reuse']['status'] == 'vision_reparse_completed'
        assert child.split_evidence['model']['binding_id'] == str(vision.id)
        assert child.split_evidence['model']['purpose'] == SECONDARY_REVIEW_PURPOSE
        assert child.split_evidence['reuse']['configuration_hash'] == p['configuration_hash']
        assert child.split_evidence['reuse']['operation_snapshot'] == request['operation_snapshot']
        db.refresh(row)
        assert row.stem_text == original_stem and row.status == CandidateStatus.superseded
        assert row.split_evidence['regeneration']['outbound']['used'] is True
        assert regeneration.run_regeneration(db, original_id, operation)['status'] == 'completed'
        # A registered operation stays idempotent even on its historical source.
        queue(row, operation=uuid.UUID(operation), configuration_hash='0' * 64)
        queue(child, operation=uuid.UUID(operation), configuration_hash='0' * 64)
        assert gateway.vision_calls == 1
        # The completed child's status-only stub does not block a new operation.
        _, next_operation = queue(child)
        assert next_operation != operation
        db.refresh(job)
        assert job.stage_inputs == before
        second = regeneration.run_regeneration(db, child.id, next_operation)
        assert second['status'] == 'completed', second
        assert gateway.vision_calls == 2
        successor = db.get(QuestionCandidate, uuid.UUID(second['candidate_id']))
        assert successor.status == CandidateStatus.review_required
        assert successor.split_evidence['reparse_operations'] == [operation, next_operation]


@pytest.mark.parametrize('text', [r'$\left(x$', '$x', r'\(x\]', r'\right)x', '$$x$', r'$x$\[y'])
def test_formula_damage_rejected(text):
    from app.services.questions.visual_reparse import validate_math_structure
    with pytest.raises(Exception, match='公式结构'):
        validate_math_structure(text)


@pytest.mark.parametrize('text', [r'$\left(x\right)$', r'\[x\] 与 \(y\)', r'价格\$5，$x$', '$$x$$', 'M(A)    A', r'\left. x \right|'])
def test_formula_structure_preserves_legal_source(text):
    from app.services.questions.visual_reparse import validate_math_structure
    assert validate_math_structure(text) is None


def http_request(method, path, body=None, identity=ADMIN):
    from httpx import ASGITransport, AsyncClient
    from app.main import app
    from app.api.dependencies import get_current_identity
    from app.database import get_async_session
    async def get_db():
        async with TestSessionLocal() as db:
            yield db
    async def run():
        previous = dict(app.dependency_overrides)
        app.dependency_overrides[get_async_session] = get_db
        app.dependency_overrides[get_current_identity] = lambda: identity
        try:
            async with AsyncClient(transport=ASGITransport(app=app), base_url='http://test') as client:
                return await client.request(method, path, json=body)
        finally:
            app.dependency_overrides = previous
    return asyncio.run(run())


def test_preview_http_authorization_unavailable_hash_conflict_and_replay(sessions, tmp_path, monkeypatch):
    from app.api.dependencies import Identity, UserRole
    from app.models import ProcessPolicy
    with sessions() as db:
        job, row, gateway, vision = prepared(db, tmp_path, monkeypatch)
        path = f'/api/v1/question-candidates/{row.id}'
        assert http_request('GET', path + '/reparse-preview', identity=Identity(uuid.uuid4(), UserRole.user)).status_code == 403
        assert http_request('GET', f'/api/v1/question-candidates/{uuid.uuid4()}/reparse-preview').status_code == 404
        before = (row.version, deepcopy(row.split_evidence))
        response = http_request('GET', path + '/reparse-preview')
        assert response.status_code == 200
        p = response.json()
        assert set(p) == {'available', 'reason', 'configuration_hash', 'purpose', 'model_name', 'process_policy_version', 'parameters'}
        assert 'sk-test' not in response.text and 'api_path' not in p['parameters']
        db.refresh(row)
        assert (row.version, row.split_evidence) == before
        body = dict(version=row.version, bundle_hash=row.split_evidence['bundle_hash'], content_hash=row.split_evidence['content_hash'], operation_id=str(uuid.uuid4()))
        assert http_request('POST', path + '/reparse', body).status_code == 400
        assert http_request('POST', path + '/reparse', {**body, 'configuration_hash': 'A'*64}).status_code == 422
        policy = db.scalar(select(ProcessPolicy).where(ProcessPolicy.purpose == SECONDARY_REVIEW_PURPOSE))
        policy.parameters = {'thinking_level': 'off'}
        policy.version += 1
        db.commit()
        assert http_request('POST', path + '/reparse', {**body, 'configuration_hash': p['configuration_hash']}).status_code == 409
        db.refresh(row)
        assert 'regeneration' not in row.split_evidence
        body['configuration_hash'] = preview(row.id)['configuration_hash']
        assert http_request('POST', path + '/reparse', body).status_code == 200
        # Already registered operation may omit hash and use stale version/tokens.
        vision.is_enabled = False
        db.commit()
        assert http_request('POST', path + '/reparse', {k:v for k,v in body.items() if k != 'configuration_hash'}).status_code == 200
        assert not preview(row.id)['available']
        assert gateway.vision_calls == 0


@pytest.mark.parametrize('unavailable', ['disabled', 'provider', 'revoked', 'images', 'output', 'missing-policy', 'missing'])
def test_preview_and_outbound_reject_unavailable_model_or_budget(sessions, tmp_path, monkeypatch, unavailable):
    from app.models import ModelProvider, ModelProviderModel, ProcessPolicy, ModelBindingStatus
    from datetime import datetime, timezone
    with sessions() as db:
        job, row, gateway, vision = prepared(db, tmp_path, monkeypatch)
        # Queue first so the same constraint is also exercised at the outbound gate.
        _, operation = queue(row)
        revision = db.get(ModelProviderRevision, vision.provider_revision_id)
        if unavailable == 'disabled':
            vision.is_enabled = False
        elif unavailable == 'provider':
            db.get(ModelProvider, vision.provider_id).is_enabled = False
        elif unavailable == 'revoked':
            revision.revoked_at = datetime.now(timezone.utc)
        elif unavailable == 'images':
            revision.model_configs = [{**v, 'supports_images': False} for v in revision.model_configs]
        elif unavailable == 'output':
            # 输出上限按模型热读取：唯一来源是提供方模型条目；旧绑定/版本里的值不参与决策，
            # 这里刻意把它设成合法值，确保失败只可能来自热读取的容量。
            revision.model_configs = [{**v, 'max_output_tokens': 32768} for v in revision.model_configs]
            runtime = db.scalar(select(ModelProviderModel).where(
                ModelProviderModel.provider_id == vision.provider_id,
                ModelProviderModel.model_id == vision.model_name,
            ))
            assert runtime is not None
            runtime.max_output_tokens = 0
        elif unavailable == 'missing-policy':
            policy = db.scalar(select(ProcessPolicy).where(ProcessPolicy.purpose == SECONDARY_REVIEW_PURPOSE))
            policy.parameters = {}
        else:
            vision.status = ModelBindingStatus.retired
        db.commit()
        # Use another untouched candidate to preview current configuration.
        peer = active(db, job)[1]
        p = preview(peer.id)
        assert p['available'] is False and p['reason']
        assert p['configuration_hash'] is None and p['parameters'] is None
        if unavailable == 'output':
            # 只有热读取的容量不可用，原因必须指向真实输出上限而不是旧绑定值。
            assert '最大输出 tokens' in p['reason']
        body = dict(version=peer.version, bundle_hash=peer.split_evidence['bundle_hash'],
                    content_hash=peer.split_evidence['content_hash'], operation_id=str(uuid.uuid4()),
                    configuration_hash='0'*64)
        assert http_request('POST', f'/api/v1/question-candidates/{peer.id}/reparse', body).status_code == 409
        outcome = regeneration.run_regeneration(db, row.id, operation)
        # 4befb1b1 改为热读取当前流程策略与活跃绑定：排队后策略缺失同样在出站前拦截且不消耗调用权。
        assert outcome['status'] == 'failed', outcome
        assert gateway.vision_calls == 0
        db.refresh(row)
        assert row.split_evidence['regeneration']['outbound']['used'] is False


def valid_raw(bundle):
    return {'question_key': bundle['question_key'], 'stem_markdown': 'M(A)    M(A) $x$',
            'options': [], 'answer': '', 'solution': '', 'formulas': [], 'figure_refs': [],
            'source_refs': {'stem_markdown': [p['part_id'] for p in bundle['parts'] if p['role'] in {'question', 'shared'}], 'answer': [], 'solution': []}, 'problems': []}


@pytest.mark.parametrize('damage', ['formula', 'options', 'formulas', 'source', 'schema', 'timeout', 'upstream_business'])
def test_invalid_results_never_replace_source_and_budget_is_not_refunded(sessions, tmp_path, monkeypatch, damage):
    from app.utils.errors import BusinessError, ErrorCode
    with sessions() as db:
        job, row, gateway, _ = prepared(db, tmp_path, monkeypatch)
        original = (row.stem_text, row.source_order, row.status)
        _, operation = queue(row)
        calls = []
        def bad(bundle, images, messages):
            calls.append(1)
            with sessions() as other:
                current = other.get(QuestionCandidate, row.id)
                assert current.split_evidence['regeneration']['outbound']['used'] is True
                assert regeneration.run_regeneration(other, row.id, operation)['status'] == 'running'
            raw = valid_raw(bundle)
            if damage == 'formula':
                raw['stem_markdown'] = r'$\left(x$'
            elif damage == 'options':
                raw['options'] = [{'label': 'A', 'text': '$x'}]
            elif damage == 'formulas':
                raw['formulas'] = [r'\right)']
            elif damage == 'source':
                raw['source_refs']['stem_markdown'] = ['another-question']
            elif damage == 'schema':
                return {'invalid_response': 'token=secret https://secret.invalid'}
            elif damage == 'timeout':
                raise TimeoutError('token=secret https://secret.invalid')
            else:
                raise BusinessError(ErrorCode.VALIDATION_ERROR, 'token=secret https://secret.invalid')
            return raw
        outcome = regeneration.run_regeneration(db, row.id, operation, extractor=bad)
        assert outcome['status'] == 'failed', outcome
        assert 'secret' not in str(outcome)
        db.refresh(row)
        assert (row.stem_text, row.source_order, row.status) == original
        assert row.split_evidence['regeneration']['outbound']['used'] is True
        assert len(active(db, job)) == 2
        assert regeneration.run_regeneration(db, row.id, operation)['status'] == 'failed'
        assert calls == [1] and gateway.vision_calls == 0


@pytest.mark.parametrize('when', ['queued', 'preflight', 'late'])
@pytest.mark.parametrize('change', ['cancel', 'version', 'content', 'bundle'])
def test_stale_operation_gates_before_call_and_after_response(sessions, tmp_path, monkeypatch, when, change):
    from app.services.imports import question_source_bundle
    with sessions() as db:
        job, row, _, _ = prepared(db, tmp_path, monkeypatch)
        original_order = row.source_order
        _, operation = queue(row)
        def mutate():
            with sessions() as other:
                if change == 'cancel':
                    other.get(ImportJob, job.id).cancel_requested = True
                else:
                    current = other.get(QuestionCandidate, row.id)
                    if change == 'content':
                        current.stem_text = '人工编辑，不能被迟到结果覆盖'
                    elif change == 'bundle':
                        current.split_evidence = {**current.split_evidence, 'bundle_hash': '0'*64}
                    else:
                        current.version += 1
                other.commit()
        if when == 'queued':
            mutate()
        elif when == 'preflight':
            reader = question_source_bundle.read_bundle_materials
            def reading(*args):
                materials = reader(*args)
                mutate()
                return materials
            monkeypatch.setattr(question_source_bundle, 'read_bundle_materials', reading)
        calls = []
        def invoke(bundle, images, messages):
            calls.append(1)
            if when == 'late':
                mutate()
            return valid_raw(bundle)
        outcome = regeneration.run_regeneration(db, row.id, operation, extractor=invoke)
        assert outcome['status'] == 'failed', outcome
        assert len(calls) == (1 if when == 'late' else 0)
        db.refresh(row)
        assert row.source_order == original_order
        assert row.split_evidence['regeneration']['outbound']['used'] is (when == 'late')


def test_timeout_recovery_and_late_result_do_not_restore_call_right(sessions, tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    with sessions() as db:
        job, row, _, _ = prepared(db, tmp_path, monkeypatch)
        _, operation = queue(row)
        def interrupted(bundle, images, messages):
            raise SystemExit('simulated worker crash after reservation')
        with pytest.raises(SystemExit):
            regeneration.run_regeneration(db, row.id, operation, extractor=interrupted)
        db.rollback()
        db.refresh(row)
        assert row.split_evidence['regeneration']['outbound']['used'] is True
        request = deepcopy(row.split_evidence['regeneration'])
        request['started_at'] = (datetime.now(timezone.utc) - timedelta(seconds=regeneration.RUN_LEASE_SECONDS+1)).isoformat()
        row.split_evidence = {**row.split_evidence, 'regeneration': request}
        db.commit()
        assert regeneration.recoverable_requests(db) == []
        assert regeneration.run_regeneration(db, row.id, operation)['status'] == 'failed'
        db.refresh(row)
        assert row.split_evidence['regeneration']['outbound']['used'] is True
        # An explicit new operation (not retransmission) may consume a new right.
        _, another = queue(row)
        assert another != operation


def test_current_switch_does_not_change_frozen_model_or_process(sessions, tmp_path, monkeypatch):
    from app.models import ModelBindingStatus, ModelProvider, ProcessPolicy
    from app.services.imports import recognition_execution
    with sessions() as db:
        job, row, _, vision = prepared(db, tmp_path, monkeypatch)
        p = preview(row.id)
        _, operation = queue(row)
        policy = db.scalar(select(ProcessPolicy).where(ProcessPolicy.purpose == SECONDARY_REVIEW_PURPOSE))
        policy.parameters = {'thinking_level': 'off'}
        policy.version += 1
        vision.status = ModelBindingStatus.retired
        db.flush()
        provider = db.get(ModelProvider, vision.provider_id)
        revision = db.get(ModelProviderRevision, vision.provider_revision_id)
        ensure_provider_model(db, provider, 'test/new-vision', supports_images=True)
        revision.model_configs = [
            *list(revision.model_configs or []),
            {'id': 'test/new-vision', 'supports_images': True, 'supports_chat': True, 'max_output_tokens': 32768},
        ]
        new = _binding(provider, revision, SECONDARY_REVIEW_PURPOSE, 3201, images=True)
        new.model_name = 'test/new-vision'
        db.add(new)
        db.commit()
        calls = []
        def invoke(model, messages, *, purpose):
            calls.append((model, purpose))
            # Return a fixture response through the normal visual gateway parser.
            from tests.mineru_region_fixtures import _visual_result, _visual_payload, _message_text
            _, parts = _visual_payload(messages)
            return _visual_result(_message_text(messages, 'user'), parts)
        monkeypatch.setattr(recognition_execution, 'call_json', invoke)
        outcome = regeneration.run_regeneration(db, row.id, operation)
        assert outcome['status'] == 'completed', outcome
        model, purpose = calls[0]
        assert len(calls) == 1 and purpose == SECONDARY_REVIEW_PURPOSE
        # 4befb1b1 支持排队与运行中任务热切换至当前活跃绑定与最新流程策略。
        assert model.binding_id == new.id and model.model_name == 'test/new-vision'
        assert model.thinking_level == 'off'
        assert model.timeout_seconds == p['parameters']['timeout_seconds']
        assert model.max_input_chars == p['parameters']['max_input_chars']
        assert model.max_output_tokens == p['parameters']['max_output_tokens']


@pytest.mark.parametrize('legacy_kind', ['mineru_reparse', 'repair'])
def test_legacy_queued_and_paper_repair_routes_keep_mineru_then_text(sessions, tmp_path, monkeypatch, legacy_kind):
    from app.services.imports import mineru_reuse
    with sessions() as db:
        job, row, gateway, _ = prepared(db, tmp_path, monkeypatch)
        _, operation = queue(row)
        db.refresh(row)
        request = deepcopy(row.split_evidence['regeneration'])
        request['kind'] = legacy_kind
        for key in ('configuration_hash', 'operation_snapshot', 'outbound'):
            request.pop(key)
        row.split_evidence = {**row.split_evidence, 'regeneration': request, 'rejection_reason': '旧路线审核建议'}
        if legacy_kind == 'repair':
            row.status = CandidateStatus.rejected
        db.flush()
        request = deepcopy(request)
        request['source_version'] = row.version  # account for this legacy fixture write
        row.split_evidence = {**row.split_evidence, 'regeneration': request}
        db.commit()
        calls = []
        def reparse(db, job, bundle, **kw):
            calls.append('mineru')
            return {'parts': [{'part_id': bundle['parts'][0]['part_id'], 'role': 'question', 'markdown': '保留旧路线'}]}
        monkeypatch.setattr(mineru_reuse, 'reparse_content', reparse)
        before = len(gateway.text_calls)
        outcome = regeneration.run_regeneration(db, row.id, operation)
        assert outcome['status'] == 'completed', outcome
        assert calls == ['mineru'] and len(gateway.text_calls) == before+1 and gateway.vision_calls == 0
        child = db.get(QuestionCandidate, uuid.UUID(outcome['candidate_id']))
        assert child.split_evidence['reuse']['status'] == 'reparse_completed'
        if legacy_kind == 'repair':
            db.refresh(row)
            assert row.status == CandidateStatus.rejected


@pytest.mark.parametrize('broken', ['missing', 'hash', 'order', 'total_budget', 'text_budget'])
def test_input_integrity_and_budgets_fail_before_reservation(sessions, tmp_path, monkeypatch, broken):
    from app.services.imports import question_source_bundle, limits
    from app.services.questions import visual_reparse
    with sessions() as db:
        job, row, gateway, _ = prepared(db, tmp_path, monkeypatch)
        if broken == 'text_budget':
            monkeypatch.setattr(visual_reparse, 'INSTRUCTION', '核' * 64001)
        _, operation = queue(row, reason='审核建议' * 300 if broken == 'text_budget' else '人工仅重解析本题')
        reader = question_source_bundle.read_bundle_materials
        def reading(*args):
            pdf, images = reader(*args)
            if broken == 'missing':
                images = images[:-1]
            elif broken == 'hash':
                images[0] = images[0] + b'corrupt'
            elif broken == 'order':
                assert len(images) > 1
                images = list(reversed(images))
            return pdf, images
        monkeypatch.setattr(question_source_bundle, 'read_bundle_materials', reading)
        if broken == 'total_budget':
            monkeypatch.setattr(limits, 'MAX_QUESTION_IMAGE_BYTES', 1)
        outcome = regeneration.run_regeneration(db, row.id, operation)
        assert outcome['status'] == 'failed', outcome
        db.refresh(row)
        assert row.split_evidence['regeneration']['outbound']['used'] is False
        assert gateway.vision_calls == 0


def test_all_image_roles_order_and_base64_is_not_text_budget(monkeypatch):
    from types import SimpleNamespace
    import base64
    from app.schemas.process_policy import parameter_defaults
    from app.services.questions import visual_reparse as visual
    from app.services.imports import question_source_bundle
    images = [b'\x89PNG\r\n\x1a\n' + bytes([i])*20000 for i in range(4)]
    roles = ['question', 'shared', 'answer', 'solution']
    bundle = {'question_key': 'q6', 'question_no': '6', 'bundle_hash': 'a'*64,
        'answer_state': 'selected', 'solution_state': 'selected', 'figure_assets': [],
        'parts': [{'part_id': f'p{i}', 'role': role, 'page_no': i+1, 'image_sha256': hashlib.sha256(images[i]).hexdigest()} for i,role in enumerate(roles)]}
    parameters = {**parameter_defaults(VISION_PURPOSE), 'max_input_chars': 3000}
    snapshot = {'supports_images': True, 'requested_purpose': VISION_PURPOSE,
                'process_policy_version': 1, 'request_parameters': parameters}
    candidate = SimpleNamespace(id=uuid.uuid4(), version=7, split_evidence={'regeneration': {
        'id': str(uuid.uuid4()), 'operation_snapshot': snapshot, 'configuration_hash': visual.digest(snapshot), 'input_fingerprint': 'f'*64}})
    monkeypatch.setattr(question_source_bundle, 'read_bundle_materials', lambda *a: (b'', images))
    calls = []
    monkeypatch.setattr(visual, 'reserve_call', lambda *a, **k: calls.append('reserved'))
    def invoke(actual, actual_images, messages):
        assert calls == ['reserved'] and actual_images == images
        blocks = messages[0]['content']
        assert len(blocks) == 5
        assert [base64.b64decode(b['image_url']['url'].split(',')[1]) for b in blocks[1:]] == images
        text = blocks[0]['text']
        positions = [text.index(f'part_id: p{i} role: {role}') for i, role in enumerate(roles)]
        assert positions == sorted(positions)
        assert len(text) <= parameters['max_input_chars'] < len(str(messages))
        raw = valid_raw(bundle)
        raw.update(answer='$1$', solution='$x=1$')
        raw['source_refs'].update(answer=['p2'], solution=['p3'])
        return raw
    result = visual.recognize(SimpleNamespace(), SimpleNamespace(id=uuid.uuid4(), stage_inputs={'source_edition': 'annotated'}), bundle, 6, '按原文忠实转写', candidate, extractor=invoke)
    assert result['stem_markdown'] == 'M(A)    M(A) $x$'
    assert [p['role'] for p in result['part_refs']] == roles
    assert result['answer'] == '$1$' and result['solution'] == '$x=1$'


def test_model_revoked_during_image_preparation_prevents_outbound(sessions, tmp_path, monkeypatch):
    from datetime import datetime, timezone
    from app.services.imports import question_source_bundle
    with sessions() as db:
        job, row, gateway, vision = prepared(db, tmp_path, monkeypatch)
        _, operation = queue(row)
        reader = question_source_bundle.read_bundle_materials
        def reading(*args):
            materials = reader(*args)
            with sessions() as other:
                other.get(ModelProviderRevision, vision.provider_revision_id).revoked_at = datetime.now(timezone.utc)
                other.commit()
            return materials
        monkeypatch.setattr(question_source_bundle, 'read_bundle_materials', reading)
        outcome = regeneration.run_regeneration(db, row.id, operation)
        assert outcome['status'] == 'failed' and gateway.vision_calls == 0
        db.refresh(row)
        assert not row.split_evidence['regeneration']['outbound']['used']


def test_lease_expires_while_model_is_returning_no_late_publish(sessions, tmp_path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    with sessions() as db:
        job, row, _, _ = prepared(db, tmp_path, monkeypatch)
        _, operation = queue(row)
        def invoke(bundle, images, messages):
            with sessions() as other:
                current = other.get(QuestionCandidate, row.id)
                request = deepcopy(current.split_evidence['regeneration'])
                request['started_at'] = (datetime.now(timezone.utc)-timedelta(hours=1)).isoformat()
                current.split_evidence = {**current.split_evidence, 'regeneration': request}
                other.commit()
                assert regeneration.recoverable_requests(other) == []
            return valid_raw(bundle)
        outcome = regeneration.run_regeneration(db, row.id, operation, extractor=invoke)
        assert outcome['status'] == 'stale'
        db.refresh(row)
        assert row.split_evidence['regeneration']['status'] == 'failed'
        assert row.split_evidence['regeneration']['outbound']['used'] is True
        assert len(active(db, job)) == 2


def test_rejected_manual_history_and_failed_operation_evidence_survive_next_operation(sessions, tmp_path, monkeypatch):
    with sessions() as db:
        job, row, _, _ = prepared(db, tmp_path, monkeypatch)
        row.status = CandidateStatus.rejected
        row.split_evidence = {**row.split_evidence, 'rejection_reason': '原人工拒绝建议不得抹掉'}
        db.commit()
        _, operation = queue(row, reason='本轮视觉重解析建议')
        def broken(bundle, *args):
            raw = valid_raw(bundle)
            raw['stem_markdown'] = r'$\left(x$'
            return raw
        assert regeneration.run_regeneration(db, row.id, operation, extractor=broken)['status'] == 'failed'
        db.refresh(row)
        assert row.split_evidence['rejection_reason'] == '原人工拒绝建议不得抹掉'
        request = row.split_evidence['regeneration']
        assert request['reason'] == '本轮视觉重解析建议'
        assert request['result_evidence']['output']['stem_markdown'] == r'$\left(x$'
        _, another = queue(row)
        db.refresh(row)
        assert row.split_evidence['reparse_history'][operation] == request
        assert row.split_evidence['regeneration']['id'] == another


@pytest.mark.parametrize('reply', ['omitted', 'empty', 'partial', 'source_mismatch', 'unknown_id', 'missing_resource', 'invalid_role'])
def test_visual_reparse_preserves_confirmed_figures_and_validates_resources(monkeypatch, reply):
    from types import SimpleNamespace
    from app.schemas.process_policy import parameter_defaults
    from app.services.questions import visual_reparse as visual
    from app.services.imports import question_source_bundle
    from app.services.imports.stages.extract import _figure_values
    from app.services.imports.stages.prepare_pdf import ImportStageError

    images = [b'\x89PNG\r\n\x1a\n' + bytes([i]) * 100 for i in range(2)]
    bundle = {'question_key': 'q6', 'question_no': '6', 'bundle_hash': 'a'*64,
        'answer_state': 'source_absent', 'solution_state': 'selected',
        'parts': [{'part_id': f'p{i}', 'role': role, 'page_no': i+1, 'image_sha256': hashlib.sha256(images[i]).hexdigest()} for i, role in enumerate(['question', 'solution'])],
        'figure_assets': [{'figure_id': f'f{i}', 'source_part_id': f'p{i}', 'artifact_id': str(uuid.uuid4()), 'sha256': 'b'*64, 'path': f'/api/v1/question-candidates/q6/figures/f{i}'} for i in range(2)]}
    snapshot = {'supports_images': True, 'requested_purpose': VISION_PURPOSE,
        'process_policy_version': 1, 'request_parameters': parameter_defaults(VISION_PURPOSE)}
    candidate = SimpleNamespace(id=uuid.uuid4(), version=7, split_evidence={'regeneration': {
        'id': str(uuid.uuid4()), 'operation_snapshot': snapshot, 'configuration_hash': visual.digest(snapshot), 'input_fingerprint': 'f'*64}})
    monkeypatch.setattr(question_source_bundle, 'read_bundle_materials', lambda *a: (b'', images))
    calls = []
    monkeypatch.setattr(visual, 'reserve_call', lambda *a, **k: calls.append('reserve'))
    def invoke(*args):
        calls.append('vision')
        raw = valid_raw(bundle)
        raw['source_refs'] = {'stem_markdown': ['p0'], 'answer': [], 'solution': ['p1']}
        if reply == 'omitted':
            raw.pop('figure_refs')
        elif reply == 'partial':
            raw['figure_refs'] = [{'figure_id': 'f0', 'source_part_id': 'p0', 'role': 'solution'}]
        elif reply == 'source_mismatch':
            raw['figure_refs'] = [{'figure_id': 'f0', 'source_part_id': 'p1'}]
        elif reply == 'unknown_id':
            raw['figure_refs'] = [{'figure_id': 'not-confirmed', 'source_part_id': 'p0'}]
        elif reply == 'missing_resource':
            bundle['figure_assets'][1]['artifact_id'] = None
        elif reply == 'invalid_role':
            raw['figure_refs'] = [{'figure_id': 'f0', 'source_part_id': 'p0', 'role': 'unknown'}]
        return raw
    def run():
        return visual.recognize(SimpleNamespace(), SimpleNamespace(id=uuid.uuid4(), stage_inputs={'source_edition': 'annotated'}), bundle, 6, '', candidate, extractor=invoke)
    if reply in {'source_mismatch', 'unknown_id', 'missing_resource', 'invalid_role'}:
        with pytest.raises(ImportStageError):
            run()
    else:
        result = run()
        figures = _figure_values(result, candidate.id)
        assert len(figures) == 2
        assert [figure['role'] for figure in figures] == ['stem', 'solution']
        assert result['reuse']['output']['figure_refs'] == result['figure_refs']
        assert 'solution_expected_missing' not in result['problems']
    assert calls == ['reserve', 'vision']


def test_visual_figure_resource_failure_retains_original_candidate(sessions, tmp_path, monkeypatch):
    with sessions() as db:
        job, row, gateway, _ = prepared(db, tmp_path, monkeypatch)
        _, operation = queue(row)
        old_id, old_stem = row.id, row.stem_text
        calls = []
        def invoke(bundle, *_):
            calls.append('vision')
            # Model a confirmed but unusable resource in the local material boundary.
            bundle['figure_assets'] = [{'figure_id': 'f1', 'source_part_id': bundle['parts'][0]['part_id'], 'artifact_id': None, 'sha256': 'b'*64, 'path': '/api/v1/missing-figure'}]
            return valid_raw(bundle)
        outcome = regeneration.run_regeneration(db, row.id, operation, extractor=invoke)
        assert outcome['status'] == 'failed'
        assert '确认配图资源或归属不完整' in outcome['error']
        db.refresh(row)
        assert row.id == old_id and row.stem_text == old_stem and row.status == CandidateStatus.review_required
        assert row.split_evidence['regeneration']['outbound']['used'] is True
        assert calls == ['vision']
        assert regeneration.run_regeneration(db, row.id, operation)['status'] == 'failed'
        assert calls == ['vision'] and gateway.vision_calls == 0


def _vision_snapshot(*, purpose=SECONDARY_REVIEW_PURPOSE, **overrides):
    """按产品冻结顺序造一份重解析快照：流程参数 + api_path + 热读取的运行期容量。"""
    from app.schemas.process_policy import parameter_defaults
    from app.services.settings.model_capabilities import RUNTIME_FIELDS

    policy = parameter_defaults(purpose)
    parameters = {
        **policy,
        'api_path': '/chat/completions',
        'context_window': 128000,
        'max_output_tokens': 4096,
        'default_thinking_level': None,
        'thinking_levels': [],
        'supports_reasoning': True,
    }
    assert set(parameters) == set(policy) | {'api_path'} | set(RUNTIME_FIELDS)
    snapshot = {
        'binding_id': str(uuid.uuid4()), 'config_version': 3, 'purpose': purpose,
        'requested_purpose': purpose, 'model_name': f'test/{purpose}',
        'supports_images': True, 'shared_from': None,
        'provider_id': str(uuid.uuid4()), 'provider_version': 1,
        'process_policy_version': 2, 'request_parameters': parameters,
    }
    snapshot.update(overrides)
    return snapshot


def test_snapshot_with_hot_read_capacity_previews_and_keeps_runtime_fields_hashed():
    """运行期容量/思考参数随快照冻结：合法快照可预览，且仍然参与配置摘要。"""
    snapshot = _vision_snapshot()
    before = deepcopy(snapshot)
    check_snapshot(snapshot)
    assert snapshot == before  # 校验不改写（也不裁剪）输入快照
    hash_value = digest(snapshot)
    assert isinstance(hash_value, str) and len(hash_value) == 64
    assert digest(snapshot) == hash_value  # 同一份快照哈希稳定
    # 运行期字段仍在哈希里：容量、思考能力与默认思考级别变化都必须改变摘要。
    for key, value in (
        ('max_output_tokens', 8192),
        ('context_window', 64000),
        ('supports_reasoning', False),
        ('default_thinking_level', 'high'),
        ('thinking_levels', ['low', 'high']),
    ):
        changed = _vision_snapshot(
            request_parameters={**snapshot['request_parameters'], key: value}
        )
        check_snapshot(changed)
        assert digest(changed) != hash_value


@pytest.mark.parametrize('broken, message', [
    ({'extra_field': 1}, '存在未知字段或只读执行约束冲突'),
    ({'temperature': 0.5}, '存在未知字段或只读执行约束冲突'),
    ({'max_attempts': 2}, '存在未知字段或只读执行约束冲突'),
    ({'prompt_version': 'split-v3'}, '存在未知字段或只读执行约束冲突'),
    ({'timeout_seconds': 1}, '存在未知字段或只读执行约束冲突'),
    ({'max_input_chars': None}, '流程参数超出允许范围'),
])
def test_snapshot_still_rejects_unknown_fields_and_readonly_constraints(broken, message):
    """排除运行期字段不等于放宽流程参数校验：未知字段、只读约束与越界仍然拒绝。"""
    from app.utils.errors import BusinessError

    snapshot = _vision_snapshot()
    snapshot['request_parameters'] = {**snapshot['request_parameters'], **broken}
    with pytest.raises(BusinessError) as error:
        check_snapshot(snapshot)
    assert message in error.value.message


def test_snapshot_still_rejects_incomplete_policy_or_model_boundary():
    """流程参数缺失、图片能力或用途/版本不完整时仍然不可预览。"""
    from app.utils.errors import BusinessError

    parameters = dict(_vision_snapshot()['request_parameters'])
    del parameters['max_input_chars']
    incomplete = _vision_snapshot(request_parameters=parameters)
    with pytest.raises(BusinessError, match='二次审核模型流程参数不完整'):
        check_snapshot(incomplete)
    with pytest.raises(BusinessError, match='二次审核模型必须明确支持图片'):
        check_snapshot(_vision_snapshot(supports_images=False))
    with pytest.raises(BusinessError, match='二次审核模型流程快照不完整'):
        check_snapshot(_vision_snapshot(requested_purpose='question_extract_text'))
    with pytest.raises(BusinessError, match='二次审核模型流程快照不完整'):
        check_snapshot(_vision_snapshot(process_policy_version=None))


def test_reparse_preview_requires_enabled_secondary_review_and_never_falls_back(sessions, tmp_path, monkeypatch):
    """即使视觉识别模型已启用，二次审核模型未配置或停用时单题重解析也必须明确拒绝且不静默回退。"""
    with sessions() as db:
        job, row, _, secondary = prepared(db, tmp_path, monkeypatch)
        secondary.is_enabled = False
        db.commit()
        disabled = preview(row.id)
        assert disabled['available'] is False
        assert disabled['purpose'] == SECONDARY_REVIEW_PURPOSE
        assert '二次审核模型已停用' in disabled['reason']

        db.delete(secondary)
        db.commit()
        missing = preview(row.id)
        assert missing['available'] is False
        assert missing['purpose'] == SECONDARY_REVIEW_PURPOSE
        assert '配置并启用二次审核模型' in missing['reason']


def test_model_context_and_historical_vision_snapshot_compatibility():
    """二次审核模型调用携带对应角色用于流控/备选校验；已冻结的历史视觉快照仍可兼容执行。"""
    from types import SimpleNamespace
    from app.services.imports.stages.extract import _model_context
    from app.services.questions.visual_reparse import apply_candidate_metadata

    model = SimpleNamespace(provider_id=uuid.uuid4(), binding_id=uuid.uuid4(), revision_id=uuid.uuid4())
    assert _model_context(model, SECONDARY_REVIEW_PURPOSE).role == SECONDARY_REVIEW_PURPOSE
    assert _model_context(model, VISION_PURPOSE).role == VISION_PURPOSE

    historical = _vision_snapshot(purpose=VISION_PURPOSE)
    assert check_snapshot(historical) == VISION_PURPOSE
    child = SimpleNamespace(split_evidence={}, splitting_metrics=None)
    apply_candidate_metadata(child, {'reuse': {'operation_snapshot': historical}})
    assert child.split_evidence['model']['purpose'] == VISION_PURPOSE
