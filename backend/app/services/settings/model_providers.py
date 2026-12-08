"""模型服务商连接的安全读写服务。"""

import asyncio
import ipaddress
import json
import logging
import socket
import ssl
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

import httpcore
import httpx
from httpx._transports.default import map_httpcore_exceptions
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity
from app.database import SyncSessionLocal
from app.clients.concurrency_limiter import (
    OutboundConcurrencyLimiter,
    get_outbound_concurrency_limiter,
)
from app.clients.embedding_constants import (
    EMBEDDING_DIMENSION,
    QUESTION_EMBEDDING_PURPOSE,
)
from app.clients.embedding_validation import is_valid_embedding_vector
from app.clients.provider_gateway import _telemetry_status_for_error
from app.clients.provider_targets import credential_required
from app.clients.retry_policy import (
    is_fallback_eligible_error,
    is_retryable_transport_error,
)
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
from app.services.safe_http import CloudflareDohPublicResolver, SystemPublicResolver
from app.services.secrets import (
    DecryptedModelSecret,
    ModelSecretConfigurationError,
    ModelSecretDecryptionError,
    decrypt_secret_with_rotation,
    encrypt_secret,
    mask_secret,
)
from app.services.settings.usage_accounting import (
    ChatUsageContext,
    UsageCounts,
    parse_usage,
    format_price,
    record_chat_attempt_async,
)
from app.utils.errors import BusinessError, ErrorCode

logger = logging.getLogger(__name__)

_PROVIDER_TEST_INPUT = "1 + 1 = ?"
# 对话补全探测只要求上游能返回非空内容；提示词同时兼容 json_object 响应格式。
_PROVIDER_CHAT_TEST_INPUT = (
    '请只返回 JSON，不要解释。格式：{"ok":true}。'
)
_EXPECTED_EMBEDDING_DIMENSION = EMBEDDING_DIMENSION
_MAX_RESPONSE_BYTES = 1024 * 1024
_TOTAL_REQUEST_TIMEOUT_SECONDS = 30.0
# 对话补全探测要留出思维链耗时；推理型模型即使只输出少量 token 也可能需要数十秒。
_CHAT_PROBE_TOTAL_TIMEOUT_SECONDS = 90.0
# 探测只验证「能否返回非空内容」，与业务输出上限无关；推理模型需要足够预算产生可见正文。
_CHAT_PROBE_MAX_OUTPUT_TOKENS = 512
_HTTP_TIMEOUT = httpx.Timeout(connect=5.0, read=20.0, write=10.0, pool=5.0)
# SSE 响应头到达后，相邻分片间的空闲读上限：避免上游 TCP 假死时把 300~600s 总预算全部空等完。
_SSE_CHUNK_IDLE_TIMEOUT_SECONDS = 90.0
# 模型发现是同步的辅助能力：慢网关的 /models 常要 30 秒以上，20 秒预算会把可用
# 的服务商误判成失败。provider 级连接测试不受这里影响，它仍由 _provider_probe_timeout
# 收敛到前端预算内（见该函数文档字符串）。
_MODELS_TOTAL_TIMEOUT_SECONDS = 60.0
# provider 级连接测试必须在前端 axios 超时（30 秒）之前返回，否则前端已经断开、
# 后端还在探测并写 connection_status，界面与数据库会给出相反的结论。留 5 秒余量。
_PROVIDER_PROBE_TIMEOUT_SECONDS = 25.0
# 聚合网关可能返回上千个模型；界面只需要可选项，超出部分截断并告知调用方。
_MODELS_MAX_ITEMS = 500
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


@dataclass(frozen=True)
class ResolvedProviderTarget:
    """已解析的提供方地址：URL、主机、端口与允许的 IP。"""
    api_url: str
    hostname: str
    port: int
    addresses: tuple[str, ...]


@dataclass(frozen=True)
class ProviderConnectionProbe:
    """一次提供方连通性探测结果：状态、耗时、时间与失败原因。"""
    status: Literal["success", "failed"]
    latency_ms: int
    tested_at: datetime
    failure_reason: str | None = None
    request_id: str | None = None
    response_model: str | None = None
    response_dimension: int | None = None


@dataclass(frozen=True)
class ProviderModelInfo:
    """上游模型清单里的一项。"""

    id: str
    owned_by: str | None = None


@dataclass(frozen=True)
class ProviderModelListResult:
    """模型发现结果；失败时只带原因，不抛异常。"""

    status: Literal["success", "failed"]
    latency_ms: int
    fetched_at: datetime
    models: tuple[ProviderModelInfo, ...] = ()
    truncated: bool = False
    failure_reason: str | None = None


def _model_entry_id(entry: object) -> tuple[str | None, str | None]:
    """从一条清单记录里取出模型标识与归属方。

    OpenAI 兼容服务返回 {"id": ..., "owned_by": ...}，部分自建网关用
    name/model 字段，还有的直接给字符串数组，这里统一兼容。
    """

    if isinstance(entry, str):
        normalized = entry.strip()
        return (normalized or None, None)
    if not isinstance(entry, dict):
        return (None, None)
    for key in ("id", "name", "model"):
        value = entry.get(key)
        if isinstance(value, str) and value.strip():
            owner = entry.get("owned_by")
            return (
                value.strip(),
                owner.strip() if isinstance(owner, str) and owner.strip() else None,
            )
    return (None, None)


