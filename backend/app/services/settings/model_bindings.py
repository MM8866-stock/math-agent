"""题目向量模型绑定的不可变版本与安全测试服务。"""

import asyncio
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import delete, func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity
from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
from app.clients.split_constants import (
    CHAT_CHANNEL_PURPOSES,
    QUESTION_ENRICHMENT_PURPOSE,
    QUESTION_RETRIEVAL_EMBEDDING_PURPOSE,
    RECOGNITION_REVIEW_PURPOSES,
    RECOGNITION_IMAGE_PURPOSES,
    METADATA_ANALYZE_PURPOSE,
    METADATA_REVIEW_PURPOSE,
    LAYOUT_PURPOSE,
    QUESTION_SPLIT_PURPOSE,
    REVIEW_PURPOSE,
    TEXT_PURPOSE,
    VISION_PURPOSE,
)
from app.models.embedding_rebuild_job import EmbeddingRebuildJob, EmbeddingRebuildStatus
from app.models.embedding_refresh_failure import EmbeddingRefreshFailure
from app.models.import_job import ImportJob, ImportJobStatus
from app.models.audit_event import AuditEvent
from app.models.model_binding import ModelBinding, ModelBindingStatus
from app.models.model_binding_fallback import ModelBindingFallback
from app.models.model_provider import ModelProvider
from app.models.model_provider_model import ModelProviderModel
from app.models.model_provider_revision import ModelProviderRevision
from app.models.process_policy import ProcessPolicy
from app.models.question import Question
from app.models.question_embedding import QuestionEmbedding
from app.schemas.process_policy import review_policy_parameters
from app.schemas.settings import (
    EmbeddingRebuildResponse,
    ModelBindingFallbackResponse,
    ModelBindingFallbackUpsert,
    ModelBindingPurposeResponse,
    ModelBindingResponse,
    ModelBindingTestResponse,
    QuestionEmbeddingDraftCreate,
    QuestionSplitDraftCreate,
    QuestionSplitParameters,
)
from app.services.audit import append_audit_event
from app.services.secrets import decrypt_secret_with_rotation
from app.services.settings.model_providers import (
    ModelProviderHttpGateway,
    ProviderConnectionProbe,
    decrypt_provider_headers,
)
from app.utils.errors import BusinessError, ErrorCode

_QUESTION_EMBEDDING_INPUT = "求解方程：2x + 3 = 7。"
_QUESTION_EMBEDDING_VERSION_LOCK = 6_210_024_001
# 对话补全用途各自一条咨询锁：config_version 按用途独立递增，锁也必须按用途隔离，
# 否则两个用途同时建草稿会互相阻塞。
_CHAT_VERSION_LOCKS = {
    QUESTION_SPLIT_PURPOSE: 6_210_024_002,
    LAYOUT_PURPOSE: 6_210_024_003,
    VISION_PURPOSE: 6_210_024_004,
    TEXT_PURPOSE: 6_210_024_005,
    **{purpose: 6_210_024_006 + index for index, purpose in enumerate(RECOGNITION_REVIEW_PURPOSES)},
    METADATA_ANALYZE_PURPOSE: 6_210_024_009,
    METADATA_REVIEW_PURPOSE: 6_210_024_010,
    REVIEW_PURPOSE: 6_210_024_011,
    QUESTION_ENRICHMENT_PURPOSE: 6_210_024_012,
    QUESTION_RETRIEVAL_EMBEDDING_PURPOSE: 6_210_024_013,
}
# 对话补全探测只验证「能否按 JSON 指令稳定返回结构化结果」，不校验业务正确性。
_CHAT_PROBE_INPUT = (
    "请把下面内容按题号切成题目，只返回 JSON，不要解释。"
    '格式：{"questions":[{"no":"1","stem":"题目正文"}]}。'
    "内容：1. 求解方程 2x + 3 = 7。2. 计算 1 + 1。"
)
# 强制视觉用途在绑定测试时发送最小 32x32 白色 PNG，确保真实多模态链路可用。
_VISION_PROBE_PURPOSES = frozenset(
    {LAYOUT_PURPOSE, VISION_PURPOSE, *RECOGNITION_IMAGE_PURPOSES}
)
_VISION_PROBE_INPUT = '请观察图片并返回 JSON，不要解释。格式：{"ok":true}。'
_VISION_PROBE_PNG_DATA_URL = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAACAAAAAgCAIAAAD8GO2jAAAAJklEQVR42u3NMQ0AAAwDoPo33arYsQQMkB6LQCAQCAQCgUAg+BIMi1X0ptsIcT0AAAAASUVORK5CYII="
)


def _chat_version_lock(purpose: str) -> int:
    lock = _CHAT_VERSION_LOCKS.get(purpose)
    if lock is None:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Model binding purpose does not use chat parameters",
            details={"purpose": purpose},
        )
    return lock


@dataclass(frozen=True)
class BindingTestSnapshot:
    """一次绑定测试的快照：绑定、提供方、模型参数与测试令牌。"""
    binding_id: uuid.UUID
    purpose: str
    config_version: int
    provider_id: uuid.UUID
    provider_version: int
    api_base_url: str
    api_key: str
    api_style: str
    custom_headers: dict[str, str]
    model_name: str
    parameters: dict
    test_token: uuid.UUID
    default_thinking_level: str | None = None
    thinking_level: str | None = None
    supports_reasoning: bool = False


def _response_parameters(binding: ModelBinding) -> dict:
    """将绑定参数限制为公开响应契约允许的字段。

    对话补全用途（切题与裁剪）的绑定会持久化模型能力快照（上下文窗口、推理档位
    等），供后台调用固定业务行为；这些并非管理员提交的参数，也不属于 API 的公开
    parameters 契约。保留在数据库中，但序列化响应时剥离，避免严格 Pydantic 模型
    报 500。
    """

    parameters = binding.parameters or {}
    if binding.purpose not in CHAT_CHANNEL_PURPOSES:
        return parameters
    return {
        key: value
        for key, value in parameters.items()
        if key in QuestionSplitParameters.model_fields
    }


