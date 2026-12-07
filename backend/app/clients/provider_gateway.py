"""统一模型出站：操作枚举、DNS 固定、TLS 身份校验和受限响应。

连接池按一次实际尝试创建/关闭，不跨调用保留已解析 IP；调用层拥有重试和预算。
这比复用 60 秒的空闲连接更保守，同时避免白名单变更后的旧连接继续被借用。
"""

from __future__ import annotations

import asyncio
import json
import math
import ssl
import time
import uuid
import zlib
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import TYPE_CHECKING, Any, Callable, Literal
from urllib.parse import urlsplit

import httpcore
import httpx
from httpx._transports.default import map_httpcore_exceptions

from app.clients.embedding_constants import EMBEDDING_DIMENSION, EMBEDDING_MODEL
from app.clients.embedding_validation import is_valid_embedding_vector
from app.clients.provider_targets import (
    ValidatedTarget, get_deployment_target, resolve_target, validate_credential,
    validate_operation_path,
)
from app.services.safe_http import PublicResolver, SystemPublicResolver
from app.utils.errors import BusinessError, ErrorCode

if TYPE_CHECKING:
    from app.services.settings.call_telemetry import CallTelemetryContext

_MAX_RESPONSE_BYTES = 1024 * 1024
_MAX_REQUEST_BYTES = 64 * 1024

# Validators intentionally receive only the decoded in-memory payload.  They
# must not retain it: the gateway uses their boolean result solely to make
# durable attempt telemetry distinguish a transport success from a response
# which the caller cannot safely consume.
ResponseValidator = Callable[[object], bool]


@dataclass(frozen=True)
class BoundedResponse:
    """一次成功请求的结果：状态码、已解析载荷与响应字节数（载荷不参与 repr）。"""
    status_code: int
    payload: object = field(repr=False)
    response_bytes: int


class ProviderHttpStatusError(httpx.HTTPStatusError):
    """A safe HTTP-status failure for retry policy.

    ``httpx.HTTPStatusError`` normally retains the original request and response.
    Provider URLs, headers, and response bodies must not escape the gateway, so
    callers receive a synthetic request/response and the parsed, scalar
    Retry-After value only.
    """

    def __init__(
        self,
        status_code: int,
        *,
        method: str,
        retry_after_seconds: float | None,
    ) -> None:
        safe_request = httpx.Request(method, "https://model-provider.invalid/")
        safe_response = httpx.Response(status_code, request=safe_request)
        super().__init__(
            f"Model provider HTTP {status_code}",
            request=safe_request,
            response=safe_response,
        )
        self.retry_after_seconds = retry_after_seconds


def _parse_retry_after(
    value: str | None,
    *,
    now: datetime | None = None,
) -> float | None:
    """Return a bounded-safe Retry-After delay without retaining the header.

    RFC Retry-After accepts delta seconds or an HTTP date.  A malformed value is
    deliberately ignored; retry policy still uses its own deadline and cap.
    """

    if value is None or len(value) > 128:
        return None
    if value.isascii() and value.isdigit():
        try:
            delay = float(value)
        except ValueError:
            return None
        return delay if math.isfinite(delay) else None
    try:
        retry_at = parsedate_to_datetime(value)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if retry_at.tzinfo is None:
        retry_at = retry_at.replace(tzinfo=timezone.utc)
    current_time = now if now is not None else datetime.now(timezone.utc)
    if current_time.tzinfo is None:
        current_time = current_time.replace(tzinfo=timezone.utc)
    delay = (retry_at - current_time).total_seconds()
    if not math.isfinite(delay):
        return None
    return max(0.0, delay)


@dataclass(frozen=True)
class ProviderConnectionProbe:
    """一次连通性探测的结果：状态、耗时、时间，以及可选的失败原因、请求 id 与响应模型名。"""
    status: Literal["success", "failed"]
    latency_ms: int
    tested_at: datetime
    failure_reason: str | None = None
    request_id: str | None = None
    response_model: str | None = None