def _parse_model_list(
    payload: object,
    *,
    max_items: int,
) -> tuple[tuple[ProviderModelInfo, ...], bool]:
    """解析模型清单响应，返回去重后的模型与是否被截断。

    上游数量可能很大，界面只需要能选的标识，因此按 max_items 截断，
    并保留上游顺序（部分网关按推荐度排序）。
    """

    entries: object = None
    if isinstance(payload, dict):
        for key in ("data", "models"):
            candidate = payload.get(key)
            if isinstance(candidate, list):
                entries = candidate
                break
    elif isinstance(payload, list):
        entries = payload
    if not isinstance(entries, list):
        return ((), False)
    seen: set[str] = set()
    models: list[ProviderModelInfo] = []
    truncated = False
    for entry in entries:
        model_id, owned_by = _model_entry_id(entry)
        if model_id is None or model_id in seen:
            continue
        if len(models) >= max_items:
            truncated = True
            break
        seen.add(model_id)
        models.append(ProviderModelInfo(id=model_id, owned_by=owned_by))
    return (tuple(models), truncated)


_MODEL_LIST_VALUE_FAILURE_REASONS = frozenset(
    {
        "redirect_not_allowed",
        "response_too_large",
        "unauthorized",
        "models_endpoint_not_found",
    }
)


def _exception_chain(error: BaseException) -> tuple[BaseException, ...]:
    """遍历异常因果链，不读取或记录异常文本，避免泄露请求中的敏感数据。"""

    pending = [error]
    seen: set[int] = set()
    chain: list[BaseException] = []
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        chain.append(current)
        for nested in (current.__cause__, current.__context__, *current.args):
            if isinstance(nested, BaseException):
                pending.append(nested)
    return tuple(chain)


def _model_list_failure(error: Exception) -> tuple[str, int | None]:
    """将模型发现异常压缩为可公开的稳定分类，绝不传递上游错误正文。"""

    chain = _exception_chain(error)
    if any(isinstance(item, (TimeoutError, httpx.TimeoutException)) for item in chain):
        return ("timeout", None)
    if any(isinstance(item, BusinessError) for item in chain):
        return ("provider_validation_failed", None)
    if isinstance(error, ValueError):
        reason = str(error)
        if reason in _MODEL_LIST_VALUE_FAILURE_REASONS:
            return (reason, None)
        return ("invalid_model_list_response", None)
    status_error = next(
        (item for item in chain if isinstance(item, httpx.HTTPStatusError)),
        None,
    )
    if status_error is not None:
        return ("upstream_http_error", status_error.response.status_code)
    if any(isinstance(item, ssl.SSLError) for item in chain):
        return ("tls_error", None)
    if any(
        isinstance(
            item,
            (
                httpx.TransportError,
                httpcore.NetworkError,
                httpcore.ProtocolError,
                OSError,
            ),
        )
        for item in chain
    ):
        return ("connection_error", None)
    return ("request_failed", None)


def _log_model_list_failure(
    error: Exception,
    *,
    failure_reason: str,
    status_code: int | None,
) -> None:
    """记录可排障的安全摘要；不得使用 exc_info 或异常消息。"""

    if status_code is None:
        logger.info(
            "Model provider model discovery failed: reason=%s exception_type=%s",
            failure_reason,
            type(error).__name__,
        )
        return
    logger.info(
        "Model provider model discovery failed: reason=%s exception_type=%s status_code=%s",
        failure_reason,
        type(error).__name__,
        status_code,
    )


class ProviderResolver(Protocol):
    """提供方域名解析器接口：把主机名解析为地址元组。"""
    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]: ...


class CloudflareDohProviderResolver(CloudflareDohPublicResolver):
    """Provider-compatible name for the shared trusted DoH resolver."""


class SystemProviderResolver(SystemPublicResolver):
    """Provider-compatible name for the shared system resolver."""


def _validated_provider_address(value: str) -> str:
    """校验已解析地址的格式。

    模型服务地址由管理员显式配置，按 PI-Desktop 的本地优先语义允许回环、局域网
    和公网端点；这里仍需把解析结果约束为 IP 字面量，供固定目标连接使用。
    """

    try:
        return ipaddress.ip_address(value).compressed
    except ValueError as exc:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Model provider target resolved to an invalid IP address",
        ) from exc


async def validate_provider_target(
    api_url: str,
    *,
    resolver: ProviderResolver,
) -> ResolvedProviderTarget:
    """校验并解析提供方地址，协议或主机非法时抛校验错误。"""
    try:
        parsed = urlsplit(api_url)
        scheme = parsed.scheme.lower()
        port = parsed.port or (443 if scheme == "https" else 80)
    except ValueError as exc:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Invalid model provider URL",
        ) from exc
    hostname = parsed.hostname
    if (
        scheme not in {"http", "https"}
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
    ):
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Model provider URL must use HTTP or HTTPS without userinfo, query, or fragment",
        )
    normalized_hostname = hostname.rstrip(".").lower()
    # 模型服务是管理员直接配置的可信目标；与 PI-Desktop 一致，允许 localhost、
    # 局域网及公网地址。仍会解析并固定到本次得到的地址，避免请求期发生 DNS 漂移。

    try:
        literal_address = ipaddress.ip_address(normalized_hostname)
    except ValueError:
        try:
            resolved_addresses = await resolver.resolve(normalized_hostname, port)
        except (OSError, socket.gaierror) as exc:
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR,
                "Model provider hostname could not be resolved",
            ) from exc
        if not resolved_addresses:
            # IP 字面量解析失败只是进入 DNS 查询的正常分支。
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR,
                "Model provider hostname did not resolve to an address",
            ) from None
        addresses = tuple(
            _validated_provider_address(address) for address in resolved_addresses
        )
    else:
        addresses = (_validated_provider_address(str(literal_address)),)
    return ResolvedProviderTarget(
        api_url=api_url.rstrip("/"),
        hostname=normalized_hostname,
        port=port,
        addresses=tuple(dict.fromkeys(addresses)),
    )


