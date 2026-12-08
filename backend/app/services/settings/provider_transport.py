"""模型服务商的传输层、目标地址校验与固定 IP 连接池。"""

from dataclasses import dataclass
import ipaddress
import socket
import ssl
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpcore
import httpx
from httpx._transports.default import map_httpcore_exceptions

from app.services.safe_http import CloudflareDohPublicResolver, SystemPublicResolver
from app.utils.errors import BusinessError, ErrorCode

_MAX_RESPONSE_BYTES = 1024 * 1024
_TOTAL_REQUEST_TIMEOUT_SECONDS = 30.0
_HTTP_TIMEOUT = httpx.Timeout(connect=5.0, read=20.0, write=10.0, pool=5.0)


@dataclass(frozen=True)
class ResolvedProviderTarget:
    """已解析的提供方地址：URL、主机、端口与允许的 IP。"""

    api_url: str
    hostname: str
    port: int
    addresses: tuple[str, ...]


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
