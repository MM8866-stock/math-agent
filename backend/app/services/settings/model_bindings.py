"""题目向量模型绑定的不可变版本与安全测试服务。"""

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity
from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
from app.models.embedding_rebuild_job import EmbeddingRebuildJob
from app.models.model_binding import ModelBinding, ModelBindingStatus
from app.models.model_provider import ModelProvider
from app.models.model_provider_revision import ModelProviderRevision
from app.models.audit_event import AuditEvent
from app.schemas.settings import (
    EmbeddingRebuildResponse,
    ModelBindingPurposeResponse,
    ModelBindingResponse,
    QuestionEmbeddingDraftCreate,
)
from app.services.audit import append_model_configuration_audit_event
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
from app.services.secrets import decrypt_secret_with_rotation
from app.clients.provider_gateway import (
    ModelProviderHttpGateway,
    ProviderConnectionProbe,
)
from app.utils.errors import BusinessError, ErrorCode
from app.services.settings.purpose_controls import binding_config_hash, check_snapshot_admission
from app.models.model_purpose_control import ModelPurposeControl

_QUESTION_EMBEDDING_INPUT = "求解方程：2x + 3 = 7。"
_QUESTION_EMBEDDING_VERSION_LOCK = 6_210_024_001
_BINDING_DIAGNOSTIC_MINIMUM_UNITS = 256


@dataclass(frozen=True)
class BindingTestSnapshot:
    binding_id: uuid.UUID
    config_version: int
    provider_id: uuid.UUID
    provider_version: int
    provider_revision_id: uuid.UUID
    api_base_url: str
    api_key: str
    model_name: str
    parameters: dict
    test_token: uuid.UUID
    config_hash: str


def _binding_diagnostic_units(snapshot: BindingTestSnapshot) -> int:
    """仅允许参数里显式限制输入上限的绑定参与预算诊断。"""

    units = snapshot.parameters.get("max_input_tokens")
    if (
        isinstance(units, bool)
        or not isinstance(units, int)
        or units < _BINDING_DIAGNOSTIC_MINIMUM_UNITS
    ):
        raise BusinessError(
            ErrorCode.MODEL_NOT_CONFIGURED,
            "Model binding has no reliable diagnostic input limit",
        )
    return units


async def _run_binding_diagnostic(
    db: AsyncSession,
    *,
    snapshot: BindingTestSnapshot,
    actor: Identity,
    diagnostic_limiter: DiagnosticLimiter | None,
    client_ip: str | None,
    invoke: Callable[[CallTelemetryContext, uuid.UUID], Awaitable[ProviderConnectionProbe]],
) -> ProviderConnectionProbe:
    logical_call_id = uuid.uuid4()
    attempt_id = uuid.uuid4()
    telemetry = CallTelemetryContext(
        logical_call_id=logical_call_id,
        purpose=QUESTION_EMBEDDING_PURPOSE,
        binding_id=snapshot.binding_id,
        revision_id=snapshot.provider_revision_id,
        model=snapshot.model_name,
        operation="binding_test",
    )

    async def invoke_and_persist_telemetry() -> ProviderConnectionProbe:
        try:
            return await invoke(telemetry, attempt_id)
        finally:
            await persist_attempt_records(db, telemetry)

    async def dispatch():
        if diagnostic_limiter is None:
            return await invoke_and_persist_telemetry()
        units = _binding_diagnostic_units(snapshot)
        return await execute_diagnostic_attempt(
            db, limiter=diagnostic_limiter, actor_id=actor.user_id, client_ip=client_ip,
            logical_call_id=logical_call_id,
            request_hash=diagnostic_request_hash(operation="binding_embedding_probe", subject_id=snapshot.binding_id, config_version=snapshot.config_version, units=units),
            units=units, deadline=diagnostic_probe_deadline(), invoke=invoke_and_persist_telemetry,
            receipt_outcome=lambda probe: f"probe_{probe.status}", attempt_id=attempt_id,
        )
    return await observe_call(telemetry, dispatch, lambda value: persist_finished_call(db, value))


