"""Shared DNS validation and IP-pinned HTTPS transport."""

import asyncio
import ipaddress
import socket
import ssl
from dataclasses import dataclass
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpcore
import httpx


class PublicResolver(Protocol):
    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]: ...


class SystemPublicResolver:
    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        loop = asyncio.get_running_loop()
        records = await loop.getaddrinfo(hostname, port, family=socket.AF_UNSPEC, type=socket.SOCK_STREAM)
        return tuple(dict.fromkeys(record[4][0] for record in records))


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
    def __init__(self, target: ResolvedHttpsTarget) -> None:
        self.pool = httpcore.AsyncConnectionPool(
            ssl_context=ssl.create_default_context(),
            max_connections=1,
            max_keepalive_connections=0,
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