def _token_usage_from_payload(payload: object) -> int | None:
    """仅提取供应商标准 usage.total_tokens，绝不保留 usage JSON。"""

    if not isinstance(payload, dict):
        return None
    usage = payload.get("usage")
    total_tokens = usage.get("total_tokens") if isinstance(usage, dict) else None
    if isinstance(total_tokens, bool) or not isinstance(total_tokens, int):
        return None
    return total_tokens if total_tokens >= 0 else None


def _telemetry_status_for_error(error: BaseException) -> str:
    if isinstance(error, asyncio.CancelledError):
        return "cancelled"
    if isinstance(error, (TimeoutError, httpx.TimeoutException)):
        return "upstream_timeout"
    if isinstance(error, httpx.HTTPStatusError):
        return "upstream_http_4xx" if error.response.status_code < 500 else "upstream_http_5xx"
    if isinstance(error, (httpx.NetworkError, httpx.TransportError, OSError)):
        return "upstream_network_error"
    if isinstance(error, ValueError):
        if isinstance(error, json.JSONDecodeError) or str(error) in {
            "invalid_compressed_response",
            "invalid_json_response",
            "incomplete_sse_stream",
            "sse_stream_error",
            "response_too_large",
            "unsupported_response_encoding",
        }:
            return "upstream_invalid_response"
        if str(error) == "tls_error":
            return "upstream_tls_error"
        return "gateway_rejected"
    if isinstance(error, BusinessError):
        return "gateway_rejected"
    return "unknown"


def _record_telemetry(
    telemetry: CallTelemetryContext,
    *,
    attempt_id: uuid.UUID,
    status: str,
    started_at: float,
    token_usage: int | None,
) -> None:
    try:
        telemetry.record(
            attempt_id=attempt_id,
            status=status,
            duration_ms=max(0, round((time.monotonic() - started_at) * 1000)),
            token_usage=token_usage,
            usage_estimated=token_usage is None,
        )
    except Exception as exc:
        raise BusinessError(
            ErrorCode.CALL_TELEMETRY_UNAVAILABLE,
            "Model call telemetry could not be recorded",
        ) from exc


class _DnsTimeout(TimeoutError):
    pass


class PinnedNetworkBackend(httpcore.AsyncNetworkBackend):
    """沿用原服务商固定 IP 建连机制；同时约束端口及整个连接尝试的 deadline。"""

    def __init__(self, *, hostname: str, addresses: tuple[str, ...], port: int = 443,
                 deadline: float | None = None, delegate: Any | None = None) -> None:
        from httpcore._backends.auto import AutoBackend

        self._hostname, self._addresses, self._port = hostname, addresses, port
        self._deadline = deadline
        self._delegate = delegate if delegate is not None else AutoBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        """只连到已校验地址：拒绝非目标主机端口，在剩余截止时间内逐个地址尝试。"""
        if host.rstrip(".").lower() != self._hostname or port != self._port:
            raise OSError("Unexpected model provider connection target")
        connection_deadline = min(
            self._deadline if self._deadline is not None else math.inf,
            time.monotonic() + timeout if timeout is not None else math.inf,
        )
        last_error = None
        for address in self._addresses:
            remaining = connection_deadline - time.monotonic()
            if remaining <= 0:
                raise httpcore.ConnectTimeout("Model provider connection deadline exceeded")
            try:
                return await self._delegate.connect_tcp(
                    address, port, timeout=remaining if math.isfinite(remaining) else None,
                    local_address=local_address, socket_options=socket_options,
                )
            except (OSError, httpcore.ConnectError, httpcore.ConnectTimeout) as exc:
                last_error = exc
        raise last_error or OSError("Model provider target has no validated addresses")

    async def connect_unix_socket(self, path, **kwargs):
        """一律拒绝 Unix socket 连接。"""
        raise OSError("Unix sockets are not allowed for model providers")

    async def sleep(self, seconds):
        """把等待委托给底层 backend，保持超时语义一致。"""
        await self._delegate.sleep(seconds)


