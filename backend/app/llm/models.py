"""大模型调用层共享类型。

这些类型不绑定具体供应商，但约定供应商接口遵循对话补全响应结构，
例如 deepseek 或本地代理都可以通过同一套字段接入。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# 元数据流水线按角色选模型：同一业务步骤固定使用同一类配置，便于审计和替换。
DEFAULT = "default"
ANALYZER = "analyzer"  # 首轮结构化分析(deepseek-v4-pro)
AUDITOR = "auditor"    # 复核 / 冲突检测(gpt 本地反代)

# 统一采用对话消息结构，便于兼容 deepseek、本地代理等供应商。
Message = dict[str, str]


@dataclass(frozen=True)
class ModelConfig:
    """单个模型角色解析后的配置。

    字段说明:
        role: 模型角色名称。
        api_url/api_key/model: 请求地址、密钥和模型名。
        temperature/max_tokens/timeout/max_attempts: 生成参数、超时和重试次数。
    """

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
        """判断当前模型角色是否可调用。

        返回:
            api_url 存在时返回 True；api_key 可为空以支持本地无鉴权代理。
        """

        # 业务上只要求 api_url 存在；api_key 可能为空，用于本地无鉴权代理。
        return bool(self.api_url)


@dataclass(frozen=True)
class LlmCallMetrics:
    """单次大模型调用的费用和耗时指标。

    字段说明:
        role/model/prompt_version: 模型角色、模型名和提示词版本。
        prompt_hash/prompt_chars: 提示词哈希和字符数。
        status_code/duration_ms/error_message: 请求结果、耗时和错误信息。
        *_tokens/usage_json: 供应商返回的 token 使用量。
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
        """转换为 LlmCallLog 可直接接收的字段字典。

        参数:
            stage: 当前 LLM 调用所属业务阶段，如 split 或 classify。
            page_no: 页级调用的页码；非页级调用传 None。

        返回:
            与 llm_call_logs 字段名匹配的字典。
        """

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
    """一次大模型补全调用的结果。

    字段说明:
        content: 模型返回的原始文本。
        metrics: 本次调用的指标。
        data: 调用方要求结构化解析时填充的解析结果。
    """

    content: str
    metrics: LlmCallMetrics
    data: Any | None = None  # 由 complete_json 填充


# --- 异常类型 ---


class LlmError(RuntimeError):
    """大模型调用层异常基类。"""


class LlmNotConfiguredError(LlmError):
    """模型角色没有配置调用地址时抛出的异常。"""

    def __init__(self, role: str):
        """创建未配置模型角色错误。

        参数:
            role: 缺少 api_url 的模型角色名称。
        """

        super().__init__(f"LLM role {role!r} is not configured (api_url is empty)")
        self.role = role


class LlmCallError(LlmError):
    """大模型接口调用失败异常，携带指标以便落库审计。"""

    def __init__(self, message: str, *, metrics: LlmCallMetrics, original: Exception | None = None):
        """创建 LLM HTTP 或网络调用错误。

        参数:
            message: 面向日志和上层异常处理的错误描述。
            metrics: 本次调用的耗时、token 和 prompt 指标。
            original: 原始 httpx 异常；HTTP 状态错误可为空。
        """

        super().__init__(message)
        self.metrics = metrics
        self.original = original


class LlmResponseError(LlmError):
    """调用成功但响应内容无法按业务预期解析时抛出的异常。"""

    def __init__(self, message: str, *, content: str, metrics: LlmCallMetrics):
        """创建 LLM 响应结构或 JSON 解析错误。

        参数:
            message: 解析失败原因。
            content: 模型返回的原始文本片段。
            metrics: 本次调用的指标，供调用方落库审计。
        """

        super().__init__(message)
        self.content = content
        self.metrics = metrics