def to_binding_response(
    binding: ModelBinding,
    *,
    fallback: ModelBindingFallbackResponse | None = None,
) -> ModelBindingResponse:
    """把绑定转换为接口响应结构。"""
    return ModelBindingResponse(
        id=binding.id,
        purpose=binding.purpose,
        provider_id=binding.provider_id,
        model_name=binding.model_name,
        parameters=_response_parameters(binding),
        config_version=binding.config_version,
        status=binding.status.value,
        namespace_state=binding.embedding_namespace_state,
        enabled=binding.is_enabled,
        created_at=binding.created_at,
        updated_at=binding.updated_at,
        fallback=fallback,
    )


def _latest_with_status(
    bindings: list[ModelBinding],
    status: ModelBindingStatus,
    *,
    fallbacks: dict[uuid.UUID, ModelBindingFallbackResponse] | None = None,
) -> ModelBindingResponse | None:
    return next(
        (
            to_binding_response(
                binding,
                fallback=(fallbacks or {}).get(binding.id),
            )
            for binding in bindings
            if binding.status == status
        ),
        None,
    )


def _to_rebuild_response(
    rebuild: EmbeddingRebuildJob | None,
) -> EmbeddingRebuildResponse | None:
    if rebuild is None:
        return None
    return EmbeddingRebuildResponse(
        id=rebuild.id,
        trace_id=getattr(rebuild, "trace_id", None),
        old_binding_id=rebuild.old_binding_id,
        new_binding_id=rebuild.new_binding_id,
        status=rebuild.status.value,
        total_count=rebuild.total_count,
        processed_count=rebuild.processed_count,
        failed_count=rebuild.failed_count,
        progress=float(rebuild.progress),
        current_error=rebuild.current_error,
        cancel_requested=rebuild.cancel_requested,
        retry_count=rebuild.retry_count,
        started_at=rebuild.started_at,
        completed_at=rebuild.completed_at,
    )


async def _load_fallback_map(
    db: AsyncSession,
    binding_ids: list[uuid.UUID],
) -> dict[uuid.UUID, ModelBindingFallbackResponse]:
    if not binding_ids:
        return {}
    rows = (
        await db.execute(
            select(
                ModelBindingFallback,
                ModelProviderRevision.provider_id,
                ModelProvider.display_name,
            )
            .outerjoin(
                ModelProviderRevision,
                ModelProviderRevision.id == ModelBindingFallback.provider_revision_id,
            )
            .outerjoin(
                ModelProvider,
                ModelProvider.id == ModelProviderRevision.provider_id,
            )
            .where(ModelBindingFallback.binding_id.in_(binding_ids))
        )
    ).all()
    result: dict[uuid.UUID, ModelBindingFallbackResponse] = {}
    for fallback, provider_id, provider_name in rows:
        result[fallback.binding_id] = ModelBindingFallbackResponse(
            binding_id=fallback.binding_id,
            provider_id=provider_id or fallback.provider_revision_id,
            provider_name=provider_name or "服务商不可用",
            model_name=fallback.model_name,
            approved_at=fallback.approved_at,
        )
    return result


async def list_model_bindings(
    db: AsyncSession,
) -> list[ModelBindingPurposeResponse]:
    """返回每个已接入用途的当前状态；向量用途附带最近一次重建，对话绑定附带备用摘要。"""

    purposes = [QUESTION_EMBEDDING_PURPOSE, *CHAT_CHANNEL_PURPOSES, QUESTION_RETRIEVAL_EMBEDDING_PURPOSE]
    bindings = (
        await db.scalars(
            select(ModelBinding)
            .where(ModelBinding.purpose.in_(purposes))
            .order_by(ModelBinding.config_version.desc())
        )
    ).all()
    fallbacks = await _load_fallback_map(db, [binding.id for binding in bindings])
    grouped = {
        purpose: [binding for binding in bindings if binding.purpose == purpose]
        for purpose in purposes
    }
    embedding_bindings = grouped[QUESTION_EMBEDDING_PURPOSE]
    binding_ids = [binding.id for binding in embedding_bindings]
    latest_rebuild = None
    if binding_ids:
        latest_rebuild = await db.scalar(
            select(EmbeddingRebuildJob)
            .where(EmbeddingRebuildJob.new_binding_id.in_(binding_ids))
            .order_by(
                EmbeddingRebuildJob.created_at.desc(),
                EmbeddingRebuildJob.id.desc(),
            )
            .limit(1)
        )
    # 只有题目向量有重建任务；其余用途逐条返回同一套「当前/待启用/草稿」结构。
    return [
        ModelBindingPurposeResponse(
            purpose=purpose,
            active=_latest_with_status(versions, ModelBindingStatus.active, fallbacks=fallbacks),
            ready=_latest_with_status(versions, ModelBindingStatus.ready, fallbacks=fallbacks),
            draft=_latest_with_status(versions, ModelBindingStatus.draft, fallbacks=fallbacks),
            versions=[
                to_binding_response(binding, fallback=fallbacks.get(binding.id))
                for binding in versions
            ],
            latest_rebuild=(
                _to_rebuild_response(latest_rebuild)
                if purpose == QUESTION_EMBEDDING_PURPOSE
                else None
            ),
        )
        for purpose, versions in grouped.items()
    ]


def _audit_evidence(
    binding: ModelBinding,
    *,
    status: str,
    duration_ms: int = 0,
    request_id: str | None = None,
    failure_reason: str | None = None,
) -> dict:
    """按用途组装审计证据；切题参数不含向量维度等字段。"""

    evidence = {
        "purpose": binding.purpose,
        "provider_id": str(binding.provider_id),
        "model_name": binding.model_name,
        "duration_ms": duration_ms,
        "request_id": request_id,
        "status": status,
    }
    parameters = binding.parameters or {}
    if "dimension" in parameters:
        evidence["dimension"] = parameters["dimension"]
    if "vector_text_version" in parameters:
        evidence["vector_text_version"] = parameters["vector_text_version"]
    if "prompt_version" in parameters:
        evidence["prompt_version"] = parameters["prompt_version"]
    if failure_reason is not None:
        evidence["failure_reason"] = failure_reason
    return evidence