class PinnedNetworkBackend(httpcore.AsyncNetworkBackend):
    """把原域名 TCP 连接固定到本次 DNS 解析得到的 IP。"""

    def __init__(
        self,
        *,
        hostname: str,
        addresses: tuple[str, ...],
        delegate: Any | None = None,
    ) -> None:
        from httpcore._backends.auto import AutoBackend

        self._hostname = hostname
        self._addresses = addresses
        self._delegate = delegate or AutoBackend()

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,
        local_address: str | None = None,
        socket_options=None,
    ):
        """只连接已校验的提供方主机与地址，逐个尝试直到成功。"""
        if host.rstrip(".").lower() != self._hostname:
            raise OSError("Unexpected model provider connection target")
        last_error: Exception | None = None
        for address in self._addresses:
            try:
                return await self._delegate.connect_tcp(
                    address,
                    port,
                    timeout=timeout,
                    local_address=local_address,
                    socket_options=socket_options,
                )
            except Exception as exc:
                last_error = exc
        if last_error is not None:
            raise last_error
        raise OSError("Model provider target has no validated addresses")

    async def connect_unix_socket(self, path: str, **kwargs):
        """拒绝 Unix 域套接字连接。"""
        raise OSError("Unix sockets are not allowed for model providers")

    async def sleep(self, seconds: float) -> None:
        """委托底层后端执行异步等待。"""
        await self._delegate.sleep(seconds)


class _HttpcoreResponseStream(httpx.AsyncByteStream):
    def __init__(self, stream) -> None:
        self._stream = stream

    async def __aiter__(self):
        with map_httpcore_exceptions():
            async for chunk in self._stream:
                yield chunk

    async def aclose(self) -> None:
        """关闭底层响应流。"""
        await self._stream.aclose()


class PinnedAsyncHTTPTransport(httpx.AsyncBaseTransport):
    """使用固定解析 IP 建连，保留原域名 Host；HTTPS 时同时保留 TLS SNI。"""

    def __init__(self, target: ResolvedProviderTarget) -> None:
        backend = PinnedNetworkBackend(
            hostname=target.hostname,
            addresses=target.addresses,
        )
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl.create_default_context(),
            max_connections=1,
            max_keepalive_connections=0,
            http1=True,
            http2=False,
            retries=0,
            network_backend=backend,
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        # 传输层的 httpcore 异常必须在这里映射成 httpx 异常，
        # 否则调用方（向量客户端）会把读超时误判成不可重试的失败。
        """把请求交给固定地址连接池处理并包装为 httpx 响应。"""
        with map_httpcore_exceptions():
            response = await self._pool.handle_async_request(
                httpcore.Request(
                    method=request.method,
                    url=httpcore.URL(
                        scheme=request.url.raw_scheme,
                        host=request.url.raw_host,
                        port=request.url.port,
                        target=request.url.raw_path,
                    ),
                    headers=request.headers.raw,
                    content=request.stream,
                    extensions=request.extensions,
                )
            )
        return httpx.Response(
            status_code=response.status,
            headers=response.headers,
            stream=_HttpcoreResponseStream(response.stream),
            extensions=response.extensions,
        )

    async def aclose(self) -> None:
        """关闭底层连接池。"""
        await self._pool.aclose()


def _provider_headers(
    api_style: str,
    api_key: str,
    custom_headers: dict[str, str] | None,
) -> dict[str, str]:
    headers = {"Content-Type": "application/json", **(custom_headers or {})}
    if api_style == "anthropic_messages":
        if api_key:
            headers["x-api-key"] = api_key
        headers.setdefault("anthropic-version", "2023-06-01")
    elif api_style != "google_generative_ai" and api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def _models_path(api_style: str, api_key: str) -> str:
    if api_style == "google_generative_ai":
        return f"/models?key={api_key}"
    return "/models"


def _chat_path(api_style: str, model: str, api_key: str) -> str:
    if api_style == "responses":
        return "/responses"
    if api_style == "anthropic_messages":
        return "/messages"
    if api_style == "google_generative_ai":
        return f"/models/{model}:generateContent?key={api_key}"
    return "/chat/completions"


def _chat_payload(
    api_style: str,
    model: str,
    messages: list[dict[str, object]],
    temperature: float,
    top_p: float,
    max_output_tokens: int,
    response_format: str,
) -> dict[str, object]:
    if any(not isinstance(message.get("content"), str) for message in messages):
        return _multimodal_chat_payload(
            api_style,
            model,
            messages,
            temperature,
            top_p,
            max_output_tokens,
            response_format,
        )
    if api_style == "responses":
        payload: dict[str, object] = {
            "model": model,
            "input": messages,
            "temperature": temperature,
            "top_p": top_p,
            "max_output_tokens": max_output_tokens,
        }
        if response_format == "json_object":
            payload["text"] = {"format": {"type": "json_object"}}
        return payload
    if api_style == "anthropic_messages":
        return {
            "model": model,
            "messages": messages,
            "temperature": temperature,
            "top_p": top_p,
            "max_tokens": max_output_tokens,
        }
    if api_style == "google_generative_ai":
        return {
            "contents": [
                {
                    "role": "model" if message["role"] == "assistant" else "user",
                    "parts": [{"text": message["content"]}],
                }
                for message in messages
            ],
            "generationConfig": {
                "temperature": temperature,
                "topP": top_p,
                "maxOutputTokens": max_output_tokens,
                **({"responseMimeType": "application/json"} if response_format == "json_object" else {}),
            },
        }
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "top_p": top_p,
        "max_tokens": max_output_tokens,
        "stream": False,
    }
    if response_format == "json_object":
        payload["response_format"] = {"type": "json_object"}
    return payload

_ENABLE_THINKING_OFF_HOST_SUFFIXES = (
    "siliconflow.cn",
    "siliconflow.com",
    "dashscope.aliyuncs.com",
    "deepseek.com",
)
_REGIONAL_STREAMING_HOST_SUFFIXES = (
    "dashscope-intl.aliyuncs.com",
    "dashscope-us.aliyuncs.com",
    "maas.aliyuncs.com",
)


