"""模型服务商连接的安全读写服务。"""

import asyncio
import ipaddress
import json
import socket
import ssl
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

import httpcore
import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity
from app.clients.embedding_constants import EMBEDDING_DIMENSION, EMBEDDING_MODEL
from app.clients.embedding_validation import is_valid_embedding_vector
from app.models.model_binding import ModelBinding, ModelBindingStatus
from app.models.model_provider import ModelProvider
from app.models.model_provider_revision import ModelProviderRevision
from app.schemas.settings import (
    ModelProviderCreate,
    ModelProviderResponse,
    ModelProviderTestResponse,
    ModelProviderUpdate,
)
from app.services.audit import append_audit_event, build_changes
from app.services.secrets import (
    DecryptedModelSecret,
    decrypt_secret_with_rotation,
    encrypt_secret,
    mask_secret,
)
from app.utils.errors import BusinessError, ErrorCode

_PROVIDER_TEST_MODEL = EMBEDDING_MODEL
_PROVIDER_TEST_INPUT = "1 + 1 = ?"
_EXPECTED_EMBEDDING_DIMENSION = EMBEDDING_DIMENSION
_MAX_RESPONSE_BYTES = 1024 * 1024
_TOTAL_REQUEST_TIMEOUT_SECONDS = 30.0
_HTTP_TIMEOUT = httpx.Timeout(connect=5.0, read=20.0, write=10.0, pool=5.0)
_CLASH_FAKE_IP_NETWORK = ipaddress.ip_network("198.18.0.0/15")
_CLOUDFLARE_DOH_URL = "https://cloudflare-dns.com/dns-query"
_DOH_TIMEOUT_SECONDS = 10.0
_DOH_MAX_RESPONSE_BYTES = 64 * 1024
_DOH_RECORD_TYPES = {"A": 1, "AAAA": 28}
_PROTECTED_BINDING_STATUSES = (
    ModelBindingStatus.active,
    ModelBindingStatus.ready,
    ModelBindingStatus.testing,
    ModelBindingStatus.rebuilding,
    ModelBindingStatus.switching,
)


@dataclass(frozen=True)
class ProviderUpdateResult:
    provider: ModelProviderResponse
    connection_test: ModelProviderTestResponse | None = None


@dataclass(frozen=True)
class ModelProviderSnapshot:
    id: uuid.UUID
    api_base_url: str
    api_key_ciphertext: bytes
    api_key_mask: str
    version: int


def _record_provider_revision(provider: ModelProvider) -> ModelProviderRevision:
    return ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        created_by=provider.updated_by,
    )


@dataclass(frozen=True)
class ResolvedProviderTarget:
    api_url: str
    hostname: str
    port: int
    addresses: tuple[str, ...]


@dataclass(frozen=True)
class ProviderConnectionProbe:
    status: Literal["success", "failed"]
    latency_ms: int
    tested_at: datetime
    failure_reason: str | None = None
    request_id: str | None = None
    response_model: str | None = None


class ProviderResolver(Protocol):
    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]: ...


class CloudflareDohProviderResolver:
    """Resolve provider hosts through a fixed HTTPS DNS endpoint."""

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
            if (
                content_length is not None
                and int(content_length) > _DOH_MAX_RESPONSE_BYTES
            ):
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


class SystemProviderResolver:
    def __init__(self, *, fallback: ProviderResolver | None = None) -> None:
        self._fallback = fallback or CloudflareDohProviderResolver()

    async def resolve(self, hostname: str, port: int) -> tuple[str, ...]:
        addresses = await self._resolve_system(hostname, port)
        if _all_clash_fake_addresses(addresses):
            return await self._fallback.resolve(hostname, port)
        return addresses

    async def _resolve_system(self, hostname: str, port: int) -> tuple[str, ...]:
        loop = asyncio.get_running_loop()
        records = await loop.getaddrinfo(
            hostname,
            port,
            family=socket.AF_UNSPEC,
            type=socket.SOCK_STREAM,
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
        address.version == 4 and address in _CLASH_FAKE_IP_NETWORK
        for address in parsed
    )