async def _configured_model(
    db: AsyncSession,
    *,
    provider: ModelProvider,
    model_name: str,
    capability: str,
) -> ModelProviderModel:
    model = await db.scalar(
        select(ModelProviderModel).where(
            ModelProviderModel.provider_id == provider.id,
            ModelProviderModel.model_id == model_name,
            ModelProviderModel.is_configured.is_(True),
        )
    )
    if model is None:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Model must be configured on the selected provider",
        )
    supported = (
        model.supports_embeddings if capability == "embedding" else model.supports_chat
    )
    if not supported:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            f"Model does not support {capability}",
        )
    if capability == "embedding" and provider.api_style in {
        "responses",
        "anthropic_messages",
    }:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            f"{provider.api_style} does not support embeddings",
        )
    return model


def _chat_model_parameters(model: ModelProviderModel) -> dict[str, object]:
    return {
        "context_window": model.context_window,
        "max_output_tokens": model.max_output_tokens,
        "thinking_levels": list(model.thinking_levels or ["off"]),
        "default_thinking_level": model.default_thinking_level,
        "supports_reasoning": model.supports_reasoning,
        "supports_temperature": model.supports_temperature,
    }


async def _current_provider_revision_id(db: AsyncSession, provider: ModelProvider) -> uuid.UUID:
    revision_id = await db.scalar(
        select(ModelProviderRevision.id).where(
            ModelProviderRevision.provider_id == provider.id,
            ModelProviderRevision.provider_version == provider.version,
        )
    )
    if revision_id is None:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model provider has no revision for the current version",
        )
    return revision_id


async def create_question_embedding_draft(
    db: AsyncSession,
    *,
    body: QuestionEmbeddingDraftCreate,
    actor: Identity,
    purpose: str = QUESTION_EMBEDDING_PURPOSE,
) -> ModelBindingResponse:
    """创建独立的向量用途草稿，不复制或启用其他用途。"""
    if purpose not in (QUESTION_EMBEDDING_PURPOSE, QUESTION_RETRIEVAL_EMBEDDING_PURPOSE):
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "向量用途不受支持")
    if purpose == QUESTION_RETRIEVAL_EMBEDDING_PURPOSE and body.parameters.max_attempts != 1:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "派生检索向量第一版固定单次传输，max_attempts 必须为 1")
    lock = _QUESTION_EMBEDDING_VERSION_LOCK if purpose == QUESTION_EMBEDDING_PURPOSE else _chat_version_lock(purpose)
    await db.execute(select(func.pg_advisory_xact_lock(lock)))
    provider = await db.scalar(
        select(ModelProvider)
        .where(ModelProvider.id == body.provider_id)
        .with_for_update()
    )
    if provider is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model provider not found")
    if not provider.is_enabled:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model provider must be enabled before creating a binding draft",
        )
    model = await _configured_model(
        db,
        provider=provider,
        model_name=body.model_name,
        capability="embedding",
    )
    max_input_tokens = min(model.context_window, 32768)
    parameters = {
        **body.parameters.model_dump(mode="json"),
        "max_input_tokens": max_input_tokens,
        "batch_token_budget": max(
            body.parameters.batch_token_budget,
            max_input_tokens,
        ),
    }
    latest_version = await db.scalar(
        select(func.max(ModelBinding.config_version)).where(
            ModelBinding.purpose == purpose
        )
    )
    binding_id = uuid.uuid4()
    binding = ModelBinding(
        id=binding_id,
        purpose=purpose,
        provider_id=provider.id,
        provider_revision_id=await _current_provider_revision_id(db, provider),
        model_name=body.model_name,
        parameters=parameters,
        embedding_version=(
            f"{body.parameters.vector_text_version if purpose == QUESTION_EMBEDDING_PURPOSE else 'retrieval-v1'}:binding:{binding_id}"
        ),
        config_version=(latest_version or 0) + 1,
        status=ModelBindingStatus.draft,
        created_by=actor.user_id,
        updated_by=actor.user_id,
    )
    try:
        async with db.begin_nested():
            db.add(binding)
            await db.flush()
    except IntegrityError as exc:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model binding version conflict",
        ) from exc
    await append_audit_event(
        db,
        entity_type="model_binding",
        entity_id=binding.id,
        action="model_binding.draft_created",
        actor=actor,
        changes={"config_version": {"new": binding.config_version}},
        evidence=_audit_evidence(binding, status=ModelBindingStatus.draft.value),
        context={
            "embedding_model": binding.model_name,
            "embedding_version": binding.embedding_version,
        },
    )
    await db.refresh(binding)
    return to_binding_response(binding)


async def create_chat_binding_draft(
    db: AsyncSession,
    *,
    purpose: str,
    body: QuestionSplitDraftCreate,
    actor: Identity,
) -> ModelBindingResponse:
    """创建对话补全用途（切题与裁剪三个用途）的草稿版本。

    草稿按期用途独立编号；启用不触发任何向量重建。模型只校验对话能力，图片能力
    由模型发现记录声明（视觉识别在导入时会据此拒绝或退回文本路径）。
    """

    await db.execute(select(func.pg_advisory_xact_lock(_chat_version_lock(purpose))))
    provider = await db.scalar(
        select(ModelProvider)
        .where(ModelProvider.id == body.provider_id)
        .with_for_update()
    )
    if provider is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model provider not found")
    if not provider.is_enabled:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model provider must be enabled before creating a binding draft",
        )
    model = await _configured_model(
        db,
        provider=provider,
        model_name=body.model_name,
        capability="chat",
    )
    if purpose in RECOGNITION_IMAGE_PURPOSES and model.supports_images is not True:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "审核模型必须使用支持图片的模型"
            if purpose == REVIEW_PURPOSE
            else "独立识别和视觉复核必须使用支持图片的模型",
        )
    supplied = body.parameters.model_dump(exclude_unset=True)
    if set(supplied) - {"api_path"}:
        raise BusinessError(ErrorCode.PURPOSE_READ_ONLY, "业务参数已独立，请使用 /api/v1/settings/process-policies/{purpose} 修改；模型选择不会修改流程设置")
    parameters = {"api_path": body.parameters.api_path}
    latest_version = await db.scalar(
        select(func.max(ModelBinding.config_version)).where(
            ModelBinding.purpose == purpose
        )
    )
    binding_id = uuid.uuid4()
    binding = ModelBinding(
        id=binding_id,
        purpose=purpose,
        provider_id=provider.id,
        provider_revision_id=await _current_provider_revision_id(db, provider),
        model_name=body.model_name,
        parameters=parameters,
        config_version=(latest_version or 0) + 1,
        status=ModelBindingStatus.draft,
        created_by=actor.user_id,
        updated_by=actor.user_id,
    )
    try:
        async with db.begin_nested():
            db.add(binding)
            await db.flush()
    except IntegrityError as exc:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model binding version conflict",
        ) from exc
    await append_audit_event(
        db,
        entity_type="model_binding",
        entity_id=binding.id,
        action="model_binding.draft_created",
        actor=actor,
        changes={"config_version": {"new": binding.config_version}},
        evidence=_audit_evidence(binding, status=ModelBindingStatus.draft.value),
    )
    await db.refresh(binding)
    return to_binding_response(binding)


