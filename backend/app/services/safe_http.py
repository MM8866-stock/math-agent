"""Shared DNS validation and IP-pinned HTTPS transport."""

import asyncio
import ipaddress
import json
import logging
import socket
import ssl
import time
import weakref
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpcore
import httpx
from httpx._transports.default import map_httpcore_exceptions

logger = logging.getLogger(__name__)


_CLASH_FAKE_IP_NETWORK = ipaddress.ip_network("198.18.0.0/15")
# IPv6 假 IP 网段随 Clash 发行版与配置而异：fdfe:dcba:9876::/64 是常见默认，Clash Verge
# 在本机配置里用的是 2001:2::/64（其 fake-ip-range6）。这里只按网段识别「这是假 IP」，
# 识别到就回退公开 DoH 取真实地址；「最终必须解析为公网地址」的判定不因此放宽。
_CLASH_FAKE_IPV6_NETWORKS = (
    ipaddress.ip_network("fdfe:dcba:9876::/64"),
    ipaddress.ip_network("2001:2::/64"),
)
_CLOUDFLARE_DOH_URL = "https://cloudflare-dns.com/dns-query"
# 国内就近直连 IP 型 DoH 端点优先，避免系统代理 Fake-IP 下先绕海外 DoH；Cloudflare 保留末位兜底。
_DOH_ENDPOINTS = (
    "https://223.5.5.5/resolve",
    "https://223.6.6.6/resolve",
    _CLOUDFLARE_DOH_URL,
)
_DOH_TIMEOUT_SECONDS = 4.0
_DOH_MAX_RESPONSE_BYTES = 64 * 1024
_DOH_RECORD_TYPES = {"A": 1, "AAAA": 28}
# 解析结果缓存：Clash 等接管型代理会让系统 DNS 返回假 IP，从而回退 DoH。
# 同一主机在 5 分钟新鲜 TTL 内复用已校验公网地址；若后续实时查询偶发失败，
# 允许在 30 分钟宽限窗口内回退复用此前已校验通过的公网旧地址（私网/假 IP 绝不入缓存）。
_RESOLUTION_CACHE_TTL_SECONDS = 300.0
_RESOLUTION_CACHE_STALE_SECONDS = 1800.0
_RESOLUTION_CACHE_MAX_ENTRIES = 64
_resolution_cache: dict[tuple[str, str, int], tuple[float, float, tuple[str, ...]]] = {}
_resolution_locks: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[tuple[str, str, int], asyncio.Lock]
] = weakref.WeakKeyDictionary()


class PublicResolver(Protocol):
    """公共域名解析器接口：把主机名解析为地址元组。"""
    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]: ...


