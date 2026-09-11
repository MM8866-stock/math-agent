"""模型服务商连接的安全读写服务。"""

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from sqlalchemy import delete, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity
from app.clients.embedding_constants import EMBEDDING_MODEL, QUESTION_EMBEDDING_PURPOSE
from app.clients.provider_gateway import (
    ModelProviderHttpGateway,
    PinnedAsyncHTTPTransport as PinnedAsyncHTTPTransport,
    PinnedNetworkBackend as PinnedNetworkBackend,
    ProviderConnectionProbe,
)
from app.clients.provider_targets import (
    ValidatedTarget as ResolvedProviderTarget,
    credential_required,
    reference_target_id,
    target_reference,
    validate_credential,
    validate_provider_target as validate_provider_target,
)
from app.models.model_binding import ModelBinding, ModelBindingStatus
from app.models.model_provider import ModelProvider
from app.models.model_provider_revision import ModelProviderRevision
from app.schemas.settings import (
    ModelProviderCreate,
    ModelProviderResponse,
    ModelProviderTestResponse,
    ModelProviderUpdate,
)
from app.services.audit import append_model_configuration_audit_event, build_changes
from app.services.settings.diagnostic_limits import (
    DiagnosticLimiter,
    diagnostic_probe_deadline,
    diagnostic_request_hash,
    execute_diagnostic_attempt,
)
from app.services.settings.call_telemetry import (
    CallTelemetryContext,
    observe_call,
    persist_finished_call,
    persist_attempt_records,
)
from app.services.safe_http import (
    CloudflareDohPublicResolver as CloudflareDohProviderResolver,
    PublicResolver as ProviderResolver,
    SystemPublicResolver as SystemProviderResolver,
)
from app.services.secrets import (
    DecryptedModelSecret,
    decrypt_secret_with_rotation,
    encrypt_secret,
    mask_secret,
)
from app.utils.errors import BusinessError, ErrorCode

# 保留旧导入位置，所有出站实现只维护在 clients/provider_gateway.py。
__all__ = [
    "CloudflareDohProviderResolver", "ModelProviderHttpGateway", "ProviderResolver",
    "ResolvedProviderTarget", "SystemProviderResolver", "PinnedAsyncHTTPTransport",
    "PinnedNetworkBackend", "ProviderConnectionProbe", "validate_provider_target",
]

_PROVIDER_TEST_MODEL = EMBEDDING_MODEL
_PROVIDER_DIAGNOSTIC_UNITS = 256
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
    revision_id: uuid.UUID | None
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


def get_model_http_gateway() -> ModelProviderHttpGateway:
    """兼容依赖入口；探针总时限 10 秒，实际向量调用使用调用方 deadline。"""

    return ModelProviderHttpGateway(total_timeout=10.0)