def to_binding_response(binding: ModelBinding) -> ModelBindingResponse:
    return ModelBindingResponse(
        id=binding.id,
        purpose=binding.purpose,
        provider_id=binding.provider_id,
        provider_revision_id=binding.provider_revision_id,
        model_name=binding.model_name,
        parameters=binding.parameters,
        config_version=binding.config_version,
        status=binding.status.value,
        namespace_state=binding.embedding_namespace_state,
        enabled=binding.is_enabled,
        created_at=binding.created_at,
        updated_at=binding.updated_at,
    )


def _latest_with_status(
    bindings: list[ModelBinding],
    status: ModelBindingStatus,
) -> ModelBindingResponse | None:
    return next(
        (
            to_binding_response(binding)
            for binding in bindings
            if binding.status == status
        ),
        None,
    )


def _to_rebuild_response(
    rebuild: EmbeddingRebuildJob | None,
) -> EmbeddingRebuildResponse | None:
    if rebuild is None:
        return None
    return EmbeddingRebuildResponse(
        id=rebuild.id,
        old_binding_id=rebuild.old_binding_id,
        new_binding_id=rebuild.new_binding_id,
        status=rebuild.status.value,
        total_count=rebuild.total_count,
        processed_count=rebuild.processed_count,
        failed_count=rebuild.failed_count,
        progress=float(rebuild.progress),
        current_error=rebuild.current_error,
        cancel_requested=rebuild.cancel_requested,
        retry_count=rebuild.retry_count,
        started_at=rebuild.started_at,
        completed_at=rebuild.completed_at,
    )


async def list_model_bindings(
    db: AsyncSession,
) -> list[ModelBindingPurposeResponse]:
    control = await db.get(ModelPurposeControl, QUESTION_EMBEDDING_PURPOSE, populate_existing=True)
    if control is None:
        raise BusinessError(ErrorCode.CONFIG_UNAVAILABLE, "Model purpose control is missing")
    bindings = (
        await db.scalars(
            select(ModelBinding)
            .where(ModelBinding.purpose == QUESTION_EMBEDDING_PURPOSE)
            .order_by(ModelBinding.config_version.desc())
        )
    ).all()
    binding_list = list(bindings)
    binding_ids = [binding.id for binding in binding_list]
    latest_rebuild = None
    if binding_ids:
        latest_rebuild = await db.scalar(
            select(EmbeddingRebuildJob)
            .where(EmbeddingRebuildJob.new_binding_id.in_(binding_ids))
            .order_by(
                EmbeddingRebuildJob.created_at.desc(),
                EmbeddingRebuildJob.id.desc(),
            )
            .limit(1)
        )
    return [
        ModelBindingPurposeResponse(
            purpose=QUESTION_EMBEDDING_PURPOSE,
            mode=control.mode,
            generation=control.generation,
            active=_latest_with_status(binding_list, ModelBindingStatus.active),
            ready=_latest_with_status(binding_list, ModelBindingStatus.ready),
            draft=_latest_with_status(binding_list, ModelBindingStatus.draft),
            versions=[to_binding_response(binding) for binding in binding_list],
            latest_rebuild=_to_rebuild_response(latest_rebuild),
        )
    ]


def _audit_evidence(
    binding: ModelBinding,
    *,
    status: str,
    duration_ms: int = 0,
    request_id: str | None = None,
    failure_reason: str | None = None,
) -> dict:
    evidence = {
        "provider_revision_id": str(binding.provider_revision_id),
        "config_hash": binding_config_hash(binding),
        "provider_id": str(binding.provider_id),
        "model_name": binding.model_name,
        "dimension": binding.parameters["dimension"],
        "vector_text_version": binding.parameters["vector_text_version"],
        "duration_ms": duration_ms,
        "request_id": request_id,
        "status": status,
    }
    if failure_reason is not None:
        evidence["failure_reason"] = failure_reason
    return evidence