def _gemini_model_forbids_zero_thinking(model: str | None) -> bool:
    name = (model or "").strip().lower()
    if "/" in name:
        name = name.rsplit("/", 1)[-1]
    return name.startswith("gemini-2.5-pro") or name.startswith("gemini-3-pro")


def _host_matches_suffixes(hostname: str | None, suffixes: tuple[str, ...]) -> bool:
    if not hostname:
        return False
    host = hostname.strip().lower().rstrip(".")
    return any(host == suffix or host.endswith(f".{suffix}") for suffix in suffixes)


def _supports_enable_thinking_toggle(hostname: str | None) -> bool:
    return _host_matches_suffixes(hostname, _ENABLE_THINKING_OFF_HOST_SUFFIXES)


def _apply_thinking_level(
    payload,
    api_style,
    level,
    *,
    hostname: str | None = None,
    supports_reasoning: bool = False,
    explicit_override: bool = False,
    model: str | None = None,
):
    """按连接协议发送有效思考级别（用途显式覆盖优先，否则沿用模型默认）。"""
    if not level:
        return
    if level == "off":
        if api_style == "google_generative_ai":
            if _gemini_model_forbids_zero_thinking(model):
                if explicit_override:
                    raise BusinessError(
                        ErrorCode.VALIDATION_ERROR,
                        f"模型 {model} 不支持显式关闭思考（off），请调整用途或模型思考强度配置",
                    )
                return
            # 支持关闭思考的 Gemini 型号（如 Gemini 2.5 Flash）在开启推理或显式覆盖为 off 时下发 thinkingBudget=0。
            if supports_reasoning or explicit_override:
                payload.setdefault("generationConfig", {})["thinkingConfig"] = {"thinkingBudget": 0}
            return
        if api_style not in {"responses", "anthropic_messages"}:
            if _supports_enable_thinking_toggle(hostname):
                payload["enable_thinking"] = False
            elif supports_reasoning:
                # 本地/OpenAI 兼容推理代理（如 workbuddy）用 reasoning_effort="none" 关闭默认思考。
                payload["reasoning_effort"] = "none"
        return
    if api_style == "responses":
        payload["reasoning"] = {"effort": level}
    elif api_style == "anthropic_messages":
        payload["thinking"] = {"type": "adaptive"}
        payload["output_config"] = {"effort": {"minimal": "low", "xhigh": "high"}.get(level, level)}
    elif api_style == "google_generative_ai":
        payload["generationConfig"]["thinkingConfig"] = {"thinkingLevel": level}
    else:
        payload["reasoning_effort"] = level


def _should_stream_chat(api_style: str, target, *, supports_reasoning: bool) -> bool:
    """仅对已确认支持 OpenAI SSE 与 stream_options 的端点启用流式，且与思考开关参数解耦。"""
    if api_style != "chat_completions":
        return False
    if _supports_enable_thinking_toggle(target.hostname) or _host_matches_suffixes(
        target.hostname, _REGIONAL_STREAMING_HOST_SUFFIXES
    ):
        return True
    host = (target.hostname or "").strip().lower().rstrip(".")
    return host in {"127.0.0.1", "localhost", "::1"} and supports_reasoning


def _parse_chat_sse_stream(raw_bytes: bytes, fallback_model: str) -> dict[str, object]:
    """将 OpenAI 兼容 SSE 流聚合为标准 chat.completion 响应对象，拦截流内错误并校验结束信号。"""
    text = raw_bytes.decode("utf-8")
    response_id: str | None = None
    model_name: str = fallback_model
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    finish_reason: str | None = None
    usage: dict[str, object] | None = None
    saw_event = False
    saw_done = False
    current_event_name: str | None = None

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            current_event_name = None
            continue
        if stripped.startswith(":"):
            continue
        if stripped.startswith("event:"):
            current_event_name = stripped[6:].strip().lower()
            continue
        if not stripped.startswith("data:"):
            continue
        data = stripped[5:].strip()
        if not data:
            continue
        if data == "[DONE]":
            saw_done = True
            break
        if current_event_name == "error":
            raise ValueError("sse_stream_error")
        event = json.loads(data)
        if not isinstance(event, dict):
            continue
        if (
            event.get("error") is not None
            or event.get("type") == "error"
            or event.get("status") in {"failed", "incomplete"}
        ):
            raise ValueError("sse_stream_error")
        saw_event = True
        if isinstance(event.get("id"), str) and not response_id:
            response_id = event["id"]
        if isinstance(event.get("model"), str) and event["model"]:
            model_name = event["model"]
        if isinstance(event.get("usage"), dict) and event["usage"]:
            usage = event["usage"]
        choices = event.get("choices")
        if isinstance(choices, list) and choices and isinstance(choices[0], dict):
            first = choices[0]
            if isinstance(first.get("finish_reason"), str) and first["finish_reason"]:
                finish_reason = first["finish_reason"]
            delta = first.get("delta")
            if isinstance(delta, dict):
                piece = delta.get("content")
                if isinstance(piece, str):
                    content_parts.append(piece)
                reasoning = delta.get("reasoning_content")
                if isinstance(reasoning, str):
                    reasoning_parts.append(reasoning)
            message = first.get("message")
            if isinstance(message, dict) and not content_parts:
                piece = message.get("content")
                if isinstance(piece, str):
                    content_parts.append(piece)

    if not saw_event:
        raise ValueError("invalid_json_response")
    if not saw_done and finish_reason is None:
        raise ValueError("incomplete_sse_stream")
    message_obj: dict[str, object] = {"role": "assistant", "content": "".join(content_parts)}
    if reasoning_parts:
        message_obj["reasoning_content"] = "".join(reasoning_parts)
    choice: dict[str, object] = {"index": 0, "message": message_obj}
    if finish_reason is not None:
        choice["finish_reason"] = finish_reason
    result: dict[str, object] = {"model": model_name, "choices": [choice]}
    if response_id is not None:
        result["id"] = response_id
    if usage is not None:
        result["usage"] = usage
    return result


