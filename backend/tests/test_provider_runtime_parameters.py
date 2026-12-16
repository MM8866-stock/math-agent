"""模型配置热更新：真实保存/数据库与假 HTTP 上游，不产生供应商调用。"""

import asyncio
import json
from copy import deepcopy
from unittest.mock import AsyncMock, Mock

from cryptography.fernet import Fernet
import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.config import settings
from app.models import ModelBinding, ModelBindingStatus, ModelProviderModel, ModelProviderRevision
from app.schemas.settings import ModelProviderModelInput, ModelProviderUpdate
from app.services.imports.embedding_snapshot import freeze_embedding_binding_snapshot
from app.services.imports.execution_config import inherit_config
from app.services.imports.llm_question_split import load_active_split_model
from app.services.imports.recognition import _freeze_binding, freeze_region_selection, load_frozen_model
from app.services.questions.embeddings import (
    EmbeddingRepositoryError,
    active_embedding_snapshot,
    resolve_embedding_binding,
)
from app.services.settings.model_capabilities import current_capabilities, runtime_capabilities
from app.services.settings.model_providers import ModelProviderHttpGateway, _model_response, update_model_provider
from app.services.settings.usage_accounting import ModelCallContext
from app.utils.errors import BusinessError, ErrorCode
from tests.committed_support import committed_case, committed_module_baseline  # noqa: F401
from tests.conftest import TEST_DB_SYNC_URL
from tests.test_provider_probe_errors import LocalResolver
from tests.test_crop_model_settings import ADMIN, ADMIN_ID, CHAT_MODEL, EMBEDDING_MODEL, _seed_provider

_uses_business_tables = pytest.mark.usefixtures("committed_case")


@pytest.fixture
def runtime_sessions():
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        yield sessionmaker(bind=engine, expire_on_commit=False)
    finally:
        engine.dispose()


async def setup_model(db):
    provider = await _seed_provider(db)
    revision = await db.scalar(select(ModelProviderRevision).where(ModelProviderRevision.provider_id == provider.id))
    binding = ModelBinding(
        purpose="question_extract_vision", provider_id=provider.id, provider_revision_id=revision.id,
        model_name=CHAT_MODEL, parameters={"max_output_tokens": 256, "context_window": 8192, "api_path": "/chat/completions"},
        config_version=1, status=ModelBindingStatus.active, created_by=ADMIN_ID, updated_by=ADMIN_ID,
    )
    db.add(binding)
    model = await db.scalar(select(ModelProviderModel).where(ModelProviderModel.provider_id == provider.id, ModelProviderModel.model_id == CHAT_MODEL))
    await db.commit()
    return provider, binding, model


async def save_runtime(db, provider, **changes):
    rows = (await db.scalars(select(ModelProviderModel).where(ModelProviderModel.provider_id == provider.id))).all()
    configs = []
    for row in rows:
        values = _model_response(row).model_dump()
        if row.model_id == CHAT_MODEL:
            values.update(changes)
        configs.append(ModelProviderModelInput.model_validate(values))
    result = await update_model_provider(db, provider_id=provider.id,
        body=ModelProviderUpdate(version=provider.version, models=configs), actor=ADMIN, gateway=Mock())
    await db.commit()
    return result


