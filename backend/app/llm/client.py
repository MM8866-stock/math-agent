"""大模型对话补全客户端，统一处理重试、指标采集和结构化解析。

本模块是业务代码调用大模型接口的唯一入口，同时支持异步调用和同步
任务调用。每次调用都会生成 LlmCallMetrics，调用方可直接写入
llm_call_logs 表用于费用、耗时和失败排查。

按模型角色选择配置示例:

    client = LlmClient(ANALYZER)                 # 异步首轮分析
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
    AUDITOR,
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

# 403 通常是永久鉴权失败；仅 auditor 本地代理存在刷新鉴权的短暂窗口。
RETRY_STATUS_CODES = {408, 429, 500, 502, 503, 504}
RETRY_DELAYS_SECONDS = (4.0, 12.0)

# 同一角色/地址只校验一次，避免按题创建客户端时重复做配置检查。
_validated_configs: set[tuple[str, str]] = set()


def _validate_config_once(config: ModelConfig) -> None:
    """首次使用某个模型角色和地址时校验配置。

    参数:
        config: 已解析的大模型配置。

    异常:
        ValueError: 配置明显错误，例如地址和密钥写反。
    """

    key = (config.role, config.api_url)
    if key in _validated_configs:
        return
    _validated_configs.add(key)
    validate_model_config(config)  # 配置无效时抛 ValueError


# ============================================================================
# 纯辅助函数，异步客户端和同步客户端共用
# ============================================================================


def _prompt_repr(messages: list[Message]) -> str:
    """生成稳定的消息文本表示。

    参数:
        messages: 本次请求的大模型消息列表。

    返回:
        用于计算提示词哈希和字符数的稳定字符串。
    """

    # 提示词哈希要能跨进程复现，所以用固定 JSON 序列化而不是 Python repr。
    return json.dumps(messages, ensure_ascii=False)


def _build_payload(
    config: ModelConfig,
    messages: list[Message],
    response_format: dict[str, Any] | None,
) -> dict[str, Any]:
    """构造对话补全请求体。

    参数:
        config: 当前模型角色解析后的配置。
        messages: 系统、用户、助手消息列表。
        response_format: 供应商支持的响应格式约束；不需要时传 None。

    返回:
        可直接作为请求正文发送的字典。
    """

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
    """构造 LLM HTTP 请求头。

    参数:
        config: 当前模型配置，api_key 为空时表示本地无鉴权代理。

    返回:
        包含内容类型和可选鉴权信息的请求头。
    """

    headers = {"Content-Type": "application/json"}
    if config.api_key:
        headers["Authorization"] = f"Bearer {config.api_key}"
    return headers


def _safe_json(resp: httpx.Response) -> dict[str, Any] | None:
    """安全解析供应商响应 JSON。

    参数:
        resp: httpx 返回的响应对象。

    返回:
        响应体是 JSON object 时返回 dict；否则返回 None。
    """

    # 供应商偶尔返回 HTML/纯文本错误页，解析失败时保留 None 让错误信息走兜底文本。
    try:
        body = resp.json()
    except (ValueError, json.JSONDecodeError):
        return None
    return body if isinstance(body, dict) else None


def _extract_request_id(headers: Any, body: dict[str, Any]) -> str | None:
    """提取供应商请求 id。

    参数:
        headers: HTTP 响应头对象。
        body: 已解析的响应 JSON。

    返回:
        优先从常见响应头获取 request id，兜底返回 body.id。
    """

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
    """把非 2xx 响应整理成可读错误。

    参数:
        status_code: HTTP 状态码。
        body: 可能解析出的 JSON 响应体。
        text: 原始响应文本。

    返回:
        包含状态码和供应商错误消息的短文本。
    """

    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error.get("code") or text
            return f"{status_code} {message}"
    return f"{status_code} {text[:1000]}"


def _extract_content(body: dict[str, Any]) -> str:
    """从响应体中取出助手消息文本。

    参数:
        body: 已解析的大模型响应体。

    返回:
        助手消息里的 content 字段。

    异常:
        KeyError: 响应结构缺少必要字段。
        IndexError: choices 为空。
        TypeError: 响应结构类型不符合预期。
    """

    return body["choices"][0]["message"]["content"]


def _extract_cached_tokens(usage: dict[str, Any]) -> int | None:
    """从 usage 中提取缓存 token 数。

    参数:
        usage: 供应商返回的用量字段。

    返回:
        prompt_tokens_details.cached_tokens 存在且为 int 时返回该值，否则返回 None。
    """

    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict):
        value = details.get("cached_tokens")
        return int(value) if isinstance(value, int) else None
    return None


def _strip_code_fence(content: str) -> str:
    """移除模型输出外层 Markdown 代码围栏。

    参数:
        content: 模型返回的原始文本。

    返回:
        去掉首尾 ``` 围栏后的文本；没有围栏则返回 strip 后文本。
    """

    stripped = content.strip()
    if not stripped.startswith("```"):
        return stripped
    stripped = stripped.split("\n", 1)[-1]
    if stripped.endswith("```"):
        stripped = stripped[:-3]
    return stripped.strip()