async def restore_recognition_inheritance(
    db: AsyncSession, *, purpose: str, expected_version: int, actor: Identity,
) -> None:
    """退休当前覆盖而非删除版本；运行中的冻结引用仍然可以读取。"""
    if purpose not in RECOGNITION_REVIEW_PURPOSES:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "用途不支持视觉配置继承")
    await db.execute(select(func.pg_advisory_xact_lock(_chat_version_lock(purpose))))
    binding = await db.scalar(select(ModelBinding).where(
        ModelBinding.purpose == purpose, ModelBinding.status == ModelBindingStatus.active,
    ).with_for_update().execution_options(populate_existing=True))
    if binding is None or binding.config_version != expected_version:
        raise BusinessError(ErrorCode.VERSION_CONFLICT, "Model binding version conflict")
    binding.status = ModelBindingStatus.retired
    binding.updated_by = actor.user_id
    await append_audit_event(
        db, entity_type="model_binding", entity_id=binding.id,
        action="model_binding.inheritance_restored", actor=actor,
        evidence={"purpose": purpose, "config_version": binding.config_version,
                  "inherited_from": VISION_PURPOSE},
    )
    await db.commit()


async def _lock_chat_purpose(db: AsyncSession, binding_id: uuid.UUID) -> str:
    """读取配置用途，并在对话补全用途上先取得用途咨询锁，返回用途字符串。

    对话补全用途的切换、停用/恢复与建草稿都按「先用途锁、再配置行锁」取锁：同用途的
    并发切换若各自先锁住自己的目标行，会互相阻塞并在提交时撞上唯一索引
    uq_model_bindings_active_purpose。purpose 不随配置版本变化，可以先无锁读取。
    题目向量等其他用途不取这条锁，保持既有锁顺序不变。
    """

    purpose = await db.scalar(
        select(ModelBinding.purpose).where(ModelBinding.id == binding_id)
    )
    if purpose is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    if purpose in (*CHAT_CHANNEL_PURPOSES, QUESTION_RETRIEVAL_EMBEDDING_PURPOSE):
        await db.execute(select(func.pg_advisory_xact_lock(_chat_version_lock(purpose))))
    return purpose


async def activate_chat_binding(
    db: AsyncSession,
    *,
    binding_id: uuid.UUID,
    expected_version: int,
    actor: Identity,
) -> ModelBindingResponse:
    """原子启用对话补全模型：停用同用途旧版本并让新版本立即对后续导入生效。

    已测试（ready）、曾启用（retired）以及当前生效（active）的配置都能再次启用，因此
    已添加过的模型可以反复 A → B → A 切换：不生成新配置版本，也不要求重新测试，探测
    结果已经写在这条配置自己的状态里。

    用途咨询锁必须先于行锁取得：同用途的两个切换事务若各自先锁住自己的目标行，再去查
    「当前生效」行，会互相阻塞并在提交时撞上唯一索引 uq_model_bindings_active_purpose。
    锁顺序与建草稿、停用/恢复保持一致（先用途锁，再配置行锁）。
    """

    # 先取用途锁（对话补全用途）再按行锁重读目标配置；purpose 不随配置版本变化。
    purpose = await _lock_chat_purpose(db, binding_id)
    if purpose not in (*CHAT_CHANNEL_PURPOSES, QUESTION_RETRIEVAL_EMBEDDING_PURPOSE):
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model binding purpose mismatch",
            details={"purpose": purpose},
        )

    new_binding = await db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == binding_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if new_binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    if new_binding.config_version != expected_version:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model binding version conflict",
            details={"current_version": new_binding.config_version},
        )
    from app.services.settings.layout_capacity import validate_layout_capacity_activation
    await validate_layout_capacity_activation(db, new_binding)
    if new_binding.status is ModelBindingStatus.active and new_binding.is_enabled:
        # 已是当前且启用的重复请求：按成功处理，不重复产生切换副作用（不写审计、
        # 不改 effective_at），也不触碰同用途其他版本。
        response = to_binding_response(new_binding)
        await db.commit()
        return response
    if new_binding.status not in {
        ModelBindingStatus.ready,
        ModelBindingStatus.retired,
        ModelBindingStatus.active,
    }:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model binding is not ready or retired",
            details={"current_status": new_binding.status.value},
        )
    previous_status = new_binding.status
    previous_enabled = new_binding.is_enabled
    old_binding = await db.scalar(
        select(ModelBinding)
        .where(
            ModelBinding.purpose == new_binding.purpose,
            ModelBinding.status == ModelBindingStatus.active,
            ModelBinding.id != new_binding.id,
        )
        .with_for_update()
    )
    if old_binding is not None:
        old_binding.status = ModelBindingStatus.retired
        old_binding.updated_by = actor.user_id
        await db.flush()
    new_binding.status = ModelBindingStatus.active
    # 曾手动停用（is_enabled=False）的配置切回来必须真正恢复可用：只改 status 会让
    # 运行时继续按「当前配置已停用」拒绝导入。
    new_binding.is_enabled = True
    new_binding.effective_at = datetime.now(timezone.utc)
    new_binding.updated_by = actor.user_id
    await db.flush()
    # 变更记录只描述这次真正发生的状态变化，供审计核对原始状态。
    changes: dict[str, dict[str, object]] = {}
    if previous_status is not ModelBindingStatus.active:
        changes["status"] = {
            "old": previous_status.value,
            "new": ModelBindingStatus.active.value,
        }
    if not previous_enabled:
        changes["is_enabled"] = {"old": previous_enabled, "new": True}
    await append_audit_event(
        db,
        entity_type="model_binding",
        entity_id=new_binding.id,
        action="model_binding.activated",
        actor=actor,
        changes=changes,
        evidence={
            **_audit_evidence(new_binding, status=ModelBindingStatus.active.value),
            "retired_binding_id": str(old_binding.id) if old_binding else None,
        },
    )
    await db.commit()
    await db.refresh(new_binding)
    return to_binding_response(new_binding)

