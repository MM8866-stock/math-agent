"""OpenAI-compatible chat-completion client with retry, metrics and JSON parsing.

This is the single place that talks to an LLM HTTP endpoint. It supports both
async (FastAPI / asyncio pipelines) and sync (Celery tasks) callers, and emits
LlmCallMetrics that map straight onto the llm_call_logs table.

Pick a model with a role:

    client = LlmClient(ANALYZER)                 # async, deepseek first pass
    completion = await client.complete_json(
        [{"role": "system", "content": SYSTEM},
         {"role": "user", "content": prompt}],
        stage="metadata_facts",
        prompt_version="meta-v2",
    )
    facts = completion.data
    session.add(LlmCallLog(file_id=fid, task_id=tid,
                           **completion.metrics.to_log_dict(stage="metadata_facts")))
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from hashlib import sha256
from typing import Any

import httpx

from app.llm.config import resolve_model_config, validate_model_config
from app.llm.models import (
    DEFAULT,
    LlmCallError,
    LlmCallMetrics,
    LlmCompletion,
    LlmNotConfiguredError,
    LlmResponseError,
    Message,
    ModelConfig,
)

logger = logging.getLogger(__name__)

# 临时性错误才重试；403 纳入重试是为了兼容本地代理刷新鉴权的短暂窗口。
RETRY_STATUS_CODES = {403, 408, 429, 500, 502, 503, 504}
RETRY_DELAYS_SECONDS = (4.0, 12.0)

# 同一角色/地址只校验一次，避免按题创建 client 时重复做配置检查。
_validated_configs: set[tuple[str, str]] = set()


def _validate_config_once(config: ModelConfig) -> None:
    """Validate config on first use per (role, url). Raises on invalid."""
    key = (config.role, config.api_url)
    if key in _validated_configs:
        return
    _validated_configs.add(key)
    validate_model_config(config)  # raises ValueError if invalid


# ============================================================================
# Pure helpers (shared by the async and sync clients)
# ============================================================================


def _prompt_repr(messages: list[Message]) -> str:
    """Stable string form of the messages, used for hashing and char counts."""
    # prompt_hash 要能跨进程复现，所以用固定 JSON 序列化而不是 Python repr。
    return json.dumps(messages, ensure_ascii=False)


def _build_payload(
    config: ModelConfig,
    messages: list[Message],
    response_format: dict[str, Any] | None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "model": config.model,
        "messages": messages,
        "temperature": config.temperature,
        "max_tokens": config.max_tokens,
    }
    if response_format is not None:
        payload["response_format"] = response_format
    return payload


def _build_headers(config: ModelConfig) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if config.api_key:
        headers["Authorization"] = f"Bearer {config.api_key}"
    return headers


def _safe_json(resp: httpx.Response) -> dict[str, Any] | None:
    # 供应商偶尔返回 HTML/纯文本错误页，解析失败时保留 None 让错误信息走兜底文本。
    try:
        body = resp.json()
    except (ValueError, json.JSONDecodeError):
        return None
    return body if isinstance(body, dict) else None


def _extract_request_id(headers: Any, body: dict[str, Any]) -> str | None:
    # 优先取响应头 request id，拿不到时用 OpenAI 风格 body.id，便于排查供应商日志。
    getter = getattr(headers, "get", None)
    if callable(getter):
        for key in ("x-request-id", "request-id", "x-openai-request-id"):
            value = getter(key)
            if value:
                return value
    return body.get("id")


def _response_error_message(
    status_code: int, body: dict[str, Any] | None, text: str
) -> str:
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error.get("code") or text
            return f"{status_code} {message}"
    return f"{status_code} {text[:1000]}"


def _extract_content(body: dict[str, Any]) -> str:
    """Pull the assistant message text. Raises on an unexpected shape."""
    return body["choices"][0]["message"]["content"]


def _extract_cached_tokens(usage: dict[str, Any]) -> int | None:
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict):
        value = details.get("cached_tokens")
        return int(value) if isinstance(value, int) else None
    return None


def _strip_code_fence(content: str) -> str:
    stripped = content.strip()
    if not stripped.startswith("```"):
        return stripped
    stripped = stripped.split("\n", 1)[-1]
    if stripped.endswith("```"):
        stripped = stripped[:-3]
    return stripped.strip()


def _parse_json(content: str) -> Any:
    """Parse model output as JSON, tolerating code fences and surrounding prose."""
    # 模型可能在 JSON 前后加解释文字，最后兜底抽取第一个 JSON 对象/数组。
    cleaned = _strip_code_fence(content)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"[\[{].*[\]}]", cleaned, re.S)
        if not match:
            raise
        return json.loads(match.group(0))


def _should_retry(status_code: int) -> bool:
    return status_code in RETRY_STATUS_CODES


def _retry_delay(attempt: int) -> float:
    # attempt is 1-based; the delay precedes attempts 2..N.
    return RETRY_DELAYS_SECONDS[min(attempt - 2, len(RETRY_DELAYS_SECONDS) - 1)]


def _build_metrics(
    config: ModelConfig,
    prompt_repr: str,
    started_at: float,
    status_code: int | None,
    body: dict[str, Any] | None,
    request_id: str | None,
    error_message: str | None,
    prompt_version: str | None,
) -> LlmCallMetrics:
    # 无论成功还是失败都构造 metrics，保证 llm_call_logs 能记录费用、耗时和错误。
    usage = body.get("usage") if isinstance(body, dict) else None
    usage_json = usage if isinstance(usage, dict) else None
    return LlmCallMetrics(
        role=config.role,
        model=config.model,
        prompt_version=prompt_version,
        prompt_hash=sha256(prompt_repr.encode("utf-8")).hexdigest(),
        prompt_chars=len(prompt_repr),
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


def _log_usage(metrics: LlmCallMetrics) -> None:
    logger.info(
        "LLM call role=%s model=%s status=%s total_tokens=%s prompt=%s completion=%s cached=%s duration_ms=%.0f",
        metrics.role,
        metrics.model,
        metrics.status_code,
        metrics.total_tokens,
        metrics.prompt_tokens,
        metrics.completion_tokens,
        metrics.cached_tokens,
        metrics.duration_ms,
    )


def _finalize_success(
    config: ModelConfig,
    prompt_repr: str,
    started_at: float,
    status_code: int | None,
    body: dict[str, Any] | None,
    request_id: str | None,
    prompt_version: str | None,
) -> LlmCompletion:
    """Build metrics + completion from a 2xx response (shared by both clients)."""
    if body is None:
        metrics = _build_metrics(
            config, prompt_repr, started_at, status_code, None, request_id,
            "LLM response body is empty", prompt_version,
        )
        raise LlmCallError("LLM response body is empty", metrics=metrics)
    metrics = _build_metrics(
        config, prompt_repr, started_at, status_code, body, request_id, None, prompt_version
    )
    try:
        content = _extract_content(body)
    except (KeyError, IndexError, TypeError) as exc:
        raise LlmResponseError(
            f"unexpected response shape: {exc}",
            content=json.dumps(body, ensure_ascii=False)[:500],
            metrics=metrics,
        ) from exc
    _log_usage(metrics)
    return LlmCompletion(content=content, metrics=metrics)


def _parse_completion_json(completion: LlmCompletion) -> LlmCompletion:
    try:
        completion.data = _parse_json(completion.content)
    except (ValueError, json.JSONDecodeError) as exc:
        raise LlmResponseError(
            f"response is not valid JSON: {exc}",
            content=completion.content,
            metrics=completion.metrics,
        ) from exc
    return completion


# ============================================================================
# Async client
# ============================================================================


class LlmClient:
    """Async OpenAI-compatible client bound to one model role."""

    def __init__(self, role: str = DEFAULT, *, config: ModelConfig | None = None):
        # role 让切题/分类/复核可以使用不同模型配置，同时共享同一个调用封装。
        self.config = config or resolve_model_config(role)
        _validate_config_once(self.config)

    async def complete(
        self,
        messages: list[Message],
        *,
        stage: str,
        prompt_version: str | None = None,
        page_no: int | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> LlmCompletion:
        config = self.config
        if not config.configured:
            # 未配置时抛专用错误，调用方可记录为“LLM 未启用”而不是普通网络失败。
            raise LlmNotConfiguredError(config.role)

        payload = _build_payload(config, messages, response_format)
        headers = _build_headers(config)
        prompt_repr = _prompt_repr(messages)
        started_at = time.perf_counter()

        status_code: int | None = None
        body: dict[str, Any] | None = None
        request_id: str | None = None
        attempt_errors: list[str] = []

        async with httpx.AsyncClient(timeout=config.timeout) as http:
            for attempt in range(1, config.max_attempts + 1):
                if attempt > 1:
                    # 重试间隔固定且较短，适合处理限流/代理刷新，不做长时间阻塞。
                    await asyncio.sleep(_retry_delay(attempt))
                try:
                    resp = await http.post(config.api_url, headers=headers, json=payload)
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    attempt_errors.append(f"attempt {attempt}: {exc}")
                    if attempt < config.max_attempts:
                        continue
                    metrics = _build_metrics(
                        config, prompt_repr, started_at, None, None, None,
                        "; ".join(attempt_errors), prompt_version,
                    )
                    raise LlmCallError("; ".join(attempt_errors), metrics=metrics, original=exc) from exc

                status_code = resp.status_code
                body = _safe_json(resp)
                if status_code >= 400:
                    # HTTP 失败也带 metrics 抛出，后续能按 prompt_hash/模型排查。
                    msg = _response_error_message(status_code, body, resp.text)
                    attempt_errors.append(f"attempt {attempt}: {msg}")
                    if _should_retry(status_code) and attempt < config.max_attempts:
                        continue
                    metrics = _build_metrics(
                        config, prompt_repr, started_at, status_code, body, None,
                        "; ".join(attempt_errors), prompt_version,
                    )
                    raise LlmCallError("; ".join(attempt_errors), metrics=metrics)

                request_id = _extract_request_id(resp.headers, body or {})
                break

        return _finalize_success(
            config, prompt_repr, started_at, status_code, body, request_id, prompt_version
        )

    async def complete_json(
        self,
        messages: list[Message],
        *,
        stage: str,
        prompt_version: str | None = None,
        page_no: int | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> LlmCompletion:
        completion = await self.complete(
            messages,
            stage=stage,
            prompt_version=prompt_version,
            page_no=page_no,
            response_format=response_format,
        )
        return _parse_completion_json(completion)


# ============================================================================
# Sync client (Celery tasks)
# ============================================================================


class SyncLlmClient:
    """Synchronous twin of LlmClient for use inside Celery workers."""

    def __init__(self, role: str = DEFAULT, *, config: ModelConfig | None = None):
        # Celery worker 里没有事件循环时使用同步 client，业务指标结构保持一致。
        self.config = config or resolve_model_config(role)
        _validate_config_once(self.config)

    def complete(
        self,
        messages: list[Message],
        *,
        stage: str,
        prompt_version: str | None = None,
        page_no: int | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> LlmCompletion:
        config = self.config
        if not config.configured:
            # 与异步 client 保持同样的未配置语义，便于上层统一捕获。
            raise LlmNotConfiguredError(config.role)

        payload = _build_payload(config, messages, response_format)
        headers = _build_headers(config)
        prompt_repr = _prompt_repr(messages)
        started_at = time.perf_counter()

        status_code: int | None = None
        body: dict[str, Any] | None = None
        request_id: str | None = None
        attempt_errors: list[str] = []

        with httpx.Client(timeout=config.timeout) as http:
            for attempt in range(1, config.max_attempts + 1):
                if attempt > 1:
                    # 同步 worker 重试会占用当前任务线程，因此只做有限次数。
                    time.sleep(_retry_delay(attempt))
                try:
                    resp = http.post(config.api_url, headers=headers, json=payload)
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    attempt_errors.append(f"attempt {attempt}: {exc}")
                    if attempt < config.max_attempts:
                        continue
                    metrics = _build_metrics(
                        config, prompt_repr, started_at, None, None, None,
                        "; ".join(attempt_errors), prompt_version,
                    )
                    raise LlmCallError("; ".join(attempt_errors), metrics=metrics, original=exc) from exc

                status_code = resp.status_code
                body = _safe_json(resp)
                if status_code >= 400:
                    msg = _response_error_message(status_code, body, resp.text)
                    attempt_errors.append(f"attempt {attempt}: {msg}")
                    if _should_retry(status_code) and attempt < config.max_attempts:
                        continue
                    metrics = _build_metrics(
                        config, prompt_repr, started_at, status_code, body, None,
                        "; ".join(attempt_errors), prompt_version,
                    )
                    raise LlmCallError("; ".join(attempt_errors), metrics=metrics)

                request_id = _extract_request_id(resp.headers, body or {})
                break

        return _finalize_success(
            config, prompt_repr, started_at, status_code, body, request_id, prompt_version
        )

    def complete_json(
        self,
        messages: list[Message],
        *,
        stage: str,
        prompt_version: str | None = None,
        page_no: int | None = None,
        response_format: dict[str, Any] | None = None,
    ) -> LlmCompletion:
        completion = self.complete(
            messages,
            stage=stage,
            prompt_version=prompt_version,
            page_no=page_no,
            response_format=response_format,
        )
        return _parse_completion_json(completion)