def _parse_json(content: str) -> Any:
    """把模型输出解析为 JSON。

    参数:
        content: 模型返回的原始文本，可能包含代码围栏或前后解释。

    返回:
        解析后的 JSON 对象或数组。

    异常:
        json.JSONDecodeError: 文本中无法提取合法 JSON。
    """

    # 模型可能在 JSON 前后加解释文字，最后兜底抽取第一个 JSON 对象/数组。
    cleaned = _strip_code_fence(content)
    try:
        return json.loads(cleaned)
    except json.JSONDecodeError:
        match = re.search(r"[\[{].*[\]}]", cleaned, re.S)
        if not match:
            raise
        return json.loads(match.group(0))


def _should_retry(config: ModelConfig, status_code: int) -> bool:
    """判断 HTTP 状态码是否适合重试。

    参数:
        config: 当前模型角色配置。
        status_code: LLM HTTP 响应状态码。

    返回:
        状态码对当前角色属于可恢复错误时返回 True。
    """

    return status_code in RETRY_STATUS_CODES or (
        config.role == AUDITOR and status_code == 403
    )


def _retry_delay(attempt: int) -> float:
    """计算指定重试轮次前的等待秒数。

    参数:
        attempt: 当前尝试次数，从 1 开始；该函数用于第 2 次及以后。

    返回:
        配置好的固定等待秒数。
    """

    # attempt 从 1 开始；这里返回第 2 次及以后尝试前的等待时间。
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
    """构造一次 LLM 调用的审计指标。

    参数:
        config: 当前模型配置。
        prompt_repr: 稳定序列化后的 prompt 文本。
        started_at: 调用开始的 perf_counter 时间。
        status_code: HTTP 状态码；网络错误时为 None。
        body: 响应 JSON；响应不可解析或网络失败时为 None。
        request_id: 供应商请求 id。
        error_message: 失败原因；成功时为 None。
        prompt_version: 当前业务 prompt 版本。

    返回:
        可直接转换为 LlmCallLog 的指标对象。
    """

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
    """输出 LLM 调用指标日志。

    参数:
        metrics: 已构造的调用指标。
    """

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
    """把成功响应转换为补全结果。

    参数:
        config: 当前模型配置。
        prompt_repr: 稳定序列化后的提示词文本。
        started_at: 调用开始时间。
        status_code: HTTP 状态码。
        body: 已解析的响应体。
        request_id: 供应商请求 id。
        prompt_version: 当前提示词版本。

    返回:
        包含响应文本和调用指标的 LlmCompletion。

    异常:
        LlmCallError: 响应体为空。
        LlmResponseError: 响应结构不符合预期。
    """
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
    """把 completion.content 解析为 JSON 并写入 completion.data。

    参数:
        completion: 已完成的 LLM 文本响应。

    返回:
        data 字段已填充的同一个 LlmCompletion。

    异常:
        LlmResponseError: 模型输出无法解析为 JSON。
    """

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
# 异步客户端
# ============================================================================


