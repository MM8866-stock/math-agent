"""Shared types for the LLM calling layer.

These are provider-agnostic but assume an OpenAI-compatible chat-completions
endpoint (deepseek, local codex proxy, etc. all expose this shape).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# 元数据流水线按角色选模型：同一业务步骤固定使用同一类配置，便于审计和替换。
DEFAULT = "default"
ANALYZER = "analyzer"  # 首轮结构化分析(deepseek-v4-pro)
AUDITOR = "auditor"    # 复核 / 冲突检测(gpt 本地反代)

# 统一采用 OpenAI chat message 形状，便于兼容 deepseek、本地代理等供应商。
Message = dict[str, str]


@dataclass(frozen=True)
class ModelConfig:
    """Resolved configuration for a single model role."""

    role: str
    api_url: str
    api_key: str
    model: str
    temperature: float
    max_tokens: int
    timeout: int
    max_attempts: int

    @property
    def configured(self) -> bool:
        # 业务上只要求 api_url 存在；api_key 可能为空，用于本地无鉴权代理。
        return bool(self.api_url)


@dataclass(frozen=True)
class LlmCallMetrics:
    """Per-call usage and latency, mirroring the llm_call_logs columns.

    Field names match LlmCallLog so callers can persist a call with
    ``LlmCallLog(**metrics.to_log_dict(stage=...))``.
    """

    role: str
    model: str
    prompt_version: str | None
    prompt_hash: str
    prompt_chars: int
    status_code: int | None
    duration_ms: float
    provider_request_id: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None
    cached_tokens: int | None = None
    usage_json: dict[str, Any] | None = None
    error_message: str | None = None

    def to_log_dict(self, *, stage: str, page_no: int | None = None) -> dict[str, Any]:
        # llm_call_logs 不存 role；stage + model 已能区分 analyzer/auditor 调用。
        return {
            "stage": stage,
            "page_no": page_no,
            "model": self.model,
            "prompt_version": self.prompt_version,
            "provider_request_id": self.provider_request_id,
            "prompt_hash": self.prompt_hash,
            "prompt_chars": self.prompt_chars,
            "status_code": self.status_code,
            "duration_ms": self.duration_ms,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "cached_tokens": self.cached_tokens,
            "usage_json": self.usage_json,
            "error_message": self.error_message,
        }


@dataclass
class LlmCompletion:
    """Result of a chat-completion call."""

    content: str
    metrics: LlmCallMetrics
    data: Any | None = None  # populated by complete_json()


# --- Exceptions ---


class LlmError(RuntimeError):
    """Base class for all LLM-layer errors."""


class LlmNotConfiguredError(LlmError):
    """Raised when a role has no api_url configured."""

    def __init__(self, role: str):
        super().__init__(f"LLM role {role!r} is not configured (api_url is empty)")
        self.role = role


class LlmCallError(LlmError):
    """HTTP/transport failure. Carries metrics so callers can still log usage."""

    def __init__(self, message: str, *, metrics: LlmCallMetrics, original: Exception | None = None):
        super().__init__(message)
        self.metrics = metrics
        self.original = original


class LlmResponseError(LlmError):
    """The call succeeded but the body could not be parsed as expected."""

    def __init__(self, message: str, *, content: str, metrics: LlmCallMetrics):
        super().__init__(message)
        self.content = content
        self.metrics = metrics
