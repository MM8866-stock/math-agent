"""切题大模型调用、重试和调用指标组装。"""

import asyncio
import json
import logging
import os
import time
from hashlib import sha256
from typing import Any

import httpx

from app.config import settings
from app.pipeline.splitting.prompts import _SYSTEM_PROMPT
from app.pipeline.splitting.types import (
    LLM_FAST_FAIL_STATUS_CODES,
    LLM_MAX_ATTEMPTS,
    LLM_RETRY_DELAYS_SECONDS,
    LLM_RETRY_STATUS_CODES,
    PROMPT_VERSION,
    LlmCallMetrics,
    LlmSplitCallError,
)

logger = logging.getLogger(__name__)


def _strip_code_fence(content: str) -> str:
    """去掉模型输出外层代码块标记。

    参数:
    content: 模型返回的原始文本。

    返回:
    可继续按 JSON 解析的文本。
    """
    content = content.strip()
    if not content.startswith("```"):
        return content
    content = content.split("\n", 1)[-1]
    if content.endswith("```"):
        content = content[:-3]
    return content.strip()


def _extract_request_id(resp: httpx.Response, body: dict[str, Any]) -> str | None:
    """从响应头或响应体中提取服务商请求编号。

    参数:
    resp: 大模型接口响应。
    body: 已解析的响应体。

    返回:
    请求编号；服务商未返回时为 None。
    """
    return (
        resp.headers.get("x-request-id")
        or resp.headers.get("request-id")
        or resp.headers.get("x-openai-request-id")
        or body.get("id")
    )


def _extract_cached_tokens(usage: dict[str, Any]) -> int | None:
    """从用量信息中提取缓存命中的提示词消耗量。

    参数:
    usage: 大模型接口返回的 usage 字段。

    返回:
    缓存消耗量；不存在或类型不符时返回 None。
    """
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict):
        value = details.get("cached_tokens")
        return int(value) if isinstance(value, int) else None
    return None


def _response_error_message(resp: httpx.Response, body: dict[str, Any] | None) -> str:
    """整理大模型 HTTP 错误为可读文本。

    参数:
    resp: 大模型接口响应。
    body: 已解析的响应体；解析失败时为 None。

    返回:
    包含状态码和错误消息的文本。
    """
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error.get("code") or resp.text
            return f"{resp.status_code} {message}"
    return f"{resp.status_code} {resp.text[:1000]}"


def _exception_message(exc: Exception) -> str:
    """把异常转换成非空错误文本。

    参数:
    exc: 任意异常对象。

    返回:
    异常消息；消息为空时返回异常类名。
    """
    return str(exc).strip() or type(exc).__name__


def _transport_error_message(
    exc: httpx.TimeoutException | httpx.TransportError,
    *,
    model: str,
    api_url: str,
    timeout: float,
) -> str:
    """整理网络层异常文本并附带调用上下文。

    参数:
    exc: 超时或传输异常。
    model: 当前调用模型名。
    api_url: 当前大模型接口地址。
    timeout: 当前超时时间。

    返回:
    包含异常、超时、模型和接口地址的错误文本。
    """
    return f"{_exception_message(exc)} (timeout={timeout}s, model={model}, api_url={api_url})"


def _should_retry_llm_status(status_code: int) -> bool:
    """判断大模型 HTTP 状态码是否应该重试。

    参数:
    status_code: 大模型响应状态码。

    返回:
    True 表示可以按退避策略重试。
    """
    if status_code in LLM_FAST_FAIL_STATUS_CODES:
        return False
    return status_code in LLM_RETRY_STATUS_CODES


def _build_metrics(
    *,
    prompt: str,
    model: str,
    started_at: float,
    status_code: int | None,
    body: dict[str, Any] | None = None,
    request_id: str | None = None,
    error_message: str | None = None,
    usage_extra: dict[str, Any] | None = None,
) -> LlmCallMetrics:
    """根据响应信息构造大模型调用指标。

    参数:
    prompt: 本次调用提示词。
    model: 实际调用模型。
    started_at: 调用开始时的计时值。
    status_code: 响应状态码。
    body: 已解析响应体。
    request_id: 服务商请求编号。
    error_message: 失败时的错误消息。
    usage_extra: 需要附加到用量字段的业务上下文。

    返回:
    可落库审计的调用指标对象。
    """
    usage = body.get("usage") if isinstance(body, dict) else None
    usage_json = dict(usage) if isinstance(usage, dict) else None
    if usage_extra:
        usage_json = usage_json or {}
        usage_json.update(usage_extra)
    return LlmCallMetrics(
        model=model,
        prompt_version=PROMPT_VERSION,
        prompt_hash=sha256(prompt.encode("utf-8")).hexdigest(),
        prompt_chars=len(prompt),
        status_code=status_code,
        duration_ms=(time.perf_counter() - started_at) * 1000,
        provider_request_id=request_id,
        prompt_tokens=usage_json.get("prompt_tokens") if usage_json else None,
        completion_tokens=usage_json.get("completion_tokens") if usage_json else None,
        total_tokens=usage_json.get("total_tokens") if usage_json else None,
        cached_tokens=_extract_cached_tokens(usage_json) if usage_json else None,
        usage_json=usage_json,
        error_message=error_message,
    )


