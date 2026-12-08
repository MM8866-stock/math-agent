"""模型服务商连接的安全读写服务。"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import json
import logging
import time
from typing import Literal
import uuid

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity
from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
from app.clients.split_constants import CHAT_CHANNEL_PURPOSES
from app.models.model_binding import ModelBinding, ModelBindingStatus
from app.models.model_binding_fallback import ModelBindingFallback
from app.models.model_provider import ModelProvider
from app.models.model_provider_model import ModelProviderModel
from app.models.model_provider_revision import ModelProviderRevision
from app.schemas.settings import (
    ModelProviderCreate,
    ModelProviderModelDiscoveryRequest,
    ModelProviderModelInput,
    ModelProviderModelItem,
    ModelProviderModelResponse,
    ModelProviderModelsResponse,
    ModelProviderProbeRequest,
    ModelProviderProbeResponse,
    ModelProviderResponse,
    ModelProviderTestResponse,
    ModelProviderUpdate,
    QuestionEmbeddingDraftCreate,
)
from app.services.audit import append_audit_event, build_changes
from app.services.secrets import (
    DecryptedModelSecret,
    ModelSecretConfigurationError,
    ModelSecretDecryptionError,
    decrypt_secret_with_rotation,
    encrypt_secret,
    mask_secret,
)
from app.services.settings.provider_gateway import (
    _APPROVED_FALLBACK_REASON as _APPROVED_FALLBACK_REASON,
    _FALLBACK_EMERGENCY_TIMEOUT_CAP_SECONDS as _FALLBACK_EMERGENCY_TIMEOUT_CAP_SECONDS,
    ModelProviderHttpGateway as ModelProviderHttpGateway,
    _ApprovedFallbackTarget as _ApprovedFallbackTarget,
    decrypt_provider_headers as decrypt_provider_headers,
    get_model_http_gateway as get_model_http_gateway,
    try_decrypt_provider_headers as try_decrypt_provider_headers,
)
from app.services.settings.provider_protocol import (
    _CHAT_PROBE_MAX_OUTPUT_TOKENS as _CHAT_PROBE_MAX_OUTPUT_TOKENS,
    _CHAT_PROBE_TOTAL_TIMEOUT_SECONDS as _CHAT_PROBE_TOTAL_TIMEOUT_SECONDS,
    _ENABLE_THINKING_OFF_HOST_SUFFIXES as _ENABLE_THINKING_OFF_HOST_SUFFIXES,
    _EXPECTED_EMBEDDING_DIMENSION as _EXPECTED_EMBEDDING_DIMENSION,
    _MODEL_LIST_VALUE_FAILURE_REASONS as _MODEL_LIST_VALUE_FAILURE_REASONS,
    _MODELS_MAX_ITEMS as _MODELS_MAX_ITEMS,
    _MODELS_TOTAL_TIMEOUT_SECONDS as _MODELS_TOTAL_TIMEOUT_SECONDS,
    _PROVIDER_CHAT_TEST_INPUT as _PROVIDER_CHAT_TEST_INPUT,
    _PROVIDER_TEST_INPUT as _PROVIDER_TEST_INPUT,
    _REGIONAL_STREAMING_HOST_SUFFIXES as _REGIONAL_STREAMING_HOST_SUFFIXES,
    _SSE_CHUNK_IDLE_TIMEOUT_SECONDS as _SSE_CHUNK_IDLE_TIMEOUT_SECONDS,
    ProviderConnectionProbe as ProviderConnectionProbe,
    ProviderModelInfo as ProviderModelInfo,
    ProviderModelListResult as ProviderModelListResult,
    _anthropic_part as _anthropic_part,
    _api_path as _api_path,
    _apply_thinking_level as _apply_thinking_level,
    _chat_path as _chat_path,
    _chat_payload as _chat_payload,
    _chat_reply_is_valid as _chat_reply_is_valid,
    _embedding_dimension as _embedding_dimension,
    _embedding_is_valid as _embedding_is_valid,
    _exception_chain as _exception_chain,
    _gemini_model_forbids_zero_thinking as _gemini_model_forbids_zero_thinking,
    _google_part as _google_part,
    _host_matches_suffixes as _host_matches_suffixes,
    _image_data_url as _image_data_url,
    _log_model_list_failure as _log_model_list_failure,
    _messages_contain_images as _messages_contain_images,
    _model_entry_id as _model_entry_id,
    _model_list_failure as _model_list_failure,
    _models_path as _models_path,
    _multimodal_chat_payload as _multimodal_chat_payload,
    _normalize_chat_payload as _normalize_chat_payload,
    _parse_chat_sse_stream as _parse_chat_sse_stream,
    _parse_model_list as _parse_model_list,
    _positive_float as _positive_float,
    _positive_int as _positive_int,
    _provider_headers as _provider_headers,
    _responses_part as _responses_part,
    _should_stream_chat as _should_stream_chat,
    _style_multimodal_message as _style_multimodal_message,
    _supports_enable_thinking_toggle as _supports_enable_thinking_toggle,
)
from app.services.settings.provider_transport import (
    _HTTP_TIMEOUT as _HTTP_TIMEOUT,
    _MAX_RESPONSE_BYTES as _MAX_RESPONSE_BYTES,
    _TOTAL_REQUEST_TIMEOUT_SECONDS as _TOTAL_REQUEST_TIMEOUT_SECONDS,
    CloudflareDohProviderResolver as CloudflareDohProviderResolver,
    PinnedAsyncHTTPTransport as PinnedAsyncHTTPTransport,
    PinnedNetworkBackend as PinnedNetworkBackend,
    ProviderResolver as ProviderResolver,
    ResolvedProviderTarget as ResolvedProviderTarget,
    SystemProviderResolver as SystemProviderResolver,
    _HttpcoreResponseStream as _HttpcoreResponseStream,
    _validated_provider_address as _validated_provider_address,
    validate_provider_target as validate_provider_target,
)
from app.services.settings.usage_accounting import (
    format_price,
    record_chat_attempt_async as record_chat_attempt_async,
)
from app.utils.errors import BusinessError, ErrorCode

logger = logging.getLogger(__name__)

# provider 级连接测试必须在前端 axios 超时（30 秒）之前返回，否则前端已经断开、
# 后端还在探测并写 connection_status，界面与数据库会给出相反的结论。留 5 秒余量。
_PROVIDER_PROBE_TIMEOUT_SECONDS = 25.0
_PROTECTED_BINDING_STATUSES = (
    ModelBindingStatus.active,
    ModelBindingStatus.ready,
    ModelBindingStatus.testing,
    ModelBindingStatus.rebuilding,
    ModelBindingStatus.switching,
)


@dataclass(frozen=True)
class ProviderUpdateResult:
    """提供方更新结果：更新后的提供方与可选的连通性测试结果。"""
    provider: ModelProviderResponse
    connection_test: ModelProviderTestResponse | None = None


ProviderProbeKind = Literal["embedding", "chat", "models"]


@dataclass(frozen=True)
class ProviderProbeTarget:
    """连接测试与换钥探测实际使用的能力、模型与请求参数。

    提交模型列表或测试已保存配置时，只从该配置的模型能力决定探测方式，
    不把历史业务绑定的模型、路径或格式限制拼到新连接上。旧 API 未提交模型列表
    的换钥操作保留绑定探测契约；完全没有可用配置或绑定时退到 /models 通用发现。
    """

    kind: ProviderProbeKind = "models"
    purpose: str | None = None
    model_name: str | None = None
    api_path: str = "/models"
    dimension: int = _EXPECTED_EMBEDDING_DIMENSION
    encoding_format: str = "float"
    temperature: float = 0.0
    top_p: float = 1.0
    response_format: str = "json_object"
    timeout_seconds: float | None = None
    max_attempts: int = 1


_DEFAULT_PROBE_TARGET = ProviderProbeTarget()


@dataclass(frozen=True)
class ModelProviderSnapshot:
    """提供方快照：地址、密钥密文、自定义请求头与版本。"""
    id: uuid.UUID
    api_base_url: str
    api_key_ciphertext: bytes
    api_key_mask: str
    api_style: str
    headers_ciphertext: bytes
    version: int
    models: tuple[ModelProviderModelResponse, ...] = ()
    probe_target: ProviderProbeTarget = _DEFAULT_PROBE_TARGET


async def _record_provider_revision(
    db: AsyncSession, provider: ModelProvider
) -> ModelProviderRevision:
    model_configs = [
        model.model_dump(mode="json")
        for model in await _provider_model_rows(db, provider.id)
    ]
    return ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_style=provider.api_style,
        headers_ciphertext=provider.headers_ciphertext,
        model_configs=model_configs,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        created_by=provider.updated_by,
    )


def _auditable_values(provider: ModelProvider) -> dict:
    return {
        "name": provider.display_name,
        "provider_type": provider.provider_type,
        "api_url": provider.api_base_url,
        "api_style": provider.api_style,
        "enabled": provider.is_enabled,
        "connection_status": provider.connection_status,
    }



def _encrypt_headers(headers: dict[str, str] | None) -> bytes:
    return encrypt_secret(json.dumps(headers or {}, ensure_ascii=False, sort_keys=True))


def _header_masks(headers: dict[str, str]) -> dict[str, str]:
    return {key: "****" for key in headers}


def _resolve_masked_headers(
    submitted_headers: dict[str, str],
    *,
    previous_headers: dict[str, str],
    endpoint_changed: bool,
) -> tuple[dict[str, str] | None, str | None]:
    """解析草稿探测/模型发现里的请求头掩码；换地址时禁止复用旧请求头明文。"""
    previous_by_name = {key.casefold(): value for key, value in previous_headers.items()}
    resolved: dict[str, str] = {}
    for key, value in submitted_headers.items():
        if value == "****":
            if endpoint_changed:
                return None, "headers_required_for_changed_endpoint"
            saved_value = previous_by_name.get(key.casefold())
            if saved_value is None:
                return None, "provider_validation_failed"
            resolved[key] = saved_value
        else:
            resolved[key] = value
    return resolved, None


def _updated_provider_headers(
    snapshot: ModelProviderSnapshot,
    body: ModelProviderUpdate,
    *,
    endpoint_changed: bool = False,
) -> dict[str, str]:
    """一次归一化更新后的请求头，供探测与持久化共用；换地址时禁止复用旧请求头。"""
    if body.clear_headers:
        return {}
    previous, headers_readable = try_decrypt_provider_headers(snapshot.headers_ciphertext)
    if body.headers is None:
        if endpoint_changed and (previous or not headers_readable):
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR,
                "Changing api_url requires re-entering or clearing saved custom headers",
                details={"reason": "headers_required_for_changed_endpoint"},
            )
        return previous
    # HTTP 字段名不区分大小写；掩码只表示保留既有值，不能成为新的上游凭据。
    previous_by_name = {key.casefold(): value for key, value in previous.items()}
    headers: dict[str, str] = {}
    for key, value in body.headers.items():
        if value == "****":
            if endpoint_changed:
                raise BusinessError(
                    ErrorCode.VALIDATION_ERROR,
                    "Changing api_url requires re-entering or clearing saved custom headers",
                    details={"reason": "headers_required_for_changed_endpoint"},
                )
            if key.casefold() not in previous_by_name:
                raise BusinessError(
                    ErrorCode.VALIDATION_ERROR,
                    "Masked header has no saved value; provide a value or remove it",
                )
            value = previous_by_name[key.casefold()]
        headers[key] = value
    return headers


def _model_response(row: ModelProviderModel, *, source: str | None = None) -> ModelProviderModelResponse:
    return ModelProviderModelResponse(
        id=row.model_id,
        provider_model_id=row.id,
        display_name=row.display_name,
        alias=row.alias,
        context_window=row.context_window,
        max_output_tokens=row.max_output_tokens,
        thinking_levels=list(row.thinking_levels or ["off"]),
        default_thinking_level=row.default_thinking_level,
        supports_reasoning=row.supports_reasoning,
        supports_chat=row.supports_chat,
        supports_embeddings=row.supports_embeddings,
        supports_images=row.supports_images,
        supports_documents=row.supports_documents,
        supports_tools=row.supports_tools,
        supports_structured_output=row.supports_structured_output,
        supports_temperature=row.supports_temperature,
        available_for_subagents=row.available_for_subagents,
        capabilities=dict(row.capabilities or {}),
        source=source or row.source,
        input_price=format_price(row.input_price_per_mtok_micros),
        output_price=format_price(row.output_price_per_mtok_micros),
        price_updated_at=row.price_updated_at,
    )


async def _provider_model_rows(
    db: AsyncSession, provider_id: uuid.UUID
) -> list[ModelProviderModelResponse]:
    rows = (
        await db.scalars(
            select(ModelProviderModel)
            .where(
                ModelProviderModel.provider_id == provider_id,
                ModelProviderModel.is_configured.is_(True),
            )
            .order_by(ModelProviderModel.created_at, ModelProviderModel.id)
        )
    ).all()
    return [_model_response(row) for row in rows]


async def _to_provider_response(
    db: AsyncSession, provider: ModelProvider
) -> ModelProviderResponse:
    return to_provider_response(provider, await _provider_model_rows(db, provider.id))


def to_provider_response(
    provider: ModelProvider,
    models: list[ModelProviderModelResponse] | None = None,
) -> ModelProviderResponse:
    """把提供方记录转换为接口响应（含密钥掩码与自定义请求头）。"""
    headers = decrypt_provider_headers(provider.headers_ciphertext)
    return ModelProviderResponse(
        id=provider.id,
        name=provider.display_name,
        provider_type=provider.provider_type,
        api_url=provider.api_base_url,
        enabled=provider.is_enabled,
        has_api_key=bool(provider.api_key_ciphertext),
        key_mask=provider.api_key_mask,
        connection_status=provider.connection_status,
        last_connection_tested_at=provider.last_connection_tested_at,
        version=provider.version,
        created_at=provider.created_at,
        updated_at=provider.updated_at,
        api_style=provider.api_style,
        models=models or [],
        header_names=list(headers),
        header_masks=_header_masks(headers),
    )


async def _ensure_unique_name(
    db: AsyncSession,
    *,
    name: str,
    excluding_id: uuid.UUID | None = None,
) -> None:
    statement = select(ModelProvider.id).where(ModelProvider.display_name == name)
    if excluding_id is not None:
        statement = statement.where(ModelProvider.id != excluding_id)
    if await db.scalar(statement) is not None:
        raise BusinessError(
            ErrorCode.RESOURCE_ALREADY_EXISTS,
            "Model provider name already exists",
        )


async def list_model_providers(db: AsyncSession) -> list[ModelProviderResponse]:
    """列出全部模型提供方。"""
    providers = (
        await db.scalars(
            select(ModelProvider).order_by(ModelProvider.created_at, ModelProvider.id)
        )
    ).all()
    return [await _to_provider_response(db, provider) for provider in providers]


def _model_from_input(
    provider_id: uuid.UUID, config: ModelProviderModelInput
) -> ModelProviderModel:
    return ModelProviderModel(
        provider_id=provider_id,
        model_id=config.id,
        display_name=config.display_name or config.id,
        alias=config.alias,
        context_window=config.context_window,
        max_output_tokens=config.max_output_tokens,
        thinking_levels=list(config.thinking_levels),
        default_thinking_level=config.default_thinking_level,
        supports_reasoning=config.supports_reasoning,
        supports_chat=config.supports_chat,
        supports_embeddings=config.supports_embeddings,
        supports_images=config.supports_images,
        supports_documents=config.supports_documents,
        supports_tools=config.supports_tools,
        supports_structured_output=config.supports_structured_output,
        supports_temperature=config.supports_temperature,
        available_for_subagents=config.available_for_subagents,
        capabilities=dict(config.capabilities),
        source=config.source,
        is_configured=True,
    )


async def _replace_provider_models(
    db: AsyncSession,
    provider_id: uuid.UUID,
    models: list[ModelProviderModelInput],
) -> None:
    # 模型清单的保存不迁移业务用途。移除条目仍保留历史元数据，供不可变 revision
    # 和已冻结任务读取；只有 is_configured=True 的条目可供当前配置与新绑定选择。
    existing = (
        await db.scalars(
            select(ModelProviderModel).where(ModelProviderModel.provider_id == provider_id)
        )
    ).all()
    # 上游模型标识按原值匹配：仅大小写变化也不能重命名历史绑定引用的行。
    by_id = {row.model_id: row for row in existing}
    retained: set[uuid.UUID] = set()
    for config in models:
        row = by_id.get(config.id)
        if row is None:
            row = _model_from_input(provider_id, config)
            db.add(row)
            await db.flush()
        else:
            row.model_id = config.id
            row.display_name = config.display_name or config.id
            row.alias = config.alias
            row.context_window = config.context_window
            row.max_output_tokens = config.max_output_tokens
            row.thinking_levels = list(config.thinking_levels)
            row.default_thinking_level = config.default_thinking_level
            row.supports_reasoning = config.supports_reasoning
            row.supports_chat = config.supports_chat
            row.supports_embeddings = config.supports_embeddings
            row.supports_images = config.supports_images
            row.supports_documents = config.supports_documents
            row.supports_tools = config.supports_tools
            row.supports_structured_output = config.supports_structured_output
            row.supports_temperature = config.supports_temperature
            row.available_for_subagents = config.available_for_subagents
            row.capabilities = dict(config.capabilities)
            row.source = config.source
            row.is_configured = True
        retained.add(row.id)
    for row in existing:
        if row.id not in retained:
            row.is_configured = False


async def create_model_provider(
    db: AsyncSession,
    *,
    body: ModelProviderCreate,
    actor: Identity,
    gateway: ModelProviderHttpGateway,
) -> ModelProviderResponse:
    """创建模型提供方：校验地址与名称唯一后写入并记录审计。"""
    await gateway.resolve_target(body.api_url)
    await _ensure_unique_name(db, name=body.name)
    provider = ModelProvider(
        display_name=body.name,
        provider_type=body.provider_type,
        api_base_url=body.api_url,
        api_style=body.api_style,
        headers_ciphertext=_encrypt_headers(body.headers),
        api_key_ciphertext=encrypt_secret(body.api_key),
        api_key_mask=mask_secret(body.api_key),
        is_enabled=body.enabled,
        created_by=actor.user_id,
        updated_by=actor.user_id,
    )
    # 兼容旧版 API：过去只传 model_name 时会直接创建题目向量草稿；新表结构要求
    # binding 指向已配置模型，因此先把这个旧字段显式落成一条 legacy 向量模型。
    model_configs = list(body.models)
    if not model_configs and body.model_name is not None:
        model_configs = [
            ModelProviderModelInput(
                id=body.model_name,
                supports_chat=False,
                supports_embeddings=True,
                source="legacy",
            )
        ]
    try:
        async with db.begin_nested():
            db.add(provider)
            await db.flush()
            for config in model_configs:
                db.add(_model_from_input(provider.id, config))
            await db.flush()
            db.add(await _record_provider_revision(db, provider))
            await db.flush()
    except IntegrityError as exc:
        raise BusinessError(
            ErrorCode.RESOURCE_ALREADY_EXISTS,
            "Model provider name or model id already exists",
        ) from exc
    await append_audit_event(
        db,
        entity_type="model_provider",
        entity_id=provider.id,
        action="model_provider.created",
        actor=actor,
        changes={
            **build_changes({}, _auditable_values(provider)),
            "key_replaced": True,
            "key_mask": provider.api_key_mask,
            "model_count": len(model_configs),
        },
    )
    if body.model_name is not None and not body.models:
        from app.services.settings.model_bindings import create_question_embedding_draft

        await create_question_embedding_draft(
            db,
            body=QuestionEmbeddingDraftCreate(
                provider_id=provider.id,
                model_name=body.model_name,
            ),
            actor=actor,
        )
    return await _to_provider_response(db, provider)


async def _get_provider_for_update(
    db: AsyncSession,
    provider_id: uuid.UUID,
    *,
    expected_version: int,
) -> ModelProvider:
    provider = await db.scalar(
        select(ModelProvider)
        .where(ModelProvider.id == provider_id)
        .with_for_update()
    )
    if provider is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model provider not found")
    if provider.version != expected_version:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model provider version conflict",
            details={"current_version": provider.version},
        )
    return provider


# 绑定选择顺序：当前生效的配置优先，其次是即将生效/正在验证的，然后是草稿，
# 最后才是 failed/retired。failed 必须参与选择：草稿测试因旧密钥失效而失败后，
# 管理员正是要靠换钥恢复；此时忽略 failed 绑定会退回无关的常量模型，
# 让只支持自定义模型的服务商永远换不上正确密钥。
_PROBE_BINDING_PRIORITY = (
    ModelBindingStatus.active,
    ModelBindingStatus.ready,
    ModelBindingStatus.switching,
    ModelBindingStatus.rebuilding,
    ModelBindingStatus.testing,
    ModelBindingStatus.draft,
    ModelBindingStatus.failed,
    ModelBindingStatus.retired,
)
# 同状态下的用途顺序：题目向量对响应结构和维度的要求更严，先验证它更有信息量；
# 只有对话补全绑定（切题与裁剪）的服务商则自然落到 chat 探测。
_PROBE_PURPOSE_PRIORITY = (QUESTION_EMBEDDING_PURPOSE, *CHAT_CHANNEL_PURPOSES)


def _probe_target_from_models(
    models: Sequence[ModelProviderModelInput],
) -> ProviderProbeTarget:
    """服务配置验证只选本次配置中的模型，不推断历史用途到新模型的映射。

    优先选可对话模型，否则选向量模型；同能力按模型标识稳定排序。一次探测只验证
    被选中的代表模型，不声称已验证整个列表，也不继承业务用途的路径和格式约束。
    """
    if not models:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "At least one configured model is required",
        )
    model = min(
        models,
        key=lambda item: (not item.supports_chat, item.id.casefold(), item.id),
    )
    if model.supports_chat:
        return ProviderProbeTarget(
            kind="chat",
            model_name=model.id,
            api_path="/chat/completions",
            response_format="text",
            timeout_seconds=_PROVIDER_PROBE_TIMEOUT_SECONDS,
        )
    return ProviderProbeTarget(
        kind="embedding",
        model_name=model.id,
        api_path="/embeddings",
        timeout_seconds=_PROVIDER_PROBE_TIMEOUT_SECONDS,
    )


async def _resolve_probe_target(
    db: AsyncSession,
    provider_id: uuid.UUID,
    *,
    prefer_configured_models: bool = True,
) -> ProviderProbeTarget:
    """已保存配置优先验证当前模型；旧换钥 API 可显式保留绑定探测契约。

    无当前配置或兼容旧 API 时，按状态、用途与配置版本选择绑定；完全没有绑定
    才退到 /models 通用发现。移除的历史模型不能参与已保存配置测试。
    """
    if prefer_configured_models:
        models = await _provider_model_rows(db, provider_id)
        if models:
            return _probe_target_from_models(models)

    bindings = (
        await db.scalars(
            select(ModelBinding).where(ModelBinding.provider_id == provider_id)
        )
    ).all()
    if not bindings:
        return _DEFAULT_PROBE_TARGET
    status_priority = {
        status: index for index, status in enumerate(_PROBE_BINDING_PRIORITY)
    }
    purpose_priority = {
        purpose: index for index, purpose in enumerate(_PROBE_PURPOSE_PRIORITY)
    }
    # 未列出的新状态或新用途排在最后，不因为枚举扩展而抛 KeyError。
    status_fallback = len(_PROBE_BINDING_PRIORITY)
    purpose_fallback = len(_PROBE_PURPOSE_PRIORITY)
    binding = min(
        bindings,
        key=lambda row: (
            status_priority.get(row.status, status_fallback),
            purpose_priority.get(row.purpose, purpose_fallback),
            -row.config_version,
        ),
    )
    return _probe_target_from_binding(binding)


def _provider_probe_timeout(value: float | None) -> float:
    """把绑定里的超时压到 provider 级探测的预算内。

    连接测试是同步请求：前端等不到响应就会断开，而后端仍会跑完探测并把
    connection_status 写库，界面于是显示「失败」而数据库记着「成功」。绑定里的
    timeout_seconds 是给真实业务用的（切题默认 120 秒），直接拿来做连接测试必然
    超出前端预算，因此这里统一收敛到 _PROVIDER_PROBE_TIMEOUT_SECONDS。

    这不会削弱绑定测试：切题与裁剪模型页的「测试」走 test_model_binding，仍用绑定
    自己的完整预算，慢速推理模型的判定以那条路径为准。
    """

    if value is None:
        return _PROVIDER_PROBE_TIMEOUT_SECONDS
    return min(value, _PROVIDER_PROBE_TIMEOUT_SECONDS)


def _probe_target_from_binding(binding: ModelBinding) -> ProviderProbeTarget:
    parameters = dict(binding.parameters or {})
    model_name = binding.model_name.strip() if binding.model_name else ""
    if not model_name:
        # 绑定没有可用模型名时同样不能假定常量向量模型，退到通用发现。
        return _DEFAULT_PROBE_TARGET
    # provider 级探测的预算还要受前端超时约束，见 _provider_probe_timeout。
    timeout_seconds = _provider_probe_timeout(
        _positive_float(parameters.get("timeout_seconds")),
    )
    if binding.purpose in CHAT_CHANNEL_PURPOSES:
        response_format = parameters.get("response_format")
        return ProviderProbeTarget(
            kind="chat",
            purpose=binding.purpose,
            model_name=model_name,
            api_path=_api_path(parameters.get("api_path"), "/chat/completions"),
            temperature=_positive_float(parameters.get("temperature")) or 0.0,
            top_p=_positive_float(parameters.get("top_p")) or 1.0,
            response_format=(
                response_format
                if response_format in {"json_object", "text"}
                else "json_object"
            ),
            timeout_seconds=timeout_seconds,
        )
    if binding.purpose != QUESTION_EMBEDDING_PURPOSE:
        # 未知用途没有确定的探测口径，退到通用发现而不是猜一种协议。
        return _DEFAULT_PROBE_TARGET
    encoding_format = parameters.get("encoding_format")
    return ProviderProbeTarget(
        kind="embedding",
        purpose=binding.purpose,
        model_name=model_name,
        api_path=_api_path(parameters.get("api_path"), "/embeddings"),
        # 维度决定向量能否写入 question_embeddings，不接受绑定里的异常值。
        dimension=(
            _positive_int(parameters.get("dimension")) or _EXPECTED_EMBEDDING_DIMENSION
        ),
        encoding_format=(
            encoding_format if isinstance(encoding_format, str) and encoding_format else "float"
        ),
        timeout_seconds=timeout_seconds,
    )


async def _probe_with_target(
    gateway: ModelProviderHttpGateway,
    *,
    api_url: str,
    api_key: str,
    target: ProviderProbeTarget,
    api_style: str = "chat_completions",
    custom_headers: dict[str, str] | None = None,
) -> ProviderConnectionProbe:
    """按 target 选定的能力发起探测；密钥只发往该 provider 自己的地址。"""

    if target.kind == "chat":
        assert target.model_name is not None
        return await gateway.probe_chat(
            api_url=api_url,
            api_key=api_key,
            model=target.model_name,
            prompt=_PROVIDER_CHAT_TEST_INPUT,
            temperature=target.temperature,
            top_p=target.top_p,
            response_format=target.response_format,
            api_path=target.api_path,
            timeout_seconds=target.timeout_seconds,
            max_attempts=target.max_attempts,
            api_style=api_style,
            custom_headers=custom_headers,
        )
    if target.kind == "embedding":
        assert target.model_name is not None
        return await gateway.probe_embedding(
            api_url=api_url,
            api_key=api_key,
            model=target.model_name,
            input_text=_PROVIDER_TEST_INPUT,
            dimensions=target.dimension,
            encoding_format=target.encoding_format,
            api_path=target.api_path,
            timeout_seconds=target.timeout_seconds,
            max_attempts=target.max_attempts,
            api_style=api_style,
            custom_headers=custom_headers,
        )
    # provider 级连接测试仍要贴合前端 30 秒预算，不能因为
    # _MODELS_TOTAL_TIMEOUT_SECONDS 调大而变长。
    return await gateway.probe_models(
        api_url=api_url,
        api_key=api_key,
        timeout_seconds=_provider_probe_timeout(target.timeout_seconds),
        api_style=api_style,
        custom_headers=custom_headers,
    )


async def _get_provider_snapshot(
    db: AsyncSession,
    provider_id: uuid.UUID,
    *,
    expected_version: int,
    submitted_models: list[ModelProviderModelInput] | None = None,
    prefer_configured_models: bool = True,
    target_model_name: str | None = None,
) -> ModelProviderSnapshot:
    provider = await db.get(ModelProvider, provider_id)
    if provider is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model provider not found")
    if provider.version != expected_version:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model provider version conflict",
            details={"current_version": provider.version},
        )
    # 外部 HTTP 期间不持有数据库事务；提交模型时不读取业务绑定作为探测目标。
    models = tuple(await _provider_model_rows(db, provider.id))
    if target_model_name is not None:
        matched = next((item for item in models if item.id == target_model_name), None)
        if matched is None:
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR,
                "Selected model is not configured on this provider",
            )
        probe_target = _probe_target_from_models([matched])
    elif submitted_models is not None:
        probe_target = _probe_target_from_models(submitted_models)
    elif prefer_configured_models and models:
        probe_target = _probe_target_from_models(models)
    else:
        probe_target = await _resolve_probe_target(
            db, provider.id, prefer_configured_models=False
        )
    snapshot = ModelProviderSnapshot(
        id=provider.id,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        api_style=provider.api_style,
        headers_ciphertext=provider.headers_ciphertext,
        version=provider.version,
        models=models,
        probe_target=probe_target,
    )
    await db.commit()
    return snapshot


def _decrypt_provider_secret(ciphertext: bytes) -> DecryptedModelSecret:
    return decrypt_secret_with_rotation(ciphertext)


def _rewrap_provider_secret_if_needed(
    provider: ModelProvider,
    decrypted: DecryptedModelSecret,
) -> None:
    if decrypted.needs_rotation:
        provider.api_key_ciphertext = encrypt_secret(decrypted.plaintext)


async def _rewrap_provider_revisions_if_needed(
    db: AsyncSession,
    provider: ModelProvider,
) -> None:
    revisions = (
        await db.scalars(
            select(ModelProviderRevision).where(
                ModelProviderRevision.provider_id == provider.id
            )
        )
    ).all()
    for revision in revisions:
        revision_secret = _decrypt_provider_secret(revision.api_key_ciphertext)
        if revision_secret.needs_rotation:
            revision.api_key_ciphertext = encrypt_secret(revision_secret.plaintext)


def _connection_test_response(
    probe: ProviderConnectionProbe,
    *,
    version: int,
    target: ProviderProbeTarget = _DEFAULT_PROBE_TARGET,
) -> ModelProviderTestResponse:
    return ModelProviderTestResponse(
        status=probe.status,
        latency_ms=probe.latency_ms,
        tested_at=probe.tested_at,
        version=version,
        probe_kind=target.kind,
        purpose=target.purpose,
        model_name=target.model_name,
        failure_reason=probe.failure_reason,
    )


def _to_models_response(
    result: ProviderModelListResult,
) -> ModelProviderModelsResponse:
    return ModelProviderModelsResponse(
        status=result.status,
        latency_ms=result.latency_ms,
        fetched_at=result.fetched_at,
        models=[
            ModelProviderModelItem(id=model.id, owned_by=model.owned_by)
            for model in result.models
        ],
        truncated=result.truncated,
        failure_reason=result.failure_reason,
    )


async def _append_connection_test_audit(
    db: AsyncSession,
    *,
    provider: ModelProvider,
    probe: ProviderConnectionProbe,
    actor: Identity,
    key_mask: str,
    changes: dict,
    target: ProviderProbeTarget = _DEFAULT_PROBE_TARGET,
    api_url: str | None = None,
    api_style: str | None = None,
) -> None:
    # 审计记录本次实际验证的能力与模型，便于排查「探测成功但导入失败」这类偏差。
    evidence: dict[str, object] = {
        "status": probe.status,
        "latency_ms": probe.latency_ms,
        "failure_reason": probe.failure_reason,
        "key_mask": key_mask,
        "probe_kind": target.kind,
        "api_url": api_url if api_url is not None else provider.api_base_url,
        "api_style": api_style if api_style is not None else provider.api_style,
    }
    if target.purpose is not None:
        evidence["purpose"] = target.purpose
    if target.model_name is not None:
        evidence["model_name"] = target.model_name
    # context 只接受白名单字段；embedding_model 语义固定为向量模型，
    # 因此仅在本次确实探测向量能力时写入，避免把对话模型记成向量模型。
    context = (
        {"embedding_model": target.model_name}
        if target.kind == "embedding" and target.model_name
        else None
    )
    await append_audit_event(
        db,
        entity_type="model_provider",
        entity_id=provider.id,
        action="model_provider.connection_tested",
        actor=actor,
        changes=changes,
        evidence=evidence,
        context=context,
    )


async def test_model_provider(
    db: AsyncSession,
    *,
    provider_id: uuid.UUID,
    expected_version: int,
    model_name: str | None = None,
    actor: Identity,
    gateway: ModelProviderHttpGateway,
) -> ModelProviderTestResponse:
    """测试提供方连通性（可指定已配置的单个模型）并记录结果。"""
    snapshot = await _get_provider_snapshot(
        db,
        provider_id,
        expected_version=expected_version,
        target_model_name=model_name,
    )
    decrypted = _decrypt_provider_secret(snapshot.api_key_ciphertext)
    # 用该 provider 真实关联的模型与参数测试，而不是硬编码的常量模型。
    probe = await _probe_with_target(
        gateway,
        api_url=snapshot.api_base_url,
        api_key=decrypted.plaintext,
        target=snapshot.probe_target,
        api_style=snapshot.api_style,
        custom_headers=decrypt_provider_headers(snapshot.headers_ciphertext),
    )
    provider = await _get_provider_for_update(
        db,
        provider_id,
        expected_version=expected_version,
    )
    old_values = _auditable_values(provider)
    provider.connection_status = probe.status
    provider.last_connection_tested_at = probe.tested_at
    provider.updated_by = actor.user_id
    _rewrap_provider_secret_if_needed(provider, decrypted)
    await _rewrap_provider_revisions_if_needed(db, provider)
    await db.flush()
    changes = build_changes(old_values, _auditable_values(provider))
    if decrypted.needs_rotation:
        changes["key_reencrypted"] = True
        changes["key_mask"] = provider.api_key_mask
    db.add(await _record_provider_revision(db, provider))
    await db.flush()
    await _append_connection_test_audit(
        db,
        provider=provider,
        probe=probe,
        actor=actor,
        key_mask=provider.api_key_mask,
        changes=changes,
        target=snapshot.probe_target,
    )
    await db.refresh(provider)
    return _connection_test_response(
        probe,
        version=provider.version,
        target=snapshot.probe_target,
    )


async def probe_provider_draft(
    db: AsyncSession | None = None,
    *,
    body: ModelProviderProbeRequest,
    gateway: ModelProviderHttpGateway,
) -> ModelProviderProbeResponse:
    """用表单里的地址、密钥、协议与模型名发起真实探测，不写入任何数据。

    支持对话（chat）与向量（embedding）两种探测类型。向量探测仍校验维度一致性；
    编辑已有服务商时可复用已保存密钥（仅限接口地址未变化，避免把旧密钥发往新地址）。
    """

    started_at = time.perf_counter()
    api_key = body.api_key or ""
    headers = dict(body.headers or {})
    if body.provider_id is not None and db is not None:
        provider = await db.get(ModelProvider, body.provider_id)
        if provider is None:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model provider not found")
        endpoint_changed = provider.api_base_url != body.api_url
        if endpoint_changed:
            if not api_key:
                await db.commit()
                return ModelProviderProbeResponse(
                    probe_kind=body.probe_kind,
                    status="failed",
                    latency_ms=0,
                    tested_at=datetime.now(timezone.utc),
                    expected_dimension=_EXPECTED_EMBEDDING_DIMENSION,
                    failure_reason="api_key_required_for_changed_endpoint",
                )
        elif not api_key:
            try:
                api_key = _decrypt_provider_secret(provider.api_key_ciphertext).plaintext
            except (ModelSecretConfigurationError, ModelSecretDecryptionError):
                await db.commit()
                return ModelProviderProbeResponse(
                    probe_kind=body.probe_kind,
                    status="failed",
                    latency_ms=0,
                    tested_at=datetime.now(timezone.utc),
                    expected_dimension=_EXPECTED_EMBEDDING_DIMENSION,
                    failure_reason="api_key_unreadable",
                )
        previous_headers = decrypt_provider_headers(provider.headers_ciphertext)
        resolved_headers, header_failure = _resolve_masked_headers(
            headers,
            previous_headers=previous_headers,
            endpoint_changed=endpoint_changed,
        )
        await db.commit()
        if resolved_headers is None:
            return ModelProviderProbeResponse(
                probe_kind=body.probe_kind,
                status="failed",
                latency_ms=0,
                tested_at=datetime.now(timezone.utc),
                expected_dimension=_EXPECTED_EMBEDDING_DIMENSION,
                failure_reason=header_failure or "provider_validation_failed",
            )
        headers = resolved_headers
    try:
        if body.probe_kind == "chat":
            probe = await gateway.probe_chat(
                api_url=body.api_url,
                api_key=api_key,
                model=body.model_name,
                prompt=_PROVIDER_CHAT_TEST_INPUT,
                response_format="text",
                timeout_seconds=_PROVIDER_PROBE_TIMEOUT_SECONDS,
                api_style=body.api_style,
                custom_headers=headers,
            )
        else:
            probe = await gateway.probe_embedding(
                api_url=body.api_url,
                api_key=api_key,
                model=body.model_name,
                input_text=_PROVIDER_TEST_INPUT,
                dimensions=_EXPECTED_EMBEDDING_DIMENSION,
                encoding_format="float",
                timeout_seconds=_PROVIDER_PROBE_TIMEOUT_SECONDS,
                api_style=body.api_style,
                custom_headers=headers,
            )
    except BusinessError:
        probe = ProviderConnectionProbe(
            status="failed",
            latency_ms=max(0, round((time.perf_counter() - started_at) * 1000)),
            tested_at=datetime.now(timezone.utc),
            failure_reason="provider_validation_failed",
        )
    return ModelProviderProbeResponse(
        probe_kind=body.probe_kind,
        status=probe.status,
        latency_ms=probe.latency_ms,
        tested_at=probe.tested_at,
        expected_dimension=_EXPECTED_EMBEDDING_DIMENSION,
        response_dimension=probe.response_dimension,
        response_model=probe.response_model,
        failure_reason=probe.failure_reason,
    )


async def discover_provider_models(
    db: AsyncSession,
    *,
    body: ModelProviderModelDiscoveryRequest,
    gateway: ModelProviderHttpGateway,
) -> ModelProviderModelsResponse:
    """探测提供方可用模型列表，可复用已保存的提供方配置。"""
    api_key = body.api_key or ""
    headers = dict(body.headers or {})
    if body.provider_id is not None:
        provider = await db.get(ModelProvider, body.provider_id)
        if provider is None:
            raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model provider not found")
        endpoint_changed = provider.api_base_url != body.api_url
        if endpoint_changed:
            if not api_key:
                return _to_models_response(
                    ProviderModelListResult(
                        status="failed",
                        latency_ms=0,
                        fetched_at=datetime.now(timezone.utc),
                        failure_reason="api_key_required_for_changed_endpoint",
                    )
                )
        elif not api_key:
            api_key = _decrypt_provider_secret(provider.api_key_ciphertext).plaintext
        previous_headers = decrypt_provider_headers(provider.headers_ciphertext)
        resolved_headers, header_failure = _resolve_masked_headers(
            headers,
            previous_headers=previous_headers,
            endpoint_changed=endpoint_changed,
        )
        if resolved_headers is None:
            return _to_models_response(
                ProviderModelListResult(
                    status="failed",
                    latency_ms=0,
                    fetched_at=datetime.now(timezone.utc),
                    failure_reason=header_failure or "provider_validation_failed",
                )
            )
        headers = resolved_headers
    started_at = time.perf_counter()
    try:
        result = await gateway.list_models(
            api_url=body.api_url,
            api_key=api_key,
            api_style=body.api_style,
            custom_headers=headers,
        )
    except (BusinessError, ModelSecretConfigurationError, ModelSecretDecryptionError):
        result = ProviderModelListResult(
            status="failed",
            latency_ms=max(0, round((time.perf_counter() - started_at) * 1000)),
            fetched_at=datetime.now(timezone.utc),
            failure_reason="provider_validation_failed",
        )
    return _to_models_response(result)


async def list_provider_models(
    db: AsyncSession,
    *,
    provider_id: uuid.UUID,
    gateway: ModelProviderHttpGateway,
) -> ModelProviderModelsResponse:
    """用已保存服务商的密钥拉取模型清单。

    密钥不出后端：调用方只给 provider_id。外部 HTTP 之前先结束数据库事务，
    与连接测试保持同一口径。
    """

    provider = await db.get(ModelProvider, provider_id)
    if provider is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model provider not found")
    api_base_url = provider.api_base_url
    ciphertext = provider.api_key_ciphertext
    api_style = provider.api_style
    headers = decrypt_provider_headers(provider.headers_ciphertext)
    await db.commit()
    started_at = time.perf_counter()
    try:
        decrypted = _decrypt_provider_secret(ciphertext)
    except (ModelSecretConfigurationError, ModelSecretDecryptionError):
        # 历史密钥无法解密时不能 500：界面据此提示先替换密钥。
        return _to_models_response(
            ProviderModelListResult(
                status="failed",
                latency_ms=0,
                fetched_at=datetime.now(timezone.utc),
                failure_reason="api_key_unreadable",
            )
        )
    try:
        result = await gateway.list_models(
            api_url=api_base_url,
            api_key=decrypted.plaintext,
            api_style=api_style,
            custom_headers=headers,
        )
    except BusinessError:
        result = ProviderModelListResult(
            status="failed",
            latency_ms=max(0, round((time.perf_counter() - started_at) * 1000)),
            fetched_at=datetime.now(timezone.utc),
            failure_reason="provider_validation_failed",
        )
    return _to_models_response(result)


async def update_model_provider(
    db: AsyncSession,
    *,
    provider_id: uuid.UUID,
    body: ModelProviderUpdate,
    actor: Identity,
    gateway: ModelProviderHttpGateway,
) -> ProviderUpdateResult:
    """更新提供方配置，并按需重新做连通性测试。"""
    snapshot = await _get_provider_snapshot(
        db,
        provider_id,
        expected_version=body.version,
        submitted_models=body.models,
        # 未提交 models 的旧换钥 API 保留原来的绑定模型、参数与返回字段契约。
        prefer_configured_models=False,
    )
    effective_url = body.api_url if body.api_url is not None else snapshot.api_base_url
    endpoint_changed = effective_url != snapshot.api_base_url
    if endpoint_changed and not body.replace_api_key:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Changing api_url requires a new api_key",
            details={"reason": "api_key_required_for_changed_endpoint"},
        )
    effective_style = body.api_style if body.api_style is not None else snapshot.api_style
    effective_models = body.models if body.models is not None else snapshot.models
    request_headers = _updated_provider_headers(
        snapshot, body, endpoint_changed=endpoint_changed
    )
    if effective_style in {"responses", "anthropic_messages"} and any(
        model.supports_embeddings for model in effective_models
    ):
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            f"{effective_style} does not support embedding models",
        )
    decrypted = _decrypt_provider_secret(snapshot.api_key_ciphertext)
    probe = None
    if body.replace_api_key:
        assert body.api_key is not None
        # URL、协议、请求头和模型来自同一份有效配置；新密钥只发送到该有效 URL。
        probe = await _probe_with_target(
            gateway,
            api_url=effective_url,
            api_key=body.api_key,
            target=snapshot.probe_target,
            api_style=effective_style,
            custom_headers=request_headers,
        )
    elif body.api_url is not None:
        await gateway.resolve_target(body.api_url)

    provider = await _get_provider_for_update(
        db,
        provider_id,
        expected_version=body.version,
    )
    if body.name is not None and body.name != provider.display_name:
        await _ensure_unique_name(db, name=body.name, excluding_id=provider.id)
    old_values = _auditable_values(provider)
    if probe is not None:
        provider.connection_status = probe.status
        provider.last_connection_tested_at = probe.tested_at
    if probe is not None and probe.status == "failed":
        provider.updated_by = actor.user_id
        _rewrap_provider_secret_if_needed(provider, decrypted)
        await _rewrap_provider_revisions_if_needed(db, provider)
        await db.flush()
        changes = build_changes(old_values, _auditable_values(provider))
        if decrypted.needs_rotation:
            changes["key_reencrypted"] = True
            changes["key_mask"] = provider.api_key_mask
        db.add(await _record_provider_revision(db, provider))
        await db.flush()
        await _append_connection_test_audit(
            db,
            provider=provider,
            probe=probe,
            actor=actor,
            key_mask=mask_secret(body.api_key or decrypted.plaintext),
            changes=changes,
            target=snapshot.probe_target,
            api_url=effective_url,
            api_style=effective_style,
        )
        await db.refresh(provider)
        return ProviderUpdateResult(
            provider=await _to_provider_response(db, provider),
            connection_test=_connection_test_response(
                probe,
                version=provider.version,
                target=snapshot.probe_target,
            ),
        )

    if body.name is not None:
        provider.display_name = body.name
    if body.api_url is not None:
        provider.api_base_url = effective_url
    if body.api_style is not None:
        provider.api_style = effective_style
    if body.clear_headers or body.headers is not None or endpoint_changed:
        provider.headers_ciphertext = _encrypt_headers(request_headers)
    if body.models is not None:
        await _replace_provider_models(db, provider.id, body.models)
        # 模型配置在子表中；显式触碰父行以递增乐观锁版本，令 revision 版本唯一。
        provider.updated_at = datetime.now(timezone.utc)
    if body.replace_api_key:
        assert body.api_key is not None
        provider.api_key_ciphertext = encrypt_secret(body.api_key)
        provider.api_key_mask = mask_secret(body.api_key)
    else:
        _rewrap_provider_secret_if_needed(provider, decrypted)
    await _rewrap_provider_revisions_if_needed(db, provider)
    provider.updated_by = actor.user_id
    try:
        async with db.begin_nested():
            await db.flush()
    except IntegrityError as exc:
        raise BusinessError(
            ErrorCode.RESOURCE_ALREADY_EXISTS,
            "Model provider name already exists",
        ) from exc
    changes = build_changes(old_values, _auditable_values(provider))
    if body.replace_api_key:
        changes["key_replaced"] = True
        changes["key_mask"] = provider.api_key_mask
    elif decrypted.needs_rotation:
        changes["key_reencrypted"] = True
        changes["key_mask"] = provider.api_key_mask
    if probe is not None:
        await _append_connection_test_audit(
            db,
            provider=provider,
            probe=probe,
            actor=actor,
            key_mask=provider.api_key_mask,
            changes=build_changes(old_values, _auditable_values(provider)),
            target=snapshot.probe_target,
            api_url=effective_url,
            api_style=effective_style,
        )
    db.add(await _record_provider_revision(db, provider))
    await db.flush()
    await append_audit_event(
        db,
        entity_type="model_provider",
        entity_id=provider.id,
        action="model_provider.updated",
        actor=actor,
        changes=changes,
    )
    await db.refresh(provider)
    return ProviderUpdateResult(
        provider=await _to_provider_response(db, provider),
        connection_test=(
            None
            if probe is None
            else _connection_test_response(
                probe,
                version=provider.version,
                target=snapshot.probe_target,
            )
        ),
    )


async def _binding_purposes(
    db: AsyncSession,
    *,
    provider_id: uuid.UUID,
    statuses: tuple[ModelBindingStatus, ...] | None = None,
) -> list[str]:
    statement = select(ModelBinding.purpose).where(
        ModelBinding.provider_id == provider_id
    )
    if statuses is not None:
        statement = statement.where(ModelBinding.status.in_(statuses))
    purposes = (await db.scalars(statement.distinct().order_by(ModelBinding.purpose))).all()
    return list(purposes)


async def _fallback_binding_purposes(
    db: AsyncSession,
    *,
    provider_id: uuid.UUID,
) -> list[str]:
    statement = (
        select(ModelBinding.purpose)
        .join(ModelBindingFallback, ModelBindingFallback.binding_id == ModelBinding.id)
        .join(
            ModelProviderRevision,
            ModelProviderRevision.id == ModelBindingFallback.provider_revision_id,
        )
        .where(ModelProviderRevision.provider_id == provider_id)
        .distinct()
        .order_by(ModelBinding.purpose)
    )
    return list((await db.scalars(statement)).all())


async def disable_model_provider(
    db: AsyncSession,
    *,
    provider_id: uuid.UUID,
    expected_version: int,
    actor: Identity,
) -> ModelProviderResponse:
    """停用提供方：受保护绑定在用则拒绝，可用时顺便轮换密钥并写审计。"""
    provider = await _get_provider_for_update(
        db,
        provider_id,
        expected_version=expected_version,
    )
    affected_purposes = await _binding_purposes(
        db,
        provider_id=provider.id,
        statuses=_PROTECTED_BINDING_STATUSES,
    )
    if affected_purposes:
        raise BusinessError(
            ErrorCode.RESOURCE_IN_USE,
            "Model provider is used by protected bindings",
            details={
                "reason": "provider_protected_bindings",
                "affected_purposes": affected_purposes,
            },
        )

    # 停用只改变可用状态，不需要读取密钥明文。历史密钥可能使用已轮换或
    # 暂时不可用的主密钥加密；此时仍应允许管理员停用，保留原密文供后续
    # 修复加密配置后使用或删除。能够解密时再顺便完成密钥轮换。
    decrypted: DecryptedModelSecret | None
    try:
        decrypted = _decrypt_provider_secret(provider.api_key_ciphertext)
    except (ModelSecretConfigurationError, ModelSecretDecryptionError):
        decrypted = None
    if provider.is_enabled or (decrypted is not None and decrypted.needs_rotation):
        old_values = _auditable_values(provider)
        provider.is_enabled = False
        provider.updated_by = actor.user_id
        if decrypted is not None:
            _rewrap_provider_secret_if_needed(provider, decrypted)
            try:
                await _rewrap_provider_revisions_if_needed(db, provider)
            except (ModelSecretConfigurationError, ModelSecretDecryptionError):
                # 某条历史 revision 失效时也不能阻断停用；保留原密文，待
                # 加密配置修复后再由后续密钥操作完成轮换。
                pass
        await db.flush()
        changes = build_changes(old_values, _auditable_values(provider))
        if decrypted is not None and decrypted.needs_rotation:
            changes["key_reencrypted"] = True
            changes["key_mask"] = provider.api_key_mask
        db.add(await _record_provider_revision(db, provider))
        await db.flush()
        await append_audit_event(
            db,
            entity_type="model_provider",
            entity_id=provider.id,
            action="model_provider.disabled",
            actor=actor,
            changes=changes,
        )
        await db.refresh(provider)
    return await _to_provider_response(db, provider)


async def enable_model_provider(
    db: AsyncSession,
    *,
    provider_id: uuid.UUID,
    expected_version: int,
    actor: Identity,
) -> ModelProviderResponse:
    """重新启用提供方：只改变服务商自身可用状态，不自动启用或改写任何用途绑定。"""
    provider = await _get_provider_for_update(
        db,
        provider_id,
        expected_version=expected_version,
    )
    decrypted: DecryptedModelSecret | None
    try:
        decrypted = _decrypt_provider_secret(provider.api_key_ciphertext)
    except (ModelSecretConfigurationError, ModelSecretDecryptionError):
        decrypted = None
    if not provider.is_enabled or (decrypted is not None and decrypted.needs_rotation):
        old_values = _auditable_values(provider)
        provider.is_enabled = True
        provider.updated_by = actor.user_id
        if decrypted is not None:
            _rewrap_provider_secret_if_needed(provider, decrypted)
            try:
                await _rewrap_provider_revisions_if_needed(db, provider)
            except (ModelSecretConfigurationError, ModelSecretDecryptionError):
                pass
        await db.flush()
        changes = build_changes(old_values, _auditable_values(provider))
        if decrypted is not None and decrypted.needs_rotation:
            changes["key_reencrypted"] = True
            changes["key_mask"] = provider.api_key_mask
        db.add(await _record_provider_revision(db, provider))
        await db.flush()
        await append_audit_event(
            db,
            entity_type="model_provider",
            entity_id=provider.id,
            action="model_provider.enabled",
            actor=actor,
            changes=changes,
        )
        await db.refresh(provider)
    return await _to_provider_response(db, provider)


async def delete_model_provider(
    db: AsyncSession,
    *,
    provider_id: uuid.UUID,
    expected_version: int,
    actor: Identity,
) -> None:
    """删除提供方；启用中或仍被绑定引用时拒绝。"""
    provider = await _get_provider_for_update(
        db,
        provider_id,
        expected_version=expected_version,
    )
    if provider.is_enabled:
        raise BusinessError(
            ErrorCode.RESOURCE_IN_USE,
            "Model provider must be disabled before deletion",
            details={"reason": "provider_must_be_disabled"},
        )
    affected_purposes = sorted(
        {
            *(await _binding_purposes(db, provider_id=provider.id)),
            *(await _fallback_binding_purposes(db, provider_id=provider.id)),
        }
    )
    if affected_purposes:
        raise BusinessError(
            ErrorCode.RESOURCE_IN_USE,
            "Model provider still has model bindings",
            details={
                "reason": "provider_has_bindings",
                "affected_purposes": affected_purposes,
            },
        )
    provider_id_value = provider.id
    old_values = _auditable_values(provider)
    key_mask = provider.api_key_mask
    await db.delete(provider)
    await db.flush()
    await append_audit_event(
        db,
        entity_type="model_provider",
        entity_id=provider_id_value,
        action="model_provider.deleted",
        actor=actor,
        changes={
            **build_changes(old_values, {}),
            "key_mask": key_mask,
        },
    )
