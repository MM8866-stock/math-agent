"""基于大模型的 MinerU Markdown 切题器。

生产环境中规则切题只作为提示词上下文；如果大模型调用失败，导入流程会失败，
避免静默生成低质量规则切题草稿。
"""

import json
import logging
import os
import re
import time
import asyncio
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from typing import Any

import httpx

from app.config import settings
from app.pipeline.markdown_splitter import (
    QuestionCandidate,
    _infer_question_type,
    _normalize_display_text,
    _normalize_options,
    split_markdown,
)

logger = logging.getLogger(__name__)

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

_SYSTEM_PROMPT = """你是数学 OCR 文档切题专家。请把 MinerU 输出的 Markdown 切分为独立数学题。

必须遵守：
1. 只使用原文，不要补写原文没有的答案、解析或选项。
2. 一道题的题干、选项、答案、解析必须归到同一个对象。
3. 不要把“学习目标、知识总结、思维导图、出门测标题、章节标题、页眉页脚”当题目。
4. 选择题选项横排时也要拆成 A/B/C/D。
5. 填空线保留为 ____，不要输出 \\_\\_\\_\\_。
6. LaTeX 和 Markdown 图片路径尽量原样保留。
7. 只输出 JSON，不要解释。

输出格式：
{
  "questions": [
    {
      "question_no": 1,
      "raw_markdown": "原文题目片段",
      "stem_text": "题干",
      "options_json": {"A": "...", "B": "..."},
      "answer_text": null,
      "solution_text": null,
      "question_type": "choice | fill_blank | subjective | proof | unknown"
    }
  ]
}
"""

_ROUTER_SYSTEM_PROMPT = """你是高中数学资料页面路由器。请判断页面是否需要进入高精度切题。

只输出 JSON，不要解释。输出格式：
{
  "has_questions": true,
  "risk_level": "low | high",
  "likely_cross_page": false,
  "image_dense": false,
  "reason": "一句话原因"
}
"""


def _rule_summary(candidates: list[QuestionCandidate]) -> str:
    """把规则切题结果压缩为提示词参考摘要。

    参数:
    candidates: 规则切题产出的候选题列表。

    返回:
    JSON 字符串，包含候选序号、题号、题型和题干预览。
    """
    rows = []
    for idx, candidate in enumerate(candidates[:80], start=1):
        stem = re.sub(r"\s+", " ", candidate.stem_text or candidate.raw_markdown)
        rows.append(
            {
                "idx": idx,
                "question_no": candidate.question_no,
                "type": candidate.question_type,
                "stem_preview": stem[:160],
            }
        )
    return json.dumps(rows, ensure_ascii=False)


def _build_prompt(markdown_text: str, rule_candidates: list[QuestionCandidate]) -> str:
    """构造整篇 Markdown 切题提示词。

    参数:
    markdown_text: MinerU 产出的完整 Markdown。
    rule_candidates: 规则切题候选结果，作为提示词参考。

    返回:
    发送给大模型的用户提示词。
    """
    return f"""下面是 MinerU full.md 原文，请重新切题。

规则切题的参考结果如下，可能有错，只能作为参考：
{_rule_summary(rule_candidates)}

MinerU Markdown 原文：
===MARKDOWN_START===
{markdown_text}
===MARKDOWN_END===

请严格按系统消息的 JSON 格式输出。"""


def _build_page_prompt(
    *,
    page_no: int,
    current_page: str,
    next_page: str,
    rule_candidates: list[QuestionCandidate],
) -> str:
    """构造单页切题提示词。

    参数:
    page_no: 当前页码。
    current_page: 当前页 Markdown。
    next_page: 下一页 Markdown，用于判断跨页续题。
    rule_candidates: 当前页规则切题候选结果。

    返回:
    只要求输出当前页起题的切题提示词。
    """
    next_part = next_page.strip() or "（无下一页）"
    return f"""请对第 {page_no} 页切题。下一页内容只作为跨页续题上下文。

关键要求：
1. 只输出“题目起点在第 {page_no} 页”的题。
2. 如果某题从第 {page_no} 页开始、延续到下一页，请把下一页的续写内容并入该题。
3. 如果某题起点在下一页，不要输出，留给下一页处理。
4. 不要输出学习目标、章节标题、页眉页脚、知识总结等非题目内容。

规则切题参考如下，可能有错：
{_rule_summary(rule_candidates)}

===CURRENT_PAGE_START===
{current_page}
===CURRENT_PAGE_END===

===NEXT_PAGE_CONTEXT_START===
{next_part}
===NEXT_PAGE_CONTEXT_END===

请严格按系统消息的 JSON 格式输出。"""