async def create_question_embedding_draft(
    db: AsyncSession,
    *,
    body: QuestionEmbeddingDraftCreate,
    actor: Identity,
) -> ModelBindingResponse:
    await db.execute(select(func.pg_advisory_xact_lock(_QUESTION_EMBEDDING_VERSION_LOCK)))
    provider = await db.scalar(
        select(ModelProvider)
        .where(ModelProvider.id == body.provider_id)
        .with_for_update()
    )
    if provider is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model provider not found")
    if not provider.is_enabled:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model provider must be enabled before creating a binding draft",
        )
    latest_version = await db.scalar(
        select(func.max(ModelBinding.config_version)).where(
            ModelBinding.purpose == QUESTION_EMBEDDING_PURPOSE
        )
    )
    revision = await db.scalar(
        select(ModelProviderRevision).where(
            ModelProviderRevision.provider_id == provider.id,
            ModelProviderRevision.provider_version == provider.version,
        )
    )
    if revision is None:
        raise BusinessError(
            ErrorCode.MODEL_NOT_CONFIGURED,
            "Model provider revision is unavailable",
        )
    binding_id = uuid.uuid4()
    binding = ModelBinding(
        id=binding_id,
        purpose=QUESTION_EMBEDDING_PURPOSE,
        provider_id=provider.id,
        provider_revision_id=revision.id,
        model_name=body.model_name,
        parameters=body.parameters.model_dump(mode="json"),
        embedding_version=(
            f"{body.parameters.vector_text_version}:binding:{binding_id}"
        ),
        config_version=(latest_version or 0) + 1,
        status=ModelBindingStatus.draft,
        created_by=actor.user_id,
        updated_by=actor.user_id,
    )
    try:
        async with db.begin_nested():
            db.add(binding)
            await db.flush()
    except IntegrityError as exc:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model binding version conflict",
        ) from exc
    await append_model_configuration_audit_event(
        db,
        entity_type="model_binding",
        entity_id=binding.id,
        action="model_binding.draft_created",
        actor=actor,
        changes={"config_version": {"new": binding.config_version}},
        evidence=_audit_evidence(binding, status=ModelBindingStatus.draft.value),
        context={
            "embedding_model": binding.model_name,
            "embedding_version": binding.embedding_version,
        },
    )
    await db.refresh(binding)
    return to_binding_response(binding)


async def _begin_binding_test(
    db: AsyncSession,
    *,
    binding_id: uuid.UUID,
    expected_version: int,
    actor: Identity,
) -> BindingTestSnapshot:
    binding = await db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == binding_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    provider = await db.scalar(
        select(ModelProvider)
        .where(ModelProvider.id == binding.provider_id)
        .with_for_update()
    )
    if binding.config_version != expected_version:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model binding version conflict",
            details={"current_version": binding.config_version},
        )
    if binding.status not in {ModelBindingStatus.draft, ModelBindingStatus.failed}:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model binding is not testable in its current status",
            details={"current_status": binding.status.value},
        )
    if provider is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model provider not found")
    if not provider.is_enabled:
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model provider is disabled",
        )
    _checked, revision = await db.run_sync(lambda session: check_snapshot_admission(
        session, purpose=binding.purpose, binding_id=binding.id,
        provider_revision_id=binding.provider_revision_id,
    ))
    decrypted = decrypt_secret_with_rotation(revision.api_key_ciphertext)
    previous_status = binding.status.value
    binding.status = ModelBindingStatus.testing
    binding.updated_by = actor.user_id
    await db.flush()
    started_event = await append_model_configuration_audit_event(
        db,
        entity_type="model_binding",
        entity_id=binding.id,
        action="model_binding.test_started",
        actor=actor,
        changes={"status": {"old": previous_status, "new": "testing"}},
        evidence=_audit_evidence(binding, status=ModelBindingStatus.testing.value),
        context={
            "embedding_model": binding.model_name,
            "embedding_version": binding.embedding_version,
        },
    )
    snapshot = BindingTestSnapshot(
        binding_id=binding.id,
        config_version=binding.config_version,
        provider_id=provider.id,
        provider_version=provider.version,
        provider_revision_id=revision.id,
        api_base_url=revision.api_base_url,
        api_key=decrypted.plaintext,
        model_name=binding.model_name,
        parameters=dict(binding.parameters),
        test_token=started_event.id,
        config_hash=binding_config_hash(binding),
    )
    await db.commit()
    return snapshot


