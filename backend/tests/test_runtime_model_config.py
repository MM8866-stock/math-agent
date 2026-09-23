"""数据库优先的临时向量绑定初始化服务测试。"""

import httpx
import pytest
from cryptography.fernet import Fernet

from app.api.dependencies import Identity, UserRole
from app.config import settings
from app.models.model_binding import ModelBinding, ModelBindingStatus
from app.models.model_provider import ModelProvider
from app.models.question import Question, QuestionType
from app.services.settings.model_providers import ModelProviderHttpGateway
from app.services.settings.runtime_model import (
    TEMPORARY_PROVIDER_NAME,
    configure_runtime_embedding,
    replace_temporary_provider_key,
    runtime_model_status,
)
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import USER_ID, TestSessionLocal

pytestmark = pytest.mark.asyncio

_ACTOR = Identity(user_id=USER_ID, role=UserRole.admin)
_API_URL = "https://api.siliconflow.cn/v1"


@pytest.fixture(autouse=True)
def model_secret_key(monkeypatch):
    monkeypatch.setattr(
        settings,
        "MODEL_SECRET_ENCRYPTION_KEY",
        Fernet.generate_key().decode(),
    )


class _FakeResolver:
    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        return ("93.184.216.34",)


def _embedding_handler(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "id": "embedding-request-123",
            "model": "provider-response-model",
            "data": [{"embedding": [0.25] * 1024}],
        },
    )


def _ok_gateway() -> ModelProviderHttpGateway:
    return ModelProviderHttpGateway(
        resolver=_FakeResolver(),
        transport=httpx.MockTransport(_embedding_handler),
    )


class _ExplodingGateway:
    """任何网络调用都视为违规；用于验证零网络路径。"""

    async def resolve_target(self, *args, **kwargs):
        raise AssertionError("gateway must not be called")

    async def probe(self, *args, **kwargs):
        raise AssertionError("gateway must not be called")

    async def probe_embedding(self, *args, **kwargs):
        raise AssertionError("gateway must not be called")


async def _fetch_active_binding(session) -> ModelBinding | None:
    from sqlalchemy import select

    return await session.scalar(
        select(ModelBinding).where(
            ModelBinding.purpose == "question_embedding",
            ModelBinding.status == ModelBindingStatus.active,
        )
    )


async def test_bootstraps_active_binding_in_empty_database(clean_business_tables):
    async with TestSessionLocal() as session:
        result = await configure_runtime_embedding(
            session,
            api_key="sk-temporary-embedding-key-1234",
            api_url=_API_URL,
            actor=_ACTOR,
            gateway=_ok_gateway(),
        )

    assert result.status == "active"
    assert result.action == "bootstrapped"
    assert result.dimension == 1024
    assert result.changed is True
    assert result.binding_id is not None
    assert result.provider_id is not None

    async with TestSessionLocal() as session:
        binding = await _fetch_active_binding(session)
        assert binding is not None
        assert binding.model_name == "Qwen/Qwen3-Embedding-8B"
        assert binding.parameters["dimension"] == 1024
        provider = await session.get(ModelProvider, binding.provider_id)
        assert provider is not None
        assert provider.display_name == TEMPORARY_PROVIDER_NAME
        assert provider.is_enabled is True


async def test_keeps_existing_active_binding_without_writes_or_network(
    active_embedding_binding,
):
    async with TestSessionLocal() as session:
        result = await configure_runtime_embedding(
            session,
            api_key="sk-temporary-embedding-key-1234",
            api_url=_API_URL,
            actor=_ACTOR,
            gateway=_ExplodingGateway(),
        )

    assert result.status == "active"
    assert result.action == "unchanged"
    assert result.changed is False
    assert result.binding_id == str(active_embedding_binding)