@_uses_business_tables
@pytest.mark.asyncio
async def test_saved_runtime_updates_old_task_without_rebinding(db_session):
    provider, binding, model = await setup_model(db_session)
    snapshot = await _freeze_binding(db_session, "question_split", images=True)
    original = deepcopy(snapshot)
    old_binding = deepcopy(binding.parameters)
    saved = await save_runtime(db_session, provider, context_window=500000, max_output_tokens=128000,
        supports_reasoning=True, thinking_levels=["off", "minimal", "low", "medium", "high", "xhigh", "max"], default_thinking_level="max")
    assert next(item for item in saved.provider.models if item.id == CHAT_MODEL).context_window == 500000
    call = await db_session.run_sync(lambda db: load_frozen_model(db, snapshot, purpose="question_split", images=True))
    assert (call.context_window, call.max_output_tokens, call.default_thinking_level) == (500000, 128000, "max")
    # 4befb1b1 热切换契约：实时加载服务商最新版本 revision（provider.version=2），不改写历史绑定与快照。
    latest_revision = await db_session.scalar(
        select(ModelProviderRevision).where(
            ModelProviderRevision.provider_id == provider.id,
            ModelProviderRevision.provider_version == provider.version,
        )
    )
    assert latest_revision is not None
    assert call.revision_id == latest_revision.id
    assert call.revision_id != binding.provider_revision_id
    assert snapshot == original
    assert binding.parameters == old_binding and binding.config_version == 1
    await db_session.refresh(model)


@_uses_business_tables
@pytest.mark.asyncio
async def test_frozen_snapshot_request_parameters_stay_fingerprintable(db_session):
    """冻结的请求参数带列表型模型能力时，识别输入指纹仍可计算。

    回归：容量与思考级别改为热读取后，快照会带 ``thinking_levels`` 列表；识别输入
    指纹只接受标量时会在提取阶段抛“精识别输入无效”，任务卡在 running 反复重试。
    """

    from app.services.imports.question_source_bundle import _public_binding

    provider, _binding, _model = await setup_model(db_session)
    await save_runtime(db_session, provider, context_window=500000, max_output_tokens=128000,
        supports_reasoning=True, thinking_levels=["high"], default_thinking_level="high")
    snapshot = await _freeze_binding(db_session, "question_split", images=True)
    assert snapshot["request_parameters"]["thinking_levels"] == ["high"]
    assert snapshot["request_parameters"]["max_output_tokens"] == 128000
    public = _public_binding(snapshot)["request_parameters"]
    assert public["thinking_levels"] == ["high"]
    assert public["context_window"] == 500000


@_uses_business_tables
@pytest.mark.asyncio
@pytest.mark.parametrize("style,output_key", [("chat_completions", "max_tokens"), ("responses", "max_output_tokens"), ("anthropic_messages", "max_tokens"), ("google_generative_ai", "maxOutputTokens")])
async def test_every_real_request_uses_latest_model_limit_and_thinking(db_session, runtime_sessions, style, output_key, monkeypatch):
    provider, binding, _ = await setup_model(db_session)
    requests = []
    def respond(request):
        requests.append(json.loads(request.content))
        bodies = {
            "chat_completions": {"choices": [{"message": {"content": "{}"}}]},
            "responses": {"output": [{"type": "message", "content": [{"type": "output_text", "text": "{}"}]}]},
            "anthropic_messages": {"content": [{"type": "text", "text": "{}"}], "stop_reason": "end_turn"},
            "google_generative_ai": {"candidates": [{"content": {"parts": [{"text": "{}"}]}, "finishReason": "STOP"}]},
        }
        return httpx.Response(200, json=bodies[style])
    # 用量记录器另有真实数据库回归；此处只观察实际发出的 HTTP 参数。
    async def no_record(*args, **kwargs):
        pass
    gateway = ModelProviderHttpGateway(resolver=LocalResolver(), transport=httpx.MockTransport(respond), runtime_session_factory=runtime_sessions)
    usage = ModelCallContext(role="question_extract_vision", purpose="question_split", provider_id=provider.id, binding_id=binding.id)
    async def invoke():
        await gateway.chat(api_url="http://127.0.0.1:3123/v1", api_key="offline-placeholder", model=CHAT_MODEL,
            messages=[{"role": "user", "content": "{}"}], max_output_tokens=256, api_style=style, context=usage)
    await asyncio.to_thread(lambda: asyncio.run(invoke()))
    await save_runtime(db_session, provider, context_window=500000, max_output_tokens=128000,
        supports_reasoning=True, thinking_levels=["max"], default_thinking_level="max")
    await asyncio.to_thread(lambda: asyncio.run(invoke()))
    first = requests[0].get("generationConfig", requests[0])
    latest = requests[1].get("generationConfig", requests[1])
    assert first[output_key] == 4096 and latest[output_key] == 128000
    if style == "chat_completions":
        assert latest["reasoning_effort"] == "max"
    if style == "responses":
        assert latest["reasoning"]["effort"] == "max"
    if style == "anthropic_messages":
        assert latest["output_config"]["effort"] == "max"
    if style == "google_generative_ai":
        assert latest["thinkingConfig"]["thinkingLevel"] == "max"


