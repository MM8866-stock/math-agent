"""管理员系统设置接口。"""

import logging
import uuid
from typing import Any, TypeVar

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.dependencies import Identity, require_admin
from app.config import settings
from app.database import get_async_session
from app.schemas.model_hub import (
    EmbeddingSimilarityDto,
    EmbeddingSimilarityRequest,
    LLM_ANALYZER_PURPOSE,
    LLM_AUDITOR_PURPOSE,
    LlmAnalyzerDraftCreate,
    LlmAuditorDraftCreate,
    LlmBindingPurposeResponse,
    LlmBindingResponse,
    LlmPlaygroundRequest,
    LlmPlaygroundResult,
    ModelBindingActivateRequest,
    ModelDiscoveryDto,
    ModelProviderPresetDto,
    MineruStatusResponse,
    MetricsPurpose,
    MetricsWindow,
    ModelCallPage,
    ModelMetricsDto,
)
from app.schemas.settings import (
    ModelBindingPurposeResponse,
    ModelBindingResponse,
    ModelBindingTestRequest,
    ModelProviderCreate,
    ModelProviderResponse,
    ModelProviderTestResponse,
    ModelProviderUpdate,
    ModelProviderVersionRequest,
    QuestionEmbeddingDraftCreate,
    ReviewPolicyResponse,
    ReviewPolicyRestore,
    ReviewPolicyUpdate,
)
from app.services.settings.model_bindings import (
    create_question_embedding_draft,
    list_model_bindings,
    test_model_binding,
)
from app.services.settings.llm_bindings import (
    activate_llm_binding,
    create_llm_binding_draft,
    is_llm_binding_purpose,
    list_llm_binding_purposes,
    test_llm_binding,
)
from app.services.settings.model_providers import (
    create_model_provider,
    delete_model_provider,
    disable_model_provider,
    get_model_http_gateway,
    list_model_providers,
    test_model_provider,
    update_model_provider,
)
from app.services.settings.provider_catalog import list_provider_presets
from app.services.settings.model_discovery import (
    ModelDiscoveryService,
    get_model_discovery_service,
)
from app.services.settings.playground import (
    EmbeddingPlaygroundService,
    LlmPlaygroundService,
    get_embedding_playground_service,
    get_llm_playground_service,
)
from app.services.settings.review_policy import (
    get_or_create_review_policy,
    restore_default_review_policy,
    update_review_policy,
)
from app.services.settings.embedding_rebuilds import (
    cancel_embedding_rebuild,
    cleanup_binding_vectors,
    activate_embedding_request,
    rebuild_status,
    retry_embedding_rebuild,
    serialize_rebuild,
)
from app.services.settings.diagnostic_limits import (
    DiagnosticLimiter,
    get_diagnostic_limiter,
    trusted_client_ip,
)
from app.services.settings.runtime_selection import runtime_selection_cache
from app.models.model_binding import ModelBinding
from app.tasks.embedding_rebuild_tasks import dispatch_embedding_rebuild
from app.utils.errors import BusinessError, ErrorCode, error_response, http_status_for

router = APIRouter(prefix="/settings", tags=["settings"])
SettingsBody = TypeVar("SettingsBody", bound=BaseModel)
logger = logging.getLogger(__name__)


@router.get("/model-metrics", response_model=ModelMetricsDto)
async def get_model_metrics_route(
    window: MetricsWindow = "24h", purpose: MetricsPurpose | None = None,
    db: AsyncSession = Depends(get_async_session), actor: Identity = Depends(require_admin),
):
    from app.services.settings.model_metrics import get_model_metrics

    return await get_model_metrics(db, window=window, purpose=purpose)


