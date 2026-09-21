"""数据库优先的临时向量绑定初始化服务。

该服务只在非生产、空 active 绑定且提供了 API key 时，复用现有 provider / binding /
连接探测 / 审计 / 激活能力，创建并激活采用统一向量维度的临时硅基流动题目向量绑定；已有
active 绑定时保持零写入、零网络、零密钥替换。所有返回结构、审计和日志都不含秘密。
"""

from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal, Protocol

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity
from app.clients.embedding_constants import (
    EMBEDDING_DIMENSION,
    EMBEDDING_MODEL,
    QUESTION_EMBEDDING_PURPOSE,
)
from app.config import settings
from app.models.model_binding import ModelBinding, ModelBindingStatus
from app.models.model_provider import ModelProvider
from app.models.question import Question
from app.schemas.settings import (
    ModelProviderCreate,
    ModelProviderModelInput,
    ModelProviderUpdate,
    QuestionEmbeddingDraftCreate,
    QuestionEmbeddingParameters,
)
from app.services.audit import append_audit_event
from app.services.settings.model_bindings import (
    create_question_embedding_draft,
    test_model_binding,
)
from app.services.settings.model_providers import (
    create_model_provider,
    update_model_provider,
)
from app.utils.errors import BusinessError, ErrorCode

TEMPORARY_PROVIDER_NAME = "本地临时硅基流动"
_TEMPORARY_PROVIDER_TYPE = "siliconflow"
_TEMPORARY_MODEL_NAME = EMBEDDING_MODEL
_QUESTION_EMBEDDING_PURPOSE = QUESTION_EMBEDDING_PURPOSE
_EXPECTED_DIMENSION = EMBEDDING_DIMENSION

RuntimeModelStatus = Literal[
    "active",
    "bootstrap-required",
    "rebuild-required",
    "configuration-error",
]
RuntimeModelAction = Literal["unchanged", "bootstrapped", "key-replaced"]


class _EmbeddingGateway(Protocol):
    async def resolve_target(self, api_url: str): ...

    async def probe(self, *, api_url: str, api_key: str): ...

    async def probe_embedding(self, **kwargs): ...


@dataclass(frozen=True)
class RuntimeModelResult:
    """临时向量绑定初始化 / 替换结果，不含任何秘密。"""

    status: RuntimeModelStatus
    action: RuntimeModelAction
    changed: bool
    provider_id: str | None = None
    binding_id: str | None = None
    dimension: int | None = None


def _require_non_production() -> None:
    if settings.ENV.strip().lower() == "production":
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Runtime embedding bootstrap is not allowed in production",
        )


async def _active_binding(db: AsyncSession) -> ModelBinding | None:
    return await db.scalar(
        select(ModelBinding).where(
            ModelBinding.purpose == _QUESTION_EMBEDDING_PURPOSE,
            ModelBinding.status == ModelBindingStatus.active,
            ModelBinding.embedding_namespace_state == "trusted",
        )
    )


async def _quarantined_active_binding(db: AsyncSession) -> ModelBinding | None:
    return await db.scalar(
        select(ModelBinding).where(
            ModelBinding.purpose == _QUESTION_EMBEDDING_PURPOSE,
            ModelBinding.status == ModelBindingStatus.active,
            ModelBinding.embedding_namespace_state == "quarantined",
        )
    )


async def _has_questions(db: AsyncSession) -> bool:
    total = await db.scalar(select(func.count(Question.id)))
    return bool(total or 0)


async def _temporary_provider(db: AsyncSession) -> ModelProvider | None:
    return await db.scalar(
        select(ModelProvider).where(
            ModelProvider.display_name == TEMPORARY_PROVIDER_NAME
        )
    )


async def _testable_binding(
    db: AsyncSession, *, provider_id
) -> ModelBinding | None:
    """返回临时 provider 下可继续测试的绑定（draft 或 failed），用于失败后重跑。"""

    return await db.scalar(
        select(ModelBinding)
        .where(
            ModelBinding.purpose == _QUESTION_EMBEDDING_PURPOSE,
            ModelBinding.provider_id == provider_id,
            ModelBinding.status.in_(
                (ModelBindingStatus.draft, ModelBindingStatus.failed)
            ),
        )
        .order_by(ModelBinding.config_version.desc())
    )


async def runtime_model_status(db: AsyncSession) -> RuntimeModelStatus:
    """只读返回当前题目向量模型状态，不触发网络或写入。"""

    if await _active_binding(db) is not None:
        return "active"
    if await _quarantined_active_binding(db) is not None:
        return "rebuild-required"
    if await _has_questions(db):
        return "rebuild-required"
    if settings.ENV.strip().lower() == "production":
        return "configuration-error"
    if not settings.MODEL_SECRET_ENCRYPTION_KEY.strip():
        return "configuration-error"
    return "bootstrap-required"