def _build_router_prompt(*, page_no: int, current_page: str, next_page: str) -> str:
    """构造页级路由判断提示词。

    参数:
    page_no: 当前页码。
    current_page: 当前页 Markdown。
    next_page: 下一页 Markdown，用于判断跨页风险。

    返回:
    要求模型输出页面风险 JSON 的提示词。
    """
    next_part = next_page.strip()[:1200] or "（无下一页）"
    return f"""请判断第 {page_no} 页是否包含高中数学题，以及切题风险。

判断标准：
1. 教学目标、知识总结、目录、页眉页脚、纯讲义说明不是题目。
2. 有题号、例题、变式、选择/填空/解答题，视为包含题目。
3. 如果本页题目延续到下一页，likely_cross_page=true。
4. 图片/表格占主要信息、OCR 明显乱码、题号混乱，risk_level=high。

===CURRENT_PAGE_START===
{current_page}
===CURRENT_PAGE_END===

===NEXT_PAGE_CONTEXT_START===
{next_part}
===NEXT_PAGE_CONTEXT_END===

请输出严格 JSON。"""


def _build_chunk_prompt(chunk: SplitChunk, rule_candidates: list[QuestionCandidate]) -> str:
    """构造页面分块切题提示词。

    参数:
    chunk: 要切题的页面分块。
    rule_candidates: 分块内规则切题候选结果。

    返回:
    要求模型输出分块内题目的提示词。
    """
    page_numbers = [page_no for page_no, _ in chunk.pages]
    return f"""请对页码范围 {page_numbers} 做高精度切题。

关键要求：
1. 只输出题目起点在这些页内的题。
2. 如果题目跨页，请合并完整题干、选项、答案和解析。
3. 不要输出学习目标、章节标题、页眉页脚、知识总结等非题目内容。
4. 保留 Markdown 图片和 LaTeX 原文。

规则切题参考如下，可能有错：
{_rule_summary(rule_candidates)}

===CHUNK_MARKDOWN_START===
{chunk.markdown}
===CHUNK_MARKDOWN_END===

请严格按系统消息的 JSON 格式输出。"""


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


def _coerce_question_no(value: Any) -> int | None:
    """把模型输出的题号转换成整数。

    参数:
    value: 题号字段原始值。

    返回:
    可用题号；无法提取数字时返回 None。
    """
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        match = re.search(r"\d{1,3}", str(value))
        return int(match.group(0)) if match else None


def _coerce_options(value: Any) -> dict[str, str] | None:
    """规范化模型输出的选择题选项。

    参数:
    value: 选项字段原始值。

    返回:
    至少包含两个有效选项的字典；不足时返回 None。
    """
    if not isinstance(value, dict):
        return None
    options = {
        str(key).strip().upper(): str(item).strip()
        for key, item in value.items()
        if str(key).strip().upper() in {"A", "B", "C", "D", "E", "F"}
        and str(item).strip()
    }
    return _normalize_options(options if len(options) >= 2 else None)


def _text_or_none(value: Any) -> str | None:
    """把任意值转换成规范化文本。

    参数:
    value: 模型输出或规则切题得到的字段值。

    返回:
    去空白后的文本；空文本返回 None。
    """
    if value is None:
        return None
    text = _normalize_display_text(str(value).strip())
    return text or None


_INLINE_ANSWER_PATTERN = re.compile(
    r"(?:【\s*(?:参考答案|答案)\s*】|(?:参考答案|答案)\s*[:：])\s*(?P<answer>.*?)(?=(?:\n\s*(?:【\s*(?:解析|标注|知识点)\s*】|解析\s*[:：]))|\Z)",
    re.S,
)
_INLINE_SOLUTION_PATTERN = re.compile(
    r"(?:【\s*解析\s*】|解析\s*[:：])\s*(?P<solution>.*?)(?=(?:\n\s*【\s*(?:标注|知识点)\s*】)|\Z)",
    re.S,
)


def _clean_extracted_section(text: str | None) -> str | None:
    """清理从题干中拆出的答案或解析片段。

    参数:
    text: 正则匹配到的答案或解析文本。

    返回:
    去掉后续标注块后的文本；无有效内容时返回 None。
    """
    if not text:
        return None
    cleaned = re.sub(r"\n\s*#?\s*【\s*(?:标注|知识点)\s*】.*\Z", "", text, flags=re.S)
    return _text_or_none(cleaned)


