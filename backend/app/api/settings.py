"""管理员系统设置接口。"""

import asyncio
import ipaddress
import json
import logging
from datetime import datetime
import uuid
from typing import Any, Literal, TypeVar

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request, status
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ValidationError
from sqlalchemy import create_engine, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Session

from app.schemas.process_policy import ProcessPolicyDto, ProcessPolicyPatch
from app.services.settings.process_policies import role_policy, list_policies, patch_policy, to_dto
from app.api.dependencies import Identity, require_admin
from app.auth.browser_security import require_csrf
from app.clients.embedding_constants import QUESTION_EMBEDDING_PURPOSE
from app.clients.split_constants import (
    CHAT_MODEL_ROLES,
    MODEL_SERVICE_ROLES,
)
from app.database import SyncSessionLocal, get_async_session, sync_engine
from app.models.model_binding import ModelBinding, ModelBindingStatus
from app.schemas.settings import (
    AiConcurrencyResponse,
    AiConcurrencyUpdateRequest,
    ModelBindingActivateRequest,
    ModelBindingFallbackResponse,
    ModelBindingFallbackUpsert,
    ModelBindingPurposeResponse,
    ModelBindingResponse,
    ModelBindingTestRequest,
    ModelProviderCreate,
    ModelProviderModelDiscoveryRequest,
    ModelProviderModelsResponse,
    ModelProviderProbeRequest,
    ModelProviderProbeResponse,
    ModelProviderResponse,
    ModelProviderTestRequest,
    ModelProviderTestResponse,
    ModelProviderUpdate,
    ModelProviderVersionRequest,
    QuestionEmbeddingDraftCreate,
    QuestionSplitDraftCreate,
    ReviewPolicyResponse,
    ReviewPolicyRestore,
    ReviewPolicyUpdate,
    ZjwCredentialsUpsert,
    ZjwImportConcurrencyResponse,
    ZjwImportConcurrencyUpdateRequest,
    ZjwLoginInputBatch,
    ZjwSolutionBackfillConfigPatch,
    ZjwSolutionBackfillRunOnceResponse,
    ZjwSolutionBackfillStatusResponse,
)
from app.services.settings.ai_concurrency import get_ai_concurrency, update_ai_concurrency
from app.services.settings.model_bindings import (
    activate_chat_binding,
    create_chat_binding_draft,
    create_question_embedding_draft,
    delete_model_binding_fallback,
    delete_unactivated_model_binding,
    get_model_binding_fallback,
    list_model_bindings,
    set_model_binding_enabled,
    test_model_binding,
    upsert_model_binding_fallback,
)
from app.services.settings.model_providers import (
    create_model_provider,
    delete_model_provider,
    disable_model_provider,
    enable_model_provider,
    discover_provider_models,
    get_model_http_gateway,
    list_model_providers,
    list_provider_models,
    probe_provider_draft,
    test_model_provider,
    update_model_provider,
)
from app.services.settings.model_usage import get_usage_summary, get_usage_task_detail, list_model_calls, list_usage_tasks
from app.services.settings.review_policy import (
    get_or_create_review_policy,
    restore_default_review_policy,
    update_review_policy,
)
from app.services.settings.embedding_rebuilds import (
    RebuildConfirmationRequired,
    cancel_embedding_rebuild,
    cleanup_binding_vectors,
    create_embedding_rebuild,
    rebuild_status,
    retry_embedding_rebuild,
    serialize_rebuild,
)
from app.services.imports.zjw_admission import (
    find_dispatchable_queued_zjw_jobs,
    find_waiting_zjw_batches,
    get_zjw_import_concurrency_status,
    update_zjw_import_max_concurrency,
)
from app.services.zjw import source_gate
from app.services.zjw.solution_backfill import (
    get_backfill_status,
    reset_backfill_circuit,
    run_backfill_tick,
    update_backfill_config,
)
from app.services.zjw.cookie_session import (
    ZjwSessionResponse,
    cancel_interactive_login,
    check_cookie_session,
    clear_zjw_credentials,
    get_cookie_session,
    renew_cookie_session,
    send_interactive_login_inputs,
    start_interactive_login,
    upsert_zjw_credentials,
    wait_interactive_login_frame,
)
from app.services.zjw.question_cookie import configured_cookie_owner
from app.tasks.batch_tasks import try_advance_batch
from app.tasks.embedding_rebuild_tasks import dispatch_embedding_rebuild
from app.tasks.parse_tasks import try_dispatch_import_job
from app.utils.errors import BusinessError, ErrorCode, error_response
from app.utils.tracing import normalize_trace_id, trace_context

