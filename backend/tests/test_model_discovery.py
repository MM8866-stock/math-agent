"""A7：服务商模型发现的缓存、降级与安全边界。"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from cryptography.fernet import Fernet

from app.api.dependencies import Identity, UserRole
from app.clients.provider_gateway import BoundedResponse
from app.config import settings
from app.models.model_provider import ModelProvider
from app.models.model_provider_revision import ModelProviderRevision
from app.services.secrets import encrypt_secret
from app.services.settings.model_discovery import ModelDiscoveryService
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import TestSessionLocal


class MutableClock:
    def __init__(self) -> None:
        self.value = datetime(2026, 9, 10, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.value

    def advance(self, duration: timedelta) -> None:
        self.value += duration


class ScriptedGateway:
    def __init__(self, *outcomes: object) -> None:
        self._outcomes = list(outcomes)
        self.calls = 0

    async def request(
        self,
        _target: object,
        operation: str,
        payload: object,
        _credential: str,
        _deadline: float,
        *,
        telemetry=None,
        telemetry_attempt_id: uuid.UUID | None = None,
    ) -> BoundedResponse:
        assert operation == "models"
        assert payload is None
        self.calls += 1
        outcome = self._outcomes.pop(0)
        status = "succeeded"
        try:
            if isinstance(outcome, BaseException):
                status = "upstream_http_5xx"
                raise outcome
            return BoundedResponse(
                status_code=200,
                payload=outcome,
                response_bytes=64,
            )
        finally:
            if telemetry is not None:
                telemetry.record(
                    attempt_id=telemetry_attempt_id or uuid.uuid4(),
                    status=status,
                    duration_ms=1,
                    token_usage=None,
                    usage_estimated=True,
                )


class BlockingGateway(ScriptedGateway):
    def __init__(self, outcome: object) -> None:
        super().__init__(outcome)
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    async def request(self, *args: object, **kwargs: object) -> BoundedResponse:
        self.calls += 1
        self.started.set()
        await self.release.wait()
        outcome = self._outcomes.pop(0)
        telemetry = kwargs.get("telemetry")
        attempt_id = kwargs.get("telemetry_attempt_id")
        if telemetry is not None:
            telemetry.record(
                attempt_id=attempt_id if isinstance(attempt_id, uuid.UUID) else uuid.uuid4(),
                status="upstream_http_5xx",
                duration_ms=1,
                token_usage=None,
                usage_estimated=True,
            )
        if isinstance(outcome, BaseException):
            raise outcome
        return BoundedResponse(status_code=200, payload=outcome, response_bytes=64)


def _http_error(status_code: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://model-provider.invalid/models")
    response = httpx.Response(status_code, request=request)
    return httpx.HTTPStatusError(
        f"Model provider HTTP {status_code}",
        request=request,
        response=response,
    )


def _actor() -> Identity:
    return Identity(user_id=uuid.uuid4(), role=UserRole.admin)


async def _seed_provider(
    db_session,
    monkeypatch,
    *,
    provider_type: str = "siliconflow",
    enabled: bool = True,
    revoked: bool = False,
) -> tuple[uuid.UUID, uuid.UUID]:
    monkeypatch.setattr(
        settings,
        "MODEL_SECRET_ENCRYPTION_KEY",
        Fernet.generate_key().decode(),
    )
    actor_id = uuid.uuid4()
    provider = ModelProvider(
        display_name=f"discovery-provider-{uuid.uuid4()}",
        provider_type=provider_type,
        api_base_url="https://api.example.test/v1",
        api_key_ciphertext=encrypt_secret("sk-discovery-secret-canary"),
        api_key_mask="****nary",
        is_enabled=enabled,
        created_by=actor_id,
        updated_by=actor_id,
    )
    db_session.add(provider)
    await db_session.flush()
    revision = ModelProviderRevision(
        provider_id=provider.id,
        provider_version=provider.version,
        provider_type=provider.provider_type,
        api_base_url=provider.api_base_url,
        api_key_ciphertext=provider.api_key_ciphertext,
        api_key_mask=provider.api_key_mask,
        created_by=actor_id,
        revoked_at=datetime.now(timezone.utc) if revoked else None,
    )
    db_session.add(revision)
    await db_session.commit()
    return provider.id, revision.id


@pytest.mark.asyncio
async def test_discovery_uses_fresh_cache_then_stale_same_revision_cache(
    db_session,
    monkeypatch,
):
    provider_id, revision_id = await _seed_provider(db_session, monkeypatch)
    clock = MutableClock()
    gateway = ScriptedGateway(
        {"data": [{"id": "BAAI/bge-m3"}, {"id": "Qwen/Qwen3-Embedding-8B"}]},
        _http_error(500),
    )
    service = ModelDiscoveryService(clock=clock)

    first = await service.discover_models(
        db_session,
        provider_id=provider_id,
        actor=_actor(),
        gateway=gateway,
        diagnostic_limiter=None,
        client_ip="203.0.113.10",
    )
    assert first.provider_id == provider_id
    assert first.revision_id == revision_id
    assert first.source == "remote_api"
    assert first.is_fallback is False
    assert first.stale is False
    assert [model.id for model in first.models] == [
        "BAAI/bge-m3",
        "Qwen/Qwen3-Embedding-8B",
    ]
    assert {model.type for model in first.models} == {"unknown"}
    assert gateway.calls == 1

    clock.advance(timedelta(minutes=4, seconds=59))
    fresh = await service.discover_models(
        db_session,
        provider_id=provider_id,
        actor=_actor(),
        gateway=gateway,
        diagnostic_limiter=None,
        client_ip="203.0.113.10",
    )
    assert fresh.source == "remote_api"
    assert fresh.models == first.models
    assert gateway.calls == 1

    clock.advance(timedelta(seconds=2))
    stale = await service.discover_models(
        db_session,
        provider_id=provider_id,
        actor=_actor(),
        gateway=gateway,
        diagnostic_limiter=None,
        client_ip="203.0.113.10",
    )
    assert stale.source == "stale_cache"
    assert stale.is_fallback is True
    assert stale.fallback_reason == "upstream_http_5xx"
    assert stale.stale is True
    assert stale.fetched_at == first.fetched_at
    assert stale.models == first.models
    assert gateway.calls == 2

    negative_cache = await service.discover_models(
        db_session,
        provider_id=provider_id,
        actor=_actor(),
        gateway=gateway,
        diagnostic_limiter=None,
        client_ip="203.0.113.10",
    )
    assert negative_cache.source == "stale_cache"
    assert negative_cache.fallback_reason == "upstream_http_5xx"
    assert gateway.calls == 2
    from sqlalchemy import select
    from app.models import ModelCallOutcome
    outcomes = list(await db_session.scalars(select(ModelCallOutcome).where(ModelCallOutcome.revision_id == revision_id)))
    assert sorted(row.status for row in outcomes) == ["failed", "succeeded"]


@pytest.mark.asyncio
async def test_discovery_expired_cache_falls_back_to_preset_then_empty_list(
    db_session,
    monkeypatch,
):
    provider_id, _ = await _seed_provider(db_session, monkeypatch)
    clock = MutableClock()
    gateway = ScriptedGateway(
        {"data": [{"id": "remote-model"}]},
        _http_error(404),
    )
    service = ModelDiscoveryService(clock=clock)
    await service.discover_models(
        db_session,
        provider_id=provider_id,
        actor=_actor(),
        gateway=gateway,
        diagnostic_limiter=None,
        client_ip=None,
    )

    clock.advance(timedelta(hours=24, seconds=1))
    preset = await service.discover_models(
        db_session,
        provider_id=provider_id,
        actor=_actor(),
        gateway=gateway,
        diagnostic_limiter=None,
        client_ip=None,
    )
    assert preset.source == "preset"
    assert preset.is_fallback is True
    assert preset.fallback_reason == "upstream_http_404"
    assert preset.stale is False
    assert preset.fetched_at is None
    assert preset.models

    unknown_provider_id, _ = await _seed_provider(
        db_session,
        monkeypatch,
        provider_type="unlisted-provider",
    )
    empty = await ModelDiscoveryService(clock=clock).discover_models(
        db_session,
        provider_id=unknown_provider_id,
        actor=_actor(),
        gateway=ScriptedGateway(_http_error(500)),
        diagnostic_limiter=None,
        client_ip=None,
    )
    assert empty.source == "preset"
    assert empty.models == []
    assert empty.fallback_reason == "upstream_http_5xx"


@pytest.mark.asyncio
async def test_discovery_403_is_fallback_but_401_and_security_rejections_are_errors(
    db_session,
    monkeypatch,
):
    provider_id, _ = await _seed_provider(db_session, monkeypatch)
    clock = MutableClock()

    forbidden = await ModelDiscoveryService(clock=clock).discover_models(
        db_session,
        provider_id=provider_id,
        actor=_actor(),
        gateway=ScriptedGateway(_http_error(403)),
        diagnostic_limiter=None,
        client_ip=None,
    )
    assert forbidden.source == "preset"
    assert forbidden.fallback_reason == "upstream_http_403"

    unauthenticated_provider_id, _ = await _seed_provider(db_session, monkeypatch)
    with pytest.raises(BusinessError) as unauthorized:
        await ModelDiscoveryService(clock=clock).discover_models(
            db_session,
            provider_id=unauthenticated_provider_id,
            actor=_actor(),
            gateway=ScriptedGateway(_http_error(401)),
            diagnostic_limiter=None,
            client_ip=None,
        )
    assert unauthorized.value.code is ErrorCode.MODEL_NOT_CONFIGURED
    assert "secret-canary" not in unauthorized.value.message

    rejected_provider_id, _ = await _seed_provider(db_session, monkeypatch)
    with pytest.raises(BusinessError) as rejected:
        await ModelDiscoveryService(clock=clock).discover_models(
            db_session,
            provider_id=rejected_provider_id,
            actor=_actor(),
            gateway=ScriptedGateway(
                BusinessError(ErrorCode.VALIDATION_ERROR, "target is not allowed")
            ),
            diagnostic_limiter=None,
            client_ip=None,
        )
    assert rejected.value.code is ErrorCode.VALIDATION_ERROR


@pytest.mark.asyncio
async def test_discovery_malformed_upstream_response_falls_back_but_tls_does_not(
    db_session,
    monkeypatch,
):
    invalid_response_id, _ = await _seed_provider(db_session, monkeypatch)
    invalid_response = await ModelDiscoveryService().discover_models(
        db_session,
        provider_id=invalid_response_id,
        actor=_actor(),
        gateway=ScriptedGateway(ValueError("invalid_json_response")),
        diagnostic_limiter=None,
        client_ip=None,
    )
    assert invalid_response.source == "preset"
    assert invalid_response.fallback_reason == "upstream_invalid_response"

    tls_provider_id, _ = await _seed_provider(db_session, monkeypatch)
    with pytest.raises(BusinessError) as tls_error:
        await ModelDiscoveryService().discover_models(
            db_session,
            provider_id=tls_provider_id,
            actor=_actor(),
            gateway=ScriptedGateway(ValueError("tls_error")),
            diagnostic_limiter=None,
            client_ip=None,
        )
    assert tls_error.value.code is ErrorCode.MODEL_NOT_CONFIGURED


@pytest.mark.asyncio
async def test_discovery_disabled_or_revoked_provider_never_uses_fallback(
    db_session,
    monkeypatch,
):
    disabled_id, _ = await _seed_provider(db_session, monkeypatch, enabled=False)
    gateway = ScriptedGateway(_http_error(500))
    with pytest.raises(BusinessError) as disabled:
        await ModelDiscoveryService().discover_models(
            db_session,
            provider_id=disabled_id,
            actor=_actor(),
            gateway=gateway,
            diagnostic_limiter=None,
            client_ip=None,
        )
    assert disabled.value.code is ErrorCode.CONFIG_DISABLED
    assert gateway.calls == 0

    revoked_id, _ = await _seed_provider(db_session, monkeypatch, revoked=True)
    with pytest.raises(BusinessError) as revoked:
        await ModelDiscoveryService().discover_models(
            db_session,
            provider_id=revoked_id,
            actor=_actor(),
            gateway=ScriptedGateway(_http_error(500)),
            diagnostic_limiter=None,
            client_ip=None,
        )
    assert revoked.value.code is ErrorCode.MODEL_NOT_CONFIGURED


@pytest.mark.asyncio
async def test_discovery_single_flight_and_negative_cache_share_one_failed_request(
    db_session,
    monkeypatch,
):
    provider_id, _ = await _seed_provider(db_session, monkeypatch)
    gateway = BlockingGateway(_http_error(500))
    service = ModelDiscoveryService()

    async def discover_from_independent_session():
        async with TestSessionLocal() as session:
            return await service.discover_models(
                session,
                provider_id=provider_id,
                actor=_actor(),
                gateway=gateway,
                diagnostic_limiter=None,
                client_ip=None,
            )

    first_task = asyncio.create_task(discover_from_independent_session())
    await asyncio.wait_for(gateway.started.wait(), timeout=1)
    second_task = asyncio.create_task(discover_from_independent_session())
    await asyncio.sleep(0)
    assert gateway.calls == 1
    gateway.release.set()
    first, second = await asyncio.gather(first_task, second_task)
    assert first.source == second.source == "preset"
    assert gateway.calls == 1

    cached = await discover_from_independent_session()
    assert cached.source == "preset"
    assert gateway.calls == 1


@pytest.mark.asyncio
async def test_discovery_api_returns_source_marked_models_for_administrator(
    client,
    db_session,
    monkeypatch,
):
    from app.main import app
    from app.services.settings.diagnostic_limits import get_diagnostic_limiter
    from app.services.settings.model_discovery import get_model_discovery_service
    from app.services.settings.model_providers import get_model_http_gateway

    provider_id, revision_id = await _seed_provider(db_session, monkeypatch)
    gateway = ScriptedGateway({"data": [{"id": "remote-model"}]})
    app.dependency_overrides[get_model_http_gateway] = lambda: gateway
    app.dependency_overrides[get_diagnostic_limiter] = lambda: None
    app.dependency_overrides[get_model_discovery_service] = lambda: ModelDiscoveryService()

    response = await client.get(f"/api/v1/settings/model-providers/{provider_id}/models")

    assert response.status_code == 200
    assert response.json() == {
        "provider_id": str(provider_id),
        "revision_id": str(revision_id),
        "models": [{"id": "remote-model", "type": "unknown"}],
        "source": "remote_api",
        "is_fallback": False,
        "fallback_reason": None,
        "stale": False,
        "fetched_at": response.json()["fetched_at"],
    }
    assert response.json()["fetched_at"] is not None
    assert gateway.calls == 1