class _ResponseStream(httpx.AsyncByteStream):
    def __init__(self, stream):
        self._stream = stream

    async def __aiter__(self):
        with map_httpcore_exceptions():
            async for chunk in self._stream:
                yield chunk

    async def aclose(self):
        """关闭底层字节流。"""
        await self._stream.aclose()


class PinnedAsyncHTTPTransport(httpx.AsyncBaseTransport):
    """把连接钉在已校验地址上的 httpx 传输层：单连接、不重用、只走 HTTP/1.1。"""
    def __init__(self, target: ValidatedTarget, *, deadline: float | None = None) -> None:
        self._target = target
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl.create_default_context(), max_connections=1,
            max_keepalive_connections=0, keepalive_expiry=60.0,
            http1=True, http2=False, retries=0,
            network_backend=PinnedNetworkBackend(
                hostname=target.hostname, addresses=target.addresses,
                port=target.port, deadline=deadline,
            ),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        """校验请求的 scheme/主机/端口与目标一致后再转发，并把响应流包成 httpx 流。"""
        parsed = urlsplit(self._target.api_url)
        expected_port = request.url.port or (443 if request.url.scheme == "https" else 80)
        if (request.url.scheme != parsed.scheme or request.url.host != self._target.hostname
            or expected_port != self._target.port):
            raise BusinessError(ErrorCode.VALIDATION_ERROR, "Unexpected model provider origin")
        with map_httpcore_exceptions():
            response = await self._pool.handle_async_request(httpcore.Request(
                method=request.method,
                url=httpcore.URL(
                    scheme=request.url.raw_scheme, host=request.url.raw_host,
                    port=request.url.port, target=request.url.raw_path,
                ),
                headers=request.headers.raw, content=request.stream, extensions=request.extensions,
            ))
        return httpx.Response(
            status_code=response.status, headers=response.headers,
            stream=_ResponseStream(response.stream), extensions=response.extensions,
        )

    async def aclose(self) -> None:
        """关闭内部连接池。"""
        await self._pool.aclose()


async def _bounded_body(response: httpx.Response, limit: int) -> bytes:
    # Mock/cached transports may already have decoded their content. Real socket
    # responses are consumed raw so a single compressed chunk cannot inflate
    # without a hard output cap inside the decompressor.
    if response.is_stream_consumed:
        if len(response.content) > limit:
            raise ValueError("response_too_large")
        return response.content
    encoding = response.headers.get("content-encoding", "identity").strip().lower()
    if encoding not in {"identity", "gzip", "deflate"}:
        raise ValueError("unsupported_response_encoding")
    decoder = None if encoding == "identity" else zlib.decompressobj(
        16 + zlib.MAX_WBITS if encoding == "gzip" else zlib.MAX_WBITS
    )
    chunks, size, wire_size = [], 0, 0
    try:
        async for chunk in response.aiter_raw():
            wire_size += len(chunk)
            if wire_size > limit:
                raise ValueError("response_too_large")
            decoded = decoder.decompress(chunk, limit - size + 1) if decoder else chunk
            size += len(decoded)
            if size > limit or (decoder is not None and decoder.unconsumed_tail):
                raise ValueError("response_too_large")
            chunks.append(decoded)
        if decoder is not None and (not decoder.eof or decoder.unused_data):
            raise ValueError("invalid_compressed_response")
    except zlib.error:
        raise ValueError("invalid_compressed_response") from None
    return b"".join(chunks)


def _is_tls_error(error: BaseException) -> bool:
    while error is not None:
        if isinstance(error, ssl.SSLError):
            return True
        error = error.__cause__ or error.__context__
    return False