async def _finish_binding_test(
    db: AsyncSession,
    *,
    snapshot: BindingTestSnapshot,
    probe: ProviderConnectionProbe,
    actor: Identity,
) -> ModelBindingResponse:
    binding = await db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == snapshot.binding_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if binding is None:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    provider = await db.scalar(
        select(ModelProvider)
        .where(ModelProvider.id == snapshot.provider_id)
        .with_for_update()
    )
    latest_test_token = await db.scalar(
        select(AuditEvent.id)
        .where(
            AuditEvent.entity_id == snapshot.binding_id,
            AuditEvent.action == "model_binding.test_started",
        )
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(1)
    )
    if (
        binding.config_version != snapshot.config_version
        or binding.status != ModelBindingStatus.testing
        or latest_test_token != snapshot.test_token
        or binding_config_hash(binding) != snapshot.config_hash
    ):
        raise BusinessError(
            ErrorCode.VERSION_CONFLICT,
            "Model binding changed while the test was running",
            details={
                "current_version": binding.config_version,
                "current_status": binding.status.value,
            },
        )
    revision = await db.get(ModelProviderRevision, snapshot.provider_revision_id, populate_existing=True)
    if (
        provider is None
        or provider.version != snapshot.provider_version
        or not provider.is_enabled
        or revision is None or revision.revoked_at is not None
    ):
        probe = ProviderConnectionProbe(
            status="failed",
            latency_ms=probe.latency_ms,
            tested_at=probe.tested_at,
            failure_reason="provider_changed",
        )
    binding.status = (
        ModelBindingStatus.ready
        if probe.status == "success"
        else ModelBindingStatus.failed
    )
    binding.updated_by = actor.user_id
    await db.flush()
    request_id = None
    action = (
        "model_binding.test_succeeded"
        if probe.status == "success"
        else "model_binding.test_failed"
    )
    await append_model_configuration_audit_event(
        db,
        entity_type="model_binding",
        entity_id=binding.id,
        action=action,
        actor=actor,
        changes={
            "status": {
                "old": ModelBindingStatus.testing.value,
                "new": binding.status.value,
            }
        },
        evidence=_audit_evidence(
            binding,
            status=binding.status.value,
            duration_ms=probe.latency_ms,
            request_id=request_id,
            failure_reason=probe.failure_reason,
        ),
        request_id=request_id,
        context={
            "embedding_model": binding.model_name,
            "embedding_version": binding.embedding_version,
        },
    )
    await db.refresh(binding)
    await db.commit()
    return to_binding_response(binding)


async def _fail_owned_binding_test(
    db: AsyncSession,
    *,
    snapshot: BindingTestSnapshot,
    actor: Identity,
    failure_reason: str,
) -> None:
    binding = await db.scalar(
        select(ModelBinding)
        .where(ModelBinding.id == snapshot.binding_id)
        .with_for_update()
    )
    if binding is None:
        await db.rollback()
        return
    latest_test_token = await db.scalar(
        select(AuditEvent.id)
        .where(
            AuditEvent.entity_id == snapshot.binding_id,
            AuditEvent.action == "model_binding.test_started",
        )
        .order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(1)
    )
    if (
        binding.config_version != snapshot.config_version
        or binding.status != ModelBindingStatus.testing
        or latest_test_token != snapshot.test_token
    ):
        await db.rollback()
        return
    binding.status = ModelBindingStatus.failed
    binding.updated_by = actor.user_id
    await db.flush()
    await append_model_configuration_audit_event(
        db,
        entity_type="model_binding",
        entity_id=binding.id,
        action="model_binding.test_failed",
        actor=actor,
        changes={"status": {"old": "testing", "new": "failed"}},
        evidence=_audit_evidence(
            binding,
            status="failed",
            failure_reason=failure_reason,
        ),
        context={
            "embedding_model": binding.model_name,
            "embedding_version": binding.embedding_version,
        },
    )
    await db.commit()