def _validated_public_address(value: str) -> str:
    try:
        address = ipaddress.ip_address(value)
    except ValueError as exc:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Model provider target resolved to an invalid IP address",
        ) from exc
    if (
        not address.is_global
        or address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_multicast
        or address.is_reserved
        or address.is_unspecified
    ):
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Model provider target must resolve only to public IP addresses",
        )
    return address.compressed


async def validate_provider_target(
    api_url: str,
    *,
    resolver: ProviderResolver,
) -> ResolvedProviderTarget:
    try:
        parsed = urlsplit(api_url)
        port = parsed.port or 443
    except ValueError as exc:
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Invalid model provider URL",
        ) from exc
    hostname = parsed.hostname
    if (
        parsed.scheme.lower() != "https"
        or not hostname
        or parsed.username is not None
        or parsed.password is not None
    ):
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Model provider URL must use HTTPS without userinfo",
        )
    normalized_hostname = hostname.rstrip(".").lower()
    if normalized_hostname == "localhost" or normalized_hostname.endswith(
        ".localhost"
    ):
        raise BusinessError(
            ErrorCode.VALIDATION_ERROR,
            "Model provider target must be a public network host",
        )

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
            raise BusinessError(
                ErrorCode.VALIDATION_ERROR,
                "Model provider hostname did not resolve to an address",
            )
        addresses = tuple(
            _validated_public_address(address) for address in resolved_addresses
        )
    else:
        addresses = (_validated_public_address(str(literal_address)),)
    return ResolvedProviderTarget(
        api_url=api_url.rstrip("/"),
        hostname=normalized_hostname,
        port=port,
        addresses=tuple(dict.fromkeys(addresses)),
    )


class PinnedNetworkBackend(httpcore.AsyncNetworkBackend):
    """把原域名 TCP 连接固定到本次 DNS 校验得到的公网 IP。"""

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
        raise OSError("Unix sockets are not allowed for model providers")

    async def sleep(self, seconds: float) -> None:
        await self._delegate.sleep(seconds)


class _HttpcoreResponseStream(httpx.AsyncByteStream):
    def __init__(self, stream) -> None:
        self._stream = stream

    async def __aiter__(self):
        async for chunk in self._stream:
            yield chunk

    async def aclose(self) -> None:
        await self._stream.aclose()


class PinnedAsyncHTTPTransport(httpx.AsyncBaseTransport):
    """使用固定公网 IP 建连，同时由 httpcore 保留原域名 Host 与 TLS SNI。"""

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
        await self._pool.aclose()


class ModelProviderHttpGateway:
    def __init__(
        self,
        *,
        resolver: ProviderResolver | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        total_timeout: float = _TOTAL_REQUEST_TIMEOUT_SECONDS,
        max_response_bytes: int = _MAX_RESPONSE_BYTES,
    ) -> None:
        self.resolver = resolver or SystemProviderResolver()
        self._transport = transport
        self._total_timeout = total_timeout
        self._max_response_bytes = max_response_bytes

    async def resolve_target(self, api_url: str) -> ResolvedProviderTarget:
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
    ) -> object:
        transport = self._transport or PinnedAsyncHTTPTransport(target)
        async with httpx.AsyncClient(
            transport=transport,
            timeout=httpx.Timeout(
                connect=min(_HTTP_TIMEOUT.connect or timeout_seconds, timeout_seconds),
                read=min(_HTTP_TIMEOUT.read or timeout_seconds, timeout_seconds),
                write=min(_HTTP_TIMEOUT.write or timeout_seconds, timeout_seconds),
                pool=min(_HTTP_TIMEOUT.pool or timeout_seconds, timeout_seconds),
            ),
            follow_redirects=False,
            trust_env=False,
            ) as client:
            async with client.stream(
                "POST",
                f"{target.api_url}{api_path}",
                headers={"Authorization": f"Bearer {api_key}"},
                json={
                    "model": model,
                    "input": input_text,
                    "dimensions": dimensions,
                    "encoding_format": encoding_format,
                },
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
        return json.loads(b"".join(chunks))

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
    ) -> object:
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
    ) -> ProviderConnectionProbe:
        started_at = time.perf_counter()
        tested_at = datetime.now(timezone.utc)
        failure_reason = "request_failed"
        target_resolved = False
        response_model: str | None = None
        request_timeout = min(
            timeout_seconds or self._total_timeout,
            self._total_timeout,
        )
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
            if _embedding_is_valid(payload, expected_dimension=dimensions):
                return ProviderConnectionProbe(
                    status="success",
                    latency_ms=max(
                        0,
                        round((time.perf_counter() - started_at) * 1000),
                    ),
                    tested_at=tested_at,
                    response_model=response_model,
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
        )

    async def probe(
        self,
        *,
        api_url: str,
        api_key: str,
    ) -> ProviderConnectionProbe:
        return await self.probe_embedding(
            api_url=api_url,
            api_key=api_key,
            model=_PROVIDER_TEST_MODEL,
            input_text=_PROVIDER_TEST_INPUT,
            dimensions=_EXPECTED_EMBEDDING_DIMENSION,
            encoding_format="float",
        )


