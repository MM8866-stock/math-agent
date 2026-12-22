"""模型服务商出站 HTTP 网关：并发限流、审批降级与探活执行。"""

import asyncio
from dataclasses import dataclass, replace
from datetime import datetime, timezone
import json
import logging
import sys
import time
from typing import Any
import uuid

import httpx
from sqlalchemy import select

from app.clients.concurrency_limiter import (
    OutboundConcurrencyLimiter,
    get_outbound_concurrency_limiter,
)
from app.clients.provider_targets import credential_required
from app.clients.split_constants import VISION_PURPOSE
from app.clients.retry_policy import (
    GATEWAY_RETRY_AFTER_LIMIT,
    TRANSIENT_GATEWAY_STATUSES,
    extract_retry_after_seconds,
    is_fallback_eligible_error,
    is_retryable_transport_error,
)
from app.database import SyncSessionLocal
from app.models.model_binding import ModelBinding
from app.models.model_binding_fallback import ModelBindingFallback
from app.models.model_provider import ModelProvider
from app.models.model_provider_model import ModelProviderModel
from app.models.model_provider_revision import ModelProviderRevision
from app.services.secrets import (
    ModelSecretConfigurationError,
    ModelSecretDecryptionError,
    decrypt_secret_with_rotation,
)
from app.services.settings.provider_protocol import (
    _CHAT_PROBE_MAX_OUTPUT_TOKENS,
    _CHAT_PROBE_TOTAL_TIMEOUT_SECONDS,
    _MODELS_MAX_ITEMS,
    _MODELS_TOTAL_TIMEOUT_SECONDS,
    _SSE_CHUNK_IDLE_TIMEOUT_SECONDS,
    ProviderConnectionProbe,
    ProviderModelListResult,
    StrictJsonSchema,
    _apply_thinking_level,
    _chat_path,
    _chat_payload,
    _chat_reply_is_valid,
    _embedding_dimension,
    _embedding_is_valid,
    _log_model_list_failure,
    _messages_contain_images,
    _model_list_failure,
    _models_path,
    _normalize_chat_payload,
    _parse_chat_sse_stream,
    _parse_model_list,
    _positive_float,
    _provider_headers,
    _should_stream_chat,
)
from app.services.settings.provider_transport import (
    _HTTP_TIMEOUT,
    _MAX_RESPONSE_BYTES,
    _TOTAL_REQUEST_TIMEOUT_SECONDS,
    PinnedAsyncHTTPTransport,
    ProviderResolver,
    ResolvedProviderTarget,
    SystemProviderResolver,
    validate_provider_target,
)
from app.services.settings.usage_accounting import (
    BeforeModelSendTimeout, ModelCallContext, mark_model_call_timeout, observe_model_call, record_model_calls,
)
from app.utils.errors import BusinessError, ErrorCode

logger = logging.getLogger(__name__)
_FALLBACK_EMERGENCY_TIMEOUT_CAP_SECONDS = 90.0


def _facade_attr(name: str, default: Any) -> Any:
    """读取门面模块 model_providers 上可能被测试或运行期替换的符号，不触发提前导入。"""
    facade = sys.modules.get("app.services.settings.model_providers")
    if facade is None:
        return default
    return getattr(facade, name, default)


def try_decrypt_provider_headers(ciphertext: bytes | None) -> tuple[dict[str, str], bool]:
    """解密提供方自定义请求头，返回 (请求头字典, 是否可读)。空密文视为可读空字典。"""
    if not ciphertext:
        return {}, True
    try:
        decrypted = decrypt_secret_with_rotation(ciphertext).plaintext
        value = json.loads(decrypted)
    except (
        ModelSecretConfigurationError,
        ModelSecretDecryptionError,
        UnicodeDecodeError,
        json.JSONDecodeError,
    ):
        return {}, False
    if not isinstance(value, dict):
        return {}, False
    return {
        key: item
        for key, item in value.items()
        if isinstance(key, str) and isinstance(item, str)
    }, True


def decrypt_provider_headers(ciphertext: bytes | None) -> dict[str, str]:
    """解密提供方自定义请求头，解密失败时返回空字典。"""
    headers, _ = try_decrypt_provider_headers(ciphertext)
    return headers


@dataclass(frozen=True)
class _ApprovedFallbackTarget:
    """已审批且通过能力校验的备用模型目标（不递归降级）。"""

    provider_id: uuid.UUID
    revision_id: uuid.UUID
    api_url: str
    api_key: str
    api_style: str
    custom_headers: dict[str, str]
    model: str
    max_output_tokens: int
    default_thinking_level: str | None
    supports_reasoning: bool
    parameters: dict[str, Any]


