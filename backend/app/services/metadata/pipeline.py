"""元数据分析管线：快照 → 首轮分析 → 本地校验 → 结构修复 → 定向复核 → 落库。

每次真实 HTTP 请求前先持久预约、请求后立即结算：确认未出站才 released，已出站按
consumed／unknown 保守记账；预约拿不到时 run 失败并记录明确 error_code。超时取绑定
超时与 deadline 剩余时间中的较小值，deadline 已过不再发新请求。用量记录失败会在 run
结果里暴露 `usage_recording_failed`，不吞掉。
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import func, select

from app.config import settings
from app.clients.split_constants import (
    METADATA_ANALYZE_PURPOSE,
    METADATA_REVIEW_PURPOSE,
)
from app.models import ModelBinding, ModelProvider, ModelProviderRevision, Question
from app.models.model_call_attempt import ModelCallAttempt
from app.models.question_metadata import (
    MetadataTaxonomyVersion,
    QuestionMetadataRun,
)
from app.services.imports.llm_question_split import (
    SplitModelCall,
    _decrypt_headers,
    _decrypt_text,
)
from app.services.imports.recognition import binding_images_ok
from app.services.metadata import budget, jobs, prompts
from app.services.metadata.application import _resolve_rubric, save_model_assessment
from app.services.metadata.catalog import load_catalog_seed
from app.services.metadata.import_config import validate_import_model_config
from app.services.metadata.schemas import validate_analysis_payload, validate_review_payload
from app.services.metadata.snapshot import (
    MetadataRunFailure,
    build_question_snapshot,
    figure_snapshot_entries,
    metadata_error,
)
from app.services.settings.model_providers import get_model_http_gateway
from app.services.settings.usage_accounting import ChatUsageContext
from app.utils.errors import BusinessError, ErrorCode
from app.utils.tracing import trace_context

logger = logging.getLogger(__name__)

DEFAULT_WORKER_ID = "metadata-worker"
USAGE_RECORDING_FAILED = "usage_recording_failed"
_KEY_FIGURE_ROLES = ("stem", "solution", None)
_PURPOSE_LABELS = {
    METADATA_ANALYZE_PURPOSE: "元数据分析",
    METADATA_REVIEW_PURPOSE: "元数据复核",
}


@dataclass(frozen=True)
class PipelineResult:
    status: str
    run_id: uuid.UUID
    generation: int | None = None
    error_code: str | None = None
    calls: int = 0
    usage_recording_failed: bool = False
    assessment_id: uuid.UUID | None = None
    stop_reason: str | None = None


@dataclass
class _RunState:
    run: QuestionMetadataRun
    generation: int
    deadline_at: datetime | None
    calls: int = 0
    usage_recording_failed: bool = False
    assessment_id: uuid.UUID | None = None
    extras: dict = field(default_factory=dict)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _requires_images(figures: list[dict]) -> bool:
    """题干／解析角色（含未知角色）的附图算关键附图，模型必须能看图。"""

    return any(entry.get("role") in _KEY_FIGURE_ROLES for entry in figures)


async def _freeze_binding(
    db, *, images_required: bool, purpose: str = METADATA_ANALYZE_PURPOSE
) -> dict:
    """冻结指定用途的绑定；没有生效绑定或图片能力不满足时明确失败，不回退。

    首轮分析与定向复核各自独立解析与冻结（计划 §4.2）：复核绑定未启用时按
    ``metadata_model_unavailable`` 明确失败，不回退到首轮绑定，也不改用未批准的模型。
    """

    label = _PURPOSE_LABELS.get(purpose)
    if label is None:
        raise metadata_error(
            ErrorCode.VALIDATION_ERROR, "模型用途不合法", purpose=purpose
        )
    binding = await db.scalar(
        select(ModelBinding).where(
            ModelBinding.purpose == purpose,
            ModelBinding.status == ModelBindingStatus_active(),
        )
    )
    if binding is None or not binding.is_enabled:
        raise MetadataRunFailure(
            "metadata_model_unavailable",
            f"尚未启用{label}用途的模型绑定",
            retryable=True,
        )
    provider = await db.get(ModelProvider, binding.provider_id)
    if provider is None or not provider.is_enabled:
        raise MetadataRunFailure(
            "metadata_model_unavailable", f"{label}绑定的服务商已停用", retryable=True
        )
    supports_images = await binding_images_ok(db, binding)
    if images_required and not supports_images:
        raise MetadataRunFailure(
            "metadata_model_lacks_images",
            "题目含关键附图，但绑定的模型不支持图片；请改用支持图片的模型",
            details={"binding_id": str(binding.id)},
        )
    from app.services.settings.process_policies import current_policy
    from app.services.settings.model_capabilities import current_capabilities, model_request_parameters
    policy = await current_policy(db, purpose)
    capabilities = await current_capabilities(db, binding)
    parameters = {**policy.parameters, "api_path": (binding.parameters or {}).get("api_path", "/chat/completions")}
    parameters = model_request_parameters(parameters, capabilities)
    return {
        "purpose": binding.purpose,
        "binding_id": str(binding.id),
        "config_version": binding.config_version,
        "model_name": binding.model_name,
        "provider_id": str(provider.id),
        "provider_version": provider.version,
        "supports_images": bool(supports_images),
        "request_parameters": parameters,
        "process_policy_version": policy.version,
        "model_capabilities": capabilities,
    }


async def freeze_run_models(db, payload):
    """记录创建时的两种用途；不可用也冻结为不可用，不在排队后换模型。"""
    result = {"model_config_schema": "metadata-model-config-v1", "catalog_context_limit_chars": int(settings.METADATA_CATALOG_CONTEXT_LIMIT_CHARS)}
    for key, purpose in (("model", METADATA_ANALYZE_PURPOSE), ("review_model", METADATA_REVIEW_PURPOSE)):
        try:
            result[key] = await _freeze_binding(db, purpose=purpose, images_required=False)
        except (BusinessError, MetadataRunFailure):
            result[key] = None
            result[key + "_error"] = "创建任务时该用途配置不可用，请配置后显式新建分析"
    return result


def recorded_run_model(run, key, *, images_required=False):
    config = run.config_snapshot or {}
    value = config.get(key)
    if not isinstance(value, dict) or not value.get("request_parameters"):
        raise MetadataRunFailure("metadata_model_unavailable", "任务缺少冻结的用途配置，请显式新建分析")
    if images_required and not value.get("supports_images"):
        raise MetadataRunFailure("metadata_model_lacks_images", "冻结模型不支持题目关键附图，请显式新建分析")
    return value


def ModelBindingStatus_active():
    """延迟导入避免与 settings 包形成循环依赖。"""

    from app.models.model_binding import ModelBindingStatus

    return ModelBindingStatus.active


async def _load_call(db, snapshot: dict) -> SplitModelCall:
    """按冻结快照读取凭证（不跟随后续切换），并把输出格式固定为 json_object。"""

    binding_id = uuid.UUID(str(snapshot["binding_id"]))
    binding = await db.get(ModelBinding, binding_id)
    if binding is None or binding.config_version != int(snapshot["config_version"]) or not binding.is_enabled:
        raise MetadataRunFailure(
            "metadata_model_unavailable",
            "冻结的模型配置已被替换或停用，请重新发起分析",
            retryable=True,
        )
    provider = await db.get(ModelProvider, binding.provider_id)
    if provider is None or not provider.is_enabled:
        raise MetadataRunFailure("metadata_model_unavailable", "冻结的服务商已停用", retryable=True)
    revision = await db.scalar(
        select(ModelProviderRevision).where(
            ModelProviderRevision.provider_id == provider.id,
            ModelProviderRevision.provider_version
            == int(snapshot.get("provider_version") or provider.version),
        )
    )
    if revision is None or revision.revoked_at is not None or not revision.api_key_ciphertext or not revision.api_base_url:
        raise MetadataRunFailure(
            "metadata_model_unavailable", "冻结的模型凭证不可用", retryable=True
        )
    # 兼容旧快照：缺少的字段从同版本绑定补齐，不把管理员配置静默改成默认值。
    parameters = {**(binding.parameters or {})}
    frozen_parameters = snapshot.get("request_parameters")
    if isinstance(frozen_parameters, dict):
        parameters.update(frozen_parameters)
    if snapshot.get("process_policy_version") is not None:
        if not isinstance(frozen_parameters, dict) or not {"temperature", "top_p", "max_input_chars", "max_output_tokens", "timeout_seconds", "max_attempts", "api_path"}.issubset(frozen_parameters):
            raise MetadataRunFailure("metadata_model_unavailable", "流程参数快照不完整，请显式新建分析")
        parameters = frozen_parameters
    from app.services.settings.model_capabilities import runtime_capabilities, model_request_parameters
    parameters = model_request_parameters(parameters, await runtime_capabilities(db, provider.id, binding.model_name))
    return SplitModelCall(
        binding_id=binding.id,
        config_version=binding.config_version,
        api_url=revision.api_base_url,
        api_key=_decrypt_text(revision.api_key_ciphertext),
        api_style=revision.api_style or "chat_completions",
        custom_headers=_decrypt_headers(revision.headers_ciphertext),
        model_name=binding.model_name,
        temperature=float(parameters.get("temperature", 0.0) or 0.0),
        top_p=float(parameters.get("top_p", 1.0) or 1.0),
        max_output_tokens=parameters["max_output_tokens"],
        timeout_seconds=float(parameters.get("timeout_seconds", 120) or 120),
        max_attempts=int(parameters.get("max_attempts", 1) or 1),
        max_input_chars=int(parameters.get("max_input_chars", 24000) or 24000),
        response_format="json_object",
        api_path=str(parameters.get("api_path", "/chat/completions")),
        provider_id=provider.id,
        revision_id=revision.id,
        context_window=parameters["context_window"],
        default_thinking_level=parameters.get("default_thinking_level"),
        thinking_level=(
            parameters.get("thinking_level")
            if parameters.get("thinking_level") not in (None, "", "inherit")
            else None
        ),
    )


async def _image_sources(db, artifact_ids: list[uuid.UUID]) -> dict[uuid.UUID, tuple[str, str]]:
    """artifact_id → (storage_key, mime_type)，只读已授权的本地资产。"""

    from app.models import File, ProcessingArtifact

    rows = (
        await db.execute(
            select(ProcessingArtifact.id, File.storage_key, File.mime_type)
            .join(File, File.id == ProcessingArtifact.file_id)
            .where(ProcessingArtifact.id.in_(artifact_ids))
        )
    ).all()
    return {artifact_id: (storage_key, mime_type) for artifact_id, storage_key, mime_type in rows}


def _authorized_path(storage_key: str) -> Path:
    root = settings.STORAGE_ROOT.resolve()
    path = (root / storage_key).resolve()
    try:
        path.relative_to(root)
    except ValueError as exc:  # pragma: no cover - 存储键由系统写入
        raise MetadataRunFailure("metadata_image_unavailable", "附图路径不受信任") from exc
    return path


async def _build_images(db, figures: list[dict]) -> list[tuple[str, str]]:
    """读取附图并转成 data URL；缺图或格式/大小不合法时明确失败，不静默丢图。"""

    artifact_ids = [uuid.UUID(entry["artifact_id"]) for entry in figures]
    sources = await _image_sources(db, artifact_ids) if artifact_ids else {}
    images: list[tuple[str, str]] = []
    for entry in figures:
        artifact_id = uuid.UUID(entry["artifact_id"])
        source = sources.get(artifact_id)
        if source is None:
            raise MetadataRunFailure(
                "metadata_image_unavailable",
                "附图资产不存在，无法出站",
                details={"artifact_id": str(artifact_id)},
            )
        storage_key, mime_type = source
        data_url = prompts.image_data_url(
            _authorized_path(storage_key),
            mime_type or "",
            max_bytes=int(settings.METADATA_IMAGE_MAX_BYTES),
        )
        images.append((mime_type, data_url))
    return images


async def _note_usage(db, *, run_id: uuid.UUID, logical_call_id: uuid.UUID) -> bool:
    """确认本次逻辑调用是否留下了用量记录；缺失时由调用方暴露到 run 结果。"""

    recorded = await db.scalar(
        select(func.count(ModelCallAttempt.attempt_id)).where(
            ModelCallAttempt.task_id == run_id,
            ModelCallAttempt.logical_call_id == logical_call_id,
        )
    )
    return bool(recorded)


def _assert_import_analysis_enabled(run) -> None:
    """导入自动分析遵守执行时安全开关；不改变既有手动任务的生命周期。"""
    if (run.config_snapshot or {}).get("import_origin") and not settings.METADATA_ANALYSIS_ENABLED:
        raise MetadataRunFailure(
            "metadata_config_disabled", "元数据分析功能已关闭，未发起新的模型调用"
        )


async def _call_once(
    db,
    state: _RunState,
    *,
    call: SplitModelCall,
    messages: list[dict[str, object]],
    kind: str,
    logical_call_id: uuid.UUID,
    gateway,
) -> dict:
    """一次出站：预约 → 请求 → 结算；每次请求恰好一条预约与一条用量记录。"""

    if kind not in budget.RESERVATION_KINDS:
        raise metadata_error(ErrorCode.VALIDATION_ERROR, "调用类型不合法", kind=kind)
    _assert_import_analysis_enabled(state.run)
    reservation = await budget.reserve_call(
        db, run=state.run, kind=kind, generation=state.generation
    )
    # 预约必须在出站前持久化，同时释放 run 行锁与全局事务级 advisory lock。
    await db.commit()
    if reservation is None:
        snapshot = await budget.budget_state(db, state.run.id)
        if snapshot.exhausted:
            raise MetadataRunFailure(
                "metadata_budget_exhausted",
                "本题分析调用预算已用尽",
                details={"used_calls": snapshot.used_calls, "max_calls": snapshot.max_calls},
            )
        raise MetadataRunFailure(
            "metadata_concurrency_unavailable", "全局元数据分析并发额度已满", retryable=True
        )
    moment = _now()
    remaining = None
    if state.deadline_at is not None:
        remaining = (state.deadline_at - moment).total_seconds()
        if remaining <= 0:
            await budget.settle_call(
                db, reservation, status="released", generation=state.generation
            )
            await db.commit()
            raise MetadataRunFailure("metadata_deadline_exceeded", "任务超过总执行时限")
    purpose = METADATA_REVIEW_PURPOSE if kind == "review" else METADATA_ANALYZE_PURPOSE
    usage = ChatUsageContext(
        purpose=purpose,
        provider_id=call.provider_id,
        binding_id=call.binding_id,
        revision_id=call.revision_id,
        task_id=state.run.id,
        logical_call_id=logical_call_id,
    )
    timeout_seconds = call.timeout_seconds
    if remaining is not None:
        timeout_seconds = min(timeout_seconds, remaining)
    state.calls += 1
    try:
        payload = await gateway.chat(
            api_url=call.api_url,
            api_key=call.api_key,
            model=call.model_name,
            messages=messages,
            temperature=call.temperature,
            top_p=call.top_p,
            max_output_tokens=call.max_output_tokens,
            response_format=call.response_format,
            api_path=call.api_path,
            timeout_seconds=timeout_seconds,
            api_style=call.api_style,
            custom_headers=call.custom_headers,
            usage=usage,
            **({"thinking_level": call.thinking_level} if getattr(call, "thinking_level", None) else {}),
        )
    except BaseException as exc:  # noqa: BLE001 - 结果不明一律保守记账
        settled = "unknown"
        if isinstance(exc, asyncio.TimeoutError) or isinstance(exc, TimeoutError):
            settled = "unknown"
        await budget.settle_call(
            db, reservation, status=settled, generation=state.generation
        )
        if not await _note_usage(db, run_id=state.run.id, logical_call_id=logical_call_id):
            state.usage_recording_failed = True
        await db.commit()
        if not isinstance(exc, Exception):
            raise  # worker 中止不能伪装为正常失败；已提交的预约仍保守计费。
        if isinstance(exc, MetadataRunFailure):
            raise
        raise MetadataRunFailure(
            "metadata_upstream_error",
            f"模型调用失败：{type(exc).__name__}",
            retryable=True,
        ) from exc
    await budget.settle_call(
        db, reservation, status="consumed", generation=state.generation
    )
    if not await _note_usage(db, run_id=state.run.id, logical_call_id=logical_call_id):
        state.usage_recording_failed = True
    await db.commit()
    if isinstance(payload, dict):
        return payload
    if isinstance(payload, str):
        return {"content": payload}
    raise MetadataRunFailure("metadata_output_invalid", "模型返回结构无法识别")


def _content_of(payload: dict) -> str:
    choices = payload.get("choices")
    if isinstance(choices, list) and choices:
        message = choices[0].get("message") if isinstance(choices[0], dict) else None
        if isinstance(message, dict) and isinstance(message.get("content"), str):
            return message["content"]
    content = payload.get("content")
    if isinstance(content, str):
        return content
    raise MetadataRunFailure("metadata_output_invalid", "模型响应缺少文本内容")


async def _call_with_transport_retries(
    db,
    state: _RunState,
    *,
    call: SplitModelCall,
    messages: list[dict[str, object]],
    kind: str,
    gateway,
) -> str:
    """同一逻辑调用的传输重试：复用 logical_call_id，受总预算与 deadline 约束。"""

    logical_call_id = uuid.uuid4()
    attempts = max(1, int(call.max_attempts))
    last_error: MetadataRunFailure | None = None
    for _ in range(attempts):
        try:
            payload = await _call_once(
                db,
                state,
                call=call,
                messages=messages,
                kind=kind,
                logical_call_id=logical_call_id,
                gateway=gateway,
            )
            return _content_of(payload)
        except MetadataRunFailure as exc:
            if exc.error_code in {
                "metadata_budget_exhausted",
                "metadata_config_disabled",
                "metadata_concurrency_unavailable",
                "metadata_deadline_exceeded",
                "metadata_model_unavailable",
                "metadata_model_lacks_images",
            }:
                raise
            last_error = exc
    assert last_error is not None
    raise last_error


async def run_metadata_pipeline(
    db,
    *,
    run_id: uuid.UUID,
    worker_id: str = DEFAULT_WORKER_ID,
    gateway=None,
    call_loader=None,
) -> PipelineResult:
    """按数据库 run 恢复 trace；上下文覆盖领取、出站与失败结算。"""

    run = await db.get(QuestionMetadataRun, run_id, populate_existing=True)
    if run is None:
        return PipelineResult(status="not_claimed", run_id=run_id)
    trace_id = await jobs.ensure_run_trace(db, run)
    with trace_context(trace_id, stage="metadata.execute"):
        try:
            return await _run_metadata_pipeline(
                db, run_id=run_id, worker_id=worker_id, gateway=gateway, call_loader=call_loader
            )
        except Exception as exc:
            # 异常消息可能含上游内容，只记内部 ID 与异常类型。
            logger.error(
                "metadata run execution failed",
                extra={"run_id": str(run_id), "error_type": type(exc).__name__},
            )
            raise


async def _run_metadata_pipeline(
    db,
    *,
    run_id: uuid.UUID,
    worker_id: str,
    gateway,
    call_loader,
) -> PipelineResult:
    claim = await jobs.claim_run(db, worker_id=worker_id, run_id=run_id)
    await db.commit()  # 首次 deadline、领取代次与 running 状态不能随网络失败回滚。
    if claim is None:
        return PipelineResult(status="not_claimed", run_id=run_id)
    run = await db.get(QuestionMetadataRun, run_id, populate_existing=True)
    if run is None:
        return PipelineResult(status="not_claimed", run_id=run_id)
    state = _RunState(run=run, generation=claim.generation, deadline_at=claim.deadline_at)
    gateway = gateway or get_model_http_gateway()
    call_loader = call_loader or _load_call

    async def finish(*, status: str, error_code=None, error_message=None, stop_reason=None):
        finished = await jobs.finish_run(
            db,
            run_id=run.id,
            generation=claim.generation,
            status=status,
            error_code=error_code,
            error_message=(
                USAGE_RECORDING_FAILED if state.usage_recording_failed and error_message is None
                else error_message
            ),
            stop_reason=stop_reason,
        )
        await db.commit()
        return finished

    try:
        await _execute_pipeline(db, state=state, call_loader=call_loader, gateway=gateway)
        finished = await finish(status="succeeded")
        return PipelineResult(
            status="succeeded" if finished else "superseded",
            run_id=run.id,
            generation=claim.generation,
            calls=state.calls,
            usage_recording_failed=state.usage_recording_failed,
            assessment_id=state.assessment_id,
            stop_reason=state.extras.get("stop_reason"),
        )
    except MetadataRunFailure as exc:
        finished = await finish(
            status="failed",
            error_code=exc.error_code,
            error_message=exc.message,
            stop_reason="pipeline_failed",
        )
        return PipelineResult(
            status="failed" if finished else "superseded",
            run_id=run.id,
            generation=claim.generation,
            error_code=exc.error_code,
            calls=state.calls,
            usage_recording_failed=state.usage_recording_failed,
        )
    except BusinessError as exc:  # 未预期业务错误：记为失败但不吞掉原因
        error_code = exc.code.value if hasattr(exc.code, "value") else str(exc.code)
        finished = await finish(
            status="failed",
            error_code=error_code,
            error_message=exc.message,
            stop_reason="pipeline_failed",
        )
        return PipelineResult(
            status="failed" if finished else "superseded",
            run_id=run.id,
            generation=claim.generation,
            error_code=error_code,
            calls=state.calls,
            usage_recording_failed=state.usage_recording_failed,
        )


async def _execute_pipeline(db, *, state: _RunState, call_loader, gateway) -> None:
    run = state.run
    _assert_import_analysis_enabled(run)
    question = await db.scalar(
        select(Question).where(Question.id == run.question_id)
        .with_for_update().execution_options(populate_existing=True)
    )
    if question is None:
        raise MetadataRunFailure("metadata_question_deleted", "题目已删除，任务终止")
    # 与创建／人工应用统一 question → run 的锁顺序；固定领取代次不读可变 ORM 值。
    await db.refresh(run, with_for_update=True)
    if run.generation != state.generation or run.status != "running":
        raise metadata_error(ErrorCode.METADATA_RESULT_STALE, "执行代次已过期或任务已终止")
    if "import_origin" in (run.config_snapshot or {}):
        validate_import_model_config(run.config_snapshot)

    snapshot = await build_question_snapshot(db, question, course_scope=run.course_scope)
    figures = await figure_snapshot_entries(db, question.id)
    frozen = recorded_run_model(run, "model", images_required=_requires_images(figures))
    call = await call_loader(db, frozen)

    seed = load_catalog_seed()
    version = await db.scalar(
        select(MetadataTaxonomyVersion).where(
            MetadataTaxonomyVersion.version_key == seed.version_key
        )
    )
    if version is None or version.status != "published":
        raise MetadataRunFailure(
            "metadata_catalog_unavailable",
            "目录尚未发布，无法分析",
            details={"version_key": seed.version_key},
        )
    if version.content_hash != seed.content_hash:
        raise MetadataRunFailure(
            "metadata_catalog_unavailable",
            "已发布目录与种子内容不一致，请先重新发布",
            details={"version_key": seed.version_key},
        )
    try:
        rubric_row, rubric_view, grade_mapping = await _resolve_rubric(
            db, question=question, parent_assessment=None
        )
    except BusinessError as exc:
        raise MetadataRunFailure(
            "metadata_rubric_unavailable", "没有可用的难度规则版本"
        ) from exc

    limit_chars = min(
        int((run.config_snapshot or {}).get("catalog_context_limit_chars") or (run.config_snapshot or {}).get("catalog", {}).get("limit_chars") or 64000), int(call.max_input_chars)
    )
    catalog = prompts.build_catalog_context(seed, limit_chars=limit_chars)
    run.config_snapshot = {
        **(run.config_snapshot or {}),
        "catalog": {
            "version_key": catalog.version_key,
            "content_hash": catalog.content_hash,
            "char_count": catalog.char_count,
            "limit_chars": limit_chars,
        },
        "rubric": {
            "version_key": rubric_row.version_key or rubric_row.version,
            "content_hash": rubric_row.content_hash,
            "calibration_status": rubric_row.calibration_status,
        },
        "prompt_version": prompts_version(),
        "model": frozen,
    }
    await db.flush()

    images = await _build_images(db, figures)
    await db.commit()  # 配置与输入准备使用短事务，预约另起一笔事务。
    dimension_keys = [dimension.key for dimension in rubric_view.dimensions]
    source_tag = _source_tag(snapshot.payload)
    system_prompt = prompts.analysis_system_prompt(dimension_keys=dimension_keys)
    first_user = prompts.analysis_user_prompt(
        snapshot=snapshot.payload,
        catalog_text=catalog.text,
        source_tag=source_tag,
        has_solution=bool(snapshot.payload.get("solution_text")),
    )
    messages: list[dict[str, object]] = [{"role": "system", "content": system_prompt}]
    if images:
        messages.extend(prompts.image_messages(text=first_user, images=images))
    else:
        messages.append({"role": "user", "content": first_user})

    raw = await _call_with_transport_retries(
        db, state, call=call, messages=messages, kind="analyze", gateway=gateway
    )
    try:
        validated = validate_analysis_payload(
            raw,
            catalog_categories=catalog.categories,
            dimension_keys=dimension_keys,
            figure_positions=[entry["position"] for entry in figures],
        )
    except MetadataRunFailure as first_error:
        if not first_error.repairable:
            raise
        repair_messages = [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": prompts.repair_user_prompt(
                    previous_output=raw,
                    error=f"{first_error.message} {first_error.details}",
                    catalog_text=catalog.text,
                    dimension_keys=dimension_keys,
                ),
            },
        ]
        repaired_raw = await _call_with_transport_retries(
            db, state, call=call, messages=repair_messages, kind="repair", gateway=gateway
        )
        validated = validate_analysis_payload(
            repaired_raw,
            catalog_categories=catalog.categories,
            dimension_keys=dimension_keys,
            figure_positions=[entry["position"] for entry in figures],
        )

    review_payload = None
    review_frozen = None
    if validated.needs_review:
        review_frozen = recorded_run_model(run, "review_model")
        review_call = await call_loader(db, review_frozen)
        run.config_snapshot = {**(run.config_snapshot or {}), "review_model": review_frozen}
        await db.flush()
        review_messages = [
            {"role": "system", "content": system_prompt},
            {
                "role": "user",
                "content": prompts.review_user_prompt(
                    snapshot=snapshot.payload,
                    catalog_text=catalog.text,
                    first_round=validated.payload,
                    issues=validated.issues,
                ),
            },
        ]
        review_raw = await _call_with_transport_retries(
            db, state, call=review_call, messages=review_messages, kind="review", gateway=gateway
        )
        review_payload, corrected = validate_review_payload(
            review_raw,
            catalog_categories=catalog.categories,
            dimension_keys=dimension_keys,
            figure_positions=[entry["position"] for entry in figures],
        )
        if corrected is not None:
            state.extras["first_round"] = validated.payload
            validated = corrected

    needs_review = validated.needs_review or (
        review_payload is not None and not review_payload.get("accepted", False)
    )
    saved = await save_model_assessment(
        db,
        run=run,
        generation=state.generation,
        knowledge_result={"entries": validated.knowledge_entries},
        difficulty_levels=validated.difficulty_levels,
        rubric=rubric_view,
        rubric_version_id=rubric_row.id,
        taxonomy_version_id=version.id,
        grade_mapping=grade_mapping,
        grade_mapping_version=(rubric_row.version_key if grade_mapping else None),
        evidence={
            "facts": validated.payload.get("facts"),
            "steps": validated.payload.get("steps"),
            "methods": validated.payload.get("methods"),
            "pitfalls": validated.payload.get("pitfalls"),
            "unmapped_concepts": validated.unmapped_concepts,
            "source_tag_check": validated.source_tag_check,
            "courses": {"course_scope": run.course_scope},
            "catalog": {
                "version_key": catalog.version_key,
                "content_hash": catalog.content_hash,
            },
            "figures": [
                {
                    "position": entry["position"],
                    "artifact_id": entry["artifact_id"],
                    "role": entry["role"],
                }
                for entry in figures
            ],
            "first_round": state.extras.get("first_round"),
        },
        issues=validated.issues,
        review_result=review_payload,
        model_snapshot={
            **frozen,
            "review_model": review_frozen,
            "prompt_version": prompts_version(),
            "catalog_version_key": catalog.version_key,
            "catalog_content_hash": catalog.content_hash,
            "rubric_version_key": rubric_row.version_key or rubric_row.version,
        },
        needs_review=needs_review,
    )
    state.assessment_id = saved.assessment.id


def prompts_version() -> str:
    from app.clients.split_constants import METADATA_PROMPT_VERSION

    return METADATA_PROMPT_VERSION


def _source_tag(payload: dict) -> str | None:
    """题目自带的来源标签只作待核验提示；没有标签时返回 None。"""

    for key in ("source_tag", "source", "source_label"):
        value = payload.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


async def execute_metadata_run(
    db,
    *,
    run_id: uuid.UUID,
    worker_id: str = DEFAULT_WORKER_ID,
    gateway=None,
    call_loader=None,
) -> PipelineResult:
    """任务入口的薄包装，便于 Celery 与测试共用。"""

    return await run_metadata_pipeline(
        db, run_id=run_id, worker_id=worker_id, gateway=gateway, call_loader=call_loader
    )