async def set_model_binding_enabled(
    db: AsyncSession,
    *,
    binding_id: uuid.UUID,
    expected_version: int,
    enabled: bool,
    actor: Identity,
) -> ModelBindingResponse:
    """停用或恢复当前生效的配置，用于临时暂停该用途的模型调用。

    停用只改 is_enabled，不改 status：配置仍是该用途的生效版本，向量与历史记录
    全部保留，可随时恢复；停用期间新建导入会被 MODEL_NOT_CONFIGURED 拒绝，相似
    检索与查重报可重试错误。不改成 status=retired 是因为「有题目但没有生效向量
    配置」时无法安全激活任何新配置：向量重建需要一个可切换的旧版本。
    """
    # 停用/恢复与切换共用同一锁顺序：对话补全用途先取用途锁再锁配置行，避免与切换
    # 互相等待；题目向量等用途不取这条锁，保持既有行为。
    await _lock_chat_purpose(db, binding_id)
    binding = await db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == binding_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    if binding.config_version != expected_version:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model binding version conflict",
            details={"current_version": binding.config_version},
        )
    if binding.status is not ModelBindingStatus.active:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Only the active model binding can be paused or resumed",
            details={"current_status": binding.status.value},
        )
    previous = binding.is_enabled
    binding.is_enabled = enabled
    binding.updated_by = actor.user_id
    await db.flush()
    await append_audit_event(
        db,
        entity_type="model_binding",
        entity_id=binding.id,
        action="model_binding.enabled" if enabled else "model_binding.disabled",
        actor=actor,
        changes={"is_enabled": {"old": previous, "new": enabled}},
        evidence=_audit_evidence(binding, status=binding.status.value),
    )
    await db.commit()
    await db.refresh(binding)
    return to_binding_response(binding)


async def delete_unactivated_model_binding(
    db: AsyncSession,
    *,
    binding_id: uuid.UUID,
    expected_version: int,
    expected_status: ModelBindingStatus | None = None,
    actor: Identity,
) -> None:
    """删除未启用、生效中或已停用的配置版本及其存储数据。"""

    binding = await db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == binding_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    if binding.config_version != expected_version:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model binding version conflict",
            details={"current_version": binding.config_version},
        )
    if expected_status is not None and binding.status != expected_status:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model binding status changed; please refresh and confirm again",
            details={
                "current_version": binding.config_version,
                "current_status": binding.status.value,
            },
        )
    if expected_status is None and binding.status is ModelBindingStatus.active:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Deleting an active model binding requires explicit expected_status=active",
            details={
                "current_version": binding.config_version,
                "current_status": binding.status.value,
            },
        )
    if binding.status not in {
        ModelBindingStatus.draft,
        ModelBindingStatus.ready,
        ModelBindingStatus.failed,
        ModelBindingStatus.retired,
        ModelBindingStatus.active,
    }:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Only unused, active or retired model bindings can be deleted",
            details={"current_status": binding.status.value},
        )

    if (
        binding.status is ModelBindingStatus.active
        and binding.purpose == QUESTION_EMBEDDING_PURPOSE
    ):
        # 题库已有题目时删掉唯一的生效向量配置，重建流程会失去可切换的旧版本，
        # 之后任何新配置都无法激活，题库会永久停在无向量状态。此时必须先启用替代
        # 配置，让本版本转为已停用再删除。
        question_count = await db.scalar(select(func.count(Question.id))) or 0
        if question_count:
            raise BusinessError(
                ErrorCode.RESOURCE_IN_USE,
                "Active embedding binding with existing questions cannot be deleted",
                details={"question_count": question_count},
            )

    # 已先锁定 binding；不要再锁 rebuild 行，避免 worker 先锁任务后锁绑定形成死锁。
    rebuilds = list(
        (
            await db.scalars(
                select(EmbeddingRebuildJob)
                .where(
                    or_(
                        EmbeddingRebuildJob.old_binding_id == binding.id,
                        EmbeddingRebuildJob.new_binding_id == binding.id,
                    )
                )
            )
        ).all()
    )
    active_rebuild = next(
        (
            rebuild
            for rebuild in rebuilds
            if rebuild.status
            in {
                EmbeddingRebuildStatus.queued,
                EmbeddingRebuildStatus.running,
                EmbeddingRebuildStatus.ready_to_switch,
            }
        ),
        None,
    )
    if active_rebuild is not None:
        raise BusinessError(
            ErrorCode.RESOURCE_IN_USE,
            "Model binding is referenced by an active embedding rebuild",
            details={"rebuild_id": str(active_rebuild.id)},
        )
    # 生效中与已停用的版本都允许连同历史数据一起删除；未生效版本若已有重建
    # 记录，说明它属于某次未完成的切换，必须先清理，不能直接删除。
    cleanup_history = binding.status in {
        ModelBindingStatus.retired,
        ModelBindingStatus.active,
    }
    if not cleanup_history and rebuilds:
        raise BusinessError(
            ErrorCode.RESOURCE_IN_USE,
            "Model binding has an embedding rebuild history",
        )

    if cleanup_history:
        referenced_job = await db.scalar(
            select(ImportJob.id)
            .where(
                ImportJob.status.in_(
                    [ImportJobStatus.queued, ImportJobStatus.running]
                ),
                ImportJob.stage_inputs["embedding_binding_snapshot"][
                    "binding_id"
                ].astext
                == str(binding.id),
            )
            .limit(1)
        )
        if referenced_job is not None:
            raise BusinessError(
                ErrorCode.RESOURCE_IN_USE,
                "Model binding is still referenced by an import job",
                details={"import_job_id": str(referenced_job)},
            )
        unresolved_failure = await db.scalar(
            select(EmbeddingRefreshFailure.id)
            .where(
                EmbeddingRefreshFailure.binding_id == binding.id,
                EmbeddingRefreshFailure.resolved_at.is_(None),
            )
            .with_for_update()
            .limit(1)
        )
        if unresolved_failure is not None:
            raise BusinessError(
                ErrorCode.RESOURCE_IN_USE,
                "Model binding has unresolved embedding refresh failures",
                details={"failure_id": str(unresolved_failure)},
            )

    binding_id_value = binding.id
    model_name = binding.model_name
    config_version = binding.config_version
    previous_status = binding.status.value
    embedding_version = binding.embedding_version

    deleted_vectors = (
        await db.execute(
            delete(QuestionEmbedding).where(
                QuestionEmbedding.embedding_version == embedding_version
            )
        )
    ).rowcount or 0
    deleted_failures = 0
    deleted_rebuilds = 0
    if cleanup_history:
        deleted_failures = (
            await db.execute(
                delete(EmbeddingRefreshFailure).where(
                    EmbeddingRefreshFailure.binding_id == binding.id
                )
            )
        ).rowcount or 0
        for rebuild in rebuilds:
            await db.delete(rebuild)
        deleted_rebuilds = len(rebuilds)
        await db.flush()

    await db.execute(
        delete(ModelBindingFallback).where(
            ModelBindingFallback.binding_id == binding.id
        )
    )
    await db.delete(binding)
    await db.flush()
    await append_audit_event(
        db,
        entity_type="model_binding",
        entity_id=binding_id_value,
        action="model_binding.deleted",
        actor=actor,
        changes={
            "config_version": {"old": config_version},
            "status": {"old": previous_status},
        },
        evidence={
            "model_name": model_name,
            "deleted_vectors": deleted_vectors,
            "deleted_refresh_failures": deleted_failures,
            "deleted_rebuilds": deleted_rebuilds,
        },
    )


