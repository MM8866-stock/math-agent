"""模型服务商模型发现：安全网关、revision 缓存与明确降级来源。"""

from __future__ import annotations

import asyncio
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity
from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
from app.clients.provider_gateway import BoundedResponse, ModelProviderHttpGateway
from app.models.model_provider import ModelProvider
from app.models.model_provider_revision import ModelProviderRevision
from app.schemas.model_hub import ModelDiscoveryDto, ModelDiscoveryModelDto
from app.services.secrets import decrypt_secret_with_rotation
from app.services.settings.call_telemetry import (
    CallTelemetryContext,
    observe_call,
    persist_finished_call,
    persist_attempt_records,
)
from app.services.settings.diagnostic_limits import (
    DiagnosticLimiter,
    diagnostic_probe_deadline,
    diagnostic_request_hash,
    execute_diagnostic_attempt,
)
from app.services.settings.provider_catalog import list_provider_preset_model_ids
from app.utils.errors import BusinessError, ErrorCode


_FRESH_CACHE_TTL = timedelta(minutes=5)
_STALE_CACHE_TTL = timedelta(hours=24)
_NEGATIVE_CACHE_TTL = timedelta(seconds=30)
_DISCOVERY_DIAGNOSTIC_UNITS = 256
_DISCOVERY_MODEL_LABEL = "model_catalog"


class _InvalidDiscoveryResponse(ValueError):
    """上游模型清单不是可安全展示的 OpenAI-compatible 响应。"""


@dataclass(frozen=True)
class _ProviderSnapshot:
    provider_id: uuid.UUID
    revision_id: uuid.UUID
    provider_type: str
    api_base_url: str
    api_key_ciphertext: bytes
    version: int


@dataclass(frozen=True)
class _DiscoveredModel:
    id: str


@dataclass(frozen=True)
class _SuccessfulCacheEntry:
    models: tuple[_DiscoveredModel, ...]
    fetched_at: datetime


@dataclass(frozen=True)
class _NegativeCacheEntry:
    fallback_reason: str | None
    expires_at: datetime
    authentication_failed: bool = False