@router.get("/model-call-attempts", response_model=ModelCallPage)
async def get_model_call_attempts_route(
    window: MetricsWindow = "24h", purpose: MetricsPurpose | None = None,
    cursor: str | None = Query(default=None, max_length=2048), limit: int = Query(default=50, ge=1, le=100),
    db: AsyncSession = Depends(get_async_session), actor: Identity = Depends(require_admin),
):
    from app.services.settings.model_metrics import list_model_call_attempts

    try:
        return await list_model_call_attempts(db, window=window, purpose=purpose, cursor=cursor, limit=limit)
    except ValueError:
        raise HTTPException(status_code=422, detail="Invalid model metrics cursor") from None


@router.get("/mineru-status", response_model=MineruStatusResponse)
async def get_mineru_status(actor: Identity = Depends(require_admin)):
    """Only report configuration presence; do not resolve DNS or send a probe."""

    configured = bool(settings.MINERU_BASE_URL.strip() and settings.MINERU_TOKEN.strip())
    return MineruStatusResponse(
        configured=configured,
        status="configured_unverified" if configured else "not_configured",
    )


def _try_dispatch_embedding_rebuild(rebuild_id: uuid.UUID) -> None:
    try:
        dispatch_embedding_rebuild.delay(str(rebuild_id))
    except Exception:
        logger.warning(
            "Embedding rebuild dispatch failed; periodic reconciliation will retry",
            extra={"rebuild_id": str(rebuild_id)},
            exc_info=True,
        )


def _validate_sensitive_body(
    model_type: type[SettingsBody],
    payload: Any,
) -> SettingsBody:
    try:
        return model_type.model_validate(payload)
    except ValidationError as exc:
        errors = [
            {
                "type": error["type"],
                "loc": ["body", *error["loc"]],
                "msg": error["msg"],
            }
            for error in exc.errors()
        ]
        raise HTTPException(status_code=422, detail=errors) from exc


def parse_model_provider_create(payload: Any = Body(...)) -> ModelProviderCreate:
    return _validate_sensitive_body(ModelProviderCreate, payload)


def parse_model_provider_update(payload: Any = Body(...)) -> ModelProviderUpdate:
    return _validate_sensitive_body(ModelProviderUpdate, payload)


def parse_question_embedding_draft(
    payload: Any = Body(...),
) -> QuestionEmbeddingDraftCreate:
    return _validate_sensitive_body(QuestionEmbeddingDraftCreate, payload)


def parse_embedding_similarity(
    payload: Any = Body(...),
) -> EmbeddingSimilarityRequest:
    """试算正文不回显到验证错误、日志或遥测中。"""

    return _validate_sensitive_body(EmbeddingSimilarityRequest, payload)