def _repair_answer_solution_fields(
    *,
    raw_markdown: str,
    stem_text: str,
    answer_text: str | None,
    solution_text: str | None,
) -> tuple[str, str | None, str | None]:
    """把教师版内嵌答案和解析从题干中拆出。

    参数:
    raw_markdown: 原始题目 Markdown。
    stem_text: 当前题干文本。
    answer_text: 当前答案文本。
    solution_text: 当前解析文本。

    返回:
    修复后的题干、答案和解析。
    """
    repaired_stem = stem_text
    repaired_answer = answer_text
    repaired_solution = solution_text
    sources = [stem_text]
    if raw_markdown and raw_markdown != stem_text:
        sources.append(raw_markdown)

    if not repaired_answer:
        for source in sources:
            answer_match = _INLINE_ANSWER_PATTERN.search(source)
            if answer_match:
                repaired_answer = _clean_extracted_section(answer_match.group("answer"))
                if repaired_answer:
                    break

    if not repaired_solution:
        for source in sources:
            solution_match = _INLINE_SOLUTION_PATTERN.search(source)
            if solution_match:
                repaired_solution = _clean_extracted_section(solution_match.group("solution"))
                if repaired_solution:
                    break

    # 只从展示题干中移除答案/解析块，raw_markdown 继续保留完整溯源文本。
    repaired_stem = _INLINE_SOLUTION_PATTERN.sub("", repaired_stem)
    repaired_stem = _INLINE_ANSWER_PATTERN.sub("", repaired_stem)
    repaired_stem = _text_or_none(repaired_stem) or stem_text
    return repaired_stem, repaired_answer, repaired_solution


def _first_present(item: dict[str, Any], keys: tuple[str, ...]) -> Any:
    """按候选字段名顺序返回第一个非空值。

    参数:
    item: 模型输出的单题对象。
    keys: 兼容的字段名列表。

    返回:
    第一个不是 None 的字段值；都不存在时返回 None。
    """
    for key in keys:
        value = item.get(key)
        if value is not None:
            return value
    return None


def _candidate_from_item(item: dict[str, Any], index: int, line_cursor: int) -> QuestionCandidate | None:
    """把模型输出的单题对象转换成候选题。

    参数:
    item: 模型输出的题目字典。
    index: 当前题目在输出数组中的序号。
    line_cursor: 当前题目在合并 Markdown 中的起始行估计。

    返回:
    可进入后续绑定和入库流程的候选题；字段不足时返回 None。
    """
    raw_markdown = _text_or_none(
        _first_present(item, ("raw_markdown", "rawMarkdown", "markdown", "raw", "content"))
    )
    stem_text = _text_or_none(
        _first_present(item, ("stem_text", "stemText", "stem", "question", "question_text", "questionText"))
    ) or raw_markdown
    if not stem_text:
        return None

    options = _coerce_options(_first_present(item, ("options_json", "optionsJson", "options", "choices")))
    answer_text = _text_or_none(_first_present(item, ("answer_text", "answerText", "answer")))
    solution_text = _text_or_none(
        _first_present(item, ("solution_text", "solutionText", "solution", "analysis", "explanation"))
    )
    question_type = str(_first_present(item, ("question_type", "questionType", "type")) or "").strip()
    if question_type not in {"choice", "fill_blank", "subjective", "proof", "unknown"}:
        question_type = _infer_question_type(options, stem_text)

    raw_markdown = raw_markdown or stem_text
    stem_text, answer_text, solution_text = _repair_answer_solution_fields(
        raw_markdown=raw_markdown,
        stem_text=stem_text,
        answer_text=answer_text,
        solution_text=solution_text,
    )
    line_count = max(1, raw_markdown.count("\n") + 1)
    return QuestionCandidate(
        question_no=_coerce_question_no(_first_present(item, ("question_no", "questionNo", "no", "number"))) or index,
        raw_markdown=raw_markdown,
        stem_text=stem_text,
        options_json=options,
        answer_text=answer_text,
        solution_text=solution_text,
        question_type=question_type,
        source_line_start=line_cursor,
        source_line_end=line_cursor + line_count - 1,
    )


