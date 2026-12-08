"""模型配置热更新：真实保存/数据库与假 HTTP 上游，不产生供应商调用。"""

import asyncio
import json
from copy import deepcopy
from unittest.mock import Mock

import httpx
import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.models import ModelBinding, ModelBindingStatus, ModelProviderModel, ModelProviderRevision
from app.schemas.settings import ModelProviderModelInput, ModelProviderUpdate
from app.services.imports.recognition import _freeze_binding, load_frozen_model
from app.services.metadata.pipeline import _load_call
from app.services.settings.model_providers import ModelProviderHttpGateway, _model_response, update_model_provider
from app.services.settings.usage_accounting import ChatUsageContext
from tests.conftest import TEST_DB_SYNC_URL
from tests.test_chat_usage_recording import LocalResolver
from tests.test_crop_model_settings import ADMIN, ADMIN_ID, CHAT_MODEL, _seed_provider

pytestmark = pytest.mark.usefixtures("clean_business_tables")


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
        purpose="question_split", provider_id=provider.id, provider_revision_id=revision.id,
        model_name=CHAT_MODEL, parameters={"max_output_tokens": 256, "context_window": 8192, "api_path": "/chat/completions"},
        config_version=1, status=ModelBindingStatus.active, created_by=ADMIN_ID, updated_by=ADMIN_ID,
    )
    db.add(binding)
    model = await db.scalar(select(ModelProviderModel).where(ModelProviderModel.provider_id == provider.id, ModelProviderModel.model_id == CHAT_MODEL))
    model.input_price_per_mtok_micros, model.output_price_per_mtok_micros = 2500000, 10000000
    await db.commit()
    return provider, binding, model


async def save_runtime(db, provider, **changes):
    rows = (await db.scalars(select(ModelProviderModel).where(ModelProviderModel.provider_id == provider.id))).all()
    configs = []
    for row in rows:
        values = _model_response(row).model_dump(
            exclude={"provider_model_id", "input_price", "output_price", "price_updated_at"}
        )
        if row.model_id == CHAT_MODEL:
            values.update(changes)
        configs.append(ModelProviderModelInput.model_validate(values))
    result = await update_model_provider(db, provider_id=provider.id,
        body=ModelProviderUpdate(version=provider.version, models=configs), actor=ADMIN, gateway=Mock())
    await db.commit()
    return result


@pytest.mark.asyncio
async def test_saved_runtime_updates_old_task_without_rebinding_or_changing_prices(db_session):
    provider, binding, model = await setup_model(db_session)
    snapshot = await _freeze_binding(db_session, "question_split", images=True)
    original = deepcopy(snapshot)
    old_binding = deepcopy(binding.parameters)
    saved = await save_runtime(db_session, provider, context_window=500000, max_output_tokens=128000,
        supports_reasoning=True, thinking_levels=["off", "minimal", "low", "medium", "high", "xhigh", "max"], default_thinking_level="max")
    assert next(item for item in saved.provider.models if item.id == CHAT_MODEL).context_window == 500000
    call = await db_session.run_sync(lambda db: load_frozen_model(db, snapshot, images=True))
    metadata_call = await _load_call(db_session, snapshot)
    for actual in (call, metadata_call):
        assert (actual.context_window, actual.max_output_tokens, actual.default_thinking_level) == (500000, 128000, "max")
        assert actual.revision_id == binding.provider_revision_id
    assert snapshot == original
    assert binding.parameters == old_binding and binding.config_version == 1
    await db_session.refresh(model)
    assert (model.input_price_per_mtok_micros, model.output_price_per_mtok_micros) == (2500000, 10000000)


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
    from app.services.settings import model_providers
    async def no_record(*args, **kwargs):
        pass
    monkeypatch.setattr(model_providers, "record_chat_attempt_async", no_record)
    gateway = ModelProviderHttpGateway(resolver=LocalResolver(), transport=httpx.MockTransport(respond), runtime_session_factory=runtime_sessions)
    usage = ChatUsageContext(purpose="question_split", provider_id=provider.id, binding_id=binding.id)
    async def invoke():
        await gateway.chat(api_url="http://127.0.0.1:3123/v1", api_key="offline-placeholder", model=CHAT_MODEL,
            messages=[{"role": "user", "content": "{}"}], max_output_tokens=256, api_style=style, usage=usage)
    await asyncio.to_thread(lambda: asyncio.run(invoke()))
    await save_runtime(db_session, provider, context_window=500000, max_output_tokens=128000,
        supports_reasoning=True, thinking_levels=["max"], default_thinking_level="max")
    await asyncio.to_thread(lambda: asyncio.run(invoke()))
    first = requests[0].get("generationConfig", requests[0])
    latest = requests[1].get("generationConfig", requests[1])
    assert first[output_key] == 4096 and latest[output_key] == 128000
    if style == "chat_completions": assert latest["reasoning_effort"] == "max"
    if style == "responses": assert latest["reasoning"]["effort"] == "max"
    if style == "anthropic_messages": assert latest["output_config"]["effort"] == "max"
    if style == "google_generative_ai": assert latest["thinkingConfig"]["thinkingLevel"] == "max"


@pytest.mark.asyncio
async def test_large_model_response_is_not_truncated_by_old_one_megabyte_guard():
    content = "a" * 1100000
    gateway = ModelProviderHttpGateway(resolver=LocalResolver(), transport=httpx.MockTransport(
        lambda request: httpx.Response(200, json={"choices": [{"message": {"content": content}}]})))
    result = await gateway.chat(api_url="http://127.0.0.1:3123/v1", api_key="offline-placeholder", model="large-output",
        messages=[{"role": "user", "content": "{}"}], max_output_tokens=128000)
    assert result["choices"][0]["message"]["content"] == content
