"""分类服务的大模型调用和调用日志记录。"""

import json
import os
import time
import uuid
from hashlib import sha256
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.config import settings
from app.models.llm_call_log import LlmCallLog
from app.services.classification.errors import ClassificationError
from app.services.classification.response_parsing import parse_json_object

DEFAULT_PROMPT_VERSION = "classification-v1"
LLM_MAX_ATTEMPTS = 3
LLM_RETRY_DELAYS_SECONDS = (4.0, 12.0)
LLM_RETRY_STATUS_CODES = {403, 408, 429, 500, 502, 503, 504}
LLM_FAST_FAIL_STATUS_CODES = {429}


def response_error_message(resp: httpx.Response, body: dict[str, Any] | None) -> str:
    """整理大模型分类接口错误信息。

    参数:
        resp: 大模型接口响应。
        body: 已解析的响应体，解析失败时为 None。

    返回:
        包含状态码和错误正文的文本。
    """

    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error.get("code") or resp.text
            return f"{resp.status_code} {message}"
    return f"{resp.status_code} {resp.text[:1000]}"


def should_retry_llm_status(status_code: int) -> bool:
    """判断分类接口状态码是否应该重试。

    参数:
        status_code: HTTP 状态码。

    返回:
        True 表示可重试，False 表示应快速失败。
    """

    if status_code in LLM_FAST_FAIL_STATUS_CODES:
        return False
    return status_code in LLM_RETRY_STATUS_CODES


def call_llm(
    prompt: str,
    *,
    file_id: uuid.UUID | None,
    task_id: uuid.UUID | None,
    session: Session,
    model: str | None = None,
    prompt_version: str = DEFAULT_PROMPT_VERSION,
    usage_extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """调用分类大模型并记录调用日志。

    参数:
        prompt: 分类提示词。
        file_id: 来源文件编号，用于日志关联。
        task_id: 处理任务编号，用于日志关联。
        session: 同步数据库会话。
        model: 可选的覆盖模型名。
        prompt_version: 提示词版本。
        usage_extra: 写入 usage_json 的额外业务上下文。

    返回:
        解析后的分类 JSON 对象。

    异常:
        ClassificationError: 未配置接口、请求失败、响应结构错误或 JSON 解析失败。
    """

    if os.environ.get("E2E_TEST") or not settings.LLM_API_URL:
        raise ClassificationError("LLM classification is not configured")

    resolved_model = model or settings.LLM_CLASSIFICATION_MODEL or settings.LLM_MODEL
    payload = {
        "model": resolved_model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0,
        "max_tokens": min(settings.LLM_MAX_TOKENS, 3000),
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {settings.LLM_API_KEY}",
    }
    started_at = time.perf_counter()
    status_code = None
    body: dict[str, Any] | None = None
    error_message = None
    attempt_errors: list[str] = []
    try:
        with httpx.Client(timeout=settings.LLM_TIMEOUT) as client:
            for attempt in range(1, LLM_MAX_ATTEMPTS + 1):
                if attempt > 1:
                    time.sleep(LLM_RETRY_DELAYS_SECONDS[min(attempt - 2, len(LLM_RETRY_DELAYS_SECONDS) - 1)])
                try:
                    resp = client.post(settings.LLM_API_URL, headers=headers, json=payload)
                    status_code = resp.status_code
                    try:
                        body = resp.json()
                    except json.JSONDecodeError:
                        body = None
                    if resp.status_code >= 400:
                        error_message = response_error_message(resp, body)
                        attempt_errors.append(f"attempt {attempt}: {error_message}")
                        if should_retry_llm_status(resp.status_code) and attempt < LLM_MAX_ATTEMPTS:
                            continue
                        raise ClassificationError("; ".join(attempt_errors))
                    error_message = None
                    break
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    error_message = str(exc)
                    attempt_errors.append(f"attempt {attempt}: {error_message}")
                    if attempt < LLM_MAX_ATTEMPTS:
                        continue
                    raise ClassificationError("; ".join(attempt_errors)) from exc
        if body is None:
            raise ClassificationError("; ".join(attempt_errors) or "LLM response body is empty")
        content = body["choices"][0]["message"]["content"]
        return parse_json_object(content)
    except ClassificationError as exc:
        error_message = str(exc)
        raise
    except Exception as exc:
        error_message = str(exc)
        raise ClassificationError(error_message) from exc
    finally:
        usage = body.get("usage") if isinstance(body, dict) else None
        usage_json = dict(usage) if isinstance(usage, dict) else None
        if usage_extra:
            usage_json = usage_json or {}
            usage_json.update(usage_extra)
        details = usage_json.get("prompt_tokens_details") if usage_json else None
        session.add(
            LlmCallLog(
                file_id=file_id,
                task_id=task_id,
                stage="classification",
                model=resolved_model,
                prompt_version=prompt_version,
                provider_request_id=(body or {}).get("id"),
                prompt_hash=sha256(prompt.encode("utf-8")).hexdigest(),
                prompt_chars=len(prompt),
                status_code=status_code,
                duration_ms=(time.perf_counter() - started_at) * 1000,
                prompt_tokens=usage_json.get("prompt_tokens") if usage_json else None,
                completion_tokens=usage_json.get("completion_tokens") if usage_json else None,
                total_tokens=usage_json.get("total_tokens") if usage_json else None,
                cached_tokens=details.get("cached_tokens") if isinstance(details, dict) else None,
                usage_json=usage_json,
                error_message=error_message,
            )
        )
        session.flush()