async def test_model_binding(
    db: AsyncSession,
    *,
    binding_id: uuid.UUID,
    expected_version: int,
    actor: Identity,
    gateway: ModelProviderHttpGateway,
    diagnostic_limiter: DiagnosticLimiter | None = None,
    client_ip: str | None = None,
) -> ModelBindingResponse:
    snapshot = await _begin_binding_test(
        db,
        binding_id=binding_id,
        expected_version=expected_version,
        actor=actor,
    )
    started_at = time.perf_counter()
    try:
        probe = await _run_binding_diagnostic(
            db,
            snapshot=snapshot,
            actor=actor,
            diagnostic_limiter=diagnostic_limiter,
            client_ip=client_ip,
            invoke=lambda telemetry, attempt_id: gateway.probe_embedding(
                api_url=snapshot.api_base_url,
                api_key=snapshot.api_key,
                model=snapshot.model_name,
                input_text=_QUESTION_EMBEDDING_INPUT,
                dimensions=snapshot.parameters["dimension"],
                encoding_format=snapshot.parameters["encoding_format"],
                api_path=snapshot.parameters.get("api_path", "/embeddings"),
                timeout_seconds=snapshot.parameters["timeout_seconds"],
                # 诊断有 Redis/PG 账本时，任何重试都必须成为一个新的 attempt；
                # 当前入口只执行一次，避免网关内部悄悄多发请求。
                max_attempts=(
                    1
                    if diagnostic_limiter is not None
                    else snapshot.parameters["max_attempts"]
                ),
                telemetry=telemetry,
                telemetry_attempt_id=attempt_id,
            ),
        )
    except BusinessError as exc:
        diagnostic_failure_codes = {
            ErrorCode.DIAGNOSTIC_DEPENDENCY_UNAVAILABLE,
            ErrorCode.IDEMPOTENCY_CONFLICT,
            ErrorCode.MODEL_NOT_CONFIGURED,
            ErrorCode.RATE_LIMITED,
            ErrorCode.VERSION_CONFLICT,
        }
        if exc.code in {
            ErrorCode.CALL_TELEMETRY_UNAVAILABLE,
            ErrorCode.IDEMPOTENCY_CONFLICT,
        } or (
            diagnostic_limiter is not None and exc.code in diagnostic_failure_codes
        ):
            await _fail_owned_binding_test(
                db,
                snapshot=snapshot,
                actor=actor,
                failure_reason=(
                    "call_telemetry_unavailable"
                    if exc.code is ErrorCode.CALL_TELEMETRY_UNAVAILABLE
                    else (
                        "diagnostic_rate_limited"
                        if exc.code is ErrorCode.RATE_LIMITED
                        else (
                            "diagnostic_not_configured"
                            if exc.code is ErrorCode.MODEL_NOT_CONFIGURED
                            else "diagnostic_dependency_unavailable"
                        )
                    )
                ),
            )
            raise
        probe = ProviderConnectionProbe(
            status="failed",
            latency_ms=max(0, round((time.perf_counter() - started_at) * 1000)),
            tested_at=datetime.now(timezone.utc),
            failure_reason="provider_validation_failed",
        )
    except asyncio.CancelledError:
        await asyncio.shield(
            _fail_owned_binding_test(
                db,
                snapshot=snapshot,
                actor=actor,
                failure_reason="cancelled",
            )
        )
        raise
    except Exception:
        await asyncio.shield(
            _fail_owned_binding_test(
                db,
                snapshot=snapshot,
                actor=actor,
                failure_reason="unexpected_error",
            )
        )
        raise
    return await _finish_binding_test(
        db,
        snapshot=snapshot,
        probe=probe,
        actor=actor,
    )