class CloudflareDohPublicResolver:
    """Resolve public hostnames through prioritized DNS-over-HTTPS endpoints."""

    def __init__(
        self,
        *,
        transport: httpx.AsyncBaseTransport | None = None,
        endpoints: tuple[str, ...] | None = None,
    ) -> None:
        self._transport = transport
        self._endpoints = endpoints or _DOH_ENDPOINTS

    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        """按优先级轮询 DoH 端点解析公网地址，单记录失败不丢弃另一记录已得结果。"""
        del port
        last_error: Exception | None = None
        async with httpx.AsyncClient(
            transport=self._transport,
            timeout=_DOH_TIMEOUT_SECONDS,
            follow_redirects=False,
            trust_env=False,
        ) as client:
            for endpoint in self._endpoints:
                addresses, endpoint_error = await self._resolve_endpoint(
                    client, endpoint, hostname
                )
                if addresses:
                    return addresses
                if endpoint_error is not None:
                    last_error = endpoint_error
        if last_error is not None:
            raise OSError("Trusted DNS-over-HTTPS lookup failed") from last_error
        raise OSError("Trusted DNS-over-HTTPS lookup returned no addresses")

    async def _resolve_endpoint(
        self,
        client: httpx.AsyncClient,
        endpoint: str,
        hostname: str,
    ) -> tuple[tuple[str, ...], Exception | None]:
        addresses: list[str] = []
        endpoint_error: Exception | None = None
        for record_name, record_type in _DOH_RECORD_TYPES.items():
            try:
                payload = await self._query(client, endpoint, hostname, record_name)
            except (httpx.HTTPError, OSError, ValueError) as exc:
                endpoint_error = exc
                continue
            if payload.get("Status") != 0:
                continue
            answers = payload.get("Answer")
            if not isinstance(answers, list):
                continue
            for answer in answers:
                if not isinstance(answer, dict) or answer.get("type") != record_type:
                    continue
                value = answer.get("data")
                if not isinstance(value, str):
                    continue
                try:
                    address = ipaddress.ip_address(value)
                except ValueError:
                    continue
                if (record_type == 1 and address.version == 4) or (
                    record_type == 28 and address.version == 6
                ):
                    addresses.append(address.compressed)
        return tuple(dict.fromkeys(addresses)), endpoint_error

    async def _query(
        self,
        client: httpx.AsyncClient,
        endpoint: str,
        hostname: str,
        record_type: str,
    ) -> dict[str, Any]:
        async with client.stream(
            "GET",
            endpoint,
            params={"name": hostname, "type": record_type},
            headers={"Accept": "application/dns-json"},
        ) as response:
            if 300 <= response.status_code < 400:
                raise OSError("Trusted DNS-over-HTTPS redirect is not allowed")
            response.raise_for_status()
            content_length = response.headers.get("Content-Length")
            if content_length is not None and int(content_length) > _DOH_MAX_RESPONSE_BYTES:
                raise OSError("Trusted DNS-over-HTTPS response is too large")
            chunks: list[bytes] = []
            size = 0
            async for chunk in response.aiter_bytes():
                size += len(chunk)
                if size > _DOH_MAX_RESPONSE_BYTES:
                    raise OSError("Trusted DNS-over-HTTPS response is too large")
                chunks.append(chunk)
        payload = json.loads(b"".join(chunks))
        if not isinstance(payload, dict):
            raise OSError("Trusted DNS-over-HTTPS response is invalid")
        return payload


class SystemPublicResolver:
    """系统解析加 DoH 兜底的公共域名解析器，带并发合并、新鲜缓存与过期兜底。"""
    def __init__(self, *, fallback: PublicResolver | None = None) -> None:
        self._fallback = fallback or CloudflareDohPublicResolver()
        # 缓存按 fallback 类型分命名空间：生产路径（Cloudflare DoH）共享缓存，
        # 测试注入的假 fallback 不会污染也不会被默认路径污染。
        fallback_type = type(self._fallback)
        self._cache_namespace = f"{fallback_type.__module__}.{fallback_type.__qualname__}"

    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        """解析主机地址：命中新鲜缓存直接返回，并发请求合并查询，失败时安全复用旧公网地址。"""
        cached = _cached_resolution(self._cache_namespace, hostname, port)
        if cached is not None:
            return cached
        cache_key = _resolution_cache_key(self._cache_namespace, hostname, port)
        async with _resolution_lock(cache_key):
            cached = _cached_resolution(self._cache_namespace, hostname, port)
            if cached is not None:
                return cached
            try:
                addresses = await self._resolve_system(hostname, port)
                if _all_clash_fake_addresses(addresses):
                    addresses = await self._fallback.resolve(hostname, port)
            except OSError as exc:
                stale = _stale_resolution(self._cache_namespace, hostname, port)
                if stale is not None:
                    logger.warning(
                        "public DNS resolution failed (%s); reusing validated cached addresses",
                        type(exc).__name__,
                    )
                    return stale
                raise
            _store_resolution(self._cache_namespace, hostname, port, addresses)
            return addresses

    async def _resolve_system(self, hostname: str, port: int) -> tuple[str, ...]:
        loop = asyncio.get_running_loop()
        records = await loop.getaddrinfo(hostname, port, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM)
        return tuple(dict.fromkeys(record[4][0] for record in records))


