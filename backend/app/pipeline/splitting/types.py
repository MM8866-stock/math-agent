"""LLM 切题流水线共享类型和常量。"""

from dataclasses import dataclass
from typing import Any

PROMPT_VERSION = "llm-split-v1"
LLM_MAX_ATTEMPTS = 3
LLM_RETRY_DELAYS_SECONDS = (4.0, 12.0)
LLM_RETRY_STATUS_CODES = {403, 408, 429, 500, 502, 503, 504}
LLM_FAST_FAIL_STATUS_CODES = {429}


@dataclass(frozen=True)
class LlmCallMetrics:
    """一次切题大模型调用的审计指标。

    字段说明:
    model: 实际调用的模型名。
    prompt_version: 提示词版本。
    prompt_hash: 提示词哈希，用于审计和去重。
    prompt_chars: 提示词字符数。
    status_code: 大模型接口响应状态码。
    duration_ms: 调用耗时，单位毫秒。
    provider_request_id: 服务商返回的请求编号。
    prompt_tokens: 提示词消耗量。
    completion_tokens: 输出消耗量。
    total_tokens: 总消耗量。
    cached_tokens: 命中的缓存消耗量。
    usage_json: 服务商返回的原始用量信息。
    error_message: 调用失败时的错误消息。
    """

    model: str
    prompt_version: str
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
        """转换成 LLM 调用日志可直接保存的字典。

        参数:
        stage: 当前导入阶段，如 split_routing 或 splitting。
        page_no: 当前页码；整段切题时可以为空。

        返回:
        包含模型、提示词、用量、耗时和错误信息的日志字典。
        """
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


class LlmSplitCallError(RuntimeError):
    """封装切题大模型调用失败及其审计指标的异常。"""

    def __init__(self, original: Exception, metrics: LlmCallMetrics):
        """保存原始异常和本次调用指标。

        参数:
        original: 大模型调用或解析过程中抛出的原始异常。
        metrics: 失败调用对应的用量和错误指标。
        """
        super().__init__(str(original))
        self.original = original
        self.metrics = metrics


@dataclass(frozen=True)
class SplitRouteDecision:
    """单页是否进入高精度切题的路由决策。

    字段说明:
    page_no: 页码。
    has_questions: 页面是否包含题目。
    risk_level: 切题风险等级。
    likely_cross_page: 是否可能存在跨页题。
    image_dense: 页面是否图片密集。
    reason: 路由判断原因。
    """

    page_no: int
    has_questions: bool
    risk_level: str
    likely_cross_page: bool
    image_dense: bool
    reason: str

    @property
    def route(self) -> str:
        """把路由判断折叠成调度分支名。

        返回:
        skip_non_question、high_risk 或 normal。
        """
        if not self.has_questions:
            return "skip_non_question"
        if self.risk_level == "high" or self.image_dense:
            return "high_risk"
        return "normal"


@dataclass(frozen=True)
class SplitChunk:
    """一次发送给切题模型的页面分块。

    字段说明:
    pages: 分块内的页码和 Markdown 文本。
    route: 分块来源路由，通常为 normal 或 high_risk。
    """

    pages: list[tuple[int, str]]
    route: str

    @property
    def page_start(self) -> int:
        """返回分块起始页码。"""
        return self.pages[0][0]

    @property
    def page_end(self) -> int:
        """返回分块结束页码。"""
        return self.pages[-1][0]

    @property
    def markdown(self) -> str:
        """拼接分块内页面 Markdown。

        返回:
        带页码注释的 Markdown 文本，供大模型识别跨页边界。
        """
        return "\n\n".join(
            f"<!-- page:{page_no} -->\n{page_text.strip()}"
            for page_no, page_text in self.pages
            if page_text.strip()
        )