class ModelDiscoveryService:
    """每个进程按 provider/revision 缓存；同 key 的在线读取 single-flight。"""

    def __init__(
        self,
        *,
        clock: Callable[[], datetime] | None = None,
        fresh_cache_ttl: timedelta = _FRESH_CACHE_TTL,
        stale_cache_ttl: timedelta = _STALE_CACHE_TTL,
        negative_cache_ttl: timedelta = _NEGATIVE_CACHE_TTL,
    ) -> None:
        if fresh_cache_ttl <= timedelta(0) or stale_cache_ttl < fresh_cache_ttl:
            raise ValueError("model discovery cache TTLs are invalid")
        if negative_cache_ttl <= timedelta(0):
            raise ValueError("model discovery negative cache TTL is invalid")
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._fresh_cache_ttl = fresh_cache_ttl
        self._stale_cache_ttl = stale_cache_ttl
        self._negative_cache_ttl = negative_cache_ttl
        self._successful: dict[tuple[uuid.UUID, uuid.UUID], _SuccessfulCacheEntry] = {}
        self._negative: dict[tuple[uuid.UUID, uuid.UUID], _NegativeCacheEntry] = {}
        self._single_flight: dict[tuple[uuid.UUID, uuid.UUID], asyncio.Lock] = {}

    def _now(self) -> datetime:
        now = self._clock()
        if now.tzinfo is None:
            raise ValueError("model discovery clock must be timezone-aware")
        return now.astimezone(timezone.utc)

    @staticmethod
    def _key(snapshot: _ProviderSnapshot) -> tuple[uuid.UUID, uuid.UUID]:
        return snapshot.provider_id, snapshot.revision_id

    def _flight_lock(self, key: tuple[uuid.UUID, uuid.UUID]) -> asyncio.Lock:
        lock = self._single_flight.get(key)
        if lock is None:
            lock = asyncio.Lock()
            self._single_flight[key] = lock
        return lock

    async def discover_models(
        self,
        db: AsyncSession,
        *,
        provider_id: uuid.UUID,
        actor: Identity,
        gateway: ModelProviderHttpGateway,
        diagnostic_limiter: DiagnosticLimiter | None,
        client_ip: str | None,
    ) -> ModelDiscoveryDto:
        """发现提供方可用模型：命中缓存直接返回，否则加锁拉取并带兜底。"""
        snapshot = await _load_provider_snapshot(db, provider_id)
        key = self._key(snapshot)
        now = self._now()
        cached = self._cached_result(snapshot, key=key, now=now)
        if cached is not None:
            return cached

        # 不跨 HTTP 持有数据库事务；同 revision 的等候者在锁释放后只读缓存。
        async with self._flight_lock(key):
            now = self._now()
            cached = self._cached_result(snapshot, key=key, now=now)
            if cached is not None:
                return cached
            return await self._fetch_or_fallback(
                db,
                snapshot=snapshot,
                actor=actor,
                gateway=gateway,
                diagnostic_limiter=diagnostic_limiter,
                client_ip=client_ip,
                now=now,
            )

    def _cached_result(
        self,
        snapshot: _ProviderSnapshot,
        *,
        key: tuple[uuid.UUID, uuid.UUID],
        now: datetime,
    ) -> ModelDiscoveryDto | None:
        successful = self._successful.get(key)
        if successful is not None:
            age = now - successful.fetched_at
            if age < self._fresh_cache_ttl:
                return _result(
                    snapshot,
                    models=successful.models,
                    source="remote_api",
                    is_fallback=False,
                    fallback_reason=None,
                    stale=False,
                    fetched_at=successful.fetched_at,
                )
            if age >= self._stale_cache_ttl:
                del self._successful[key]

        negative = self._negative.get(key)
        if negative is None:
            return None
        if now >= negative.expires_at:
            del self._negative[key]
            return None
        if negative.authentication_failed:
            raise BusinessError(
                ErrorCode.MODEL_NOT_CONFIGURED,
                "Model provider authentication is unavailable for model discovery",
            )
        return self._fallback_result(
            snapshot,
            reason=negative.fallback_reason or "upstream_invalid_response",
            now=now,
        )

    async def _fetch_or_fallback(
        self,
        db: AsyncSession,
        *,
        snapshot: _ProviderSnapshot,
        actor: Identity,
        gateway: ModelProviderHttpGateway,
        diagnostic_limiter: DiagnosticLimiter | None,
        client_ip: str | None,
        now: datetime,
    ) -> ModelDiscoveryDto:
        key = self._key(snapshot)
        try:
            models = await _fetch_remote_models(
                db,
                snapshot=snapshot,
                actor=actor,
                gateway=gateway,
                diagnostic_limiter=diagnostic_limiter,
                client_ip=client_ip,
            )
        except httpx.HTTPStatusError as exc:
            status_code = exc.response.status_code
            if status_code == 401:
                self._negative[key] = _NegativeCacheEntry(
                    fallback_reason=None,
                    expires_at=now + self._negative_cache_ttl,
                    authentication_failed=True,
                )
                raise BusinessError(
                    ErrorCode.MODEL_NOT_CONFIGURED,
                    "Model provider authentication is unavailable for model discovery",
                ) from None
            reason = _fallback_reason_for_http_status(status_code)
            if reason is None:
                raise BusinessError(
                    ErrorCode.MODEL_NOT_CONFIGURED,
                    "Model provider model discovery request failed",
                ) from None
            return self._remember_fallback(snapshot, reason=reason, now=now)
        except (TimeoutError, httpx.TimeoutException):
            return self._remember_fallback(
                snapshot,
                reason="upstream_timeout",
                now=now,
            )
        except httpx.NetworkError:
            return self._remember_fallback(
                snapshot,
                reason="upstream_network_error",
                now=now,
            )
        except _InvalidDiscoveryResponse:
            return self._remember_fallback(
                snapshot,
                reason="upstream_invalid_response",
                now=now,
            )
        except ValueError as exc:
            if str(exc) not in {
                "invalid_compressed_response",
                "invalid_json_response",
                "response_too_large",
                "unsupported_response_encoding",
            }:
                raise BusinessError(
                    ErrorCode.MODEL_NOT_CONFIGURED,
                    "Model provider model discovery response was rejected",
                ) from None
            return self._remember_fallback(
                snapshot,
                reason="upstream_invalid_response",
                now=now,
            )

        self._successful[key] = _SuccessfulCacheEntry(models=models, fetched_at=now)
        self._negative.pop(key, None)
        return _result(
            snapshot,
            models=models,
            source="remote_api",
            is_fallback=False,
            fallback_reason=None,
            stale=False,
            fetched_at=now,
        )

    def _remember_fallback(
        self,
        snapshot: _ProviderSnapshot,
        *,
        reason: str,
        now: datetime,
    ) -> ModelDiscoveryDto:
        self._negative[self._key(snapshot)] = _NegativeCacheEntry(
            fallback_reason=reason,
            expires_at=now + self._negative_cache_ttl,
        )
        return self._fallback_result(snapshot, reason=reason, now=now)

    def _fallback_result(
        self,
        snapshot: _ProviderSnapshot,
        *,
        reason: str,
        now: datetime,
    ) -> ModelDiscoveryDto:
        successful = self._successful.get(self._key(snapshot))
        if successful is not None and now - successful.fetched_at < self._stale_cache_ttl:
            return _result(
                snapshot,
                models=successful.models,
                source="stale_cache",
                is_fallback=True,
                fallback_reason=reason,
                stale=True,
                fetched_at=successful.fetched_at,
            )
        preset_models = tuple(
            _DiscoveredModel(model_id)
            for model_id in list_provider_preset_model_ids(snapshot.provider_type)
        )
        return _result(
            snapshot,
            models=preset_models,
            source="preset",
            is_fallback=True,
            fallback_reason=reason,
            stale=False,
            fetched_at=None,
        )