def _parse_llm_questions(data: Any, *, allow_empty: bool = False) -> list[QuestionCandidate]:
    """解析大模型切题 JSON 为候选题列表。

    参数:
    data: 大模型返回的 JSON 数据。
    allow_empty: 是否允许没有可用题目。

    返回:
    候选题列表。

    异常:
    ValueError: 输出结构缺少题目数组，或不允许为空却没有可用题目。
    """
    items = None
    if isinstance(data, list):
        items = data
    elif isinstance(data, dict):
        for key in ("questions", "items", "data", "results"):
            if isinstance(data.get(key), list):
                items = data.get(key)
                break
    if not isinstance(items, list):
        raise ValueError("LLM split output missing questions array")

    candidates: list[QuestionCandidate] = []
    line_cursor = 0
    for index, item in enumerate(items, start=1):
        if not isinstance(item, dict):
            continue
        candidate = _candidate_from_item(item, index, line_cursor)
        if candidate is None:
            continue
        candidates.append(candidate)
        line_cursor = candidate.source_line_end + 1

    if not candidates and not allow_empty:
        raise ValueError("LLM split output contains no usable questions")
    return candidates


def _parse_route_decision(data: Any, *, page_no: int) -> SplitRouteDecision:
    """解析页面路由模型输出。

    参数:
    data: 大模型返回的路由 JSON。
    page_no: 当前页码。

    返回:
    规范化后的页面路由决策。

    异常:
    ValueError: 输出不是对象。
    """
    if not isinstance(data, dict):
        raise ValueError("LLM route output must be an object")
    risk = str(data.get("risk_level") or "high").strip().lower()
    if risk not in {"low", "high"}:
        risk = "high"
    return SplitRouteDecision(
        page_no=page_no,
        has_questions=bool(data.get("has_questions")),
        risk_level=risk,
        likely_cross_page=bool(data.get("likely_cross_page")),
        image_dense=bool(data.get("image_dense")),
        reason=str(data.get("reason") or "").strip(),
    )


def _rule_route_decision(page_no: int, page_text: str, next_page: str) -> SplitRouteDecision:
    """用规则兜底判断页面切题路由。

    参数:
    page_no: 当前页码。
    page_text: 当前页 Markdown。
    next_page: 下一页 Markdown。

    返回:
    基于题号、题型信号、图片密度和跨页迹象的路由决策。
    """
    rule_candidates = split_markdown(page_text)
    image_count = len(re.findall(r"!\[[^\]]*\]\(", page_text))
    has_question_signal = bool(
        rule_candidates
        or re.search(r"(?:^|\n)\s*(?:\d{1,3}[.、．)]|例\s*\d*|变式\s*\d*)", page_text)
        or re.search(r"（\s*）|\(\s*\)|____|求证|证明|解答", page_text)
    )
    likely_cross_page = bool(
        has_question_signal
        and next_page
        and not re.search(r"(?:【\s*答案\s*】|答案\s*[:：]|【\s*解析\s*】|解析\s*[:：])", page_text)
        and re.search(r"(?:^|\n)\s*(?:【\s*答案\s*】|答案\s*[:：]|【\s*解析\s*】|解析\s*[:：])", next_page)
    )
    risk = "high" if image_count >= 3 or likely_cross_page else "low"
    return SplitRouteDecision(
        page_no=page_no,
        has_questions=has_question_signal,
        risk_level=risk,
        likely_cross_page=likely_cross_page,
        image_dense=image_count >= 3,
        reason="rule_router",
    )


async def _route_page(
    *,
    page_no: int,
    page_text: str,
    next_page: str,
) -> tuple[SplitRouteDecision, LlmCallMetrics | None]:
    """获取单页切题路由决策。

    参数:
    page_no: 当前页码。
    page_text: 当前页 Markdown。
    next_page: 下一页 Markdown。

    返回:
    路由决策和可选的大模型调用指标。
    """
    if not settings.LLM_SPLIT_ROUTER_ENABLED:
        return _rule_route_decision(page_no, page_text, next_page), None
    prompt = _build_router_prompt(page_no=page_no, current_page=page_text, next_page=next_page)
    usage_extra = {"route_stage": "router", "page_no": page_no}
    data, metrics = await _call_llm_split(
        prompt,
        model=settings.LLM_SPLIT_ROUTER_MODEL or settings.LLM_MODEL,
        system_prompt=_ROUTER_SYSTEM_PROMPT,
        usage_extra=usage_extra,
    )
    decision = _parse_route_decision(data, page_no=page_no)
    metrics_usage = dict(metrics.usage_json or {})
    metrics_usage.update(
        {
            "route_decision": decision.route,
            "risk_level": decision.risk_level,
            "likely_cross_page": decision.likely_cross_page,
            "image_dense": decision.image_dense,
            "route_reason": decision.reason,
        }
    )
    metrics = LlmCallMetrics(**{**metrics.__dict__, "usage_json": metrics_usage})
    return decision, metrics