@router.get(
    "/model-bindings",
    response_model=list[ModelBindingPurposeResponse],
)
async def get_model_bindings(
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    return await list_model_bindings(db)


@router.get(
    "/model-bindings/llm",
    response_model=list[LlmBindingPurposeResponse],
)
async def get_llm_model_bindings(
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """Expose managed LLM roles without changing the legacy embedding list contract."""

    return await list_llm_binding_purposes(db)


@router.post(
    "/model-bindings/question_embedding/drafts",
    response_model=ModelBindingResponse,
    status_code=status.HTTP_201_CREATED,
)
@router.post(
    "/model-bindings/question-embedding/drafts",
    response_model=ModelBindingResponse,
    status_code=status.HTTP_201_CREATED,
)
async def post_question_embedding_draft(
    body: QuestionEmbeddingDraftCreate = Depends(parse_question_embedding_draft),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    return await create_question_embedding_draft(db, body=body, actor=actor)


@router.post(
    "/model-bindings/{purpose}/drafts",
    response_model=LlmBindingResponse,
    status_code=status.HTTP_201_CREATED,
)
async def post_llm_binding_draft(
    purpose: str,
    payload: Any = Body(...),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """Create a strongly typed analyzer/auditor draft; MinerU is read-only."""

    if purpose == LLM_ANALYZER_PURPOSE:
        body = _validate_sensitive_body(LlmAnalyzerDraftCreate, payload)
    elif purpose == LLM_AUDITOR_PURPOSE:
        body = _validate_sensitive_body(LlmAuditorDraftCreate, payload)
    else:
        # Keep the MinerU error contractual rather than trying to validate a
        # writable body for an externally managed, read-only purpose.
        body = None
    return await create_llm_binding_draft(
        db,
        purpose=purpose,
        body=body,
        actor=actor,
    )


@router.post(
    "/model-bindings/{binding_id}/test",
    response_model=ModelBindingResponse | LlmBindingResponse,
)
async def post_model_binding_test(
    request: Request,
    binding_id: uuid.UUID,
    body: ModelBindingTestRequest,
    gateway=Depends(get_model_http_gateway),
    diagnostic_limiter: DiagnosticLimiter | None = Depends(get_diagnostic_limiter),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    binding = await db.get(ModelBinding, binding_id, populate_existing=True)
    if binding is not None and is_llm_binding_purpose(binding.purpose):
        result = await test_llm_binding(
            db,
            binding_id=binding_id,
            expected_version=body.version,
            actor=actor,
            gateway=gateway,
            diagnostic_limiter=diagnostic_limiter,
            client_ip=trusted_client_ip(request),
        )
    else:
        result = await test_model_binding(
            db,
            binding_id=binding_id,
            expected_version=body.version,
            actor=actor,
            gateway=gateway,
            diagnostic_limiter=diagnostic_limiter,
            client_ip=trusted_client_ip(request),
        )
    if result.status == "failed":
        return error_response(
            request,
            ErrorCode.BINDING_FAILED,
            "Model binding test failed",
            details={"status": "failed"},
        )
    return result


@router.post("/model-bindings/{binding_id}/activate", status_code=202)
async def activate_model_binding(
    binding_id: uuid.UUID,
    body: ModelBindingActivateRequest,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    binding = await db.get(ModelBinding, binding_id, populate_existing=True)
    if binding is not None and is_llm_binding_purpose(binding.purpose):
        purpose = binding.purpose
        result = await db.run_sync(
            lambda sync_db: activate_llm_binding(
                sync_db,
                binding_id,
                body=body,
                actor=actor,
            )
        )
        await db.commit()
        generation = int(result["generation"])
        runtime_selection_cache.invalidate(purpose, generation)
        runtime_selection_cache.publish_invalidation(purpose, generation)
        return JSONResponse(
            status_code=status.HTTP_200_OK,
            content=jsonable_encoder(result),
        )
    result = await db.run_sync(lambda sync_db: activate_embedding_request(
        sync_db, binding_id, body=body, actor=actor,
    ))
    await db.commit()
    if result["rebuild"] is not None:
        _try_dispatch_embedding_rebuild(uuid.UUID(str(result["rebuild"]["id"])))
    return result


@router.get("/embedding-rebuilds/{rebuild_id}")
async def get_embedding_rebuild(
    rebuild_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    return await db.run_sync(lambda sync_db: rebuild_status(sync_db, rebuild_id))


@router.post("/embedding-rebuilds/{rebuild_id}/cancel")
async def cancel_embedding_rebuild_route(
    rebuild_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    rebuild = await db.run_sync(
        lambda sync_db: cancel_embedding_rebuild(
            sync_db,
            rebuild_id,
            actor=actor,
        )
    )
    _try_dispatch_embedding_rebuild(rebuild.id)
    return serialize_rebuild(rebuild)


@router.post("/embedding-rebuilds/{rebuild_id}/retry-failures", status_code=202)
async def retry_embedding_rebuild_route(
    rebuild_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    rebuild = await db.run_sync(
        lambda sync_db: retry_embedding_rebuild(
            sync_db,
            rebuild_id,
            actor=actor,
        )
    )
    _try_dispatch_embedding_rebuild(rebuild.id)
    return serialize_rebuild(rebuild)


@router.delete("/embedding-versions/{binding_id}/vectors")
async def delete_embedding_version_vectors(
    binding_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    deleted = await db.run_sync(
        lambda sync_db: cleanup_binding_vectors(
            sync_db,
            binding_id,
            actor=actor,
        )
    )
    return {"binding_id": binding_id, "deleted_vectors": deleted}


@router.get("/model-providers", response_model=list[ModelProviderResponse])
async def get_model_providers(
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    return await list_model_providers(db)


@router.get("/model-provider-presets", response_model=list[ModelProviderPresetDto])
async def get_model_provider_presets(actor: Identity = Depends(require_admin)):
    return list_provider_presets()


@router.get(
    "/model-providers/{provider_id}/models",
    response_model=ModelDiscoveryDto,
)
async def get_model_provider_models(
    request: Request,
    provider_id: uuid.UUID,
    gateway=Depends(get_model_http_gateway),
    diagnostic_limiter: DiagnosticLimiter | None = Depends(get_diagnostic_limiter),
    discovery_service: ModelDiscoveryService = Depends(get_model_discovery_service),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    return await discovery_service.discover_models(
        db,
        provider_id=provider_id,
        actor=actor,
        gateway=gateway,
        diagnostic_limiter=diagnostic_limiter,
        client_ip=trusted_client_ip(request),
    )


@router.post(
    "/playground/embedding-similarity",
    response_model=EmbeddingSimilarityDto,
)
async def post_embedding_similarity(
    request: Request,
    body: EmbeddingSimilarityRequest = Depends(parse_embedding_similarity),
    gateway=Depends(get_model_http_gateway),
    diagnostic_limiter: DiagnosticLimiter | None = Depends(get_diagnostic_limiter),
    playground_service: EmbeddingPlaygroundService = Depends(get_embedding_playground_service),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    return await playground_service.evaluate_similarity(
        db,
        body=body,
        actor=actor,
        gateway=gateway,
        diagnostic_limiter=diagnostic_limiter,
        client_ip=trusted_client_ip(request),
    )


def _llm_playground_error(request: Request, exc: BusinessError) -> JSONResponse:
    """Only local classifications, never validator input or provider bodies."""

    retryable = exc.details.get("retryable") if isinstance(exc.details, dict) else None
    if not isinstance(retryable, bool):
        retryable = exc.code in {
            ErrorCode.RATE_LIMITED, ErrorCode.UPSTREAM_ERROR, ErrorCode.UPSTREAM_TIMEOUT,
            ErrorCode.CONFIG_UNAVAILABLE, ErrorCode.DIAGNOSTIC_DEPENDENCY_UNAVAILABLE,
            ErrorCode.CALL_TELEMETRY_UNAVAILABLE,
        }
    retry_after_ms = exc.details.get("retry_after_ms") if isinstance(exc.details, dict) else None
    if isinstance(retry_after_ms, bool) or not isinstance(retry_after_ms, int) or retry_after_ms < 0:
        retry_after_ms = None
    return JSONResponse(
        status_code=422 if exc.code is ErrorCode.VALIDATION_ERROR else http_status_for(exc.code),
        content={"error": {
            "code": exc.code.value,
            "message": exc.message,
            "retryable": retryable,
            "retry_after_ms": retry_after_ms,
            "request_id": getattr(request.state, "request_id", None) or str(uuid.uuid4()),
        }},
    )


@router.post(
    "/playground/llm-test",
    response_model=LlmPlaygroundResult,
    openapi_extra={"requestBody": {
        "required": True,
        "content": {"application/json": {"schema": LlmPlaygroundRequest.model_json_schema()}},
    }},
)
async def post_llm_playground(
    request: Request,
    gateway=Depends(get_model_http_gateway),
    diagnostic_limiter: DiagnosticLimiter = Depends(get_diagnostic_limiter),
    playground_service: LlmPlaygroundService = Depends(get_llm_playground_service),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    # Authenticate first, then cap the actual stream (not just Content-Length).
    # Parsing here keeps both malformed JSON and unknown field names out of
    # FastAPI's default validation-error bodies.
    raw_body = bytearray()
    try:
        async for chunk in request.stream():
            if len(raw_body) + len(chunk) > 64 * 1024:
                raise ValueError("request body exceeds the playground limit")
            raw_body.extend(chunk)
        body = LlmPlaygroundRequest.model_validate_json(raw_body)
    except (ValueError, UnicodeError):
        return _llm_playground_error(
            request, BusinessError(ErrorCode.VALIDATION_ERROR, "Invalid LLM playground request"),
        )
    try:
        return await playground_service.evaluate_split(
            db, body=body, actor=actor, gateway=gateway,
            diagnostic_limiter=diagnostic_limiter, client_ip=trusted_client_ip(request),
        )
    except BusinessError as exc:
        return _llm_playground_error(request, exc)


@router.post(
    "/model-providers",
    response_model=ModelProviderResponse,
    status_code=status.HTTP_201_CREATED,
)
async def post_model_provider(
    body: ModelProviderCreate = Depends(parse_model_provider_create),
    gateway=Depends(get_model_http_gateway),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    return await create_model_provider(db, body=body, actor=actor, gateway=gateway)


@router.patch(
    "/model-providers/{provider_id}",
    response_model=ModelProviderResponse,
)
async def patch_model_provider(
    request: Request,
    provider_id: uuid.UUID,
    body: ModelProviderUpdate = Depends(parse_model_provider_update),
    gateway=Depends(get_model_http_gateway),
    diagnostic_limiter: DiagnosticLimiter | None = Depends(get_diagnostic_limiter),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    result = await update_model_provider(
        db,
        provider_id=provider_id,
        body=body,
        actor=actor,
        gateway=gateway,
        diagnostic_limiter=diagnostic_limiter,
        client_ip=trusted_client_ip(request),
    )
    if result.connection_test is not None and result.connection_test.status == "failed":
        return error_response(
            request,
            ErrorCode.BINDING_FAILED,
            "Model provider connection test failed; changes were not applied",
            details={"status": "failed"},
        )
    return result.provider


@router.post(
    "/model-providers/{provider_id}/test",
    response_model=ModelProviderTestResponse,
)
async def post_model_provider_test(
    request: Request,
    provider_id: uuid.UUID,
    body: ModelProviderVersionRequest,
    gateway=Depends(get_model_http_gateway),
    diagnostic_limiter: DiagnosticLimiter | None = Depends(get_diagnostic_limiter),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    result = await test_model_provider(
        db,
        provider_id=provider_id,
        expected_version=body.version,
        actor=actor,
        gateway=gateway,
        diagnostic_limiter=diagnostic_limiter,
        client_ip=trusted_client_ip(request),
    )
    if result.status == "failed":
        return error_response(
            request,
            ErrorCode.BINDING_FAILED,
            "Model provider connection test failed",
            details={"status": "failed"},
        )
    return result


@router.post(
    "/model-providers/{provider_id}/disable",
    response_model=ModelProviderResponse,
)
async def post_model_provider_disable(
    provider_id: uuid.UUID,
    body: ModelProviderVersionRequest,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    return await disable_model_provider(
        db,
        provider_id=provider_id,
        expected_version=body.version,
        actor=actor,
    )


@router.delete(
    "/model-providers/{provider_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
async def delete_model_provider_route(
    provider_id: uuid.UUID,
    version: int = Query(ge=1),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    await delete_model_provider(
        db,
        provider_id=provider_id,
        expected_version=version,
        actor=actor,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/review-policy", response_model=ReviewPolicyResponse)
async def get_review_policy(
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    return await get_or_create_review_policy(db, actor=actor)


@router.put("/review-policy", response_model=ReviewPolicyResponse)
async def put_review_policy(
    body: ReviewPolicyUpdate,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    return await update_review_policy(db, body=body, actor=actor)


@router.post(
    "/review-policy/restore-defaults",
    response_model=ReviewPolicyResponse,
)
async def restore_review_policy_defaults(
    body: ReviewPolicyRestore,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    return await restore_default_review_policy(
        db,
        expected_version=body.version,
        actor=actor,
    )