router = APIRouter(prefix="/settings", tags=["settings"])
SettingsBody = TypeVar("SettingsBody", bound=BaseModel)
logger = logging.getLogger(__name__)


_ZJW_CREDENTIALS_MAX_BODY_BYTES = 8 * 1024
_ZJW_LOGIN_INPUT_MAX_BODY_BYTES = 16 * 1024


def _require_local_zjw_owner_read(
    request: Request,
    actor: Identity = Depends(require_admin),
) -> Identity:
    """只读端点校验：仅限本机回环及组卷网归属管理员访问。"""
    try:
        if request.client is None or not ipaddress.ip_address(request.client.host).is_loopback:
            raise ValueError
    except ValueError:
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "Local access required") from None

    owner = configured_cookie_owner()
    if owner is None or actor.user_id != owner:
        raise BusinessError(ErrorCode.PERMISSION_DENIED, "当前管理员不是该登录态的归属用户。")
    return actor


def _require_local_zjw_owner(
    request: Request,
    actor: Identity = Depends(_require_local_zjw_owner_read),
) -> Identity:
    """严格限制组卷网交互登录、画布输入与本机凭据写入只能由本机归属管理员发起。"""
    if not request.headers.getlist("authorization") or request.headers.getlist("origin"):
        require_csrf(request)
    return actor


async def _read_json_body(
    request: Request,
    *,
    max_bytes: int,
    too_large_detail: str,
) -> Any:
    content_types = request.headers.getlist("content-type")
    if (
        len(content_types) != 1
        or content_types[0].split(";", 1)[0].strip().lower() != "application/json"
    ):
        raise HTTPException(status_code=415, detail="JSON required")

    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > max_bytes:
            raise HTTPException(status_code=413, detail=too_large_detail)
        body.extend(chunk)

    def _reject_duplicate_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
        result: dict[str, Any] = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("duplicate key")
            result[key] = value
        return result

    try:
        return json.loads(bytes(body).decode("utf-8"), object_pairs_hook=_reject_duplicate_keys)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise HTTPException(
            status_code=422,
            detail=[{"type": "json_invalid", "loc": ["body"], "msg": "Invalid JSON body"}],
        ) from None


async def _parse_zjw_credentials(
    request: Request,
    actor: Identity = Depends(_require_local_zjw_owner),
) -> tuple[Identity, ZjwCredentialsUpsert]:
    payload = await _read_json_body(
        request,
        max_bytes=_ZJW_CREDENTIALS_MAX_BODY_BYTES,
        too_large_detail="Credentials payload too large",
    )
    return actor, _validate_credentials_body(payload)


async def _parse_zjw_login_input(
    request: Request,
    actor: Identity = Depends(_require_local_zjw_owner),
) -> tuple[Identity, ZjwLoginInputBatch]:
    payload = await _read_json_body(
        request,
        max_bytes=_ZJW_LOGIN_INPUT_MAX_BODY_BYTES,
        too_large_detail="Login input payload too large",
    )
    return actor, _validate_login_input_body(payload)


@router.get("/zjw-session", response_model=ZjwSessionResponse)
def get_zjw_session(response: Response, actor: Identity = Depends(require_admin)):
    """查看当前管理员可见的本机组卷网登录态。"""
    response.headers["Cache-Control"] = "no-store"
    return get_cookie_session(actor.user_id)


@router.post("/zjw-session/check", response_model=ZjwSessionResponse)
async def check_zjw_session(response: Response, actor: Identity = Depends(require_admin)):
    """由归属管理员显式发起一次巡检。"""
    response.headers["Cache-Control"] = "no-store"
    return await check_cookie_session(actor.user_id, force=True)


@router.post("/zjw-session/renew", response_model=ZjwSessionResponse)
async def renew_zjw_session(response: Response, actor: Identity = Depends(require_admin)):
    """由归属管理员显式发起一次半自动续登。"""
    response.headers["Cache-Control"] = "no-store"
    return await renew_cookie_session(actor.user_id, force=True)