async def _build_split_chunks(
    pages: list[tuple[int, str]],
    on_llm_call: Callable[[dict[str, Any]], None] | None = None,
    on_page_done: Callable[[int, int], None] | None = None,
) -> list[SplitChunk]:
    """按页路由结果构建切题分块。

    参数:
    pages: 页码和页面 Markdown 列表。
    on_llm_call: 大模型路由调用日志回调。
    on_page_done: 页级路由进度回调。

    返回:
    需要进入切题模型的页面分块列表。
    """
    decisions: list[tuple[tuple[int, str], SplitRouteDecision]] = []
    for position, (page_no, page_text_raw) in enumerate(pages):
        # 先做页级路由：跳过非题页，把高风险/跨页/图片密集页拆成更小 chunk。
        # 这样可以降低模型把目录、知识总结或下一页题目误切进来的概率。
        page_text = page_text_raw.strip()
        if not page_text:
            if on_page_done:
                on_page_done(position + 1, len(pages))
            continue
        next_page = pages[position + 1][1].strip() if position + 1 < len(pages) else ""
        try:
            decision, metrics = await _route_page(
                page_no=page_no,
                page_text=page_text,
                next_page=next_page,
            )
        except LlmSplitCallError as exc:
            if on_llm_call:
                on_llm_call(exc.metrics.to_log_dict(stage="split_routing", page_no=page_no))
            raise RuntimeError(f"LLM split routing failed page={page_no}: {exc.original}") from exc
        except Exception as exc:
            raise RuntimeError(f"LLM split routing failed page={page_no}: {exc}") from exc
        if metrics and on_llm_call:
            on_llm_call(metrics.to_log_dict(stage="split_routing", page_no=page_no))
        if decision.route == "skip_non_question":
            if on_page_done:
                on_page_done(position + 1, len(pages))
            continue
        decisions.append(((page_no, page_text), decision))
        if on_page_done:
            on_page_done(position + 1, len(pages))

    if not decisions:
        return []
    if len(decisions) <= 3 and all(decision.route == "normal" for _, decision in decisions):
        # 少量连续普通页合并一次请求，减少 LLM 调用次数。
        return [SplitChunk([page for page, _ in decisions], "normal")]

    chunks: list[SplitChunk] = []
    normal_buffer: list[tuple[int, str]] = []

    def flush_normal() -> None:
        """把连续普通页缓冲区切成最多两页一组的分块。"""
        nonlocal normal_buffer
        while normal_buffer:
            chunk_pages = normal_buffer[:2]
            chunks.append(SplitChunk(chunk_pages, "normal"))
            normal_buffer = normal_buffer[2:]

    for page, decision in decisions:
        if decision.route == "normal":
            normal_buffer.append(page)
            if len(normal_buffer) >= 2:
                flush_normal()
            continue
        flush_normal()
        chunks.append(SplitChunk([page], decision.route))
    flush_normal()
    return chunks


async def split_markdown_with_llm(markdown_text: str) -> list[QuestionCandidate]:
    """用大模型对整篇 Markdown 切题。

    参数:
    markdown_text: MinerU 输出的完整 Markdown。

    返回:
    切题候选列表。

    说明:
    生产环境必须可调用大模型；测试环境可通过 E2E_TEST 使用规则切题保持结果稳定。
    """
    rule_candidates = split_markdown(markdown_text)
    if os.environ.get("E2E_TEST"):
        return rule_candidates
    if not settings.LLM_API_URL:
        raise RuntimeError("LLM_API_URL not configured")

    prompt = _build_prompt(markdown_text, rule_candidates)
    started_at = time.perf_counter()
    data, _metrics = _unpack_llm_call_result(
        await _call_llm_split(prompt),
        prompt,
        started_at,
    )
    candidates = _parse_llm_questions(data)
    logger.info(
        "LLM split produced %d candidates (rule context had %d)",
        len(candidates),
        len(rule_candidates),
    )
    return candidates