class LlmClient:
    """绑定单个模型角色的异步大模型客户端。"""

    def __init__(self, role: str = DEFAULT, *, config: ModelConfig | None = None):
        """初始化异步大模型客户端。

        参数:
            role: 模型角色名称，如 default、analyzer、auditor。
            config: 已解析配置；传入时跳过按 role 从 settings 解析。
        """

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
        """发起一次异步 LLM 文本补全调用。

        参数:
            messages: 对话消息列表。
            stage: 当前业务阶段，用于调用方落库和日志归类。
            prompt_version: 当前 prompt 版本，便于复现和灰度。
            page_no: 页级切题时的页码；非页级调用传 None。
            response_format: 供应商 JSON mode 或 schema 参数。

        返回:
            包含原始 content 和 metrics 的 LlmCompletion。

        异常:
            LlmNotConfiguredError: 该角色没有 api_url。
            LlmCallError: HTTP 或网络调用失败。
            LlmResponseError: 响应结构不符合对话补全接口约定。
        """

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
                    if _should_retry(config, status_code) and attempt < config.max_attempts:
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
        """发起异步 LLM 调用并解析 JSON。

        参数:
            messages: 对话消息列表。
            stage: 当前业务阶段。
            prompt_version: prompt 版本。
            page_no: 页级调用的页码。
            response_format: 供应商响应格式约束。

        返回:
            data 字段已解析为 JSON 的 LlmCompletion。
        """

        completion = await self.complete(
            messages,
            stage=stage,
            prompt_version=prompt_version,
            page_no=page_no,
            response_format=response_format,
        )
        return _parse_completion_json(completion)


# ============================================================================
# 同步客户端，用于后台任务
# ============================================================================


class SyncLlmClient:
    """后台任务中使用的同步大模型客户端。"""

    def __init__(self, role: str = DEFAULT, *, config: ModelConfig | None = None):
        """初始化同步大模型客户端。

        参数:
            role: 模型角色名称。
            config: 已解析模型配置；为空时按 role 从 settings 解析。
        """

        # 后台任务里没有事件循环时使用同步客户端，业务指标结构保持一致。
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
        """发起一次同步 LLM 文本补全调用。

        参数:
            messages: 对话消息列表。
            stage: 当前业务阶段，用于调用方落库和日志归类。
            prompt_version: 当前 prompt 版本。
            page_no: 页级切题时的页码；非页级调用传 None。
            response_format: 供应商 JSON mode 或 schema 参数。

        返回:
            包含原始 content 和 metrics 的 LlmCompletion。

        异常:
            LlmNotConfiguredError: 该角色没有 api_url。
            LlmCallError: HTTP 或网络调用失败。
            LlmResponseError: 响应结构不符合对话补全接口约定。
        """

        config = self.config
        if not config.configured:
            # 与异步客户端保持同样的未配置语义，便于上层统一捕获。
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
                    # 同步重试会占用当前任务线程，因此只做有限次数。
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
                    if _should_retry(config, status_code) and attempt < config.max_attempts:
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
        """发起同步 LLM 调用并解析 JSON。

        参数:
            messages: 对话消息列表。
            stage: 当前业务阶段。
            prompt_version: prompt 版本。
            page_no: 页级调用的页码。
            response_format: 供应商响应格式约束。

        返回:
            data 字段已解析为 JSON 的 LlmCompletion。
        """

        completion = self.complete(
            messages,
            stage=stage,
            prompt_version=prompt_version,
            page_no=page_no,
            response_format=response_format,
        )
        return _parse_completion_json(completion)