def _fallback_reason_for_http_status(status_code: int) -> str | None:
    if status_code == 403:
        return "upstream_http_403"
    if status_code == 404:
        return "upstream_http_404"
    if status_code == 429:
        return "upstream_http_429"
    if 500 <= status_code <= 599:
        return "upstream_http_5xx"
    return None


async def _load_provider_snapshot(
    db: AsyncSession,
    provider_id: uuid.UUID,
) -> _ProviderSnapshot:
    provider = await db.get(ModelProvider, provider_id)
    if provider is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model provider not found")
    if not provider.is_enabled:
        raise BusinessError(ErrorCode.CONFIG_DISABLED, "Model provider is disabled")
    revision = await db.scalar(
        select(ModelProviderRevision).where(
            ModelProviderRevision.provider_id == provider.id,
            ModelProviderRevision.provider_version == provider.version,
            ModelProviderRevision.revoked_at.is_(None),
        )
    )
    if revision is None:
        raise BusinessError(
            ErrorCode.MODEL_NOT_CONFIGURED,
            "Current model provider revision is unavailable",
        )
    snapshot = _ProviderSnapshot(
        provider_id=provider.id,
        revision_id=revision.id,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        version=provider.version,
    )
    await db.commit()
    return snapshot


async def _fetch_remote_models(
    db: AsyncSession,
    *,
    snapshot: _ProviderSnapshot,
    actor: Identity,
    gateway: ModelProviderHttpGateway,
    diagnostic_limiter: DiagnosticLimiter | None,
    client_ip: str | None,
) -> tuple[_DiscoveredModel, ...]:
    try:
        credential = decrypt_secret_with_rotation(snapshot.api_key_ciphertext).plaintext
    except Exception:
        raise BusinessError(
            ErrorCode.MODEL_NOT_CONFIGURED,
            "Model provider credential is unavailable for model discovery",
        ) from None
    logical_call_id = uuid.uuid4()
    attempt_id = uuid.uuid4()
    telemetry = CallTelemetryContext(
        logical_call_id=logical_call_id,
        purpose=QUESTION_EMBEDDING_PURPOSE,
        revision_id=snapshot.revision_id,
        model=_DISCOVERY_MODEL_LABEL,
        operation="models",
    )

    async def invoke() -> tuple[_DiscoveredModel, ...]:
        try:
            response = await gateway.request(
                snapshot.api_base_url,
                "models",
                None,
                credential,
                time.monotonic() + 10,
                telemetry=telemetry,
                telemetry_attempt_id=attempt_id,
            )
            return _extract_models(response)
        finally:
            await persist_attempt_records(db, telemetry)

    async def dispatch():
        if diagnostic_limiter is None:
            return await invoke()
        return await execute_diagnostic_attempt(
            db, limiter=diagnostic_limiter, actor_id=actor.user_id, client_ip=client_ip,
            logical_call_id=logical_call_id,
            request_hash=diagnostic_request_hash(operation="model_discovery", subject_id=snapshot.provider_id, config_version=snapshot.version, units=_DISCOVERY_DIAGNOSTIC_UNITS),
            units=_DISCOVERY_DIAGNOSTIC_UNITS, deadline=diagnostic_probe_deadline(), invoke=invoke,
            receipt_outcome=lambda _models: "models_listed", attempt_id=attempt_id,
        )
    return await observe_call(telemetry, dispatch, lambda value: persist_finished_call(db, value))


def _extract_models(response: BoundedResponse) -> tuple[_DiscoveredModel, ...]:
    payload = response.payload
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, list) or len(data) > 500:
        raise _InvalidDiscoveryResponse("invalid_models_response")
    models: list[_DiscoveredModel] = []
    seen: set[str] = set()
    for item in data:
        model_id = item.get("id") if isinstance(item, dict) else item
        if (
            not isinstance(model_id, str)
            or not model_id.strip()
            or len(model_id) > 256
            or any(not char.isprintable() for char in model_id)
        ):
            raise _InvalidDiscoveryResponse("invalid_models_response")
        if model_id not in seen:
            seen.add(model_id)
            models.append(_DiscoveredModel(model_id))
    return tuple(models)


def _result(
    snapshot: _ProviderSnapshot,
    *,
    models: tuple[_DiscoveredModel, ...],
    source: str,
    is_fallback: bool,
    fallback_reason: str | None,
    stale: bool,
    fetched_at: datetime | None,
) -> ModelDiscoveryDto:
    return ModelDiscoveryDto(
        provider_id=snapshot.provider_id,
        revision_id=snapshot.revision_id,
        models=[ModelDiscoveryModelDto(id=model.id, type="unknown") for model in models],
        source=source,
        is_fallback=is_fallback,
        fallback_reason=fallback_reason,
        stale=stale,
        fetched_at=fetched_at,
    )


_model_discovery_service = ModelDiscoveryService()


def get_model_discovery_service() -> ModelDiscoveryService:
    """FastAPI 依赖入口；缓存以应用进程为边界，不持有数据库连接。"""

    return _model_discovery_service