async def configure_runtime_embedding(
    db: AsyncSession,
    *,
    api_key: str,
    api_url: str,
    actor: Identity,
    gateway: _EmbeddingGateway,
) -> RuntimeModelResult:
    """在空库中创建并激活采用统一向量维度的临时题目向量绑定；已有 active 绑定则零副作用。

    这是可恢复的多阶段流程，不承诺单事务原子性。连接测试会先提交 provider、
    draft 和 ``testing`` 状态，再执行外部请求，随后分别提交测试结果与激活结果；
    重试会复用已持久化的临时资源和失败绑定。
    """

    active = await _active_binding(db)
    if active is not None:
        return RuntimeModelResult(
            status="active",
            action="unchanged",
            changed=False,
            provider_id=str(active.provider_id),
            binding_id=str(active.id),
            dimension=active.parameters.get("dimension"),
        )

    if await _quarantined_active_binding(db) is not None:
        return RuntimeModelResult(
            status="rebuild-required",
            action="unchanged",
            changed=False,
        )

    _require_non_production()
    if not api_key.strip():
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Model API key is required to bootstrap the temporary embedding binding",
        )

    if await _has_questions(db):
        # 有正式题却无 active 绑定：只能走显式重建，不能假装完成激活。
        return RuntimeModelResult(
            status="rebuild-required",
            action="unchanged",
            changed=False,
        )

    provider = await _temporary_provider(db)
    if provider is None:
        created = await create_model_provider(
            db,
            body=ModelProviderCreate(
                name=TEMPORARY_PROVIDER_NAME,
                provider_type=_TEMPORARY_PROVIDER_TYPE,
                api_url=api_url,
                api_key=api_key,
                models=[
                    ModelProviderModelInput(
                        id=_TEMPORARY_MODEL_NAME,
                        supports_chat=False,
                        supports_embeddings=True,
                        source="legacy",
                    )
                ],
                enabled=True,
            ),
            actor=actor,
            gateway=gateway,
        )
        provider = await db.get(ModelProvider, created.id)

    binding = await _testable_binding(db, provider_id=provider.id)
    if binding is None:
        draft = await create_question_embedding_draft(
            db,
            body=QuestionEmbeddingDraftCreate(
                provider_id=provider.id,
                model_name=_TEMPORARY_MODEL_NAME,
                parameters=QuestionEmbeddingParameters(),
            ),
            actor=actor,
        )
        binding = await db.get(ModelBinding, draft.id)

    tested = await test_model_binding(
        db,
        binding_id=binding.id,
        expected_version=binding.config_version,
        actor=actor,
        gateway=gateway,
    )
    if tested.status != ModelBindingStatus.ready.value:
        raise BusinessError(
            ErrorCode.BINDING_FAILED,
            "Temporary embedding binding failed its connection test",
        )

    activated = await _activate_ready_binding(db, binding_id=binding.id, actor=actor)
    return RuntimeModelResult(
        status="active",
        action="bootstrapped",
        changed=True,
        provider_id=str(provider.id),
        binding_id=str(activated.id),
        dimension=activated.parameters.get("dimension"),
    )


async def _activate_ready_binding(
    db: AsyncSession, *, binding_id, actor: Identity
) -> ModelBinding:
    """空库场景下把 ready 绑定内联激活；零题目时无需排队重建。"""

    binding = await db.get(ModelBinding, binding_id)
    if binding is None or binding.status != ModelBindingStatus.ready:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Temporary embedding binding is not ready to activate",
        )
    binding.status = ModelBindingStatus.active
    binding.effective_at = datetime.now(timezone.utc)
    binding.updated_by = actor.user_id
    await db.flush()
    await append_audit_event(
        db,
        entity_type="model_binding",
        entity_id=binding.id,
        action="model_binding.activated",
        actor=actor,
        changes={"status": {"old": "ready", "new": "active"}},
        evidence={"question_count": 0},
    )
    await db.commit()
    await db.refresh(binding)
    return binding


async def replace_temporary_provider_key(
    db: AsyncSession,
    *,
    api_key: str,
    actor: Identity,
    gateway: _EmbeddingGateway,
) -> RuntimeModelResult:
    """只更新固定名称临时 provider 的密钥；provider 不存在时返回稳定业务错误。

    ``update_model_provider`` 会先提交只读快照以释放数据库事务，再探测外部服务；
    本函数负责提交探测成功后的密钥版本、revision 与审计记录。
    """

    _require_non_production()
    if not api_key.strip():
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Model API key is required to replace the temporary provider key",
        )
    provider = await _temporary_provider(db)
    if provider is None:
        raise BusinessError(
            ErrorCode.RESOURCE_NOT_FOUND,
            "Temporary embedding provider does not exist",
        )
    result = await update_model_provider(
        db,
        provider_id=provider.id,
        body=ModelProviderUpdate(
            version=provider.version,
            replace_api_key=True,
            confirm_replace_api_key=True,
            api_key=api_key,
        ),
        actor=actor,
        gateway=gateway,
    )
    await db.commit()
    return RuntimeModelResult(
        status=(
            "active"
            if await _active_binding(db) is not None
            else (
                "rebuild-required"
                if await _quarantined_active_binding(db) is not None
                else "bootstrap-required"
            )
        ),
        action="key-replaced",
        changed=True,
        provider_id=str(result.provider.id),
    )
