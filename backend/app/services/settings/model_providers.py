"""模型服务商连接的安全读写服务。"""

import math
import time
import uuid
from collections.abc import AsyncGenerator
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Literal

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity
from app.models.model_binding import ModelBinding, ModelBindingStatus
from app.models.model_provider import ModelProvider
from app.schemas.settings import (
    ModelProviderCreate,
    ModelProviderResponse,
    ModelProviderTestResponse,
    ModelProviderUpdate,
)
from app.services.audit import append_audit_event, build_changes
from app.services.secrets import decrypt_secret, encrypt_secret, mask_secret
from app.utils.errors import BusinessError, ErrorCode

_PROVIDER_TEST_MODEL = "Qwen/Qwen3-Embedding-8B"
_PROVIDER_TEST_INPUT = "1 + 1 = ?"
_EXPECTED_EMBEDDING_DIMENSION = 1024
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


async def get_model_http_client() -> AsyncGenerator[httpx.AsyncClient, None]:
    """提供可由 API 测试覆盖的后端 HTTP client。"""

    async with httpx.AsyncClient(
        timeout=30,
        follow_redirects=False,
        trust_env=False,
    ) as client:
        yield client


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
) -> ModelProviderResponse:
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
) -> ModelProvider:
    provider = await db.scalar(
        select(ModelProvider)
        .where(ModelProvider.id == provider_id)
        .with_for_update()
    )
    if provider is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model provider not found")
    return provider


def _embedding_is_valid(payload: object) -> bool:
    if not isinstance(payload, dict):
        return False
    data = payload.get("data")
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        return False
    embedding = data[0].get("embedding")
    return (
        isinstance(embedding, list)
        and len(embedding) == _EXPECTED_EMBEDDING_DIMENSION
        and all(
            not isinstance(value, bool)
            and isinstance(value, (int, float))
            and math.isfinite(value)
            for value in embedding
        )
    )


async def _run_connection_test(
    client: httpx.AsyncClient,
    *,
    api_url: str,
    api_key: str,
) -> ModelProviderTestResponse:
    started_at = time.perf_counter()
    tested_at = datetime.now(timezone.utc)
    status: Literal["success", "failed"] = "failed"
    try:
        response = await client.post(
            f"{api_url.rstrip('/')}/embeddings",
            headers={"Authorization": f"Bearer {api_key}"},
            json={
                "model": _PROVIDER_TEST_MODEL,
                "input": _PROVIDER_TEST_INPUT,
                "dimensions": _EXPECTED_EMBEDDING_DIMENSION,
                "encoding_format": "float",
            },
        )
        response.raise_for_status()
        if _embedding_is_valid(response.json()):
            status = "success"
    except (httpx.HTTPError, ValueError):
        status = "failed"
    latency_ms = max(0, round((time.perf_counter() - started_at) * 1000))
    return ModelProviderTestResponse(
        status=status,
        latency_ms=latency_ms,
        tested_at=tested_at,
    )


async def _record_connection_test(
    db: AsyncSession,
    *,
    provider: ModelProvider,
    result: ModelProviderTestResponse,
    actor: Identity,
    key_mask: str,
) -> None:
    old_values = _auditable_values(provider)
    provider.connection_status = result.status
    provider.last_connection_tested_at = result.tested_at
    provider.updated_by = actor.user_id
    await db.flush()
    await append_audit_event(
        db,
        entity_type="model_provider",
        entity_id=provider.id,
        action="model_provider.connection_tested",
        actor=actor,
        changes=build_changes(old_values, _auditable_values(provider)),
        evidence={
            "status": result.status,
            "latency_ms": result.latency_ms,
            "key_mask": key_mask,
        },
        context={"embedding_model": _PROVIDER_TEST_MODEL},
    )


async def test_model_provider(
    db: AsyncSession,
    *,
    provider_id: uuid.UUID,
    actor: Identity,
    client: httpx.AsyncClient,
) -> ModelProviderTestResponse:
    provider = await _get_provider_for_update(db, provider_id)
    result = await _run_connection_test(
        client,
        api_url=provider.api_base_url,
        api_key=decrypt_secret(provider.api_key_ciphertext),
    )
    await _record_connection_test(
        db,
        provider=provider,
        result=result,
        actor=actor,
        key_mask=provider.api_key_mask,
    )
    return result


async def update_model_provider(
    db: AsyncSession,
    *,
    provider_id: uuid.UUID,
    body: ModelProviderUpdate,
    actor: Identity,
    client: httpx.AsyncClient,
) -> ProviderUpdateResult:
    provider = await _get_provider_for_update(db, provider_id)
    if body.name is not None and body.name != provider.display_name:
        await _ensure_unique_name(db, name=body.name, excluding_id=provider.id)

    connection_test = None
    if body.replace_api_key:
        assert body.api_key is not None
        connection_test = await _run_connection_test(
            client,
            api_url=body.api_url or provider.api_base_url,
            api_key=body.api_key,
        )
        await _record_connection_test(
            db,
            provider=provider,
            result=connection_test,
            actor=actor,
            key_mask=mask_secret(body.api_key),
        )
        if connection_test.status == "failed":
            await db.refresh(provider)
            return ProviderUpdateResult(
                provider=to_provider_response(provider),
                connection_test=connection_test,
            )

    old_values = _auditable_values(provider)
    if body.name is not None:
        provider.display_name = body.name
    if body.api_url is not None:
        provider.api_base_url = body.api_url
    if body.replace_api_key:
        assert body.api_key is not None
        provider.api_key_ciphertext = encrypt_secret(body.api_key)
        provider.api_key_mask = mask_secret(body.api_key)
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
        connection_test=connection_test,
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
    actor: Identity,
) -> ModelProviderResponse:
    provider = await _get_provider_for_update(db, provider_id)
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
    if provider.is_enabled:
        old_values = _auditable_values(provider)
        provider.is_enabled = False
        provider.updated_by = actor.user_id
        await db.flush()
        await append_audit_event(
            db,
            entity_type="model_provider",
            entity_id=provider.id,
            action="model_provider.disabled",
            actor=actor,
            changes=build_changes(old_values, _auditable_values(provider)),
        )
        await db.refresh(provider)
    return to_provider_response(provider)


async def delete_model_provider(
    db: AsyncSession,
    *,
    provider_id: uuid.UUID,
    actor: Identity,
) -> None:
    provider = await _get_provider_for_update(db, provider_id)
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