@pytest.mark.asyncio
async def test_large_model_response_is_not_truncated_by_old_one_megabyte_guard():
    content = "a" * 1100000
    gateway = ModelProviderHttpGateway(resolver=LocalResolver(), transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"choices": [{"message": {"content": content}}]})))
    result = await gateway.chat(api_url="http://127.0.0.1:3123/v1", api_key="offline-placeholder", model="large-output",
        messages=[{"role": "user", "content": "{}"}], max_output_tokens=128000)
    assert result["choices"][0]["message"]["content"] == content


async def _replace_models(db, provider, models):
    gateway = AsyncMock(spec=ModelProviderHttpGateway)
    result = await update_model_provider(
        db,
        provider_id=provider.id,
        body=ModelProviderUpdate(
            version=provider.version,
            models=models,
        ),
        actor=ADMIN,
        gateway=gateway,
    )
    await db.commit()
    gateway.resolve_target.assert_not_awaited()
    gateway.probe_chat.assert_not_awaited()
    gateway.probe_embedding.assert_not_awaited()
    return result


async def _seed_embedding_for_removal(db):
    provider = await _seed_provider(db)
    revision = await db.scalar(
        select(ModelProviderRevision).where(ModelProviderRevision.provider_id == provider.id)
    )
    binding = ModelBinding(
        purpose="question_embedding",
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name=EMBEDDING_MODEL,
        parameters={
            "dimension": 1024,
            "encoding_format": "float",
            "vector_text_version": "question-v1",
            "max_input_tokens": 8192,
            "batch_token_budget": 32768,
            "api_path": "/embeddings",
        },
        embedding_version="removed-model-regression-v1",
        config_version=1,
        status=ModelBindingStatus.active,
        is_enabled=True,
        created_by=ADMIN_ID,
        updated_by=ADMIN_ID,
    )
    db.add(binding)
    await db.commit()
    return provider, binding


@_uses_business_tables
@pytest.mark.asyncio
async def test_removed_chat_model_blocks_new_tasks_but_keeps_frozen_connection(db_session, monkeypatch):
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    provider, binding, model = await setup_model(db_session)
    snapshot = await _freeze_binding(db_session, "question_split", images=True)
    original = deepcopy(snapshot)
    old_url = provider.api_base_url
    old_revision = binding.provider_revision_id
    expected_limit = model.max_output_tokens

    await _replace_models(
        db_session,
        provider,
        [ModelProviderModelInput(id="replacement-chat", supports_images=True)],
    )
    await db_session.refresh(model)
    assert model.is_configured is False
    assert binding.model_name == model.model_id
    assert binding.provider_revision_id == old_revision
    assert (await runtime_capabilities(db_session, provider.id, model.model_id))["max_output_tokens"] == expected_limit

    with pytest.raises(BusinessError) as current_error:
        await current_capabilities(db_session, binding)
    assert current_error.value.code is ErrorCode.MODEL_NOT_CONFIGURED
    with pytest.raises(BusinessError) as split_error:
        await db_session.run_sync(load_active_split_model)
    assert split_error.value.code is ErrorCode.MODEL_NOT_CONFIGURED
    with pytest.raises(BusinessError):
        await _freeze_binding(db_session, "question_split", images=True)

    with pytest.raises(BusinessError, match="图片能力") as removed_error:
        await db_session.run_sync(lambda db: load_frozen_model(db, snapshot, purpose="question_split", images=True))
    assert removed_error.value.code is ErrorCode.MODEL_NOT_CONFIGURED

    binding.model_name = "replacement-chat"
    await db_session.commit()
    latest_revision = await db_session.scalar(
        select(ModelProviderRevision).where(
            ModelProviderRevision.provider_id == provider.id,
            ModelProviderRevision.provider_version == provider.version,
        )
    )
    assert latest_revision is not None
    hot_swapped = await db_session.run_sync(
        lambda db: load_frozen_model(db, snapshot, purpose="question_split", images=True)
    )
    assert hot_swapped.api_url == old_url
    assert hot_swapped.model_name == "replacement-chat"
    assert hot_swapped.revision_id == latest_revision.id
    assert hot_swapped.revision_id != old_revision
    assert snapshot == original