async def split_pages_with_llm(
    pages: list[tuple[int, str]],
    fallback_markdown: str,
    on_page_done: Callable[[int, int], None] | None = None,
    on_llm_call: Callable[[dict[str, Any]], None] | None = None,
) -> list[QuestionCandidate]:
    """按页面分块调用大模型切题，避免提示词过长。

    参数:
    pages: 真实页码和页面 Markdown 组成的列表；没有文本块的页可能不存在。
    fallback_markdown: 测试或兜底规则切题使用的完整 Markdown。
    on_page_done: 页级路由完成回调，用于更新进度。
    on_llm_call: 大模型调用日志回调，用于保存用量和错误。

    返回:
    带全局行号和页码范围的候选题列表。

    说明:
    页码必须使用 pages 中携带的真实页码，不能用列表下标替代。
    """
    if os.environ.get("E2E_TEST"):
        return split_markdown(fallback_markdown)
    if not settings.LLM_API_URL:
        raise RuntimeError("LLM_API_URL not configured")

    all_candidates: list[QuestionCandidate] = []
    failed_chunks = 0
    chunks = await _build_split_chunks(
        pages,
        on_llm_call=on_llm_call,
        on_page_done=on_page_done,
    )

    for chunk_index, chunk in enumerate(chunks, start=1):
        # 每个 chunk 都带规则切题结果作为参考，但最终以 LLM 输出为准；
        # LLM 空结果时才退回规则切题，LLM 调用失败则让整个切题阶段失败。
        rule_candidates = split_markdown(chunk.markdown)
        prompt = _build_chunk_prompt(chunk, rule_candidates)
        usage_extra = {
            "route_decision": chunk.route,
            "chunk_page_start": chunk.page_start,
            "chunk_page_end": chunk.page_end,
            "chunk_size_pages": len(chunk.pages),
            "chunk_index": chunk_index,
            "chunk_count": len(chunks),
        }
        try:
            started_at = time.perf_counter()
            data, metrics = _unpack_llm_call_result(
                await _call_llm_split(
                    prompt,
                    model=settings.LLM_SPLIT_MODEL or settings.LLM_MODEL,
                    usage_extra=usage_extra,
                ),
                prompt,
                started_at,
            )
            if on_llm_call:
                on_llm_call(metrics.to_log_dict(stage="splitting", page_no=chunk.page_start))
            chunk_candidates = _parse_llm_questions(data, allow_empty=True)
            if not chunk_candidates:
                chunk_candidates = split_markdown(chunk.markdown)
                if not chunk_candidates:
                    logger.info(
                        "LLM chunk split returned no questions pages=%s-%s, skipping chunk",
                        chunk.page_start,
                        chunk.page_end,
                    )
                    continue
                logger.warning(
                    "LLM chunk split returned no questions pages=%s-%s, falling back to rule split with %d candidates",
                    chunk.page_start,
                    chunk.page_end,
                    len(chunk_candidates),
                )
            logger.info(
                "LLM chunk split pages=%s-%s produced %d candidates (rule had %d)",
                chunk.page_start,
                chunk.page_end,
                len(chunk_candidates),
                len(rule_candidates),
            )
        except LlmSplitCallError as exc:
            failed_chunks += 1
            if on_llm_call:
                on_llm_call(exc.metrics.to_log_dict(stage="splitting", page_no=chunk.page_start))
            raise RuntimeError(
                f"LLM chunk split failed pages={chunk.page_start}-{chunk.page_end}: {exc.original}"
            ) from exc
        except Exception as exc:
            failed_chunks += 1
            raise RuntimeError(
                f"LLM chunk split failed pages={chunk.page_start}-{chunk.page_end}: {exc}"
            ) from exc

        line_offset = sum(
            # source_line_* 需要映射回整份文档的行号，便于后续绑定和人工排查。
            page_text.strip().count("\n") + 1
            for page_no, page_text in pages
            if page_no < chunk.page_start and page_text.strip()
        )
        for candidate in chunk_candidates:
            local_start = candidate.source_line_start
            local_end = candidate.source_line_end
            candidate.source_line_start = line_offset + local_start
            candidate.source_line_end = line_offset + local_end
            candidate.source_page_start = chunk.page_start
            candidate.source_page_end = chunk.page_end
            all_candidates.append(candidate)

    logger.info(
        "LLM chunk split produced %d total candidates (%d failed chunks)",
        len(all_candidates),
        failed_chunks,
    )
    if not all_candidates:
        raise RuntimeError("LLM page split produced no questions in the whole document")
    return all_candidates