def get_model_http_gateway() -> ModelProviderHttpGateway:
    """提供每次请求重新解析 DNS 并固定连接 IP 的安全网关。"""

    return ModelProviderHttpGateway()


def _public_values(provider: ModelProvider) -> dict:
    return {
        "name": provider.display_name,
        "provider_type": provider.provider_type,
        "api_url": provider.api_base_url,
        "enabled": provider.is_enabled,
        "has_api_key": bool(provider.api_key_ciphertext),
        "key_mask": provider.api_key_mask,
        "connection_status": provider.connection_status,
    }


def _auditable_values(provider: ModelProvider) -> dict:
    return {
        "name": provider.display_name,
        "provider_type": provider.provider_type,
        "api_url": provider.api_base_url,
        "enabled": provider.is_enabled,
        "connection_status": provider.connection_status,
    }


def to_provider_response(provider: ModelProvider) -> ModelProviderResponse:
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
            ErrorCode.VERSION_CONFLICT,
            "Model provider name already exists",
        )


async def list_model_providers(db: AsyncSession) -> list[ModelProviderResponse]:
    providers = (
        await db.scalars(
            select(ModelProvider).order_by(
                ModelProvider.created_at,
                ModelProvider.id,
            )
        )
    ).all()
    return [to_provider_response(provider) for provider in providers]


async def create_model_provider(
    db: AsyncSession,
    *,
    body: ModelProviderCreate,
    actor: Identity,
    gateway: ModelProviderHttpGateway,
) -> ModelProviderResponse:
    await gateway.resolve_target(body.api_url)
    await _ensure_unique_name(db, name=body.name)
    provider = ModelProvider(
        display_name=body.name,
        provider_type=body.provider_type,
        api_base_url=body.api_url,
        api_key_ciphertext=encrypt_secret(body.api_key),
        api_key_mask=mask_secret(body.api_key),
        is_enabled=body.enabled,
        created_by=actor.user_id,
        updated_by=actor.user_id,
    )
    try:
        async with db.begin_nested():
            db.add(provider)
            await db.flush()
            db.add(_record_provider_revision(provider))
            await db.flush()
    except IntegrityError as exc:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model provider name already exists",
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
        },
    )
    return to_provider_response(provider)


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


