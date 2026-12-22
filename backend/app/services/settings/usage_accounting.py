"""在真实出站请求边界记录调用事实，只保留标识、状态、耗时与数值用量。"""

import asyncio
import logging
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from functools import wraps

import httpx
from sqlalchemy import null

from app.clients.retry_policy import TRANSIENT_GATEWAY_STATUSES
from app.models.model_call_attempt import ModelCallAttempt
from app.utils.tracing import get_trace_id, normalize_trace_id

logger = logging.getLogger(__name__)
_business_task = ContextVar[uuid.UUID | None]("model_call_business_task", default=None)
_pending = ContextVar[list[ModelCallAttempt]]("model_call_records")
_MAX_BIGINT = 2**63 - 1


@contextmanager
def model_task(task_id: uuid.UUID):
    """task_id 指向业务任务；Celery 投递 ID 不能替代它。"""
    token = _business_task.set(task_id)
    try:
        yield
    finally:
        _business_task.reset(token)


class BeforeModelSendTimeout(TimeoutError):
    """本次传输尚未开始：预算用在配置、目标校验或并发准入。"""


@dataclass(frozen=True)
class ModelCallContext:
    purpose: str
    role: str | None = None
    provider_id: uuid.UUID | None = None
    binding_id: uuid.UUID | None = None
    revision_id: uuid.UUID | None = None
    allow_fallback: bool = True
    task_id: uuid.UUID | None = field(default_factory=_business_task.get)
    logical_call_id: uuid.UUID = field(default_factory=uuid.uuid4)
    trace_id: str | None = field(default_factory=get_trace_id)
    # 对不可幂等的计费识别，已发出但回执不确定时不能用备用请求代替对账。
    require_confirmed_failure: bool = False
    max_output_tokens_cap: int | None = None

    def fallback_safe(self, error):
        if not self.require_confirmed_failure:
            return True
        if isinstance(error, httpx.HTTPStatusError):
            return error.response.status_code in {401, 402, 403} or error.response.status_code in TRANSIENT_GATEWAY_STATUSES
        return isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout))


@dataclass(frozen=True)
class UsageCounts:
    input: int | None = None
    output: int | None = None
    total: int | None = None


def _count(value):
    return value if type(value) is int and 0 <= value <= _MAX_BIGINT else None


def _with_reported_parts(base: int | None, usage: dict, *keys: str) -> int | None:
    if base is None:
        return None
    for key in keys:
        part = _count(usage.get(key, 0))
        if part is None:
            return None
        base += part
    return _count(base)


def parse_usage(payload: object, api_style: str) -> UsageCounts:
    if not isinstance(payload, dict):
        return UsageCounts()
    usage = payload.get("usage") or payload.get("usageMetadata")
    if not isinstance(usage, dict):
        return UsageCounts()
    if api_style == "google_generative_ai":
        keys = ("promptTokenCount", "candidatesTokenCount", "totalTokenCount")
    elif api_style in {"responses", "anthropic_messages"}:
        keys = ("input_tokens", "output_tokens", "total_tokens")
    else:
        keys = ("prompt_tokens", "completion_tokens", "total_tokens")
    input_tokens, output_tokens, total = (_count(usage.get(key)) for key in keys)
    # Anthropic 分列未缓存、写缓存、读缓存的输入。Gemini 将思考 Token 与候选输出分列。
    # 原厂其他协议的分项（例如 OpenAI cached_tokens）已计入总输入，不重复相加。
    if api_style == "anthropic_messages":
        input_tokens = _with_reported_parts(input_tokens, usage, "cache_read_input_tokens", "cache_creation_input_tokens")
    elif api_style == "google_generative_ai":
        output_tokens = _with_reported_parts(output_tokens, usage, "thoughtsTokenCount")
    if total is None and input_tokens is not None and output_tokens is not None:
        total = _count(input_tokens + output_tokens)
    return UsageCounts(input_tokens, output_tokens, total)