class SystemIntranetResolver:
    """只使用部署所在系统/Compose 网络的解析器，绝不回退公网 DoH。"""

    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        """用系统 getaddrinfo 解析内网主机地址。"""
        loop = asyncio.get_running_loop()
        records = await loop.getaddrinfo(
            hostname, port, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM,
        )
        return tuple(dict.fromkeys(record[4][0] for record in records))


def _all_clash_fake_addresses(addresses: tuple[str, ...]) -> bool:
    if not addresses:
        return False
    try:
        parsed = tuple(ipaddress.ip_address(address) for address in addresses)
    except ValueError:
        return False
    return all(
        (address.version == 4 and address in _CLASH_FAKE_IP_NETWORK)
        or (
            address.version == 6
            and any(address in network for network in _CLASH_FAKE_IPV6_NETWORKS)
        )
        for address in parsed
    )


def _resolution_lock(key: tuple[str, str, int]) -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    locks = _resolution_locks.get(loop)
    if locks is None:
        locks = {}
        _resolution_locks[loop] = locks
    lock = locks.get(key)
    if lock is None:
        lock = asyncio.Lock()
        locks[key] = lock
    return lock


def _resolution_cache_key(namespace: str, hostname: str, port: int) -> tuple[str, str, int]:
    return (namespace, hostname.rstrip(".").lower(), port)


def _lookup_resolution(
    namespace: str,
    hostname: str,
    port: int,
    *,
    allow_stale: bool = False,
) -> tuple[str, ...] | None:
    now = time.monotonic()
    _prune_resolution_cache(now)
    entry = _resolution_cache.get(_resolution_cache_key(namespace, hostname, port))
    if entry is None:
        return None
    deadline = entry[1] if allow_stale else entry[0]
    return entry[2] if deadline > now else None


def _cached_resolution(namespace: str, hostname: str, port: int) -> tuple[str, ...] | None:
    return _lookup_resolution(namespace, hostname, port, allow_stale=False)


def _stale_resolution(namespace: str, hostname: str, port: int) -> tuple[str, ...] | None:
    return _lookup_resolution(namespace, hostname, port, allow_stale=True)


def _store_resolution(
    namespace: str,
    hostname: str,
    port: int,
    addresses: tuple[str, ...],
) -> None:
    if not addresses:
        # 解析失败不缓存，避免把偶发故障固化整个 TTL。
        return
    try:
        validated = tuple(_public_address(address) for address in addresses)
    except ValueError:
        # 私网/保留地址（含 Clash 假 IP）不入缓存，必须每次重新解析并校验。
        return
    now = time.monotonic()
    _prune_resolution_cache(now)
    _resolution_cache[_resolution_cache_key(namespace, hostname, port)] = (
        now + _RESOLUTION_CACHE_TTL_SECONDS,
        now + _RESOLUTION_CACHE_STALE_SECONDS,
        validated,
    )
    _trim_resolution_cache()


def _prune_resolution_cache(now: float) -> None:
    expired = [key for key, entry in _resolution_cache.items() if entry[1] <= now]
    for key in expired:
        _resolution_cache.pop(key, None)


def _trim_resolution_cache() -> None:
    while len(_resolution_cache) > _RESOLUTION_CACHE_MAX_ENTRIES:
        oldest = min(_resolution_cache, key=lambda key: _resolution_cache[key][1])
        _resolution_cache.pop(oldest, None)


@dataclass(frozen=True)
class ResolvedHttpsTarget:
    """已校验的 HTTPS 目标：地址、主机名、端口与允许的 IP 列表。"""
    url: str
    hostname: str
    port: int
    addresses: tuple[str, ...]


def _public_address(value: str) -> str:
    address = ipaddress.ip_address(value)
    if not address.is_global or any(
        (address.is_private, address.is_loopback, address.is_link_local, address.is_multicast,
         address.is_reserved, address.is_unspecified)
    ):
        raise ValueError("target_must_resolve_only_to_public_addresses")
    return address.compressed


