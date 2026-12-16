from copy import deepcopy
from types import SimpleNamespace
import uuid

import pytest
from sqlalchemy import select

from app.models import AuditEvent, ImportBatch, ImportBatchItem, ImportBatchItemStatus, ImportJob, ImportJobStatus, ImportJobType, Paper
from app.models.process_policy import ProcessPolicy
from app.services.imports.submission import refresh_zjw_source_title
from app.services.imports.zjw_discovery import DiscoveredPaper
from app.services.imports import batch_config_refresh as refresh
from app.services.imports.batch_execution import advance_batch
from app.services.imports.recognition import PIPELINE_ZJW_QUESTION, freeze_region_selection
from app.utils.errors import BusinessError
from tests.conftest import TestSessionLocal
from tests.test_ai_review_config import _patch_credentials
from tests.test_import_batch_execution import identity, manifest as _manifest, sync_factory as _sync_factory

manifest = _manifest
sync_factory = _sync_factory


@pytest.mark.asyncio
async def test_batch_preview_uses_zjw_review_level_and_preserves_original_snapshot(manifest, monkeypatch):
    _patch_credentials(monkeypatch)
    async with TestSessionLocal() as db:
        batch = await db.get(ImportBatch, manifest)
        frozen = await freeze_region_selection(db, None, version=PIPELINE_ZJW_QUESTION, source_edition="student")
        batch.input_payload = {**batch.input_payload, **frozen}
        original = deepcopy(batch.input_payload)
        policy = await db.scalar(select(ProcessPolicy).where(
            ProcessPolicy.purpose == "question_review",
        ))
        policy.parameters = {**policy.parameters, "pdf_thinking_level": "medium", "zjw_thinking_level": "low"}
        await db.commit()

    async with TestSessionLocal() as db:
        preview = await refresh.preview_batch_config_refresh(db, batch_id=manifest, identity=identity)
        assert preview["current_error"] is None and preview["confirmation_token"], preview
        for section, level in (("original", "off"), ("current", "low")):
            values = {row["key"]: row for row in preview[section]["values"]}
            assert values["ai_review.binding.thinking_level"]["label"] == "组卷网审核思考强度"
            assert values["ai_review.binding.thinking_level"]["value"] == level
        assert (await db.get(ImportBatch, manifest)).input_payload == original


@pytest.mark.asyncio
async def test_preview_save_is_explicit_and_only_never_started(manifest, sync_factory, monkeypatch):
    async with TestSessionLocal() as db:
        batch = await db.get(ImportBatch, manifest)
        items = list(await db.scalars(select(ImportBatchItem).where(ImportBatchItem.batch_id == manifest).order_by(ImportBatchItem.source_order)))
        items[0].status = ImportBatchItemStatus.queued
        items[1].status = ImportBatchItemStatus.queued
        items[2].status = ImportBatchItemStatus.failed
        db.add(ImportJob(batch_id=manifest, paper_id=items[1].paper_id, job_type=ImportJobType.initial_import, status=ImportJobStatus.failed, stage_inputs={}))
        await db.commit()
        baseline = deepcopy(batch.input_payload)
        ids = [item.id for item in items]

    async def current(_db, original, _pipeline):
        return {**deepcopy(original), 'configuration_mode': 'current', 'extract_prompt_version': 'new-revision'}
    monkeypatch.setattr(refresh, 'current_config', current)
    async with TestSessionLocal() as db:
        preview = await refresh.preview_batch_config_refresh(db, batch_id=manifest, identity=identity)
        assert preview['eligible_count'] == 1 and preview['confirmation_token']
        assert (await db.get(ImportBatch, manifest)).input_payload == baseline
    async with TestSessionLocal() as db:
        result = await refresh.refresh_batch_execution_config(db, batch_id=manifest, identity=identity, version=preview['version'], confirmation_token=preview['confirmation_token'])
        assert result.execution_status.value == 'idle'
        registry = result.input_payload['pending_execution_configs']
        assert list(registry['items']) == [str(ids[0])]
        assert refresh.item_execution_payload(result.input_payload, ids[0])['extract_prompt_version'] == 'new-revision'
        assert refresh.item_execution_payload(result.input_payload, ids[1]).get('extract_prompt_version') != 'new-revision'
        assert refresh.item_execution_payload(result.input_payload, ids[2]).get('extract_prompt_version') != 'new-revision'
        assert await db.scalar(select(AuditEvent.id).where(AuditEvent.entity_id == manifest, AuditEvent.action == 'import.batch_execution_config_refreshed'))
    async with TestSessionLocal() as db:
        with pytest.raises(BusinessError):
            await refresh.refresh_batch_execution_config(db, batch_id=manifest, identity=identity, version=preview['version'], confirmation_token=preview['confirmation_token'])


@pytest.mark.asyncio
async def test_selected_missing_vector_fails_only_selected_item(manifest, sync_factory):
    from tests.test_import_batch_execution import start
    async with TestSessionLocal() as db:
        batch = await db.get(ImportBatch, manifest)
        item = await db.scalar(select(ImportBatchItem).where(ImportBatchItem.batch_id == manifest).order_by(ImportBatchItem.source_order))
        selection = deepcopy(batch.input_payload)
        selection['embedding_binding_snapshot']['binding_id'] = str(uuid.uuid4())
        batch.input_payload = {**batch.input_payload, 'pending_execution_configs': {'snapshots': {'1': selection}, 'items': {str(item.id): '1'}}}
        await db.commit()
    await start(manifest)
    with sync_factory() as db:
        assert advance_batch(db, manifest) is None
        item = db.get(ImportBatchItem, item.id)
        assert item.status == ImportBatchItemStatus.failed
        assert db.get(ImportBatch, manifest).execution_status.value == 'paused'
        assert item.error_code == 'SNAPSHOT_EXPIRED'


