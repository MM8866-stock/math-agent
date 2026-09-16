"""Shared DNS validation and IP-pinned HTTPS transport."""

import asyncio
import ipaddress
import json
import socket
import ssl
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpcore
import httpx


_CLASH_FAKE_IP_NETWORK = ipaddress.ip_network("198.18.0.0/15")
_CLASH_FAKE_IPV6_NETWORK = ipaddress.ip_network("fdfe:dcba:9876::/64")
_CLOUDFLARE_DOH_URL = "https://cloudflare-dns.com/dns-query"
_DOH_TIMEOUT_SECONDS = 10.0
_DOH_MAX_RESPONSE_BYTES = 64 * 1024
_DOH_RECORD_TYPES = {"A": 1, "AAAA": 28}


class PublicResolver(Protocol):
    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]: ...


class CloudflareDohPublicResolver:
    """Resolve public hostnames through a fixed HTTPS DNS endpoint."""

    def __init__(self, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._transport = transport

    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        del port
        addresses: list[str] = []
        try:
            async with httpx.AsyncClient(
                transport=self._transport,
                timeout=_DOH_TIMEOUT_SECONDS,
                follow_redirects=False,
                trust_env=False,
            ) as client:
                for record_name, record_type in _DOH_RECORD_TYPES.items():
                    payload = await self._query(client, hostname, record_name)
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
        except (httpx.HTTPError, OSError, ValueError, json.JSONDecodeError) as exc:
            raise OSError("Trusted DNS-over-HTTPS lookup failed") from exc
        unique = tuple(dict.fromkeys(addresses))
        if not unique:
            raise OSError("Trusted DNS-over-HTTPS lookup returned no addresses")
        return unique

    async def _query(
        self,
        client: httpx.AsyncClient,
        hostname: str,
        record_type: str,
    ) -> dict[str, Any]:
        async with client.stream(
            "GET",
            _CLOUDFLARE_DOH_URL,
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
    def __init__(self, *, fallback: PublicResolver | None = None) -> None:
        self._fallback = fallback or CloudflareDohPublicResolver()

    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        addresses = await self._resolve_system(hostname, port)
        if _all_clash_fake_addresses(addresses):
            return await self._fallback.resolve(hostname, port)
        return addresses

    async def _resolve_system(self, hostname: str, port: int) -> tuple[str, ...]:
        loop = asyncio.get_running_loop()
        records = await loop.getaddrinfo(hostname, port, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM)
        return tuple(dict.fromkeys(record[4][0] for record in records))


def _all_clash_fake_addresses(addresses: tuple[str, ...]) -> bool:
    if not addresses:
        return False
    try:
        parsed = tuple(ipaddress.ip_address(address) for address in addresses)
    except ValueError:
        return False
    return all(
        (
            address.version == 4 and address in _CLASH_FAKE_IP_NETWORK
        ) or (
            address.version == 6 and address in _CLASH_FAKE_IPV6_NETWORK
        )
        for address in parsed
    )


@dataclass(frozen=True)
class ResolvedHttpsTarget:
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
        if host.rstrip(".").lower() != self.target.hostname:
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
        raise OSError("unix_sockets_not_allowed")

    async def sleep(self, seconds):
        await self.delegate.sleep(seconds)


class _ResponseStream(httpx.AsyncByteStream):
    def __init__(self, stream) -> None:
        self.stream = stream

    async def __aiter__(self):
        async for chunk in self.stream:
            yield chunk

    async def aclose(self):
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
        await self.pool.aclose()