def _multimodal_chat_payload(
    api_style: str,
    model: str,
    messages: list[dict[str, object]],
    temperature: float,
    top_p: float,
    max_output_tokens: int,
    response_format: str,
) -> dict[str, object]:
    """把文本加图片消息转换成当前服务商的请求体。字符串消息仍走原路径。"""

    styled = [_style_multimodal_message(api_style, message) for message in messages]
    if api_style == "google_generative_ai":
        config: dict[str, object] = {
            "temperature": temperature,
            "topP": top_p,
            "maxOutputTokens": max_output_tokens,
        }
        if response_format == "json_object":
            config["responseMimeType"] = "application/json"
        return {
            "contents": [
                {
                    "role": "model" if item["role"] == "assistant" else "user",
                    "parts": item["parts"],
                }
                for item in styled
            ],
            "generationConfig": config,
        }
    if api_style == "responses":
        payload: dict[str, object] = {
            "model": model,
            "input": styled,
            "temperature": temperature,
            "top_p": top_p,
            "max_output_tokens": max_output_tokens,
        }
        if response_format == "json_object":
            payload["text"] = {"format": {"type": "json_object"}}
        return payload
    if api_style == "anthropic_messages":
        return {
            "model": model,
            "messages": styled,
            "temperature": temperature,
            "top_p": top_p,
            "max_tokens": max_output_tokens,
        }
    payload = {
        "model": model,
        "messages": styled,
        "temperature": temperature,
        "top_p": top_p,
        "max_tokens": max_output_tokens,
        "stream": False,
    }
    if response_format == "json_object":
        payload["response_format"] = {"type": "json_object"}
    return payload


def _style_multimodal_message(api_style: str, message: dict[str, object]) -> dict[str, object]:
    role = str(message.get("role") or "user")
    content = message.get("content")
    parts = content if isinstance(content, list) else [{"type": "text", "text": str(content or "")}]
    if api_style == "google_generative_ai":
        return {"role": role, "parts": [_google_part(part) for part in parts]}
    if api_style == "anthropic_messages":
        return {"role": role, "content": [_anthropic_part(part) for part in parts]}
    if api_style == "responses":
        return {"role": role, "content": [_responses_part(part) for part in parts]}
    return {"role": role, "content": parts}


def _image_data_url(part: object) -> tuple[str, str]:
    if not isinstance(part, dict):
        raise ValueError("invalid_image_content")
    image = part.get("image_url")
    url = image.get("url") if isinstance(image, dict) else None
    if not isinstance(url, str) or not url.startswith("data:") or "," not in url:
        raise ValueError("invalid_image_content")
    header, data = url.split(",", 1)
    mime = header[5:].split(";", 1)[0]
    if mime not in {"image/png", "image/jpeg", "image/webp"} or len(data) > 8 * 1024 * 1024:
        raise ValueError("invalid_image_content")
    return mime, data


def _google_part(part: object) -> dict[str, object]:
    if isinstance(part, dict) and part.get("type") == "text":
        return {"text": str(part.get("text") or "")}
    mime, data = _image_data_url(part)
    return {"inline_data": {"mime_type": mime, "data": data}}


def _anthropic_part(part: object) -> dict[str, object]:
    if isinstance(part, dict) and part.get("type") == "text":
        return {"type": "text", "text": str(part.get("text") or "")}
    mime, data = _image_data_url(part)
    return {"type": "image", "source": {"type": "base64", "media_type": mime, "data": data}}


def _responses_part(part: object) -> dict[str, object]:
    if isinstance(part, dict) and part.get("type") == "text":
        return {"type": "input_text", "text": str(part.get("text") or "")}
    _mime, data_url = _image_data_url(part)
    image = part.get("image_url") if isinstance(part, dict) else None
    url = image.get("url") if isinstance(image, dict) else ""
    del data_url
    return {"type": "input_image", "image_url": url}


def _normalize_chat_payload(payload: object, api_style: str, model: str) -> object:
    if not isinstance(payload, dict) or api_style == "chat_completions":
        return payload
    content = ""
    if api_style == "responses":
        content = str(payload.get("output_text") or "")
        if not content:
            output = payload.get("output")
            if isinstance(output, list):
                for item in output:
                    if isinstance(item, dict) and isinstance(item.get("content"), list):
                        for part in item["content"]:
                            if isinstance(part, dict) and isinstance(part.get("text"), str):
                                content += part["text"]
    elif api_style == "anthropic_messages":
        parts = payload.get("content")
        if isinstance(parts, list):
            content = "".join(
                str(part.get("text") or "") for part in parts if isinstance(part, dict)
            )
    else:
        candidates = payload.get("candidates")
        if isinstance(candidates, list) and candidates and isinstance(candidates[0], dict):
            candidate_content = candidates[0].get("content")
            if isinstance(candidate_content, dict) and isinstance(candidate_content.get("parts"), list):
                content = "".join(
                    str(part.get("text") or "")
                    for part in candidate_content["parts"]
                    if isinstance(part, dict)
                )
    # 不丢弃供应商的截断/失败标志：严格识别调用方不能将截断 JSON 当作成功。
    if api_style == "responses":
        finish_reason = "stop" if payload.get("status") in (None, "completed") else str(payload["status"])
    elif api_style == "anthropic_messages":
        reason = payload.get("stop_reason")
        finish_reason = "stop" if reason in (None, "end_turn", "stop_sequence") else str(reason)
    else:
        candidates = payload.get("candidates") or []
        reason = candidates[0].get("finishReason") if candidates and isinstance(candidates[0], dict) else None
        finish_reason = "stop" if reason in (None, "STOP") else str(reason)
    return {
        "id": payload.get("id"),
        "model": payload.get("model") or payload.get("modelVersion") or model,
        "choices": [{"finish_reason": finish_reason, "message": {"role": "assistant", "content": content}}],
        "usage": payload.get("usage") or payload.get("usageMetadata"),
    }


