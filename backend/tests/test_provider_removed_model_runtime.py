"""服务模型移除：新准入拒绝旧模型，历史冻结解析仍使用原连接。"""

from copy import deepcopy
from unittest.mock import AsyncMock

from cryptography.fernet import Fernet
import pytest
from sqlalchemy import select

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
from app.services.settings.model_providers import ModelProviderHttpGateway, update_model_provider
from app.utils.errors import BusinessError, ErrorCode
from tests.test_crop_model_settings import ADMIN, ADMIN_ID, EMBEDDING_MODEL, _seed_provider
from tests.test_provider_runtime_parameters import setup_model

pytestmark = pytest.mark.usefixtures("clean_business_tables")


@pytest.fixture(autouse=True)
def encryption_key(monkeypatch):
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())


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


@pytest.mark.asyncio
async def test_removed_chat_model_blocks_new_tasks_but_keeps_frozen_connection(db_session):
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

    # 4befb1b1 热切换契约：load_frozen_model 实时读取最新 provider revision；旧模型移除后拒绝旧绑定，
    # 切换当前启用绑定到新模型后立即热切换生效且不改写历史快照。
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


async def _seed_embedding(db):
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


@pytest.mark.asyncio
async def test_removed_embedding_blocks_current_but_resolves_original_snapshot(db_session):
    provider, binding = await _seed_embedding(db_session)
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


@pytest.mark.asyncio
async def test_inherit_checks_frozen_embedding_credentials_after_catalog_removal(db_session, monkeypatch):
    await setup_model(db_session)
    provider, _binding = await _seed_embedding(db_session)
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

    # 不替换 _check_vector_credentials：真实冻结解析必须仍能解出旧 revision 的凭证。
    inherited = await inherit_config(db_session, original, "legacy_markdown")
    assert inherited["configuration_mode"] == "inherit"
    assert inherited["embedding_binding_snapshot"] == before["embedding_binding_snapshot"]
    assert original == before
    with pytest.raises(BusinessError) as current_error:
        await freeze_embedding_binding_snapshot(db_session)
    assert current_error.value.code is ErrorCode.MODEL_NOT_CONFIGURED