async def test_quarantined_active_binding_reports_rebuild_required(
    active_embedding_binding,
):
    async with TestSessionLocal() as session:
        binding = await session.get(ModelBinding, active_embedding_binding)
        binding.embedding_namespace_state = "quarantined"
        await session.commit()

    async with TestSessionLocal() as session:
        assert await runtime_model_status(session) == "rebuild-required"
        result = await configure_runtime_embedding(
            session,
            api_key="sk-temporary-embedding-key-1234",
            api_url=_API_URL,
            actor=_ACTOR,
            gateway=_ExplodingGateway(),
        )

    assert result.status == "rebuild-required"
    assert result.action == "unchanged"
    assert result.changed is False


async def test_rejects_production_environment(clean_business_tables, monkeypatch):
    from app.services.settings import runtime_model

    monkeypatch.setattr(runtime_model.settings, "ENV", "production", raising=False)
    async with TestSessionLocal() as session:
        with pytest.raises(BusinessError) as excinfo:
            await configure_runtime_embedding(
                session,
                api_key="sk-temporary-embedding-key-1234",
                api_url=_API_URL,
                actor=_ACTOR,
                gateway=_ExplodingGateway(),
            )
    assert excinfo.value.code == ErrorCode.VALIDATION_ERROR


async def test_rejects_empty_api_key(clean_business_tables):
    async with TestSessionLocal() as session:
        with pytest.raises(BusinessError) as excinfo:
            await configure_runtime_embedding(
                session,
                api_key="   ",
                api_url=_API_URL,
                actor=_ACTOR,
                gateway=_ExplodingGateway(),
            )
    assert excinfo.value.code == ErrorCode.VALIDATION_ERROR


async def test_reports_rebuild_required_when_questions_exist_without_binding(
    clean_business_tables,
):
    async with TestSessionLocal() as session:
        session.add(
            Question(
                question_type=QuestionType.fill_blank,
                stem_text="占位题目",
                content_fingerprint="a" * 64,
                subject="math",
            )
        )
        await session.commit()

    async with TestSessionLocal() as session:
        result = await configure_runtime_embedding(
            session,
            api_key="sk-temporary-embedding-key-1234",
            api_url=_API_URL,
            actor=_ACTOR,
            gateway=_ExplodingGateway(),
        )

    assert result.status == "rebuild-required"
    assert result.action == "unchanged"
    assert result.changed is False

    async with TestSessionLocal() as session:
        assert await _fetch_active_binding(session) is None


async def test_status_reflects_bootstrap_required_and_active(clean_business_tables):
    async with TestSessionLocal() as session:
        assert await runtime_model_status(session) == "bootstrap-required"

    async with TestSessionLocal() as session:
        await configure_runtime_embedding(
            session,
            api_key="sk-temporary-embedding-key-1234",
            api_url=_API_URL,
            actor=_ACTOR,
            gateway=_ok_gateway(),
        )

    async with TestSessionLocal() as session:
        assert await runtime_model_status(session) == "active"


async def test_replace_temporary_key_updates_only_temporary_provider(
    clean_business_tables,
):
    async with TestSessionLocal() as session:
        await configure_runtime_embedding(
            session,
            api_key="sk-temporary-embedding-key-1234",
            api_url=_API_URL,
            actor=_ACTOR,
            gateway=_ok_gateway(),
        )

    async with TestSessionLocal() as session:
        result = await replace_temporary_provider_key(
            session,
            api_key="sk-replacement-embedding-key-5678",
            actor=_ACTOR,
            gateway=_ok_gateway(),
        )

    assert result.action == "key-replaced"
    assert result.changed is True

    async with TestSessionLocal() as session:
        from sqlalchemy import select

        provider = await session.scalar(
            select(ModelProvider).where(
                ModelProvider.display_name == TEMPORARY_PROVIDER_NAME
            )
        )
        assert provider is not None
        assert provider.api_key_mask == "****5678"


async def test_replace_temporary_key_errors_without_provider(clean_business_tables):
    async with TestSessionLocal() as session:
        with pytest.raises(BusinessError) as excinfo:
            await replace_temporary_provider_key(
                session,
                api_key="sk-replacement-embedding-key-5678",
                actor=_ACTOR,
                gateway=_ok_gateway(),
            )
    assert excinfo.value.code == ErrorCode.RESOURCE_NOT_FOUND