_APPROVED_FALLBACK_REASON = "approved_fallback"
_FALLBACK_EMERGENCY_TIMEOUT_CAP_SECONDS = 90.0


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


def _messages_contain_images(messages: Sequence[dict[str, object]]) -> bool:
    """检查对话消息里是否包含任意图片块，防止多模态请求降级到纯文本备用模型。"""
    for message in messages:
        if not isinstance(message, dict):
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        for part in content:
            if not isinstance(part, dict):
                continue
            part_type = str(part.get("type") or "").strip().lower()
            if (
                part_type in {"image_url", "image", "input_image"}
                or "image_url" in part
                or "inline_data" in part
            ):
                return True
    return False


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
        usage: ChatUsageContext,
        *,
        primary_provider_id: uuid.UUID | None,
        primary_revision_id: uuid.UUID | None,
        primary_model: str,
        needs_images: bool,
    ) -> _ApprovedFallbackTarget | None:
        """在独立短同步会话里读取并校验该 binding 已审批的唯一备用模型。"""
        if usage.binding_id is None:
            return None
        from app.services.settings.model_capabilities import (
            revision_capabilities,
            runtime_capabilities_sync,
        )

        try:
            with self._runtime_session_factory() as session:
                fallback = session.scalar(
                    select(ModelBindingFallback)
                    .where(ModelBindingFallback.binding_id == usage.binding_id)
                    .execution_options(populate_existing=True)
                )
                if fallback is None:
                    return None
                binding = session.get(
                    ModelBinding, usage.binding_id, populate_existing=True
                )
                if (
                    binding is None
                    or not binding.is_enabled
                    or binding.purpose != usage.purpose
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
                        usage.purpose,
                    )
                    return None
                provider = session.get(
                    ModelProvider, revision.provider_id, populate_existing=True
                )
                if provider is None or not provider.is_enabled:
                    logger.warning(
                        "approved fallback skipped: provider disabled (purpose=%s)",
                        usage.purpose,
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
                    )
                    .execution_options(populate_existing=True)
                )
                if model_row is None or not model_row.supports_chat:
                    logger.warning(
                        "approved fallback skipped: model unavailable for chat (purpose=%s)",
                        usage.purpose,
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
                            usage.purpose,
                        )
                        return None
                runtime = runtime_capabilities_sync(
                    session, provider.id, fallback.model_name
                )
                secret = decrypt_secret_with_rotation(revision.api_key_ciphertext)
                if credential_required(revision.api_base_url) and not secret.plaintext.strip():
                    logger.warning(
                        "approved fallback skipped: credential missing (purpose=%s)",
                        usage.purpose,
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
                usage.purpose,
                type(exc).__name__,
            )
            return None

    async def resolve_target(self, api_url: str) -> ResolvedProviderTarget:
        """解析提供方地址，DNS 超时抛校验错误。"""
        try:
            return await asyncio.wait_for(
                validate_provider_target(api_url, resolver=self.resolver),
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
    ) -> object:
        if api_style in {"responses", "anthropic_messages"}:
            raise ValueError("embedding_not_supported")
        transport = self._transport or PinnedAsyncHTTPTransport(target)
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
        async with httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(
                connect=min(_HTTP_TIMEOUT.connect or timeout_seconds, timeout_seconds),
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
        if api_style != "google_generative_ai" or not isinstance(result, dict):
            return result
        embeddings = result.get("embeddings")
        if not isinstance(embeddings, list):
            return result
        return {
            "model": model,
            "data": [
                {"index": index, "embedding": item.get("values")}
                for index, item in enumerate(embeddings)
                if isinstance(item, dict)
            ],
        }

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
    ) -> object:
        """在剩余时限内调用向量接口并返回向量结果。"""
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise TimeoutError
        target = await asyncio.wait_for(
            validate_provider_target(api_url, resolver=self.resolver),
            timeout=remaining,
        )
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise TimeoutError
        return await asyncio.wait_for(
            self._request_embedding(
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
    ) -> ProviderConnectionProbe:
        """探测向量接口连通性与维度，失败时返回失败探测结果。"""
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

        async def execute_probe() -> object:
            nonlocal target_resolved
            last_error: Exception | None = None
            for _ in range(max_attempts):
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError
                target = await asyncio.wait_for(
                    validate_provider_target(api_url, resolver=self.resolver),
                    timeout=remaining,
                )
                target_resolved = True
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError
                try:
                    return await self._request_embedding(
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
        messages: list[dict[str, str]],
        temperature: float,
        top_p: float,
        max_output_tokens: int,
        response_format: str,
        api_path: str,
        timeout_seconds: float,
        api_style: str = "chat_completions",
        custom_headers: dict[str, str] | None = None,
        default_thinking_level: str | None = None,
        thinking_level: str | None = None,
        supports_reasoning: bool = False,
    ) -> object:
        transport = self._transport or PinnedAsyncHTTPTransport(target)
        request_path = api_path if api_path != "/chat/completions" else _chat_path(api_style, model, api_key)
        payload = _chat_payload(
            api_style,
            model,
            messages,
            temperature,
            top_p,
            max_output_tokens,
            response_format,
        )
        explicit_thinking = thinking_level not in (None, "", "inherit")
        effective_thinking = thinking_level if explicit_thinking else default_thinking_level
        _apply_thinking_level(
            payload,
            api_style,
            effective_thinking,
            hostname=target.hostname,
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
                    if use_sse and _SSE_CHUNK_IDLE_TIMEOUT_SECONDS > 0:
                        idle_limit = min(timeout_seconds, _SSE_CHUNK_IDLE_TIMEOUT_SECONDS)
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
                    size += len(chunk)
                    if size > max_response_bytes:
                        raise ValueError("response_too_large")
                    chunks.append(chunk)
        raw_body = b"".join(chunks)
        stripped = raw_body.lstrip()
        if "text/event-stream" in content_type or (
            use_sse and (stripped.startswith(b"data:") or stripped.startswith(b":"))
        ):
            result = _parse_chat_sse_stream(raw_body, model)
        else:
            result = json.loads(raw_body)
        return _normalize_chat_payload(result, api_style, model)

    async def _record_chat_attempt_safe(
        self,
        usage: ChatUsageContext | None,
        *,
        model: str,
        status: str,
        started_at: float,
        counts: UsageCounts,
        fallback_reason: str | None = None,
    ) -> None:
        if usage is None:
            return
        duration_ms = round((time.perf_counter() - started_at) * 1000)
        kwargs: dict[str, Any] = {
            "model": model,
            "status": status,
            "duration_ms": duration_ms,
            "counts": counts,
        }
        if fallback_reason is not None:
            kwargs["fallback_reason"] = fallback_reason
        try:
            await asyncio.shield(record_chat_attempt_async(usage, **kwargs))
        except asyncio.CancelledError:
            from app.services.settings.usage_accounting import record_chat_attempt

            record_chat_attempt(usage, **kwargs)
            raise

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
        response_format: str,
        api_path: str,
        timeout_seconds: float,
        api_style: str,
        custom_headers: dict[str, str] | None,
        usage: ChatUsageContext | None,
        default_thinking_level: str | None,
        thinking_level: str | None,
        supports_reasoning: bool | None,
        load_runtime_parameters: bool,
        fallback_reason: str | None,
    ) -> object:
        started_at = time.perf_counter()
        counts = UsageCounts()
        status = "succeeded"
        try:
            deadline = asyncio.get_running_loop().time() + timeout_seconds
            if load_runtime_parameters and usage is not None and usage.provider_id is not None:
                # 每次真实尝试使用独立短会话，避免长任务缓存或旧快照覆盖热更新。
                runtime = await asyncio.wait_for(
                    asyncio.to_thread(self._runtime_parameters, usage.provider_id, model),
                    timeout=timeout_seconds,
                )
                max_output_tokens = runtime["max_output_tokens"]
                default_thinking_level = runtime["default_thinking_level"]
                if supports_reasoning is None:
                    supports_reasoning = bool(runtime.get("supports_reasoning"))
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError
            target = await asyncio.wait_for(
                validate_provider_target(api_url, resolver=self.resolver),
                timeout=remaining,
            )
            limiter = self._active_concurrency_limiter() if usage is not None else None
            if limiter is not None:
                async with limiter.slot(
                    provider_id=usage.provider_id,
                    purpose=usage.purpose,
                    deadline=deadline,
                ):
                    remaining = deadline - asyncio.get_running_loop().time()
                    if remaining <= 0:
                        raise TimeoutError
                    payload = await asyncio.wait_for(
                        self._request_chat(
                            target=target,
                            api_key=api_key,
                            model=model,
                            messages=messages,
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
                            supports_reasoning=bool(supports_reasoning),
                        ),
                        timeout=remaining,
                    )
            else:
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError
                payload = await asyncio.wait_for(
                    self._request_chat(
                        target=target,
                        api_key=api_key,
                        model=model,
                        messages=messages,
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
                        supports_reasoning=bool(supports_reasoning),
                    ),
                    timeout=remaining,
                )
            counts = parse_usage(payload, api_style)
            return payload
        except BaseException as exc:
            # 429 归入 upstream_http_4xx，展示层与 5xx 合并为「限流/服务端错误」。
            status = _telemetry_status_for_error(exc)
            raise
        finally:
            await self._record_chat_attempt_safe(
                usage,
                model=model,
                status=status,
                started_at=started_at,
                counts=counts,
                fallback_reason=fallback_reason,
            )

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
        response_format: str = "json_object",
        api_path: str = "/chat/completions",
        timeout_seconds: float = 120.0,
        api_style: str = "chat_completions",
        custom_headers: dict[str, str] | None = None,
        usage: ChatUsageContext | None = None,
        default_thinking_level: str | None = None,
        thinking_level: str | None = None,
        supports_reasoning: bool | None = None,
    ) -> object:
        """调用对话补全接口并规范化返回内容。

        `usage` 给出时每次 HTTP 尝试记一行用量：成功记输入/输出与费用，失败只记
        状态；记录失败只写日志，不影响本次调用结果。不传 `usage` 时代码路径与
        以前完全一致。主调用出现服务商/传输层故障且该 binding 显式配置了能力兼容的
        `ModelBindingFallback` 时，在同一次 `logical_call_id` 下执行最多一次审批降级。
        """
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
                usage=usage,
                default_thinking_level=default_thinking_level,
                thinking_level=thinking_level,
                supports_reasoning=supports_reasoning,
                load_runtime_parameters=True,
                fallback_reason=None,
            )
        except Exception as primary_exc:
            if (
                usage is None
                or usage.binding_id is None
                or not self._fallback_enabled()
                or not is_fallback_eligible_error(primary_exc)
            ):
                raise
            needs_images = _messages_contain_images(messages)
            fallback = await asyncio.to_thread(
                self._load_approved_fallback,
                usage,
                primary_provider_id=usage.provider_id,
                primary_revision_id=usage.revision_id,
                primary_model=model,
                needs_images=needs_images,
            )
            if fallback is None:
                raise
            remaining = overall_deadline - loop.time()
            min_useful_budget = min(timeout_seconds * 0.25, 30.0)
            fallback_timeout = (
                remaining
                if remaining >= min_useful_budget
                else min(timeout_seconds, _FALLBACK_EMERGENCY_TIMEOUT_CAP_SECONDS)
            )
            fallback_usage = ChatUsageContext(
                purpose=usage.purpose,
                provider_id=fallback.provider_id,
                binding_id=usage.binding_id,
                revision_id=fallback.revision_id,
                task_id=usage.task_id,
                logical_call_id=usage.logical_call_id,
                trace_id=usage.trace_id,
            )
            fb_params = fallback.parameters
            logger.warning(
                "primary model attempt failed (%s); switching to approved fallback (purpose=%s)",
                type(primary_exc).__name__,
                usage.purpose,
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
                    usage=fallback_usage,
                    default_thinking_level=fallback.default_thinking_level,
                    thinking_level=fb_params.get("thinking_level", thinking_level),
                    supports_reasoning=fallback.supports_reasoning,
                    load_runtime_parameters=False,
                    fallback_reason=_APPROVED_FALLBACK_REASON,
                )
            except Exception as fallback_exc:
                # 备用也失败时：若备用是可重试故障，抛出备用异常让上层退避重试；
                # 若备用因自身配置/权限失败，重抛主异常，不掩盖主链路可重试语义。
                if is_retryable_transport_error(fallback_exc):
                    raise
                raise primary_exc from fallback_exc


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
    ) -> ProviderConnectionProbe:
        """探测对话补全可用性；只判断是否返回了非空文本内容。"""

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

        async def execute_probe() -> object:
            nonlocal target_resolved
            last_error: Exception | None = None
            for _ in range(max_attempts):
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError
                target = await asyncio.wait_for(
                    validate_provider_target(api_url, resolver=self.resolver),
                    timeout=remaining,
                )
                target_resolved = True
                remaining = deadline - asyncio.get_running_loop().time()
                if remaining <= 0:
                    raise TimeoutError
                try:
                    return await self._request_chat(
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
        transport = self._transport or PinnedAsyncHTTPTransport(target)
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

        async def execute() -> object:
            nonlocal target_resolved
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                raise TimeoutError
            target = await asyncio.wait_for(
                validate_provider_target(api_url, resolver=self.resolver),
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


def decrypt_provider_headers(ciphertext: bytes | None) -> dict[str, str]:
    """解密提供方自定义请求头，解密失败时返回空字典。"""
    if not ciphertext:
        return {}
    try:
        decrypted = decrypt_secret_with_rotation(ciphertext).plaintext
        value = json.loads(decrypted)
    except (
        ModelSecretConfigurationError,
        ModelSecretDecryptionError,
        UnicodeDecodeError,
        json.JSONDecodeError,
    ):
        return {}
    if not isinstance(value, dict):
        return {}
    return {
        key: item
        for key, item in value.items()
        if isinstance(key, str) and isinstance(item, str)
    }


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


def _updated_provider_headers(
    snapshot: ModelProviderSnapshot,
    body: ModelProviderUpdate,
) -> dict[str, str]:
    """一次归一化更新后的请求头，供探测与持久化共用。"""
    if body.clear_headers:
        return {}
    previous = decrypt_provider_headers(snapshot.headers_ciphertext)
    if body.headers is None:
        return previous
    # HTTP 字段名不区分大小写；掩码只表示保留既有值，不能成为新的上游凭据。
    previous_by_name = {key.casefold(): value for key, value in previous.items()}
    headers: dict[str, str] = {}
    for key, value in body.headers.items():
        if value == "****":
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


def _positive_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def _positive_float(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return float(value)


def _api_path(value: object, default: str) -> str:
    return value if isinstance(value, str) and value.startswith("/") else default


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


def _embedding_dimension(payload: object) -> int | None:
    """返回响应中第一条向量的实际维度；结构不符合时返回 None。

    与 _embedding_is_valid 分离，是为了在维度不匹配时仍能把真实维度回报给调用方，
    而不是只给出一个布尔结论。
    """

    if not isinstance(payload, dict):
        return None
    data = payload.get("data")
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        return None
    embedding = data[0].get("embedding")
    if not isinstance(embedding, list):
        return None
    return len(embedding)


def _embedding_is_valid(payload: object, *, expected_dimension: int) -> bool:
    if not isinstance(payload, dict):
        return False
    data = payload.get("data")
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        return False
    embedding = data[0].get("embedding")
    return is_valid_embedding_vector(embedding, dimension=expected_dimension)


def _chat_reply_is_valid(payload: object) -> bool:
    """对话补全探测只要求返回非空文本内容，不解析业务结构。"""

    if not isinstance(payload, dict):
        return False
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices or not isinstance(choices[0], dict):
        return False
    message = choices[0].get("message")
    if not isinstance(message, dict):
        return False
    content = message.get("content")
    if isinstance(content, str):
        return bool(content.strip())
    if isinstance(content, list):
        return any(
            isinstance(item, dict) and str(item.get("text") or "").strip()
            for item in content
        )
    return False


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
        if provider.api_base_url != body.api_url:
            if not api_key:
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
                return ModelProviderProbeResponse(
                    probe_kind=body.probe_kind,
                    status="failed",
                    latency_ms=0,
                    tested_at=datetime.now(timezone.utc),
                    expected_dimension=_EXPECTED_EMBEDDING_DIMENSION,
                    failure_reason="api_key_unreadable",
                )
        previous_headers = decrypt_provider_headers(provider.headers_ciphertext)
        headers = {
            key: previous_headers.get(key, value) if value == "****" else value
            for key, value in headers.items()
        }
        await db.commit()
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
        if provider.api_base_url != body.api_url:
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
        headers = {
            key: previous_headers.get(key, value) if value == "****" else value
            for key, value in headers.items()
        }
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
    effective_style = body.api_style if body.api_style is not None else snapshot.api_style
    effective_models = body.models if body.models is not None else snapshot.models
    request_headers = _updated_provider_headers(snapshot, body)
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
    if body.clear_headers or body.headers is not None:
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
    affected_purposes = await _binding_purposes(db, provider_id=provider.id)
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