class ModelProviderHttpGateway:
    """提供方出站网关：固定地址、限时限长并统一错误语义。"""

    def __init__(
        self,
        *,
        resolver: ProviderResolver | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        total_timeout: float = _TOTAL_REQUEST_TIMEOUT_SECONDS,
        max_response_bytes: int = _MAX_RESPONSE_BYTES,
        runtime_session_factory=None,
        concurrency_limiter: OutboundConcurrencyLimiter | None = None,
        enable_fallback: bool | None = None,
    ) -> None:
        self.resolver = resolver or SystemProviderResolver()
        self._transport = transport
        self._total_timeout = total_timeout
        self._max_response_bytes = max_response_bytes
        self._has_custom_session_factory = runtime_session_factory is not None
        self._runtime_session_factory = runtime_session_factory or SyncSessionLocal
        # 注入传输用于模拟上游。只有调用方同时指定存储时才保存这类请求。
        self._call_record_session_factory = (
            self._runtime_session_factory if transport is None else runtime_session_factory
        )
        self._concurrency_limiter = concurrency_limiter
        self._enable_fallback = enable_fallback

    def _active_concurrency_limiter(self) -> OutboundConcurrencyLimiter | None:
        if self._concurrency_limiter is not None:
            return self._concurrency_limiter
        # 纯离线 mock transport 单测未显式注入限流器时不触碰宿主 Redis。
        if self._transport is not None:
            return None
        return get_outbound_concurrency_limiter()

    def _fallback_enabled(self) -> bool:
        if self._enable_fallback is not None:
            return self._enable_fallback
        return self._transport is None or self._has_custom_session_factory

    def _runtime_parameters(self, provider_id, model):
        from app.services.settings.model_capabilities import runtime_capabilities_sync

        # Celery 的同步任务会反复创建事件循环；使用短同步会话避免跨循环复用 asyncpg 连接。
        with self._runtime_session_factory() as session:
            return runtime_capabilities_sync(session, provider_id, model)

    def _load_approved_fallback(
        self,
        context: ModelCallContext,
        *,
        primary_provider_id: uuid.UUID | None,
        primary_revision_id: uuid.UUID | None,
        primary_model: str,
        needs_images: bool,
    ) -> _ApprovedFallbackTarget | None:
        """在独立短同步会话里读取并校验该 binding 已审批的唯一备用模型。"""
        if context.binding_id is None:
            return None
        from app.services.settings.model_capabilities import (
            revision_capabilities,
            runtime_capabilities_sync,
        )

        try:
            with self._runtime_session_factory() as session:
                fallback = session.scalar(
                    select(ModelBindingFallback)
                    .where(ModelBindingFallback.binding_id == context.binding_id)
                    .execution_options(populate_existing=True)
                )
                if fallback is None:
                    return None
                binding = session.get(
                    ModelBinding, context.binding_id, populate_existing=True
                )
                if (
                    binding is None
                    or not binding.is_enabled
                    or binding.purpose != context.role
                    or binding.provider_id != context.provider_id
                    or binding.model_name != primary_model
                ):
                    return None
                revision = session.get(
                    ModelProviderRevision,
                    fallback.provider_revision_id,
                    populate_existing=True,
                )
                if revision is None or revision.revoked_at is not None:
                    logger.warning(
                        "approved fallback skipped: revision unavailable (purpose=%s)",
                        context.purpose,
                    )
                    return None
                provider = session.get(
                    ModelProvider, revision.provider_id, populate_existing=True
                )
                if provider is None or not provider.is_enabled:
                    logger.warning(
                        "approved fallback skipped: provider disabled (purpose=%s)",
                        context.purpose,
                    )
                    return None
                if (
                    provider.id == primary_provider_id
                    and revision.id == primary_revision_id
                    and fallback.model_name == primary_model
                ):
                    return None
                model_row = session.scalar(
                    select(ModelProviderModel)
                    .where(
                        ModelProviderModel.provider_id == provider.id,
                        ModelProviderModel.model_id == fallback.model_name,
                        ModelProviderModel.is_configured.is_(True),
                    )
                    .execution_options(populate_existing=True)
                )
                if model_row is None or not model_row.supports_chat:
                    logger.warning(
                        "approved fallback skipped: model unavailable for chat (purpose=%s)",
                        context.purpose,
                    )
                    return None
                if needs_images:
                    rev_caps = revision_capabilities(revision, fallback.model_name)
                    supports_images = (
                        model_row.supports_images
                        if model_row.supports_images is not None
                        else rev_caps.get("supports_images")
                    )
                    if supports_images is not True:
                        logger.warning(
                            "approved fallback skipped: fallback model lacks image support (purpose=%s)",
                            context.purpose,
                        )
                        return None
                runtime = runtime_capabilities_sync(
                    session, provider.id, fallback.model_name
                )
                secret = decrypt_secret_with_rotation(revision.api_key_ciphertext)
                if credential_required(revision.api_base_url) and not secret.plaintext.strip():
                    logger.warning(
                        "approved fallback skipped: credential missing (purpose=%s)",
                        context.purpose,
                    )
                    return None
                custom_headers = decrypt_provider_headers(revision.headers_ciphertext)
                return _ApprovedFallbackTarget(
                    provider_id=provider.id,
                    revision_id=revision.id,
                    api_url=revision.api_base_url,
                    api_key=secret.plaintext,
                    api_style=revision.api_style or "chat_completions",
                    custom_headers=custom_headers,
                    model=fallback.model_name,
                    max_output_tokens=int(runtime["max_output_tokens"]),
                    default_thinking_level=runtime["default_thinking_level"],
                    supports_reasoning=bool(runtime.get("supports_reasoning")),
                    parameters=dict(fallback.parameters or {}),
                )
        except Exception as exc:
            logger.warning(
                "approved fallback lookup failed (purpose=%s): %s",
                context.purpose,
                type(exc).__name__,
            )
            return None

    async def resolve_target(self, api_url: str) -> ResolvedProviderTarget:
        """解析提供方地址，DNS 超时抛校验错误。"""
        validate_fn = _facade_attr("validate_provider_target", validate_provider_target)
        try:
            return await asyncio.wait_for(
                validate_fn(api_url, resolver=self.resolver),
                timeout=self._total_timeout,
            )
        except TimeoutError as exc:
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR,
                "Model provider DNS resolution exceeded the total deadline",
            ) from exc

    async def _request_embedding(
        self,
        *,
        target: ResolvedProviderTarget,
        api_key: str,
        model: str,
        input_text: str | list[str],
        dimensions: int,
        encoding_format: str,
        api_path: str,
        timeout_seconds: float,
        api_style: str = "chat_completions",
        custom_headers: dict[str, str] | None = None,
        call_context: ModelCallContext,
        operation: str,
    ) -> object:
        if api_style in {"responses", "anthropic_messages"}:
            raise ValueError("embedding_not_supported")
        transport_cls = _facade_attr(
            "PinnedAsyncHTTPTransport", PinnedAsyncHTTPTransport
        )
        transport = self._transport or transport_cls(target)
        if api_style == "google_generative_ai":
            values = [input_text] if isinstance(input_text, str) else input_text
            wire_model = model if model.startswith("models/") else f"models/{model}"
            clean_model = wire_model.removeprefix("models/")
            request_path = f"/models/{clean_model}:batchEmbedContents?key={api_key}"
            payload: dict[str, object] = {
                "requests": [
                    {
                        "model": wire_model,
                        "content": {"parts": [{"text": value}]},
                        "outputDimensionality": dimensions,
                    }
                    for value in values
                ]
            }
        else:
            request_path = api_path
            payload = {
                "model": model,
                "input": input_text,
                "dimensions": dimensions,
                "encoding_format": encoding_format,
            }
        with observe_model_call(
            call_context, model=model, api_style=api_style,
            operation=operation,
        ) as received:
            async with httpx.AsyncClient(
                transport=transport,
                timeout=httpx.Timeout(
                    connect=min(max(_HTTP_TIMEOUT.connect or 10.0, 10.0), timeout_seconds),
                    # 调用方传入的 timeout_seconds 是已经算好的剩余预算，读取阶段就是
                    # 这一次调用的硬预算，不能被 _HTTP_TIMEOUT 的 20 秒默认值截短。
                    read=timeout_seconds,
                    write=min(_HTTP_TIMEOUT.write or timeout_seconds, timeout_seconds),
                    pool=min(_HTTP_TIMEOUT.pool or timeout_seconds, timeout_seconds),
                ),
                follow_redirects=False,
                trust_env=False,
            ) as client:
                async with client.stream(
                    "POST",
                    f"{target.api_url}{request_path}",
                    headers=_provider_headers(api_style, api_key, custom_headers),
                    json=payload,
                ) as response:
                    if 300 <= response.status_code < 400:
                        raise ValueError("redirect_not_allowed")
                    response.raise_for_status()
                    content_length = response.headers.get("Content-Length")
                    if content_length is not None and int(content_length) > self._max_response_bytes:
                        raise ValueError("response_too_large")
                    chunks: list[bytes] = []
                    size = 0
                    async for chunk in response.aiter_bytes():
                        size += len(chunk)
                        if size > self._max_response_bytes:
                            raise ValueError("response_too_large")
                        chunks.append(chunk)
            result = json.loads(b"".join(chunks))
            if api_style == "google_generative_ai" and isinstance(result, dict) and isinstance(result.get("embeddings"), list):
                embeddings = result["embeddings"]
                result = {
                    "usage": result.get("usageMetadata"),
                    "model": model,
                    "data": [
                        {"index": index, "embedding": item.get("values")}
                        for index, item in enumerate(embeddings)
                        if isinstance(item, dict)
                    ],
                }
            received(result, valid=_embedding_is_valid(
                result, expected_dimension=dimensions,
                expected_count=1 if isinstance(input_text, str) else len(input_text),
            ))
            return result

    @record_model_calls
    async def embed(
        self,
        *,
        api_url: str,
        api_key: str,
        model: str,
        input_texts: list[str],
        dimensions: int,
        encoding_format: str,
        api_path: str = "/embeddings",
        timeout_seconds: float = 60.0,
        api_style: str = "chat_completions",
        custom_headers: dict[str, str] | None = None,
        context: ModelCallContext | None = None,
    ) -> object:
        """在剩余时限内调用向量接口并返回向量结果。"""
        context = context or ModelCallContext(purpose="question_embedding")
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise TimeoutError
        validate_fn = _facade_attr("validate_provider_target", validate_provider_target)
        target = await asyncio.wait_for(
            validate_fn(api_url, resolver=self.resolver),
            timeout=remaining,
        )
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise TimeoutError
        return await asyncio.wait_for(
            self._request_embedding(
                call_context=context, operation="production_embedding",
                target=target,
                api_key=api_key,
                model=model,
                input_text=input_texts,
                dimensions=dimensions,
                encoding_format=encoding_format,
                api_path=api_path,
                timeout_seconds=remaining,
                api_style=api_style,
                custom_headers=custom_headers,
            ),
            timeout=remaining,
        )

    @record_model_calls
    async def probe_embedding(
        self,
        *,
        api_url: str,
        api_key: str,
        model: str,
        input_text: str,
        dimensions: int,
        encoding_format: str,
        api_path: str = "/embeddings",
        timeout_seconds: float | None = None,
        max_attempts: int = 1,
        api_style: str = "chat_completions",
        custom_headers: dict[str, str] | None = None,
        context: ModelCallContext | None = None,
        operation: str = "provider_test",
    ) -> ProviderConnectionProbe:
        """探测向量接口连通性与维度，失败时返回失败探测结果。"""
        context = context or ModelCallContext(purpose="question_embedding")
        started_at = time.perf_counter()
        tested_at = datetime.now(timezone.utc)
        failure_reason = "request_failed"
        target_resolved = False
        response_model: str | None = None
        response_dimension: int | None = None
        # 绑定测试（test_model_binding）必须用绑定自己的预算：上游对慢速向量模型
        # 常要 25～35 秒才返回，被网关默认的 30 秒截短会变成假失败；网关默认值只
        # 是调用方没给预算时的兜底。provider 级探测不受影响，那条路径在 _probe_target
        # 之前已被 _provider_probe_timeout 收敛，前端预算仍受保护。
        request_timeout = _positive_float(timeout_seconds) or self._total_timeout
        deadline = asyncio.get_running_loop().time() + request_timeout
        validate_fn = _facade_attr("validate_provider_target", validate_provider_target)

        async def execute_probe() -> object:
            nonlocal target_resolved
            last_error: Exception | None = None
            for _ in range(max_attempts):
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError
                target = await asyncio.wait_for(
                    validate_fn(api_url, resolver=self.resolver),
                    timeout=remaining,
                )
                target_resolved = True
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError
                try:
                    return await self._request_embedding(
                        call_context=context, operation=operation,
                        target=target,
                        api_key=api_key,
                        model=model,
                        input_text=input_text,
                        dimensions=dimensions,
                        encoding_format=encoding_format,
                        api_path=api_path,
                        timeout_seconds=remaining,
                        api_style=api_style,
                        custom_headers=custom_headers,
                    )
                except Exception as exc:
                    last_error = exc
            assert last_error is not None
            raise last_error

        try:
            payload = await asyncio.wait_for(
                execute_probe(),
                timeout=request_timeout,
            )
            if isinstance(payload, dict):
                payload_response_model = payload.get("model")
                response_model = (
                    payload_response_model
                    if isinstance(payload_response_model, str)
                    else None
                )
            response_dimension = _embedding_dimension(payload)
            if _embedding_is_valid(payload, expected_dimension=dimensions):
                return ProviderConnectionProbe(
                    status="success",
                    latency_ms=max(
                        0,
                        round((time.perf_counter() - started_at) * 1000),
                    ),
                    tested_at=tested_at,
                    response_model=response_model,
                    response_dimension=response_dimension,
                )
            failure_reason = "invalid_embedding_response"
        except TimeoutError as exc:
            if not target_resolved:
                raise BusinessError(
                    ErrorCode.VALIDATION_ERROR,
                    "Model provider DNS resolution exceeded the total deadline",
                ) from exc
            failure_reason = "timeout"
        except ValueError as exc:
            if str(exc) in {"redirect_not_allowed", "response_too_large"}:
                failure_reason = str(exc)
        except Exception:
            failure_reason = "request_failed"
        return ProviderConnectionProbe(
            status="failed",
            latency_ms=max(0, round((time.perf_counter() - started_at) * 1000)),
            tested_at=tested_at,
            failure_reason=failure_reason,
            response_model=response_model,
            response_dimension=response_dimension,
        )

    async def _request_chat(
        self,
        *,
        target: ResolvedProviderTarget,
        api_key: str,
        model: str,
        messages: list[dict[str, object]],
        temperature: float,
        top_p: float,
        max_output_tokens: int,
        response_format: str | StrictJsonSchema,
        api_path: str,
        timeout_seconds: float,
        api_style: str = "chat_completions",
        custom_headers: dict[str, str] | None = None,
        default_thinking_level: str | None = None,
        thinking_level: str | None = None,
        supports_reasoning: bool = False,
        call_context: ModelCallContext,
        operation: str,
        fallback_reason: str | None = None,
    ) -> object:
        transport_cls = _facade_attr(
            "PinnedAsyncHTTPTransport", PinnedAsyncHTTPTransport
        )
        transport = self._transport or transport_cls(target)
        request_path = api_path if api_path != "/chat/completions" else _chat_path(api_style, model, api_key)
        payload = _chat_payload(
            api_style,
            model,
            messages,
            temperature,
            top_p,
            max_output_tokens,
            response_format if isinstance(response_format, str) else "text",
        )
        strict_schema = isinstance(response_format, StrictJsonSchema)
        if strict_schema:
            payload.update(response_format.format_fields(api_style))
        explicit_thinking = thinking_level not in (None, "", "inherit")
        effective_thinking = thinking_level if explicit_thinking else default_thinking_level
        _apply_thinking_level(
            payload,
            api_style,
            effective_thinking,
            hostname=getattr(target, "hostname", None),
            supports_reasoning=supports_reasoning,
            explicit_override=explicit_thinking,
            model=model,
        )
        use_sse = _should_stream_chat(api_style, target, supports_reasoning=supports_reasoning)
        if use_sse:
            payload["stream"] = True
            payload["stream_options"] = {"include_usage": True}
        # 响应完整性保护随模型输出容量增长，不能用固定 1 MB 截短大输出模型；
        # SSE 逐 token 包裹额外开销更大，按 256 B/token 放宽线字节上限。
        per_token_bytes = 256 if use_sse else 32
        max_response_bytes = max(self._max_response_bytes, max_output_tokens * per_token_bytes)
        sse_idle_timeout = _facade_attr(
            "_SSE_CHUNK_IDLE_TIMEOUT_SECONDS", _SSE_CHUNK_IDLE_TIMEOUT_SECONDS
        )
        with observe_model_call(
            call_context, model=model, api_style=api_style,
            operation=operation, fallback_reason=fallback_reason,
        ) as received:
            async with httpx.AsyncClient(
                transport=transport,
                timeout=httpx.Timeout(
                    connect=min(_HTTP_TIMEOUT.connect or timeout_seconds, timeout_seconds),
                    read=timeout_seconds,
                    write=timeout_seconds,
                    pool=min(_HTTP_TIMEOUT.pool or timeout_seconds, timeout_seconds),
                ),
                follow_redirects=False,
                trust_env=False,
            ) as client:
                async with client.stream(
                    "POST",
                    f"{target.api_url}{request_path}",
                    headers=_provider_headers(api_style, api_key, custom_headers),
                    json=payload,
                ) as response:
                    received.progress = "headers"
                    if 300 <= response.status_code < 400:
                        raise ValueError("redirect_not_allowed")
                    response.raise_for_status()
                    content_type = (response.headers.get("Content-Type") or "").lower()
                    content_length = response.headers.get("Content-Length")
                    if content_length is not None and int(content_length) > max_response_bytes:
                        raise ValueError("response_too_large")
                    chunks: list[bytes] = []
                    size = 0
                    stream_iter = response.aiter_bytes().__aiter__()
                    while True:
                        if use_sse and sse_idle_timeout > 0:
                            idle_limit = min(timeout_seconds, sse_idle_timeout)
                            async with asyncio.timeout(idle_limit):
                                try:
                                    chunk = await stream_iter.__anext__()
                                except StopAsyncIteration:
                                    break
                        else:
                            try:
                                chunk = await stream_iter.__anext__()
                            except StopAsyncIteration:
                                break
                        received.progress = "stream"
                        size += len(chunk)
                        if size > max_response_bytes:
                            raise ValueError("response_too_large")
                        chunks.append(chunk)
            raw_body = b"".join(chunks)
            stripped = raw_body.lstrip()
            if "text/event-stream" in content_type or (
                use_sse and (stripped.startswith(b"data:") or stripped.startswith(b":"))
            ):
                result = _parse_chat_sse_stream(raw_body, model, single_choice=strict_schema)
            else:
                result = json.loads(raw_body)
            normalized = _normalize_chat_payload(result, api_style, model, strict_schema=strict_schema)
            received(normalized, valid=_chat_reply_is_valid(normalized))
            return normalized

    async def _execute_chat_attempt(
        self,
        *,
        api_url: str,
        api_key: str,
        model: str,
        messages: list[dict[str, object]],
        temperature: float,
        top_p: float,
        max_output_tokens: int,
        response_format: str | StrictJsonSchema,
        api_path: str,
        timeout_seconds: float,
        api_style: str,
        custom_headers: dict[str, str] | None,
        context: ModelCallContext | None,
        default_thinking_level: str | None,
        thinking_level: str | None,
        supports_reasoning: bool | None,
        load_runtime_parameters: bool,
    ) -> object:
        validate_fn = _facade_attr("validate_provider_target", validate_provider_target)
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        call_context = context or ModelCallContext(purpose="chat")
        phase = "configuration"
        try:
            if load_runtime_parameters and context is not None and context.provider_id is not None:
                # 每次真实尝试使用独立短会话，避免长任务缓存或旧快照覆盖热更新。
                runtime = await asyncio.wait_for(
                    asyncio.to_thread(self._runtime_parameters, context.provider_id, model),
                    timeout=timeout_seconds,
                )
                max_output_tokens = runtime["max_output_tokens"]
                default_thinking_level = runtime["default_thinking_level"]
                if supports_reasoning is None:
                    supports_reasoning = bool(runtime.get("supports_reasoning"))
            if call_context.max_output_tokens_cap is not None:
                max_output_tokens = min(max_output_tokens, call_context.max_output_tokens_cap)
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError
            phase = "target"
            target = await asyncio.wait_for(
                validate_fn(api_url, resolver=self.resolver),
                timeout=remaining,
            )
        except TimeoutError:
            logger.warning("model preflight task=%s logical_call=%s phase=%s_timeout",
                           call_context.task_id, call_context.logical_call_id, phase)
            raise BeforeModelSendTimeout(phase) from None

        async def send():
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise BeforeModelSendTimeout("queue")
            deadline_guard = asyncio.timeout(remaining)
            try:
                async with deadline_guard:
                    return await self._request_chat(
                        target=target, api_key=api_key, model=model, messages=messages,
                        temperature=temperature, top_p=top_p, max_output_tokens=max_output_tokens,
                        response_format=response_format, api_path=api_path, timeout_seconds=remaining,
                        api_style=api_style, custom_headers=custom_headers,
                        default_thinking_level=default_thinking_level, thinking_level=thinking_level,
                        supports_reasoning=bool(supports_reasoning), call_context=call_context,
                        operation="production_chat",
                        fallback_reason=None if load_runtime_parameters else "approved_fallback",
                    )
            except TimeoutError:
                if deadline_guard.expired():
                    mark_model_call_timeout()
                    logger.warning("model budget expired task=%s logical_call=%s phase=transfer_deadline",
                                   call_context.task_id, call_context.logical_call_id)
                raise

        limiter = self._active_concurrency_limiter() if context is not None else None
        if limiter is not None:
            queued_at = asyncio.get_running_loop().time()
            acquired = False
            try:
                async with limiter.slot(provider_id=context.provider_id, purpose=context.purpose, deadline=deadline):
                    acquired = True
                    waited = round((asyncio.get_running_loop().time() - queued_at) * 1000)
                    if waited >= 100:
                        logger.info("model slot task=%s logical_call=%s wait_ms=%d",
                                    context.task_id, context.logical_call_id, waited)
                    return await send()
            except TimeoutError:
                if not acquired:
                    logger.warning("model slot task=%s logical_call=%s phase=queue_timeout wait_ms=%d",
                                   context.task_id, context.logical_call_id,
                                   round((asyncio.get_running_loop().time() - queued_at) * 1000))
                    raise BeforeModelSendTimeout("queue") from None
                raise
        return await send()

    @record_model_calls
    async def chat(
        self,
        *,
        api_url: str,
        api_key: str,
        model: str,
        messages: list[dict[str, object]],
        temperature: float = 0.0,
        top_p: float = 1.0,
        max_output_tokens: int = 4096,
        response_format: str | StrictJsonSchema = "json_object",
        api_path: str = "/chat/completions",
        timeout_seconds: float = 120.0,
        api_style: str = "chat_completions",
        custom_headers: dict[str, str] | None = None,
        context: ModelCallContext | None = None,
        default_thinking_level: str | None = None,
        thinking_level: str | None = None,
        supports_reasoning: bool | None = None,
    ) -> object:
        """按运行配置请求模型，主调用发生可降级故障时尝试一次已审批备用。"""
        loop = asyncio.get_running_loop()
        overall_deadline = loop.time() + timeout_seconds
        try:
            return await self._execute_chat_attempt(
                api_url=api_url,
                api_key=api_key,
                model=model,
                messages=messages,
                temperature=temperature,
                top_p=top_p,
                max_output_tokens=max_output_tokens,
                response_format=response_format,
                api_path=api_path,
                timeout_seconds=timeout_seconds,
                api_style=api_style,
                custom_headers=custom_headers,
                context=context,
                default_thinking_level=default_thinking_level,
                thinking_level=thinking_level,
                supports_reasoning=supports_reasoning,
                load_runtime_parameters=True,
            )
        except Exception as primary_exc:
            if (
                isinstance(response_format, StrictJsonSchema)
                or context is None
                or not context.allow_fallback
                or not context.fallback_safe(primary_exc)
                or context.binding_id is None
                or not self._fallback_enabled()
                or not is_fallback_eligible_error(primary_exc)
            ):
                raise
            needs_images = _messages_contain_images(messages)
            fallback = await asyncio.to_thread(
                self._load_approved_fallback,
                context,
                primary_provider_id=context.provider_id,
                primary_revision_id=context.revision_id,
                primary_model=model,
                needs_images=needs_images,
            )
            if fallback is None:
                raise
            delayed_fallback = False
            if (
                context.purpose == VISION_PURPOSE and context.require_confirmed_failure
                and isinstance(primary_exc, httpx.HTTPStatusError)
                and primary_exc.response.status_code in TRANSIENT_GATEWAY_STATUSES
            ):
                primary_url, backup_url = httpx.URL(api_url), httpx.URL(fallback.api_url)
                if (primary_url.scheme, primary_url.host, primary_url.port) == (
                    backup_url.scheme, backup_url.host, backup_url.port,
                ):
                    # 同一网关切换模型也要遵守来源等待窗口，不能靠备用超时预算延长等待。
                    delay = max(1.0, extract_retry_after_seconds(primary_exc) or 0.0)
                    if delay > GATEWAY_RETRY_AFTER_LIMIT or loop.time() + delay >= overall_deadline:
                        raise
                    await asyncio.sleep(delay)
                    delayed_fallback = True
            remaining = overall_deadline - loop.time()
            if delayed_fallback and remaining <= 0:
                raise
            min_useful_budget = min(timeout_seconds * 0.25, 30.0)
            fallback_timeout = (
                remaining
                if delayed_fallback or remaining >= min_useful_budget
                else min(timeout_seconds, _FALLBACK_EMERGENCY_TIMEOUT_CAP_SECONDS)
            )
            fallback_context = replace(
                context,
                provider_id=fallback.provider_id,
                revision_id=fallback.revision_id,
            )
            fb_params = fallback.parameters
            logger.warning(
                "primary model attempt failed (%s); switching to approved fallback (purpose=%s)",
                type(primary_exc).__name__,
                context.purpose,
            )
            try:
                return await self._execute_chat_attempt(
                    api_url=fallback.api_url,
                    api_key=fallback.api_key,
                    model=fallback.model,
                    messages=messages,
                    temperature=float(fb_params.get("temperature", temperature)),
                    top_p=float(fb_params.get("top_p", top_p)),
                    max_output_tokens=fallback.max_output_tokens,
                    response_format=response_format,
                    api_path=str(fb_params.get("api_path", api_path)),
                    timeout_seconds=fallback_timeout,
                    api_style=fallback.api_style,
                    custom_headers=fallback.custom_headers,
                    context=fallback_context,
                    default_thinking_level=fallback.default_thinking_level,
                    thinking_level=fb_params.get("thinking_level", thinking_level),
                    supports_reasoning=fallback.supports_reasoning,
                    load_runtime_parameters=False,
                )
            except Exception as fallback_exc:
                # 备用也失败时：
                # 1) 要求确认失败且备用回执不确定（如超时/断流/500）时，抛出备用异常以保留核账语义；
                # 2) 若备用本身是可重试故障，抛出备用异常让上层退避重试；
                # 3) 若备用因自身配置/权限（如 401/403）明确拒绝，重抛主异常，不掩盖主链路可重试语义。
                if (
                    (context.require_confirmed_failure and not context.fallback_safe(fallback_exc))
                    or is_retryable_transport_error(fallback_exc)
                ):
                    raise
                raise primary_exc from fallback_exc

    @record_model_calls
    async def probe_chat(
        self,
        *,
        api_url: str,
        api_key: str,
        model: str,
        prompt: str,
        messages: list[dict[str, object]] | None = None,
        temperature: float = 0.0,
        top_p: float = 1.0,
        max_output_tokens: int = _CHAT_PROBE_MAX_OUTPUT_TOKENS,
        response_format: str = "json_object",
        api_path: str = "/chat/completions",
        timeout_seconds: float | None = None,
        max_attempts: int = 1,
        api_style: str = "chat_completions",
        custom_headers: dict[str, str] | None = None,
        default_thinking_level: str | None = None,
        thinking_level: str | None = None,
        supports_reasoning: bool = False,
        context: ModelCallContext | None = None,
        operation: str = "provider_test",
    ) -> ProviderConnectionProbe:
        """探测对话补全可用性；只判断是否返回了非空文本内容。"""

        context = context or ModelCallContext(purpose="tests")
        started_at = time.perf_counter()
        tested_at = datetime.now(timezone.utc)
        failure_reason = "request_failed"
        target_resolved = False
        response_model: str | None = None
        request_timeout = min(
            timeout_seconds or _CHAT_PROBE_TOTAL_TIMEOUT_SECONDS,
            _CHAT_PROBE_TOTAL_TIMEOUT_SECONDS,
        )
        deadline = asyncio.get_running_loop().time() + request_timeout
        probe_messages: list[dict[str, object]] = (
            messages if messages is not None else [{"role": "user", "content": prompt}]
        )
        validate_fn = _facade_attr("validate_provider_target", validate_provider_target)

        async def execute_probe() -> object:
            nonlocal target_resolved
            last_error: Exception | None = None
            for _ in range(max_attempts):
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError
                target = await asyncio.wait_for(
                    validate_fn(api_url, resolver=self.resolver),
                    timeout=remaining,
                )
                target_resolved = True
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError
                try:
                    return await self._request_chat(
                        call_context=context, operation=operation,
                        target=target,
                        api_key=api_key,
                        model=model,
                        messages=probe_messages,
                        temperature=temperature,
                        top_p=top_p,
                        max_output_tokens=max_output_tokens,
                        response_format=response_format,
                        api_path=api_path,
                        timeout_seconds=remaining,
                        api_style=api_style,
                        custom_headers=custom_headers,
                        default_thinking_level=default_thinking_level,
                        thinking_level=thinking_level,
                        supports_reasoning=supports_reasoning,
                    )
                except Exception as exc:
                    last_error = exc
            assert last_error is not None
            raise last_error

        try:
            payload = await asyncio.wait_for(
                execute_probe(),
                timeout=request_timeout,
            )
            if isinstance(payload, dict):
                payload_response_model = payload.get("model")
                response_model = (
                    payload_response_model
                    if isinstance(payload_response_model, str)
                    else None
                )
            if _chat_reply_is_valid(payload):
                return ProviderConnectionProbe(
                    status="success",
                    latency_ms=max(
                        0,
                        round((time.perf_counter() - started_at) * 1000),
                    ),
                    tested_at=tested_at,
                    response_model=response_model,
                )
            failure_reason = "invalid_chat_response"
        except TimeoutError as exc:
            if not target_resolved:
                raise BusinessError(
                    ErrorCode.VALIDATION_ERROR,
                    "Model provider DNS resolution exceeded the total deadline",
                ) from exc
            failure_reason = "timeout"
        except BusinessError as exc:
            if target_resolved and exc.code == ErrorCode.VALIDATION_ERROR and "思考" in exc.message:
                failure_reason = "incompatible_thinking_level"
            else:
                failure_reason = "provider_validation_failed"
        except Exception as exc:
            # 只公开稳定类别和 HTTP 状态码，不回传请求、凭据或上游正文。
            failure_reason, http_status = _model_list_failure(exc)
            if http_status is not None:
                failure_reason = f"http_{http_status}"
            elif failure_reason == "invalid_model_list_response":
                failure_reason = "invalid_chat_response"
        return ProviderConnectionProbe(
            status="failed",
            latency_ms=max(0, round((time.perf_counter() - started_at) * 1000)),
            tested_at=tested_at,
            failure_reason=failure_reason,
            response_model=response_model,
        )

    async def probe_models(
        self,
        *,
        api_url: str,
        api_key: str,
        timeout_seconds: float | None = None,
        api_style: str = "chat_completions",
        custom_headers: dict[str, str] | None = None,
    ) -> ProviderConnectionProbe:
        """探测模型列表接口，返回连通性探测结果。"""
        result = await self.list_models(
            api_url=api_url,
            api_key=api_key,
            timeout_seconds=timeout_seconds,
            api_style=api_style,
            custom_headers=custom_headers,
        )
        return ProviderConnectionProbe(
            status=result.status,
            latency_ms=result.latency_ms,
            tested_at=result.fetched_at,
            failure_reason=result.failure_reason,
        )

    async def _request_models(
        self,
        *,
        target: ResolvedProviderTarget,
        api_key: str,
        api_path: str,
        timeout_seconds: float,
        api_style: str = "chat_completions",
        custom_headers: dict[str, str] | None = None,
    ) -> object:
        transport_cls = _facade_attr(
            "PinnedAsyncHTTPTransport", PinnedAsyncHTTPTransport
        )
        transport = self._transport or transport_cls(target)
        async with httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(
                connect=min(_HTTP_TIMEOUT.connect or timeout_seconds, timeout_seconds),
                # 调用方传入的是已算好的剩余预算，读取阶段就是这一次调用的硬预算，
                # 不能被 _HTTP_TIMEOUT 的 20 秒默认值截短。
                read=timeout_seconds,
                write=min(_HTTP_TIMEOUT.write or timeout_seconds, timeout_seconds),
                pool=min(_HTTP_TIMEOUT.pool or timeout_seconds, timeout_seconds),
            ),
            follow_redirects=False,
            trust_env=False,
        ) as client:
            async with client.stream(
                "GET",
                f"{target.api_url}{api_path}",
                headers=_provider_headers(api_style, api_key, custom_headers),
            ) as response:
                if 300 <= response.status_code < 400:
                    raise ValueError("redirect_not_allowed")
                if response.status_code in (401, 403):
                    raise ValueError("unauthorized")
                if response.status_code == 404:
                    raise ValueError("models_endpoint_not_found")
                response.raise_for_status()
                content_length = response.headers.get("Content-Length")
                if (
                    content_length is not None
                    and int(content_length) > self._max_response_bytes
                ):
                    raise ValueError("response_too_large")
                chunks: list[bytes] = []
                size = 0
                async for chunk in response.aiter_bytes():
                    size += len(chunk)
                    if size > self._max_response_bytes:
                        raise ValueError("response_too_large")
                    chunks.append(chunk)
        return json.loads(b"".join(chunks))

    async def list_models(
        self,
        *,
        api_url: str,
        api_key: str,
        api_path: str | None = None,
        timeout_seconds: float | None = None,
        max_items: int = _MODELS_MAX_ITEMS,
        api_style: str = "chat_completions",
        custom_headers: dict[str, str] | None = None,
    ) -> ProviderModelListResult:
        """拉取上游模型清单；失败只回报原因，不抛给调用方。

        模型发现是「尽力而为」的辅助能力：不少自建网关没有 /models，
        或者要求与业务请求不同的权限。失败时界面仍允许手工填写模型名，
        所以这里把网络与协议层面的错误统一归类成 failure_reason。
        """

        started_at = time.perf_counter()
        fetched_at = datetime.now(timezone.utc)
        # 调用方带了预算就照用；只有没给预算时才退回默认值，不再把预算压回默认值。
        request_timeout = _positive_float(timeout_seconds) or _MODELS_TOTAL_TIMEOUT_SECONDS
        deadline = asyncio.get_running_loop().time() + request_timeout
        target_resolved = False
        failure_reason = "request_failed"
        validate_fn = _facade_attr("validate_provider_target", validate_provider_target)

        async def execute() -> object:
            nonlocal target_resolved
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError
            target = await asyncio.wait_for(
                validate_fn(api_url, resolver=self.resolver),
                timeout=remaining,
            )
            target_resolved = True
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError
            return await self._request_models(
                target=target,
                api_key=api_key,
                api_path=api_path or _models_path(api_style, api_key),
                timeout_seconds=remaining,
                api_style=api_style,
                custom_headers=custom_headers,
            )

        try:
            payload = await asyncio.wait_for(execute(), timeout=request_timeout)
            models, truncated = _parse_model_list(payload, max_items=max_items)
            if models:
                return ProviderModelListResult(
                    status="success",
                    latency_ms=max(
                        0,
                        round((time.perf_counter() - started_at) * 1000),
                    ),
                    fetched_at=fetched_at,
                    models=models,
                    truncated=truncated,
                )
            failure_reason = "empty_model_list"
        except TimeoutError as exc:
            if not target_resolved:
                raise BusinessError(
                    ErrorCode.VALIDATION_ERROR,
                    "Model provider DNS resolution exceeded the total deadline",
                ) from exc
            failure_reason = "timeout"
            _log_model_list_failure(
                exc,
                failure_reason=failure_reason,
                status_code=None,
            )
        except Exception as exc:
            failure_reason, status_code = _model_list_failure(exc)
            _log_model_list_failure(
                exc,
                failure_reason=failure_reason,
                status_code=status_code,
            )
        return ProviderModelListResult(
            status="failed",
            latency_ms=max(0, round((time.perf_counter() - started_at) * 1000)),
            fetched_at=fetched_at,
            failure_reason=failure_reason,
        )


def get_model_http_gateway() -> ModelProviderHttpGateway:
    """提供每次请求重新解析 DNS 并固定连接 IP 的安全网关。"""

    return ModelProviderHttpGateway()