@router.post(
    "/zjw-session/login",
    response_model=ZjwSessionResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def start_zjw_login(
    response: Response,
    actor: Identity = Depends(_require_local_zjw_owner),
):
    """由本机归属管理员在后台异步打开组卷网受控登录推流进程。"""
    response.headers["Cache-Control"] = "no-store"
    return await start_interactive_login(actor.user_id)


@router.get("/zjw-session/login/frame")
async def get_zjw_login_frame(
    since: int = Query(default=0, ge=0),
    actor: Identity = Depends(_require_local_zjw_owner_read),
):
    """长轮询返回组卷网登录实时画面最新 JPEG 帧或 204 无变化。"""
    frame = await wait_interactive_login_frame(actor.user_id, since=since, timeout_seconds=2.5)
    headers = {
        "Cache-Control": "no-store",
        "X-Zjw-Frame-Seq": str(frame.seq),
        "X-Zjw-Viewport": f"{frame.width}x{frame.height}",
        "X-Zjw-Login-Active": "1" if frame.active else "0",
    }
    if frame.jpeg_bytes is None:
        return Response(status_code=status.HTTP_204_NO_CONTENT, headers=headers)
    return Response(
        content=frame.jpeg_bytes,
        status_code=status.HTTP_200_OK,
        media_type="image/jpeg",
        headers=headers,
    )


@router.post("/zjw-session/login/input")
async def post_zjw_login_input(
    parsed: tuple[Identity, ZjwLoginInputBatch] = Depends(_parse_zjw_login_input),
):
    """转发网页内嵌画布中的指针/按键/文本输入到受控浏览器。"""
    actor, body = parsed
    events = [event.model_dump(exclude_none=True) for event in body.events]
    accepted = await asyncio.to_thread(send_interactive_login_inputs, actor.user_id, events)
    return JSONResponse({"accepted": accepted}, headers={"Cache-Control": "no-store"})


@router.delete("/zjw-session/login", response_model=ZjwSessionResponse)
async def cancel_zjw_login_route(
    response: Response,
    actor: Identity = Depends(_require_local_zjw_owner),
):
    """由本机归属管理员主动中止并清理进行中的组卷网登录进程。"""
    response.headers["Cache-Control"] = "no-store"
    return await cancel_interactive_login(actor.user_id)


@router.put("/zjw-session/credentials", response_model=ZjwSessionResponse)
def put_zjw_credentials(
    response: Response,
    parsed: tuple[Identity, ZjwCredentialsUpsert] = Depends(_parse_zjw_credentials),
):
    """由本机归属管理员安全保存或更新 0600 本机组卷网账密。"""
    actor, body = parsed
    response.headers["Cache-Control"] = "no-store"
    return upsert_zjw_credentials(
        actor.user_id,
        username=body.username,
        password=body.password,
    )


@router.delete("/zjw-session/credentials", response_model=ZjwSessionResponse)
def delete_zjw_credentials_route(
    response: Response,
    actor: Identity = Depends(_require_local_zjw_owner),
):
    """由本机归属管理员安全清除已保存的组卷网本机账密。"""
    response.headers["Cache-Control"] = "no-store"
    return clear_zjw_credentials(actor.user_id)


def _try_dispatch_embedding_rebuild(rebuild_id: uuid.UUID) -> None:
    try:
        dispatch_embedding_rebuild.delay(str(rebuild_id))
    except Exception:
        logger.warning(
            "Embedding rebuild dispatch failed; periodic reconciliation will retry",
            extra={"rebuild_id": str(rebuild_id)},
            exc_info=True,
        )


_CREDENTIALS_ALLOWED_FIELDS = frozenset({"username", "password"})


def _sanitize_credentials_validation_error(error: dict[str, Any]) -> dict[str, Any]:
    raw_loc = error.get("loc") or ()
    first_loc = raw_loc[0] if raw_loc else None
    error_type = str(error.get("type") or "value_error")
    if first_loc in _CREDENTIALS_ALLOWED_FIELDS and len(raw_loc) == 1:
        loc: list[str] = ["body", str(first_loc)]
    else:
        # 未知字段、额外键名或嵌套位置不得在 422 详情中回显调用方键名。
        loc = ["body"]
        first_loc = None

    if error_type == "missing":
        msg = "Field required"
    elif error_type == "extra_forbidden":
        msg = "Extra inputs are not permitted"
    elif error_type == "model_type":
        msg = "Input should be a valid dictionary"
    elif error_type == "string_type":
        msg = "Input should be a valid string"
    elif first_loc is not None:
        msg = "Invalid credentials field"
    else:
        msg = "Invalid credentials payload"
    return {"type": error_type, "loc": loc, "msg": msg}


def _validate_credentials_body(payload: Any) -> ZjwCredentialsUpsert:
    try:
        return ZjwCredentialsUpsert.model_validate(payload)
    except ValidationError as exc:
        errors = [
            _sanitize_credentials_validation_error(error)
            for error in exc.errors()
        ]
        raise HTTPException(status_code=422, detail=errors) from exc


def _validate_login_input_body(payload: Any) -> ZjwLoginInputBatch:
    try:
        return ZjwLoginInputBatch.model_validate(payload)
    except ValidationError as exc:
        errors = [
            {
                "type": str(error.get("type") or "value_error"),
                "loc": ["body", "events"]
                if (error.get("loc") and error["loc"][0] == "events")
                else ["body"],
                "msg": "Invalid login input event",
            }
            for error in exc.errors()
        ]
        raise HTTPException(status_code=422, detail=errors) from exc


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
    """依赖项：把请求体按 ModelProviderCreate 严格校验，失败按 422 返回字段级错误。"""
    return _validate_sensitive_body(ModelProviderCreate, payload)


def parse_model_provider_update(payload: Any = Body(...)) -> ModelProviderUpdate:
    """依赖项：把请求体按 ModelProviderUpdate 严格校验。"""
    return _validate_sensitive_body(ModelProviderUpdate, payload)


def parse_model_provider_probe(payload: Any = Body(...)) -> ModelProviderProbeRequest:
    """依赖项：把请求体按 ModelProviderProbeRequest 严格校验。"""
    return _validate_sensitive_body(ModelProviderProbeRequest, payload)


def parse_model_provider_model_discovery(
    payload: Any = Body(...),
) -> ModelProviderModelDiscoveryRequest:
    """依赖项：把请求体按 ModelProviderModelDiscoveryRequest 严格校验。"""
    return _validate_sensitive_body(ModelProviderModelDiscoveryRequest, payload)



@router.get(
    "/model-bindings",
    response_model=list[ModelBindingPurposeResponse],
)
async def get_model_bindings(
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """返回各用途当前的模型绑定概览。"""
    return await list_model_bindings(db)


@router.post(
    "/model-bindings/{purpose}/drafts",
    response_model=ModelBindingResponse,
    status_code=status.HTTP_201_CREATED,
)
async def post_model_binding_draft(
    purpose: str,
    payload: Any = Body(...),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """为模型服务中心的指定角色创建草稿。"""
    if purpose not in MODEL_SERVICE_ROLES:
        raise BusinessError(
            ErrorCode.RESOURCE_NOT_FOUND,
            "Model binding purpose is not supported",
        )
    if purpose == QUESTION_EMBEDDING_PURPOSE:
        return await create_question_embedding_draft(
            db, body=_validate_sensitive_body(QuestionEmbeddingDraftCreate, payload), actor=actor,
        )
    return await create_chat_binding_draft(
        db,
        purpose=purpose,
        body=_validate_sensitive_body(QuestionSplitDraftCreate, payload),
        actor=actor,
    )


@router.delete(
    "/model-bindings/{binding_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
async def delete_model_binding_route(
    binding_id: uuid.UUID,
    version: int = Query(ge=1),
    expected_status: ModelBindingStatus | None = Query(default=None),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """删除尚未启用的绑定，需带 version 做并发校验，可选校验 expected_status 防并发启用误删。"""
    await delete_unactivated_model_binding(
        db,
        binding_id=binding_id,
        expected_version=version,
        expected_status=expected_status,
        actor=actor,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/model-bindings/{binding_id}/test",
    response_model=ModelBindingResponse,
)
async def post_model_binding_test(
    request: Request,
    binding_id: uuid.UUID,
    body: ModelBindingTestRequest,
    gateway=Depends(get_model_http_gateway),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """测试绑定连通性；失败时以错误响应返回失败原因，不改变绑定状态。"""
    result = await test_model_binding(
        db,
        binding_id=binding_id,
        expected_version=body.version,
        actor=actor,
        gateway=gateway,
    )
    if result.status == "failed":
        return error_response(
            request,
            ErrorCode.BINDING_FAILED,
            "Model binding test failed",
            details={
                "status": "failed",
                "config_version": result.config_version,
                "failure_reason": result.failure_reason,
            },
        )
    return result


@router.post("/model-bindings/{binding_id}/activate", status_code=202)
async def activate_model_binding(
    binding_id: uuid.UUID,
    body: ModelBindingActivateRequest,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """启用对话模型，或在操作者确认后重建题目向量。"""

    purpose = await db.scalar(
        select(ModelBinding.purpose).where(ModelBinding.id == binding_id)
    )
    if purpose not in MODEL_SERVICE_ROLES:
        raise BusinessError(ErrorCode.RESOURCE_NOT_FOUND, "Model binding not found")
    if purpose in CHAT_MODEL_ROLES:
        binding = await activate_chat_binding(
            db,
            binding_id=binding_id,
            expected_version=body.version,
            actor=actor,
        )
        return {"binding_id": binding.id, "activated": True, "rebuild": None}
    rebuild = await db.run_sync(
        lambda sync_db: create_embedding_rebuild(
            sync_db,
            binding_id,
            expected_version=body.version,
            actor=actor,
            confirm_rebuild=body.confirm_rebuild,
        )
    )
    if isinstance(rebuild, RebuildConfirmationRequired):
        return {
            "binding_id": binding_id,
            "activated": False,
            "rebuild": None,
            "confirmation_question_count": rebuild.question_count,
        }
    if rebuild is None:
        return {"binding_id": binding_id, "activated": True, "rebuild": None}
    with trace_context(normalize_trace_id(getattr(rebuild, "trace_id", None)) or rebuild.id.hex):
        _try_dispatch_embedding_rebuild(rebuild.id)
    return {
        "binding_id": binding_id,
        "activated": False,
        "rebuild": serialize_rebuild(rebuild),
    }

@router.post(
    "/model-bindings/{binding_id}/deactivate",
    response_model=ModelBindingResponse,
)
async def post_model_binding_deactivate(
    binding_id: uuid.UUID,
    body: ModelProviderVersionRequest,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """停用当前生效的模型配置：保留配置与向量，导入与相似检索会暂停。"""

    return await set_model_binding_enabled(
        db,
        binding_id=binding_id,
        expected_version=body.version,
        enabled=False,
        actor=actor,
    )


@router.post(
    "/model-bindings/{binding_id}/reactivate",
    response_model=ModelBindingResponse,
)
async def post_model_binding_reactivate(
    binding_id: uuid.UUID,
    body: ModelProviderVersionRequest,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """恢复被停用的生效模型配置。"""

    return await set_model_binding_enabled(
        db,
        binding_id=binding_id,
        expected_version=body.version,
        enabled=True,
        actor=actor,
    )


@router.get(
    "/model-bindings/{binding_id}/fallback",
    response_model=ModelBindingFallbackResponse | None,
)
async def get_model_binding_fallback_route(
    binding_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """读取对话绑定的备用降级模型；未配置返回 null。"""
    del actor
    return await get_model_binding_fallback(db, binding_id=binding_id)


@router.put(
    "/model-bindings/{binding_id}/fallback",
    response_model=ModelBindingFallbackResponse,
)
async def put_model_binding_fallback_route(
    binding_id: uuid.UUID,
    body: ModelBindingFallbackUpsert,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """设置或更新对话绑定的已审批备用降级模型。"""
    return await upsert_model_binding_fallback(
        db, binding_id=binding_id, body=body, actor=actor
    )


@router.delete(
    "/model-bindings/{binding_id}/fallback",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
)
async def delete_model_binding_fallback_route(
    binding_id: uuid.UUID,
    version: int = Query(ge=1),
    expected_approved_at: datetime | None = Query(default=None),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """清除对话绑定的备用降级模型配置。"""
    await delete_model_binding_fallback(db, binding_id=binding_id, version=version, expected_approved_at=expected_approved_at)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/embedding-rebuilds/{rebuild_id}")
async def get_embedding_rebuild(
    rebuild_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """返回向量重建任务的当前状态。"""
    return await db.run_sync(lambda sync_db: rebuild_status(sync_db, rebuild_id))


@router.post("/embedding-rebuilds/{rebuild_id}/cancel")
async def cancel_embedding_rebuild_route(
    rebuild_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """取消向量重建任务，并再投递一次调度以推进状态。"""
    rebuild = await db.run_sync(
        lambda sync_db: cancel_embedding_rebuild(
            sync_db,
            rebuild_id,
            actor=actor,
        )
    )
    with trace_context(normalize_trace_id(getattr(rebuild, "trace_id", None)) or rebuild.id.hex):
        _try_dispatch_embedding_rebuild(rebuild.id)
    return serialize_rebuild(rebuild)


@router.post("/embedding-rebuilds/{rebuild_id}/retry-failures", status_code=202)
async def retry_embedding_rebuild_route(
    rebuild_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """重试向量重建中失败的条目，并再投递一次调度。"""
    rebuild = await db.run_sync(
        lambda sync_db: retry_embedding_rebuild(
            sync_db,
            rebuild_id,
            actor=actor,
        )
    )
    with trace_context(normalize_trace_id(getattr(rebuild, "trace_id", None)) or rebuild.id.hex):
        _try_dispatch_embedding_rebuild(rebuild.id)
    return serialize_rebuild(rebuild)


@router.delete("/embedding-versions/{binding_id}/vectors")
async def delete_embedding_version_vectors(
    binding_id: uuid.UUID,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """清理该绑定对应的向量数据，返回删除条数。"""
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
    """返回已登记的模型提供方列表。"""
    return await list_model_providers(db)


@router.post(
    "/model-providers/probe",
    response_model=ModelProviderProbeResponse,
)
async def post_model_provider_probe(
    body: ModelProviderProbeRequest = Depends(parse_model_provider_probe),
    gateway=Depends(get_model_http_gateway),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """保存前试探测：不落库，直接验证地址、密钥、协议与模型是否可用。"""

    return await probe_provider_draft(db, body=body, gateway=gateway)


@router.post(
    "/model-providers/discover-models",
    response_model=ModelProviderModelsResponse,
)
async def post_model_provider_discover_models(
    body: ModelProviderModelDiscoveryRequest = Depends(
        parse_model_provider_model_discovery
    ),
    gateway=Depends(get_model_http_gateway),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """保存前拉取上游模型清单；已保存密钥始终留在后端。"""

    return await discover_provider_models(db, body=body, gateway=gateway)


@router.get(
    "/model-providers/{provider_id}/models",
    response_model=ModelProviderModelsResponse,
)
async def get_model_provider_models(
    provider_id: uuid.UUID,
    gateway=Depends(get_model_http_gateway),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """用已保存服务商的密钥拉取模型清单；密钥不出后端。"""

    return await list_provider_models(db, provider_id=provider_id, gateway=gateway)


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
    """创建模型提供方，并按需记录连接测试结果。"""
    return await create_model_provider(db, body=body, actor=actor, gateway=gateway)


def _connection_failure_details(result: ModelProviderTestResponse) -> dict[str, Any]:
    """连接测试失败详情：说明这次到底验证了哪种能力和哪个模型。

    provider 级测试的口径随绑定变化，只回 status 会让界面只能给出
    「操作失败」这类无从行动的提示。这里只暴露用途与模型名，不含任何密钥。
    """

    return {
        "status": result.status,
        "version": result.version,
        "tested_at": result.tested_at.isoformat(),
        "probe_kind": result.probe_kind,
        "purpose": result.purpose,
        "model_name": result.model_name,
        "failure_reason": result.failure_reason,
    }


@router.patch(
    "/model-providers/{provider_id}",
    response_model=ModelProviderResponse,
)
async def patch_model_provider(
    request: Request,
    provider_id: uuid.UUID,
    body: ModelProviderUpdate = Depends(parse_model_provider_update),
    gateway=Depends(get_model_http_gateway),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """更新模型提供方；若连接测试失败则不落改动并返回失败详情。"""
    result = await update_model_provider(
        db,
        provider_id=provider_id,
        body=body,
        actor=actor,
        gateway=gateway,
    )
    if result.connection_test is not None and result.connection_test.status == "failed":
        return error_response(
            request,
            ErrorCode.BINDING_FAILED,
            "Model provider connection test failed; changes were not applied",
            details=_connection_failure_details(result.connection_test),
        )
    return result.provider


@router.post(
    "/model-providers/{provider_id}/test",
    response_model=ModelProviderTestResponse,
)
async def post_model_provider_test(
    request: Request,
    provider_id: uuid.UUID,
    body: ModelProviderTestRequest,
    gateway=Depends(get_model_http_gateway),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """按 version 测试提供方连通性（可指定已配置的单个模型）；失败时返回失败详情。"""
    result = await test_model_provider(
        db,
        provider_id=provider_id,
        expected_version=body.version,
        model_name=body.model_name,
        actor=actor,
        gateway=gateway,
    )
    if result.status == "failed":
        return error_response(
            request,
            ErrorCode.BINDING_FAILED,
            "Model provider connection test failed",
            details=_connection_failure_details(result),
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
    """停用模型提供方，需带 version 做并发校验。"""
    return await disable_model_provider(
        db,
        provider_id=provider_id,
        expected_version=body.version,
        actor=actor,
    )


@router.post(
    "/model-providers/{provider_id}/enable",
    response_model=ModelProviderResponse,
)
async def post_model_provider_enable(
    provider_id: uuid.UUID,
    body: ModelProviderVersionRequest,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """重新启用模型提供方，需带 version 做并发校验；不自动改动任何用途绑定。"""
    return await enable_model_provider(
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
    """删除模型提供方，需带 version 做并发校验。"""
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
    """返回当前审核策略，不存在时创建默认值。"""
    return await get_or_create_review_policy(db, actor=actor)


@router.put("/review-policy", response_model=ReviewPolicyResponse)
async def put_review_policy(
    body: ReviewPolicyUpdate,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """按给定值更新审核策略并返回最新版本。"""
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
    """按 version 校验后把审核策略恢复为默认值。"""
    return await restore_default_review_policy(
        db,
        expected_version=body.version,
        actor=actor,
    )


@router.get("/process-policies", response_model=list[ProcessPolicyDto])
async def get_process_policies(db: AsyncSession = Depends(get_async_session), actor: Identity = Depends(require_admin)):
    return await list_policies(db)


@router.get("/process-policies/{purpose}", response_model=ProcessPolicyDto)
async def get_process_policy(purpose: str, db: AsyncSession = Depends(get_async_session), actor: Identity = Depends(require_admin)):
    return to_dto(await role_policy(db, purpose))


@router.patch("/process-policies/{purpose}", response_model=ProcessPolicyDto)
async def patch_process_policy(purpose: str, body: ProcessPolicyPatch, db: AsyncSession = Depends(get_async_session), actor: Identity = Depends(require_admin)):
    return await patch_policy(db, purpose, body, actor)


@router.get("/model-usage/summary")
async def get_model_usage_summary(
    window: Literal["today", "7d", "30d", "all"] = Query("7d"),
    include_tests: bool = Query(False),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """用量总览：汇总、趋势、按用途与按模型。"""

    return await get_usage_summary(db, window=window, include_tests=include_tests)


@router.get("/model-usage/tasks")
async def get_model_usage_tasks(
    window: Literal["today", "7d", "30d", "all"] = Query("7d"),
    include_tests: bool = Query(False),
    sort: Literal["recent", "tokens", "cost"] = Query("recent"),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """时间窗内有生产调用的全部导入任务，可排序与分页。"""

    return await list_usage_tasks(
        db,
        window=window,
        include_tests=include_tests,
        sort=sort,
        page=page,
        page_size=page_size,
    )


@router.get("/model-usage/tasks/{task_id}")
async def get_model_usage_task(
    task_id: uuid.UUID,
    include_tests: bool = Query(False),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """单个导入任务的用量汇总与逐次调用明细。"""

    return await get_usage_task_detail(
        db, task_id=task_id, include_tests=include_tests
    )

@router.get("/model-usage/calls")
async def get_model_usage_calls(
    window: Literal["today", "7d", "30d", "all"] = Query("all"),
    include_tests: bool = Query(False),
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """管理员查询逐次调用。查询不访问服务商。"""
    return await list_model_calls(db, window=window, include_tests=include_tests, page=page, page_size=page_size)


@router.get("/zjw-solution-backfill", response_model=ZjwSolutionBackfillStatusResponse)
async def get_zjw_solution_backfill(
    response: Response,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """查看组卷网自动慢补解析开关、单日配额、熔断状态与待补统计。"""
    response.headers["Cache-Control"] = "no-store"
    return await db.run_sync(get_backfill_status)


@router.put("/zjw-solution-backfill", response_model=ZjwSolutionBackfillStatusResponse)
async def put_zjw_solution_backfill(
    response: Response,
    body: ZjwSolutionBackfillConfigPatch,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """局部更新组卷网自动慢补解析配置（不连带改写无关字段或熔断状态）。"""
    response.headers["Cache-Control"] = "no-store"
    patch = body.model_dump(exclude_unset=True)

    def _apply(sync_db: Session):
        update_backfill_config(sync_db, patch)
        return get_backfill_status(sync_db)

    result = await db.run_sync(_apply)
    await db.commit()
    return result


@router.post("/zjw-solution-backfill/reset-circuit", response_model=ZjwSolutionBackfillStatusResponse)
async def post_zjw_solution_backfill_reset_circuit(
    response: Response,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """手动关闭组卷网慢补解析熔断器，恢复后续试探与调度。"""
    response.headers["Cache-Control"] = "no-store"

    def _reset(sync_db: Session):
        reset_backfill_circuit(sync_db)
        return get_backfill_status(sync_db)

    result = await db.run_sync(_reset)
    await db.commit()
    return result


@router.post("/zjw-solution-backfill/run-once", response_model=ZjwSolutionBackfillRunOnceResponse)
async def post_zjw_solution_backfill_run_once(
    response: Response,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """管理员显式试跑 1 题慢补解析（忽略开关与间隔，仍受日上限约束并触发风控/认证熔断）。"""
    response.headers["Cache-Control"] = "no-store"
    bind_url = await db.run_sync(lambda s: s.get_bind().engine.url)
    await db.commit()

    def _execute_once():
        if bind_url is not None and bind_url.database != sync_engine.url.database:
            ephemeral = create_engine(
                bind_url.set(drivername="postgresql+psycopg2"),
                hide_parameters=True,
            )
            try:
                with Session(bind=ephemeral, expire_on_commit=False) as sync_db:
                    outcome = run_backfill_tick(sync_db, force_once=True)
                    snapshot = get_backfill_status(sync_db)
                    return {"result": outcome, "status": snapshot}
            finally:
                ephemeral.dispose()
        with SyncSessionLocal() as sync_db:
            outcome = run_backfill_tick(sync_db, force_once=True)
            snapshot = get_backfill_status(sync_db)
            return {"result": outcome, "status": snapshot}

    return await asyncio.to_thread(_execute_once)


@router.get("/ai-concurrency", response_model=AiConcurrencyResponse)
async def get_ai_concurrency_settings(
    response: Response,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    response.headers["Cache-Control"] = "no-store"
    return await db.run_sync(get_ai_concurrency)


@router.put("/ai-concurrency", response_model=AiConcurrencyResponse)
async def put_ai_concurrency_settings(
    response: Response,
    body: AiConcurrencyUpdateRequest,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    response.headers["Cache-Control"] = "no-store"
    result = await db.run_sync(update_ai_concurrency, payload=body, actor=actor)
    await db.commit()
    return result


@router.get("/zjw-import-concurrency", response_model=ZjwImportConcurrencyResponse)
async def get_zjw_import_concurrency(
    response: Response,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """查看当前生效的组卷网整卷导入并发上限及实时运行、排队统计。"""
    response.headers["Cache-Control"] = "no-store"
    return await db.run_sync(get_zjw_import_concurrency_status)


@router.put("/zjw-import-concurrency", response_model=ZjwImportConcurrencyResponse)
async def put_zjw_import_concurrency(
    response: Response,
    body: ZjwImportConcurrencyUpdateRequest,
    db: AsyncSession = Depends(get_async_session),
    actor: Identity = Depends(require_admin),
):
    """更新组卷网整卷导入并发上限（1..4）并立即生效；调大时即时唤醒等待批次。"""
    response.headers["Cache-Control"] = "no-store"

    def _apply(sync_db: Session):
        previous, current = update_zjw_import_max_concurrency(
            sync_db, max_concurrency=body.max_concurrency, actor=actor
        )
        delta = max(0, current - previous)
        should_wake = delta > 0 and not source_gate.paused()
        waiting_batches = (
            find_waiting_zjw_batches(sync_db, limit=delta) if should_wake else []
        )
        remaining = max(0, delta - len(waiting_batches))
        queued_jobs = (
            find_dispatchable_queued_zjw_jobs(sync_db, limit=remaining)
            if should_wake and remaining > 0
            else []
        )
        status_payload = get_zjw_import_concurrency_status(sync_db)
        return status_payload, waiting_batches, queued_jobs

    status_payload, waiting_batches, queued_jobs = await db.run_sync(_apply)
    await db.commit()
    for batch_id, trace_id in waiting_batches:
        try_advance_batch(batch_id, trace_id=trace_id)
    for job_id, trace_id in queued_jobs:
        try_dispatch_import_job(job_id, trace_id=trace_id)
    return status_payload