async def _begin_binding_test(
    db: AsyncSession,
    *,
    binding_id: uuid.UUID,
    expected_version: int,
    actor: Identity,
) -> BindingTestSnapshot:
    binding = await db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == binding_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    provider = await db.scalar(
        select(ModelProvider)
        .where(ModelProvider.id == binding.provider_id)
        .with_for_update()
    )
    if binding.config_version != expected_version:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model binding version conflict",
            details={"current_version": binding.config_version},
        )
    if binding.status not in {ModelBindingStatus.draft, ModelBindingStatus.failed}:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model binding is not testable in its current status",
            details={"current_status": binding.status.value},
        )
    if provider is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model provider not found")
    if not provider.is_enabled:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model provider is disabled",
        )
    decrypted = decrypt_secret_with_rotation(provider.api_key_ciphertext)
    previous_status = binding.status.value
    binding.status = ModelBindingStatus.testing
    binding.updated_by = actor.user_id
    await db.flush()
    started_event = await append_audit_event(
        db,
        entity_type="model_binding",
        entity_id=binding.id,
        action="model_binding.test_started",
        actor=actor,
        changes={"status": {"old": previous_status, "new": "testing"}},
        evidence=_audit_evidence(binding, status=ModelBindingStatus.testing.value),
        context={
            "embedding_model": binding.model_name,
            "embedding_version": binding.embedding_version,
        },
    )
    default_thinking_level: str | None = None
    thinking_level: str | None = None
    supports_reasoning = False
    snapshot_parameters = dict(binding.parameters)
    if binding.purpose in CHAT_CHANNEL_PURPOSES:
        configured_model = await db.scalar(
            select(ModelProviderModel).where(
                ModelProviderModel.provider_id == provider.id,
                ModelProviderModel.model_id == binding.model_name,
            )
        )
        if configured_model is not None:
            default_thinking_level = configured_model.default_thinking_level
            supports_reasoning = bool(configured_model.supports_reasoning)
        policy = await db.scalar(
            select(ProcessPolicy).where(
                ProcessPolicy.purpose == binding.purpose,
                ProcessPolicy.is_current.is_(True),
            )
        )
        if policy is not None and isinstance(policy.parameters, dict):
            policy_params = (
                review_policy_parameters(policy.parameters)
                if binding.purpose == REVIEW_PURPOSE
                else policy.parameters
            )
            thinking_value = (
                policy_params.get("pdf_thinking_level")
                if binding.purpose == REVIEW_PURPOSE
                else policy_params.get("thinking_level")
            )
            if isinstance(thinking_value, str) and thinking_value:
                thinking_level = thinking_value
            if (
                "timeout_seconds" not in snapshot_parameters
                and "timeout_seconds" in policy_params
            ):
                snapshot_parameters["timeout_seconds"] = policy_params[
                    "timeout_seconds"
                ]
    snapshot = BindingTestSnapshot(
        binding_id=binding.id,
        purpose=binding.purpose,
        config_version=binding.config_version,
        provider_id=provider.id,
        provider_version=provider.version,
        api_base_url=provider.api_base_url,
        api_key=decrypted.plaintext,
        api_style=provider.api_style,
        custom_headers=decrypt_provider_headers(provider.headers_ciphertext),
        model_name=binding.model_name,
        parameters=snapshot_parameters,
        test_token=started_event.id,
        default_thinking_level=default_thinking_level,
        thinking_level=thinking_level,
        supports_reasoning=supports_reasoning,
    )
    await db.commit()
    return snapshot