@pytest.mark.asyncio
async def test_missing_baseline_does_not_block_valid_assigned_item(manifest, sync_factory):
    from tests.test_import_batch_execution import start
    async with TestSessionLocal() as db:
        batch = await db.get(ImportBatch, manifest)
        items = list(await db.scalars(select(ImportBatchItem).where(ImportBatchItem.batch_id == manifest).order_by(ImportBatchItem.source_order)))
        selection = deepcopy(batch.input_payload)
        baseline = deepcopy(batch.input_payload)
        baseline['embedding_binding_snapshot']['binding_id'] = str(uuid.uuid4())
        old = deepcopy(selection)
        old['embedding_binding_snapshot']['binding_id'] = str(uuid.uuid4())
        batch.input_payload = {**baseline, 'pending_execution_configs': {'snapshots': {'old': old, 'new': selection}, 'items': {str(item.id): 'new' for item in items}}}
        await db.commit()
    await start(manifest)
    with sync_factory() as db:
        job_id = advance_batch(db, manifest)
        assert job_id is not None
        job = db.get(ImportJob, job_id)
        assert job.stage_inputs['embedding_binding_snapshot'] == selection['embedding_binding_snapshot']


def test_source_title_refresh_preserves_manual_and_rejects_badges():
    def discovered(title):
        return DiscoveredPaper('https://example.test/123', 'https://example.test/123', '123', title, None)
    existing = Paper(paper_title='旧标题', source_title='旧标题', subject='math')
    refresh_zjw_source_title(existing, discovered('新标题'))
    assert (existing.paper_title, existing.source_title) == ('新标题', '新标题')
    existing.paper_title = '人工标题'
    refresh_zjw_source_title(existing, discovered('另一个来源标题'))
    assert (existing.paper_title, existing.source_title) == ('人工标题', '另一个来源标题')
    refresh_zjw_source_title(existing, discovered('高考真题'))
    assert (existing.paper_title, existing.source_title) == ('人工标题', '另一个来源标题')


@pytest.mark.asyncio
async def test_failed_items_refresh_only_when_explicit(manifest, sync_factory, monkeypatch):
    async with TestSessionLocal() as db:
        items = list(await db.scalars(select(ImportBatchItem).where(ImportBatchItem.batch_id == manifest).order_by(ImportBatchItem.source_order)))
        items[0].status = ImportBatchItemStatus.queued
        items[1].status = ImportBatchItemStatus.failed
        items[2].status = ImportBatchItemStatus.failed
        db.add(ImportJob(batch_id=manifest, paper_id=items[1].paper_id, job_type=ImportJobType.initial_import, status=ImportJobStatus.failed, stage_inputs={}))
        await db.commit()
        ids = [item.id for item in items]

    async def current(_db, original, _pipeline):
        return {**deepcopy(original), 'configuration_mode': 'current', 'extract_prompt_version': 'new-revision'}
    monkeypatch.setattr(refresh, 'current_config', current)
    async with TestSessionLocal() as db:
        default = await refresh.preview_batch_config_refresh(db, batch_id=manifest, identity=identity)
        assert default['eligible_count'] == 1 and default['failed_count'] == 2
        assert default['include_failed'] is False
        widened = await refresh.preview_batch_config_refresh(db, batch_id=manifest, identity=identity, include_failed=True)
        assert widened['eligible_count'] == 3 and widened['include_failed'] is True
        assert widened['confirmation_token'] != default['confirmation_token']
        # 预览按失败条目重算，但保存没有带上同样的意图时必须拒绝。
        with pytest.raises(BusinessError):
            await refresh.refresh_batch_execution_config(
                db, batch_id=manifest, identity=identity,
                version=widened['version'], confirmation_token=widened['confirmation_token'],
            )
    async with TestSessionLocal() as db:
        result = await refresh.refresh_batch_execution_config(
            db, batch_id=manifest, identity=identity, version=widened['version'],
            confirmation_token=widened['confirmation_token'], include_failed=True,
        )
        registry = result.input_payload['pending_execution_configs']
        assert set(registry['items']) == {str(item_id) for item_id in ids}
        assert refresh.item_execution_payload(result.input_payload, ids[2])['extract_prompt_version'] == 'new-revision'
        event = await db.scalar(select(AuditEvent).where(
            AuditEvent.entity_id == manifest, AuditEvent.action == 'import.batch_execution_config_refreshed',
        ))
        assert event.evidence['include_failed'] is True
        assert sorted(event.evidence['failed_item_ids']) == sorted([str(ids[1]), str(ids[2])])


def test_p2_batch_config_refresh_detects_mixed_original_snapshots():
    """P2-11: 批次中排队条目已刷新而失败条目仍用旧快照时，必须按原配置分组识别。"""
    id_queued = uuid.uuid4()
    id_failed = uuid.uuid4()
    payload = {
        "pipeline_version": "zjw-question-llm-v1",
        "extract_prompt_version": "old-v1",
        "pending_execution_configs": {
            "snapshots": {
                "2": {"pipeline_version": "zjw-question-llm-v1", "extract_prompt_version": "new-v2"},
            },
            "items": {str(id_queued): "2"},
        },
    }
    items = [SimpleNamespace(id=id_queued), SimpleNamespace(id=id_failed)]
    groups = refresh._original_groups(payload, items)
    assert len(groups) == 2
    assert sum(len(group_ids) for _, _, group_ids in groups) == 2