async def _get_provider_snapshot(
    db: AsyncSession,
    provider_id: uuid.UUID,
    *,
    expected_version: int,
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
    snapshot = ModelProviderSnapshot(
        id=provider.id,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        version=provider.version,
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


def _embedding_is_valid(payload: object, *, expected_dimension: int) -> bool:
    if not isinstance(payload, dict):
        return False
    data = payload.get("data")
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        return False
    embedding = data[0].get("embedding")
    return is_valid_embedding_vector(embedding, dimension=expected_dimension)


def _connection_test_response(
    probe: ProviderConnectionProbe,
    *,
    version: int,
) -> ModelProviderTestResponse:
    return ModelProviderTestResponse(
        status=probe.status,
        latency_ms=probe.latency_ms,
        tested_at=probe.tested_at,
        version=version,
    )


async def _append_connection_test_audit(
    db: AsyncSession,
    *,
    provider: ModelProvider,
    probe: ProviderConnectionProbe,
    actor: Identity,
    key_mask: str,
    changes: dict,
) -> None:
    await append_audit_event(
        db,
        entity_type="model_provider",
        entity_id=provider.id,
        action="model_provider.connection_tested",
        actor=actor,
        changes=changes,
        evidence={
            "status": probe.status,
            "latency_ms": probe.latency_ms,
            "failure_reason": probe.failure_reason,
            "key_mask": key_mask,
        },
        context={"embedding_model": _PROVIDER_TEST_MODEL},
    )


async def test_model_provider(
    db: AsyncSession,
    *,
    provider_id: uuid.UUID,
    expected_version: int,
    actor: Identity,
    gateway: ModelProviderHttpGateway,
) -> ModelProviderTestResponse:
    snapshot = await _get_provider_snapshot(
        db,
        provider_id,
        expected_version=expected_version,
    )
    decrypted = _decrypt_provider_secret(snapshot.api_key_ciphertext)
    probe = await gateway.probe(
        api_url=snapshot.api_base_url,
        api_key=decrypted.plaintext,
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
    db.add(_record_provider_revision(provider))
    await db.flush()
    await _append_connection_test_audit(
        db,
        provider=provider,
        probe=probe,
        actor=actor,
        key_mask=provider.api_key_mask,
        changes=changes,
    )
    await db.refresh(provider)
    return _connection_test_response(probe, version=provider.version)


async def update_model_provider(
    db: AsyncSession,
    *,
    provider_id: uuid.UUID,
    body: ModelProviderUpdate,
    actor: Identity,
    gateway: ModelProviderHttpGateway,
) -> ProviderUpdateResult:
    snapshot = await _get_provider_snapshot(
        db,
        provider_id,
        expected_version=body.version,
    )
    decrypted = _decrypt_provider_secret(snapshot.api_key_ciphertext)
    probe = None
    if body.replace_api_key:
        assert body.api_key is not None
        probe = await gateway.probe(
            api_url=body.api_url or snapshot.api_base_url,
            api_key=body.api_key,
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
        db.add(_record_provider_revision(provider))
        await db.flush()
        await _append_connection_test_audit(
            db,
            provider=provider,
            probe=probe,
            actor=actor,
            key_mask=mask_secret(body.api_key or decrypted.plaintext),
            changes=changes,
        )
        await db.refresh(provider)
        return ProviderUpdateResult(
            provider=to_provider_response(provider),
            connection_test=_connection_test_response(
                probe,
                version=provider.version,
            ),
        )

    if body.name is not None:
        provider.display_name = body.name
    if body.api_url is not None:
        provider.api_base_url = body.api_url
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
            ErrorCode.VERSION_CONFLICT,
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
        )
    db.add(_record_provider_revision(provider))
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
        provider=to_provider_response(provider),
        connection_test=(
            None
            if probe is None
            else _connection_test_response(probe, version=provider.version)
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
            ErrorCode.VERSION_CONFLICT,
            "Model provider is used by protected bindings",
            details={"affected_purposes": affected_purposes},
        )
    decrypted = _decrypt_provider_secret(provider.api_key_ciphertext)
    if provider.is_enabled or decrypted.needs_rotation:
        old_values = _auditable_values(provider)
        provider.is_enabled = False
        provider.updated_by = actor.user_id
        _rewrap_provider_secret_if_needed(provider, decrypted)
        await _rewrap_provider_revisions_if_needed(db, provider)
        await db.flush()
        changes = build_changes(old_values, _auditable_values(provider))
        if decrypted.needs_rotation:
            changes["key_reencrypted"] = True
            changes["key_mask"] = provider.api_key_mask
        db.add(_record_provider_revision(provider))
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
    return to_provider_response(provider)


async def delete_model_provider(
    db: AsyncSession,
    *,
    provider_id: uuid.UUID,
    expected_version: int,
    actor: Identity,
) -> None:
    provider = await _get_provider_for_update(
        db,
        provider_id,
        expected_version=expected_version,
    )
    if provider.is_enabled:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model provider must be disabled before deletion",
        )
    affected_purposes = await _binding_purposes(db, provider_id=provider.id)
    if affected_purposes:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model provider still has model bindings",
            details={"affected_purposes": affected_purposes},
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