def _unpack_llm_call_result(
    result: Any,
    prompt: str,
    started_at: float,
) -> tuple[dict[str, Any], LlmCallMetrics]:
    """兼容测试桩和真实调用的返回结构。

    参数:
    result: 大模型调用返回值，可能是数据本身或数据加指标的二元组。
    prompt: 本次调用提示词。
    started_at: 调用开始时的计时值。

    返回:
    解析后的数据和调用指标。
    """
    if isinstance(result, tuple) and len(result) == 2:
        data, metrics = result
        if isinstance(metrics, LlmCallMetrics):
            return data, metrics
    return result, _build_metrics(
        prompt=prompt,
        model=settings.LLM_SPLIT_MODEL or settings.LLM_MODEL,
        started_at=started_at,
        status_code=None,
    )


async def _call_llm_split(
    prompt: str,
    *,
    model: str | None = None,
    system_prompt: str = _SYSTEM_PROMPT,
    usage_extra: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], LlmCallMetrics]:
    """调用切题大模型并解析 JSON 响应。

    参数:
    prompt: 用户提示词。
    model: 可选的覆盖模型名。
    system_prompt: 系统提示词。
    usage_extra: 要写入调用日志的业务上下文。

    返回:
    解析后的 JSON 对象和调用指标。

    异常:
    LlmSplitCallError: 请求、重试、响应解析或 JSON 解析失败。
    RuntimeError: 测试环境跳过 LLM 或未配置接口地址。
    """
    if os.environ.get("E2E_TEST"):
        raise RuntimeError("E2E_TEST skips LLM splitter")

    if not settings.LLM_API_URL:
        raise RuntimeError("LLM_API_URL not configured")

    resolved_model = model or settings.LLM_SPLIT_MODEL or settings.LLM_MODEL
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {settings.LLM_API_KEY}",
    }
    payload = {
        "model": resolved_model,
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": prompt},
        ],
        "temperature": settings.LLM_TEMPERATURE,
        "max_tokens": settings.LLM_MAX_TOKENS,
    }

    started_at = time.perf_counter()
    resp: httpx.Response | None = None
    body: dict[str, Any] | None = None
    request_id: str | None = None
    try:
        async with httpx.AsyncClient(timeout=settings.LLM_TIMEOUT) as client:
            attempt_errors: list[str] = []
            for attempt in range(1, LLM_MAX_ATTEMPTS + 1):
                if attempt > 1:
                    await asyncio.sleep(LLM_RETRY_DELAYS_SECONDS[min(attempt - 2, len(LLM_RETRY_DELAYS_SECONDS) - 1)])
                try:
                    resp = await client.post(settings.LLM_API_URL, headers=headers, json=payload)
                    status_code = resp.status_code
                    try:
                        body = resp.json()
                    except ValueError:
                        body = None
                    if resp.status_code >= 400:
                        error_message = _response_error_message(resp, body)
                        attempt_errors.append(f"attempt {attempt}: {error_message}")
                        if _should_retry_llm_status(resp.status_code) and attempt < LLM_MAX_ATTEMPTS:
                            continue
                        raise RuntimeError("; ".join(attempt_errors))
                    request_id = _extract_request_id(resp, body or {})
                    break
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    error_message = _transport_error_message(
                        exc,
                        model=resolved_model,
                        api_url=settings.LLM_API_URL,
                        timeout=settings.LLM_TIMEOUT,
                    )
                    attempt_errors.append(f"attempt {attempt}: {error_message}")
                    if attempt < LLM_MAX_ATTEMPTS:
                        continue
                    raise RuntimeError("; ".join(attempt_errors)) from exc
            if body is None:
                raise RuntimeError("; ".join(attempt_errors) or "LLM response body is empty")

        content = body["choices"][0]["message"]["content"]
        data = json.loads(_strip_code_fence(content))
        metrics = _build_metrics(
            prompt=prompt,
            model=resolved_model,
            started_at=started_at,
            status_code=status_code,
            body=body,
            request_id=request_id,
            usage_extra=usage_extra,
        )
        logger.info(
            "LLM split usage model=%s total_tokens=%s prompt_tokens=%s completion_tokens=%s cached_tokens=%s duration_ms=%.0f",
            metrics.model,
            metrics.total_tokens,
            metrics.prompt_tokens,
            metrics.completion_tokens,
            metrics.cached_tokens,
            metrics.duration_ms,
        )
        return data, metrics
    except Exception as exc:
        if resp is not None and body is None:
            try:
                body = resp.json()
            except ValueError:
                body = None
        metrics = _build_metrics(
            prompt=prompt,
            model=resolved_model,
            started_at=started_at,
            status_code=resp.status_code if resp is not None else None,
            body=body,
            request_id=_extract_request_id(resp, body) if resp is not None and body else request_id,
            error_message=_exception_message(exc),
            usage_extra=usage_extra,
        )
        raise LlmSplitCallError(exc, metrics) from exc