def _attempt_phase(error, progress):
    """不改变数据库枚举；阶段信息只取本地固定值，不记录请求和异常文本。"""
    if isinstance(error, httpx.ConnectTimeout):
        return "connect_timeout"
    if isinstance(error, httpx.PoolTimeout):
        return "pool_timeout"
    if isinstance(error, httpx.WriteTimeout):
        return "write_timeout"
    if isinstance(error, (httpx.ReadTimeout, TimeoutError)):
        return {"request": "response_headers_timeout", "headers": "first_chunk_timeout",
                "stream": "stream_timeout"}.get(progress, "deadline")
    if isinstance(error, asyncio.CancelledError):
        return "cancelled"
    return None


def _status_for_error(error):
    if isinstance(error, asyncio.CancelledError):
        return "cancelled"
    if isinstance(error, (TimeoutError, httpx.TimeoutException)):
        return "upstream_timeout"
    if isinstance(error, httpx.HTTPStatusError):
        return "upstream_http_5xx" if error.response.status_code >= 500 else "upstream_http_4xx"
    if isinstance(error, (httpx.TransportError, OSError)):
        return "upstream_network_error"
    if isinstance(error, ValueError):
        return "upstream_invalid_response"
    return "unknown"


def _persist(session_factory, rows):
    with session_factory() as db:
        db.add_all(rows)
        db.commit()


def mark_model_call_timeout():
    records = _pending.get()
    if records and records[-1].status == "cancelled":
        records[-1].status = "upstream_timeout"


def record_model_calls(method):
    """将本次逻辑调用的全部尝试一次写入，数据库耗时不会触发网关超时或降级。"""
    @wraps(method)
    async def wrapped(gateway, *args, **kwargs):
        rows = []
        token = _pending.set(rows)
        try:
            result = await method(gateway, *args, **kwargs)
            if getattr(result, "failure_reason", None) == "timeout":
                mark_model_call_timeout()
            return result
        except TimeoutError:
            mark_model_call_timeout()
            raise
        finally:
            _pending.reset(token)
            if rows and gateway._call_record_session_factory is not None:
                try:
                    await asyncio.to_thread(_persist, gateway._call_record_session_factory, rows)
                except Exception as exc:
                    logger.warning("Model call record unavailable (%s)", type(exc).__name__)
    return wrapped


@contextmanager
def observe_model_call(context, *, model, api_style, operation, fallback_reason=None):
    """每次传输独立记一行。重试共享逻辑 ID，观测故障不触发新的付费请求。"""
    started = time.monotonic()
    created_at = datetime.now(timezone.utc)
    counts = UsageCounts()
    status = "succeeded"

    def received(payload, *, valid=True):
        nonlocal counts, status
        counts = parse_usage(payload, api_style)
        if not valid:
            status = "upstream_invalid_response"

    received.progress = "request"
    try:
        yield received
    except BaseException as exc:
        status = _status_for_error(exc)
        phase = _attempt_phase(exc, received.progress)
        if phase:
            logger.warning(
                "model transfer task=%s logical_call=%s phase=%s elapsed_ms=%d",
                context.task_id, context.logical_call_id, phase,
                round((time.monotonic() - started) * 1000),
            )
        raise
    finally:
        try:
            if not isinstance(model, str) or not model.strip() or len(model) > 256 or not model.isprintable():
                raise ValueError("invalid model identifier")
            row = ModelCallAttempt(
                attempt_id=uuid.uuid4(), logical_call_id=context.logical_call_id, created_at=created_at,
                purpose=context.purpose, model=model, operation=operation, status=status,
                duration_ms=max(0, round((time.monotonic() - started) * 1000)),
                task_id=context.task_id, trace_id=normalize_trace_id(context.trace_id) or null(),
                provider_id=context.provider_id, binding_id=context.binding_id, revision_id=context.revision_id,
                input_tokens=counts.input, output_tokens=counts.output, token_usage=counts.total,
                usage_estimated=counts.total is None, fallback_reason=fallback_reason,
            )
            _pending.get().append(row)
        except Exception as exc:
            logger.warning("Model call record unavailable (%s)", type(exc).__name__)