async def resolve_public_https_target(
    url: str,
    *,
    resolver: PublicResolver,
    approved_hosts: set[str] | None = None,
) -> ResolvedHttpsTarget:
    """校验并解析公开 HTTPS 目标，非 HTTPS、未批准主机或解析失败时抛 ValueError。"""
    parsed = urlsplit(url)
    hostname = (parsed.hostname or "").rstrip(".").lower()
    if parsed.scheme.lower() != "https" or not hostname or parsed.username or parsed.password:
        raise ValueError("https_target_required")
    if approved_hosts is not None and hostname not in approved_hosts:
        raise ValueError("unapproved_host")
    port = parsed.port or 443
    addresses = await resolver.resolve(hostname, port)
    if not addresses:
        raise ValueError("hostname_did_not_resolve")
    return ResolvedHttpsTarget(
        url=url,
        hostname=hostname,
        port=port,
        addresses=tuple(dict.fromkeys(_public_address(value) for value in addresses)),
    )


class _PinnedBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, target: ResolvedHttpsTarget, delegate: Any | None = None) -> None:
        from httpcore._backends.auto import AutoBackend
        self.target = target
        self.delegate = delegate or AutoBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        """只连接已校验的主机与地址，逐个尝试并返回首个成功的连接。"""
        if host.rstrip(".").lower() != self.target.hostname or port != self.target.port:
            raise OSError("unexpected_connection_target")
        last_error = None
        for address in self.target.addresses:
            try:
                return await self.delegate.connect_tcp(
                    address, port, timeout=timeout, local_address=local_address,
                    socket_options=socket_options,
                )
            except Exception as exc:
                last_error = exc
        raise last_error or OSError("no_validated_address")

    async def connect_unix_socket(self, path, **kwargs):
        """拒绝 Unix 域套接字连接，避免绕过地址校验。"""
        raise OSError("unix_sockets_not_allowed")

    async def sleep(self, seconds):
        """委托底层后端执行异步等待。"""
        await self.delegate.sleep(seconds)


class _ResponseStream(httpx.AsyncByteStream):
    def __init__(self, stream) -> None:
        self.stream = stream

    async def __aiter__(self):
        with map_httpcore_exceptions():
            async for chunk in self.stream:
                yield chunk

    async def aclose(self):
        """关闭底层响应流。"""
        await self.stream.aclose()


class PinnedAsyncHTTPTransport(httpx.AsyncBaseTransport):
    """HTTPS transport whose TCP connections only ever reach the pinned address.

    ``max_connections``/``max_keepalive_connections`` default to the previous
    single-use behaviour. Callers that fetch several assets from one host may raise
    them to reuse one TLS session instead of paying a handshake per request.
    """

    def __init__(
        self,
        target: ResolvedHttpsTarget,
        *,
        max_connections: int = 1,
        max_keepalive_connections: int = 0,
    ) -> None:
        if max_connections < 1 or max_keepalive_connections < 0:
            raise ValueError("invalid pinned connection limits")
        self.pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl.create_default_context(),
            max_connections=max_connections,
            max_keepalive_connections=max_keepalive_connections,
            retries=0,
            network_backend=_PinnedBackend(target),
        )

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        # 传输层的 httpcore 异常必须在这里映射成 httpx 异常，否则调用方
        # （MinerU 下载、组卷网抓取）的 except (httpx.TimeoutException,
        # httpx.NetworkError) 判定不到，重试与降级会整体失效。
        """把请求交给固定地址连接池处理，并包装为 httpx 响应。"""
        with map_httpcore_exceptions():
            response = await self.pool.handle_async_request(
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
            stream=_ResponseStream(response.stream),
            extensions=response.extensions,
        )

    async def aclose(self):
        """关闭底层连接池。"""
        await self.pool.aclose()
