"""模型传输层重试判定与退避策略：统一 4xx 快速失败、瞬时流中断识别及带抖动指数退避。"""

from __future__ import annotations

import json
import random
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime

import httpx

from app.utils.errors import ErrorCode

TRANSIENT_GATEWAY_STATUSES = frozenset({429, 502, 503})
GATEWAY_RETRY_AFTER_LIMIT = 30.0
TRANSIENT_STREAM_ERROR_CODES = frozenset({"incomplete_sse_stream", "sse_stream_error"})
# 换一份试卷也同样失败的上游状态：限流、网关不可用、认证与余额故障。
UPSTREAM_UNAVAILABLE_STATUSES = TRANSIENT_GATEWAY_STATUSES | {401, 402, 403}
# 因上述状态失败的导入任务使用的错误码；批量导入遇到它暂停整批。
MODEL_UPSTREAM_UNAVAILABLE = ErrorCode.MODEL_UPSTREAM_UNAVAILABLE.value


def is_non_retryable_http_status(status: int) -> bool:
    """认证、余额、权限、参数等确定性 4xx 应快速失败，不浪费重试预算。"""
    return 400 <= status < 500 and status not in {408, 429}


def is_retryable_http_status(status: int) -> bool:
    """限流、网关超时与 5xx 属于瞬时可重试状态码。"""
    return status in {408, 429} or 500 <= status < 600


def is_transient_stream_error(exc: BaseException) -> bool:
    """识别上游 SSE 流中途中断、流内错误帧或非完整 JSON 响应。"""
    if isinstance(exc, json.JSONDecodeError):
        return True
    return (
        isinstance(exc, ValueError)
        and len(exc.args) == 1
        and exc.args[0] in TRANSIENT_STREAM_ERROR_CODES
    )


def is_retryable_transport_error(exc: BaseException) -> bool:
    """判定一次模型调用异常是否属于可退避重试的瞬时传输/流错误。"""
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return type(status) is int and is_retryable_http_status(status)
    if isinstance(exc, (TimeoutError, httpx.TimeoutException, httpx.TransportError, ConnectionError)):
        return True
    return is_transient_stream_error(exc)


def is_fallback_eligible_error(exc: BaseException) -> bool:
    """判定主模型失败后是否允许切换到已审批的 ModelBindingFallback。

    仅对服务商/传输层故障（含超时、5xx/429、流中断以及 401/402/403 账号/额度故障）
    放行降级；对客户端参数错误（400/404/413/422）、取消异常或业务校验失败绝不降级。
    """
    if not isinstance(exc, Exception):
        return False
    if is_retryable_transport_error(exc):
        return True
    if isinstance(exc, httpx.HTTPStatusError):
        status = exc.response.status_code
        return type(status) is int and status in {401, 402, 403}
    return False


def _parse_retry_after_header(value: str | None) -> float | None:
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            target = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
        if target.tzinfo is None:
            target = target.replace(tzinfo=timezone.utc)
        seconds = (target - datetime.now(timezone.utc)).total_seconds()
    return seconds if seconds > 0 else None


def extract_retry_after_seconds(exc: BaseException) -> float | None:
    """提取异常携带或响应头里的 Retry-After 秒数。"""
    direct = getattr(exc, "retry_after_seconds", None)
    if isinstance(direct, (int, float)) and not isinstance(direct, bool) and direct > 0:
        return float(direct)
    if isinstance(exc, httpx.HTTPStatusError):
        return _parse_retry_after_header(exc.response.headers.get("retry-after"))
    return None


def compute_backoff_seconds(
    exc: BaseException,
    retry_index: int,
    *,
    base_seconds: float = 2.0,
    max_seconds: float = 15.0,
    max_retry_after: float = 30.0,
    jitter_ratio: float = 0.25,
    rng=random.uniform,
) -> float:
    """计算下一次重试前的等待秒数：优先遵守 Retry-After，否则指数退避加抖动。"""
    retry_after = extract_retry_after_seconds(exc)
    if retry_after is not None:
        capped = min(max(0.5, retry_after), max_retry_after)
        jitter = rng(0.0, min(1.0, capped * 0.1)) if jitter_ratio > 0 else 0.0
        return round(capped + jitter, 3)
    status = exc.response.status_code if isinstance(exc, httpx.HTTPStatusError) else None
    effective_base = base_seconds * 1.5 if status in {429, 503} else base_seconds
    raw = min(effective_base * (2 ** max(0, retry_index)), max_seconds)
    jitter = rng(0.0, raw * jitter_ratio) if jitter_ratio > 0 else 0.0
    return round(min(raw + jitter, max_retry_after), 3)