async def _finish_binding_test(
    db: AsyncSession,
    *,
    snapshot: BindingTestSnapshot,
    probe: ProviderConnectionProbe,
    actor: Identity,
) -> ModelBindingTestResponse:
    binding = await db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == snapshot.binding_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    provider = await db.scalar(
        select(ModelProvider)
        .where(ModelProvider.id == snapshot.provider_id)
        .with_for_update()
    )
    latest_test_token = await db.scalar(
        select(AuditEvent.id)
        .where(
            AuditEvent.entity_id == snapshot.binding_id,
            AuditEvent.action == "model_binding.test_started",
        )
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(1)
    )
    if (
        binding.config_version != snapshot.config_version
        or binding.status != ModelBindingStatus.testing
        or latest_test_token != snapshot.test_token
    ):
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model binding changed while the test was running",
            details={
                "current_version": binding.config_version,
                "current_status": binding.status.value,
            },
        )
    if (
        provider is None
        or provider.version != snapshot.provider_version
        or not provider.is_enabled
    ):
        probe = ProviderConnectionProbe(
            status="failed",
            latency_ms=probe.latency_ms,
            tested_at=probe.tested_at,
            failure_reason="provider_changed",
        )
    binding.status = (
        ModelBindingStatus.ready
        if probe.status == "success"
        else ModelBindingStatus.failed
    )
    binding.updated_by = actor.user_id
    await db.flush()
    request_id = None
    action = (
        "model_binding.test_succeeded"
        if probe.status == "success"
        else "model_binding.test_failed"
    )
    await append_audit_event(
        db,
        entity_type="model_binding",
        entity_id=binding.id,
        action=action,
        actor=actor,
        changes={
            "status": {
                "old": ModelBindingStatus.testing.value,
                "new": binding.status.value,
            }
        },
        evidence=_audit_evidence(
            binding,
            status=binding.status.value,
            duration_ms=probe.latency_ms,
            request_id=request_id,
            failure_reason=probe.failure_reason,
        ),
        request_id=request_id,
        context={
            "embedding_model": binding.model_name,
            "embedding_version": binding.embedding_version,
        },
    )
    await db.refresh(binding)
    await db.commit()
    return ModelBindingTestResponse(
        **to_binding_response(binding).model_dump(), failure_reason=probe.failure_reason
    )


async def _fail_owned_binding_test(
    db: AsyncSession,
    *,
    snapshot: BindingTestSnapshot,
    actor: Identity,
    failure_reason: str,
) -> None:
    binding = await db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == snapshot.binding_id)
        .with_for_update()
    )
    if binding is None:
        await db.rollback()
        return
    latest_test_token = await db.scalar(
        select(AuditEvent.id)
        .where(
            AuditEvent.entity_id == snapshot.binding_id,
            AuditEvent.action == "model_binding.test_started",
        )
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(1)
    )
    if (
        binding.config_version != snapshot.config_version
        or binding.status != ModelBindingStatus.testing
        or latest_test_token != snapshot.test_token
    ):
        await db.rollback()
        return
    binding.status = ModelBindingStatus.failed
    binding.updated_by = actor.user_id
    await db.flush()
    await append_audit_event(
        db,
        entity_type="model_binding",
        entity_id=binding.id,
        action="model_binding.test_failed",
        actor=actor,
        changes={"status": {"old": "testing", "new": "failed"}},
        evidence=_audit_evidence(
            binding,
            status="failed",
            failure_reason=failure_reason,
        ),
        context={
            "embedding_model": binding.model_name,
            "embedding_version": binding.embedding_version,
        },
    )
    await db.commit()


async def _probe_binding(
    gateway: ModelProviderHttpGateway,
    snapshot: BindingTestSnapshot,
) -> ProviderConnectionProbe:
    """按用途选择探测方式：向量走 embeddings，对话补全用途走对话补全。"""

    if snapshot.purpose in CHAT_CHANNEL_PURPOSES:
        probe_messages: list[dict[str, object]] | None = None
        if snapshot.purpose in _VISION_PROBE_PURPOSES:
            probe_messages = [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": _VISION_PROBE_INPUT},
                        {
                            "type": "image_url",
                            "image_url": {"url": _VISION_PROBE_PNG_DATA_URL},
                        },
                    ],
                }
            ]
        return await gateway.probe_chat(
            api_url=snapshot.api_base_url,
            api_key=snapshot.api_key,
            model=snapshot.model_name,
            prompt=_VISION_PROBE_INPUT if probe_messages is not None else _CHAT_PROBE_INPUT,
            messages=probe_messages,
            temperature=float(snapshot.parameters.get("temperature", 0.0)),
            top_p=float(snapshot.parameters.get("top_p", 1.0)),
            # 探测预算由网关固定为最小值；配置里的 max_output_tokens 只用于真实切题。
            response_format=str(
                snapshot.parameters.get("response_format", "json_object")
            ),
            api_path=str(
                snapshot.parameters.get("api_path", "/chat/completions")
            ),
            timeout_seconds=snapshot.parameters.get("timeout_seconds"),
            max_attempts=int(snapshot.parameters.get("max_attempts", 1)),
            api_style=snapshot.api_style,
            custom_headers=snapshot.custom_headers,
            default_thinking_level=snapshot.default_thinking_level,
            thinking_level=snapshot.thinking_level,
            supports_reasoning=snapshot.supports_reasoning,
        )
    return await gateway.probe_embedding(
        api_url=snapshot.api_base_url,
        api_key=snapshot.api_key,
        model=snapshot.model_name,
        input_text=_QUESTION_EMBEDDING_INPUT,
        dimensions=snapshot.parameters["dimension"],
        encoding_format=snapshot.parameters["encoding_format"],
        api_path=snapshot.parameters.get("api_path", "/embeddings"),
        timeout_seconds=snapshot.parameters["timeout_seconds"],
        max_attempts=snapshot.parameters["max_attempts"],
        api_style=snapshot.api_style,
        custom_headers=snapshot.custom_headers,
    )