def _public_values(provider: ModelProvider) -> dict:
    return {
        "name": provider.display_name,
        "provider_type": provider.provider_type,
        "api_url": provider.api_base_url,
        "enabled": provider.is_enabled,
        "has_api_key": bool(provider.api_key_mask),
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
    target_id = reference_target_id(provider.api_base_url)
    return ModelProviderResponse(
        id=provider.id,
        name=provider.display_name,
        provider_type=provider.provider_type,
        api_url=None if target_id is not None else provider.api_base_url,
        target_id=target_id,
        enabled=provider.is_enabled,
        has_api_key=bool(provider.api_key_mask),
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
    _require_target_write_enabled(body.connection_reference)
    await gateway.resolve_target(body.connection_reference)
    validate_credential(body.connection_reference, body.api_key)
    await _ensure_unique_name(db, name=body.name)
    provider = ModelProvider(
        display_name=body.name,
        provider_type=body.provider_type,
        api_base_url=body.connection_reference,
        api_key_ciphertext=encrypt_secret(body.api_key),
        api_key_mask=mask_secret(body.api_key) if body.api_key else "",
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
    await append_model_configuration_audit_event(
        db,
        entity_type="model_provider",
        entity_id=provider.id,
        action="model_provider.created",
        actor=actor,
        changes={
            **build_changes({}, _auditable_values(provider)),
            "key_replaced": bool(body.api_key),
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
    revision_id = await db.scalar(
        select(ModelProviderRevision.id).where(
            ModelProviderRevision.provider_id == provider.id,
            ModelProviderRevision.provider_version == provider.version,
        )
    )
    snapshot = ModelProviderSnapshot(
        id=provider.id,
        revision_id=revision_id,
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


def _require_target_write_enabled(reference: str) -> None:
    from app.config import settings

    if reference_target_id(reference) is not None and not settings.MODEL_HUB_ENABLED:
        raise BusinessError(
            ErrorCode.MODEL_NOT_CONFIGURED,
            "Deployment target writes require model hub joint acceptance",
        )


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


async def _run_provider_diagnostic(
    db: AsyncSession,
    *,
    actor: Identity,
    provider_id: uuid.UUID,
    revision_id: uuid.UUID | None,
    config_version: int,
    operation: str,
    diagnostic_limiter: DiagnosticLimiter | None,
    client_ip: str | None,
    invoke: Callable[[CallTelemetryContext, uuid.UUID], Awaitable[ProviderConnectionProbe]],
) -> ProviderConnectionProbe:
    """固定、短小的连接探测按单个独立预算 attempt 出站。"""

    logical_call_id = uuid.uuid4()
    attempt_id = uuid.uuid4()
    telemetry = CallTelemetryContext(
        logical_call_id=logical_call_id,
        purpose=QUESTION_EMBEDDING_PURPOSE,
        binding_id=None,
        revision_id=revision_id,
        model=_PROVIDER_TEST_MODEL,
        operation="provider_test",
    )

    async def invoke_and_persist_telemetry() -> ProviderConnectionProbe:
        try:
            return await invoke(telemetry, attempt_id)
        finally:
            await persist_attempt_records(db, telemetry)

    async def dispatch():
        if diagnostic_limiter is None:
            return await invoke_and_persist_telemetry()
        return await execute_diagnostic_attempt(
            db, limiter=diagnostic_limiter, actor_id=actor.user_id, client_ip=client_ip,
            logical_call_id=logical_call_id,
            request_hash=diagnostic_request_hash(operation=operation, subject_id=provider_id, config_version=config_version, units=_PROVIDER_DIAGNOSTIC_UNITS),
            units=_PROVIDER_DIAGNOSTIC_UNITS, deadline=diagnostic_probe_deadline(), invoke=invoke_and_persist_telemetry,
            receipt_outcome=lambda probe: f"probe_{probe.status}", attempt_id=attempt_id,
        )
    return await observe_call(telemetry, dispatch, lambda value: persist_finished_call(db, value))


async def _append_connection_test_audit(
    db: AsyncSession,
    *,
    provider: ModelProvider,
    probe: ProviderConnectionProbe,
    actor: Identity,
    key_mask: str,
    changes: dict,
) -> None:
    await append_model_configuration_audit_event(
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
    diagnostic_limiter: DiagnosticLimiter | None = None,
    client_ip: str | None = None,
) -> ModelProviderTestResponse:
    snapshot = await _get_provider_snapshot(
        db,
        provider_id,
        expected_version=expected_version,
    )
    decrypted = _decrypt_provider_secret(snapshot.api_key_ciphertext)
    probe = await _run_provider_diagnostic(
        db,
        actor=actor,
        provider_id=snapshot.id,
        revision_id=snapshot.revision_id,
        config_version=snapshot.version,
        operation="provider_probe",
        diagnostic_limiter=diagnostic_limiter,
        client_ip=client_ip,
        invoke=lambda telemetry, attempt_id: gateway.probe(
            api_url=snapshot.api_base_url,
            api_key=decrypted.plaintext,
            telemetry=telemetry,
            telemetry_attempt_id=attempt_id,
        ),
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
    diagnostic_limiter: DiagnosticLimiter | None = None,
    client_ip: str | None = None,
) -> ProviderUpdateResult:
    snapshot = await _get_provider_snapshot(
        db,
        provider_id,
        expected_version=body.version,
    )
    decrypted = _decrypt_provider_secret(snapshot.api_key_ciphertext)
    probe = None
    requested_reference = (
        target_reference(body.target_id) if body.target_id is not None else body.api_url
    )
    effective_reference = requested_reference if requested_reference is not None else snapshot.api_base_url
    clear_credential = requested_reference is not None and not credential_required(requested_reference)
    effective_key = body.api_key if body.replace_api_key else ("" if clear_credential else decrypted.plaintext)
    _require_target_write_enabled(effective_reference)
    if requested_reference is not None or body.replace_api_key:
        try:
            validate_credential(effective_reference, effective_key)
        except BusinessError:
            raise BusinessError(
                ErrorCode.MODEL_NOT_CONFIGURED, "Provider target and credential do not match"
            ) from None
    if body.replace_api_key:
        assert body.api_key is not None
        probe = await _run_provider_diagnostic(
            db,
            actor=actor,
            provider_id=snapshot.id,
            # 待替换的 URL/密钥尚无已提交 revision，不能错误归因给旧版本。
            revision_id=None,
            config_version=snapshot.version,
            operation="provider_credential_probe",
            diagnostic_limiter=diagnostic_limiter,
            client_ip=client_ip,
            invoke=lambda telemetry, attempt_id: gateway.probe(
                api_url=effective_reference,
                api_key=body.api_key,
                telemetry=telemetry,
                telemetry_attempt_id=attempt_id,
            ),
        )
    elif requested_reference is not None:
        await gateway.resolve_target(requested_reference)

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
    if requested_reference is not None:
        provider.api_base_url = requested_reference
    if body.replace_api_key:
        assert body.api_key is not None
        provider.api_key_ciphertext = encrypt_secret(body.api_key)
        provider.api_key_mask = mask_secret(body.api_key)
    elif clear_credential:
        # 不把原公网上游的密钥带到免鉴权的部署目标，历史 revision 不改变语义。
        provider.api_key_ciphertext = encrypt_secret("")
        provider.api_key_mask = ""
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
    elif clear_credential:
        changes["key_removed"] = True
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
    await append_model_configuration_audit_event(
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
        await append_model_configuration_audit_event(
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
    await db.execute(
        delete(ModelProviderRevision).where(
            ModelProviderRevision.provider_id == provider.id
        )
    )
    await db.delete(provider)
    await db.flush()
    await append_model_configuration_audit_event(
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