class ProviderGateway:
    """模型上游网关：逐次解析与准入、有界读取响应，只对外暴露安全错误与调用遥测。"""
    def __init__(
        self, *, resolver: PublicResolver | None = None,
        intranet_resolver: PublicResolver | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        transport_factory: Callable[[ValidatedTarget], httpx.AsyncBaseTransport] | None = None,
        total_timeout: float = 30.0, max_response_bytes: int = _MAX_RESPONSE_BYTES,
    ) -> None:
        if not math.isfinite(total_timeout) or total_timeout <= 0 or max_response_bytes <= 0:
            raise ValueError("invalid provider request limits")
        self.resolver = resolver if resolver is not None else SystemPublicResolver()
        self._intranet_resolver = intranet_resolver
        self._transport, self._transport_factory = transport, transport_factory
        self._total_timeout = total_timeout
        self._max_response_bytes = min(max_response_bytes, _MAX_RESPONSE_BYTES)

    async def _resolve(self, reference: str, deadline: float) -> ValidatedTarget:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise _DnsTimeout
        try:
            return await asyncio.wait_for(resolve_target(
                reference, resolver=self.resolver, intranet_resolver=self._intranet_resolver,
            ), timeout=remaining)
        except TimeoutError:
            raise _DnsTimeout from None

    async def resolve_target(self, api_url: str) -> ValidatedTarget:
        """在总超时内解析目标地址，DNS 超时按校验错误返回。"""
        try:
            return await self._resolve(api_url, time.monotonic() + self._total_timeout)
        except _DnsTimeout:
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR, "Model provider DNS resolution exceeded the total deadline"
            ) from None

    async def request(
        self,
        target: ValidatedTarget | str,
        operation: str,
        payload: object,
        credential: str,
        deadline: float,
        *,
        api_path: str | None = None,
        telemetry: CallTelemetryContext | None = None,
        telemetry_attempt_id: uuid.UUID | None = None,
        response_validator: ResponseValidator | None = None,
    ) -> BoundedResponse:
        """执行一次出站请求：校验操作、凭据与载荷，逐次重新准入目标，并记录调用遥测。"""
        started_at = time.monotonic()
        attempt_id = telemetry_attempt_id or uuid.uuid4()
        telemetry_status = "unknown"
        token_usage: int | None = None
        try:
            if not math.isfinite(deadline) or deadline <= time.monotonic():
                raise TimeoutError
            try:
                path = validate_operation_path(operation, api_path)
            except ValueError:
                raise BusinessError(
                    ErrorCode.VALIDATION_ERROR,
                    "Invalid model provider operation path",
                ) from None
            reference = target.reference if isinstance(target, ValidatedTarget) else target
            validate_credential(reference, credential)
            if (operation == "models" and payload is not None) or (
                operation != "models" and not isinstance(payload, dict)
            ):
                raise ValueError("invalid_request_payload")
            try:
                body = None if payload is None else json.dumps(
                    payload,
                    ensure_ascii=False,
                    allow_nan=False,
                    separators=(",", ":"),
                ).encode("utf-8")
            except (TypeError, ValueError):
                raise ValueError("invalid_request_payload") from None
            if body is not None and len(body) > _MAX_REQUEST_BYTES:
                raise ValueError("request_too_large")
            # A ValidatedTarget is not an everlasting capability: revalidate it on
            # every attempt, including retries and calls using an old snapshot.
            resolved = await self._resolve(reference, deadline)
            if operation not in resolved.allowed_operations:
                raise BusinessError(
                    ErrorCode.VALIDATION_ERROR,
                    "Model provider operation is not allowed",
                )
            if resolved.target_id is not None:
                current = get_deployment_target(resolved.target_id)
                if current != resolved.deployment_config:
                    raise BusinessError(
                        ErrorCode.VALIDATION_ERROR,
                        "Model provider target changed during resolution",
                    )
            validate_credential(reference, credential)
            from app.config import settings

            # Pools are never reused, and an in-use connection also has a hard age
            # ceiling. DNS time has already been deducted from the caller deadline.
            deadline = min(
                deadline,
                time.monotonic() + settings.MODEL_PROVIDER_CONNECTION_MAX_AGE_SECONDS,
            )
            # ``deadline`` is measured with ``time.monotonic()`` while
            # ``asyncio.timeout_at`` expects the event loop's own clock. Those
            # clocks have different epochs under uvloop, so use the remaining
            # duration instead of crossing clock domains.
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError
            async with asyncio.timeout(remaining):
                response = await self._dispatch(
                    resolved,
                    operation,
                    path,
                    body,
                    credential,
                    deadline,
                )
            token_usage = _token_usage_from_payload(response.payload)
            if response_validator is None:
                telemetry_status = "succeeded"
            else:
                try:
                    response_is_valid = bool(response_validator(response.payload))
                except Exception:
                    # A caller-supplied validator must never turn a completed
                    # exchange into an unsafe exception or expose provider data.
                    response_is_valid = False
                telemetry_status = "succeeded" if response_is_valid else "upstream_invalid_response"
            return response
        except BaseException as exc:
            telemetry_status = _telemetry_status_for_error(exc)
            raise
        finally:
            if telemetry is not None:
                _record_telemetry(
                    telemetry,
                    attempt_id=attempt_id,
                    status=telemetry_status,
                    started_at=started_at,
                    token_usage=token_usage,
                )

    async def _dispatch(self, target, operation, path, body, credential, deadline):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError
        transport = self._transport
        if transport is None:
            transport = self._transport_factory(target) if self._transport_factory else PinnedAsyncHTTPTransport(
                target, deadline=deadline,
            )
        headers = {"Accept": "application/json", "Accept-Encoding": "gzip, deflate"}
        if target.auth_mode == "bearer":
            headers["Authorization"] = f"Bearer {credential}"
        if body is not None:
            headers["Content-Type"] = "application/json"
        method = "GET" if operation == "models" else "POST"
        try:
            async with httpx.AsyncClient(
                transport=transport, follow_redirects=False, trust_env=False,
                timeout=httpx.Timeout(remaining, connect=min(5, remaining)),
            ) as client:
                async with client.stream(method, f"{target.api_url}{path}", headers=headers, content=body) as response:
                    if 300 <= response.status_code < 400:
                        raise ValueError("redirect_not_allowed")
                    if not 200 <= response.status_code < 300:
                        # Preserve status-based retry compatibility without an
                        # upstream body, internal URL or credential in exceptions.
                        raise ProviderHttpStatusError(
                            response.status_code,
                            method=method,
                            retry_after_seconds=_parse_retry_after(
                                response.headers.get("retry-after")
                            ),
                        )
                    request_payload = json.loads(body) if operation == "chat" and body else {}
                    output_tokens = request_payload.get("max_tokens", 0)
                    response_limit = max(self._max_response_bytes, output_tokens * 32) if type(output_tokens) is int else self._max_response_bytes
                    content = await _bounded_body(response, response_limit)
                    try:
                        parsed = json.loads(content)
                    except (ValueError, UnicodeDecodeError):
                        raise ValueError("invalid_json_response") from None
                    return BoundedResponse(response.status_code, parsed, len(content))
        except httpx.TransportError as exc:
            if _is_tls_error(exc):
                raise ValueError("tls_error") from None
            if isinstance(exc, httpx.TimeoutException):
                raise TimeoutError("Model provider request timed out") from None
            raise httpx.ConnectError("Model provider network request failed") from None

    def request_sync(self, target, operation, payload, credential, deadline, **kwargs) -> BoundedResponse:
        """同步入口：没有运行中的事件循环时用 asyncio.run 发起请求，否则报错。"""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.request(target, operation, payload, credential, deadline, **kwargs))
        raise RuntimeError("Use ProviderGateway.request inside an asynchronous context")

    async def embed(
        self,
        *,
        api_url,
        api_key,
        model,
        input_texts,
        dimensions,
        encoding_format,
        api_path="/embeddings",
        timeout_seconds=60.0,
        telemetry: CallTelemetryContext | None = None,
        telemetry_attempt_id: uuid.UUID | None = None,
    ) -> object:
        """调用上游 embeddings 接口并返回已解析的响应载荷。"""
        response = await self.request(
            api_url, "embedding", {
                "model": model, "input": input_texts, "dimensions": dimensions,
                "encoding_format": encoding_format,
            }, api_key, time.monotonic() + timeout_seconds, api_path=api_path,
            telemetry=telemetry,
            telemetry_attempt_id=telemetry_attempt_id,
        )
        return response.payload

    async def probe_embedding(
        self,
        *,
        api_url,
        api_key,
        model,
        input_text,
        dimensions,
        encoding_format,
        api_path="/embeddings",
        timeout_seconds=None,
        max_attempts=1,
        telemetry: CallTelemetryContext | None = None,
        telemetry_attempt_id: uuid.UUID | None = None,
    ) -> ProviderConnectionProbe:
        """用一次向量请求探测连通性：校验返回向量维度，最多重试 3 次并给出失败原因。"""
        started, tested_at = time.monotonic(), datetime.now(timezone.utc)
        timeout = self._total_timeout if timeout_seconds is None else min(timeout_seconds, self._total_timeout)
        deadline, failure = started + timeout, "request_failed"
        for attempt in range(min(max_attempts, 3)):
            try:
                response = await self.request(
                    api_url, "embedding", {
                        "model": model, "input": input_text, "dimensions": dimensions,
                        "encoding_format": encoding_format,
                    }, api_key, deadline, api_path=api_path,
                    telemetry=telemetry,
                    telemetry_attempt_id=(
                        telemetry_attempt_id
                        if attempt == 0 and telemetry_attempt_id is not None
                        else uuid.uuid4()
                    ),
                )
                payload = response.payload
                data = payload.get("data") if isinstance(payload, dict) else None
                if (isinstance(data, list) and len(data) == 1 and isinstance(data[0], dict)
                    and is_valid_embedding_vector(data[0].get("embedding"), dimension=dimensions)):
                    return ProviderConnectionProbe(
                        status="success", latency_ms=max(0, round((time.monotonic() - started) * 1000)),
                        tested_at=tested_at, response_model=model,
                    )
                failure = "invalid_embedding_response"
                break
            except _DnsTimeout:
                raise BusinessError(
                    ErrorCode.VALIDATION_ERROR, "Model provider DNS resolution exceeded the total deadline"
                ) from None
            except BusinessError as exc:
                if exc.code in {
                    ErrorCode.CALL_TELEMETRY_UNAVAILABLE,
                    ErrorCode.IDEMPOTENCY_CONFLICT,
                }:
                    raise
                failure = "target_not_allowed"
                break
            except (TimeoutError, httpx.NetworkError):
                failure = "timeout" if time.monotonic() >= deadline else "request_failed"
                if attempt >= 1 or time.monotonic() >= deadline:
                    break
            except httpx.HTTPStatusError as exc:
                failure = f"http_{exc.response.status_code}"
                # Probes do not retry rate limits without the calling layer's
                # Retry-After/budget policy; authentication never retries.
                if exc.response.status_code < 500 or attempt >= 1:
                    break
            except ValueError as exc:
                failure = str(exc) if str(exc) in {
                    "redirect_not_allowed", "response_too_large", "request_too_large",
                    "tls_error", "unsupported_response_encoding", "invalid_compressed_response",
                    "invalid_json_response", "invalid_request_payload",
                } else "request_failed"
                break
        return ProviderConnectionProbe(
            status="failed", latency_ms=max(0, round((time.monotonic() - started) * 1000)),
            tested_at=tested_at, failure_reason=failure,
        )

    async def probe(
        self,
        *,
        api_url: str,
        api_key: str,
        telemetry: CallTelemetryContext | None = None,
        telemetry_attempt_id: uuid.UUID | None = None,
    ) -> ProviderConnectionProbe:
        """用固定提示词与向量模型做一次连通性探测。"""
        return await self.probe_embedding(
            api_url=api_url, api_key=api_key, model=EMBEDDING_MODEL, input_text="1 + 1 = ?",
            dimensions=EMBEDDING_DIMENSION, encoding_format="float",
            telemetry=telemetry,
            telemetry_attempt_id=telemetry_attempt_id,
        )


ModelProviderHttpGateway = ProviderGateway