async def test_model_binding(
    db: AsyncSession,
    *,
    binding_id: uuid.UUID,
    expected_version: int,
    actor: Identity,
    gateway: ModelProviderHttpGateway,
) -> ModelBindingTestResponse:
    """执行绑定连通性测试并记录结果，异常时返回失败探测。"""
    snapshot = await _begin_binding_test(
        db,
        binding_id=binding_id,
        expected_version=expected_version,
        actor=actor,
    )
    started_at = time.perf_counter()
    try:
        probe = await _probe_binding(gateway, snapshot)
    except BusinessError:
        probe = ProviderConnectionProbe(
            status="failed",
            latency_ms=max(0, round((time.perf_counter() - started_at) * 1000)),
            tested_at=datetime.now(timezone.utc),
            failure_reason="provider_validation_failed",
        )
    except asyncio.CancelledError:
        await asyncio.shield(
            _fail_owned_binding_test(
                db,
                snapshot=snapshot,
                actor=actor,
                failure_reason="cancelled",
            )
        )
        raise
    except Exception:
        await asyncio.shield(
            _fail_owned_binding_test(
                db,
                snapshot=snapshot,
                actor=actor,
                failure_reason="unexpected_error",
            )
        )
        raise
    return await _finish_binding_test(
        db,
        snapshot=snapshot,
        probe=probe,
        actor=actor,
    )


async def get_model_binding_fallback(
    db: AsyncSession,
    *,
    binding_id: uuid.UUID,
) -> ModelBindingFallbackResponse | None:
    """读取对话绑定的已审批备用降级模型；未配置时返回 None。"""
    binding = await db.get(ModelBinding, binding_id)
    if binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    if binding.purpose not in CHAT_CHANNEL_PURPOSES:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Only chat model bindings support approved fallback configuration",
        )
    fallback = await db.scalar(
        select(ModelBindingFallback).where(
            ModelBindingFallback.binding_id == binding_id
        )
    )
    if fallback is None:
        return None
    revision = await db.get(ModelProviderRevision, fallback.provider_revision_id)
    provider = await db.get(ModelProvider, revision.provider_id) if revision else None
    return ModelBindingFallbackResponse(
        binding_id=fallback.binding_id,
        provider_id=revision.provider_id if revision else binding.provider_id,
        provider_name=provider.display_name if provider else "服务商不可用",
        model_name=fallback.model_name,
        approved_at=fallback.approved_at,
    )


async def upsert_model_binding_fallback(
    db: AsyncSession,
    *,
    binding_id: uuid.UUID,
    body: ModelBindingFallbackUpsert,
    actor: Identity,
) -> ModelBindingFallbackResponse:
    """为对话用途绑定设置或更新唯一的已审批备用降级模型。"""
    binding = await db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == binding_id)
        .with_for_update()
    )
    if binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    if binding.purpose not in CHAT_CHANNEL_PURPOSES:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Only chat model bindings support approved fallback configuration",
        )
    if binding.provider_id == body.provider_id and binding.model_name == body.model_name:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "备用模型不能与主模型相同",
        )
    provider = await db.scalar(
        select(ModelProvider)
        .where(ModelProvider.id == body.provider_id)
        .with_for_update()
    )
    if provider is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model provider not found")
    if not provider.is_enabled:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model provider must be enabled before configuring a fallback",
        )
    model = await _configured_model(
        db,
        provider=provider,
        model_name=body.model_name,
        capability="chat",
    )
    if binding.purpose in _VISION_PROBE_PURPOSES and model.supports_images is not True:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "该用途需要能接收图片的备用模型",
        )
    revision_id = await _current_provider_revision_id(db, provider)
    now = datetime.now(timezone.utc)
    existing = await db.scalar(
        select(ModelBindingFallback)
        .where(ModelBindingFallback.binding_id == binding.id)
        .with_for_update()
    )
    previous_model = existing.model_name if existing else None
    if existing is None:
        existing = ModelBindingFallback(
            binding_id=binding.id,
            provider_revision_id=revision_id,
            model_name=body.model_name,
            parameters={},
            prompt_version="binding-fallback-v1",
            output_schema_version="v1",
            approved_by=actor.user_id,
            approved_at=now,
        )
        db.add(existing)
    else:
        existing.provider_revision_id = revision_id
        existing.model_name = body.model_name
        existing.approved_by = actor.user_id
        existing.approved_at = now
    await db.flush()
    await append_audit_event(
        db,
        entity_type="model_binding",
        entity_id=binding.id,
        action="model_binding.fallback_updated",
        actor=actor,
        changes={"fallback_model": {"old": previous_model, "new": body.model_name}},
        evidence={
            "purpose": binding.purpose,
            "provider_id": str(provider.id),
            "model_name": body.model_name,
        },
    )
    await db.commit()
    return ModelBindingFallbackResponse(
        binding_id=binding.id,
        provider_id=provider.id,
        provider_name=provider.display_name,
        model_name=body.model_name,
        approved_at=existing.approved_at,
    )


async def delete_model_binding_fallback(
    db: AsyncSession,
    *,
    binding_id: uuid.UUID,
    actor: Identity,
) -> None:
    """清除对话绑定的备用降级模型配置。"""
    binding = await db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == binding_id)
        .with_for_update()
    )
    if binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    if binding.purpose not in CHAT_CHANNEL_PURPOSES:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Only chat model bindings support approved fallback configuration",
        )
    existing = await db.scalar(
        select(ModelBindingFallback)
        .where(ModelBindingFallback.binding_id == binding.id)
        .with_for_update()
    )
    if existing is None:
        return
    old_model = existing.model_name
    await db.delete(existing)
    await db.flush()
    await append_audit_event(
        db,
        entity_type="model_binding",
        entity_id=binding.id,
        action="model_binding.fallback_deleted",
        actor=actor,
        changes={"fallback_model": {"old": old_model, "new": None}},
        evidence={"purpose": binding.purpose, "model_name": old_model},
    )
    await db.commit()