@_uses_business_tables
@pytest.mark.asyncio
async def test_removed_embedding_blocks_current_but_resolves_original_snapshot(db_session, monkeypatch):
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    provider, binding = await _seed_embedding_for_removal(db_session)
    snapshot = await freeze_embedding_binding_snapshot(db_session)
    original = deepcopy(snapshot)
    old_url = provider.api_base_url
    old_revision = binding.provider_revision_id

    await _replace_models(
        db_session,
        provider,
        [ModelProviderModelInput(id="replacement-embedding", supports_chat=False, supports_embeddings=True)],
    )
    removed = await db_session.scalar(
        select(ModelProviderModel).where(
            ModelProviderModel.provider_id == provider.id,
            ModelProviderModel.model_id == EMBEDDING_MODEL,
        )
    )
    assert removed.is_configured is False
    with pytest.raises(BusinessError) as admission_error:
        await freeze_embedding_binding_snapshot(db_session)
    assert admission_error.value.code is ErrorCode.MODEL_NOT_CONFIGURED
    with pytest.raises(EmbeddingRepositoryError) as refresh_error:
        await db_session.run_sync(active_embedding_snapshot)
    assert refresh_error.value.code == "EMBEDDING_MODEL_UNAVAILABLE"
    assert refresh_error.value.retryable is False

    resolved = await db_session.run_sync(
        lambda db: resolve_embedding_binding(db, saved_snapshot=snapshot)
    )
    assert resolved.snapshot.provider_revision_id == old_revision
    assert resolved.client_config.api_url == old_url
    assert resolved.client_config.model_name == EMBEDDING_MODEL
    assert resolved.client_config.api_key == "sk-crop-model-test-key"
    assert snapshot == original


@_uses_business_tables
@pytest.mark.asyncio
async def test_inherit_checks_frozen_embedding_credentials_after_catalog_removal(db_session, monkeypatch):
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    await setup_model(db_session)
    provider, _binding = await _seed_embedding_for_removal(db_session)
    monkeypatch.setattr(settings, "MINERU_TOKEN", "offline-placeholder")
    monkeypatch.setattr("app.services.imports.recognition._decrypt_text", lambda _: "offline-placeholder")
    monkeypatch.setattr("app.services.imports.recognition._decrypt_headers", lambda _: {})
    original = await freeze_region_selection(db_session, None, version="legacy_markdown")
    before = deepcopy(original)
    await _replace_models(
        db_session,
        provider,
        [ModelProviderModelInput(id="replacement-embedding", supports_chat=False, supports_embeddings=True)],
    )

    inherited = await inherit_config(db_session, original, "legacy_markdown")
    assert inherited["configuration_mode"] == "inherit"
    assert inherited["embedding_binding_snapshot"] == before["embedding_binding_snapshot"]
    assert original == before
    with pytest.raises(BusinessError) as current_error:
        await freeze_embedding_binding_snapshot(db_session)
    assert current_error.value.code is ErrorCode.MODEL_NOT_CONFIGURED
