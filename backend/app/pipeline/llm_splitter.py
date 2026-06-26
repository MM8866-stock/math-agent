"""基于大模型的 MinerU Markdown 切题器兼容入口。

生产环境中规则切题只作为提示词上下文；如果大模型调用失败，导入流程会失败，
避免静默生成低质量规则切题草稿。
"""

import json
from collections.abc import Callable
from typing import Any

import httpx

from app.config import settings
from app.pipeline.markdown_splitter import QuestionCandidate
from app.pipeline.splitting import llm_gateway as _llm_gateway
from app.pipeline.splitting.llm_gateway import (
    _build_metrics,
    _exception_message,
    _extract_cached_tokens,
    _extract_request_id,
    _response_error_message,
    _should_retry_llm_status,
    _strip_code_fence,
    _transport_error_message,
    _unpack_llm_call_result,
)
from app.pipeline.splitting.orchestrator import split_markdown_with_llm as _split_markdown_with_llm
from app.pipeline.splitting.orchestrator import split_pages_with_llm as _split_pages_with_llm
from app.pipeline.splitting.prompts import (
    _ROUTER_SYSTEM_PROMPT,
    _SYSTEM_PROMPT,
    _build_chunk_prompt,
    _build_page_prompt,
    _build_prompt,
    _build_router_prompt,
    _rule_summary,
)
from app.pipeline.splitting.response_parser import (
    _candidate_from_item,
    _clean_extracted_section,
    _coerce_options,
    _coerce_question_no,
    _first_present,
    _parse_llm_questions,
    _parse_route_decision,
    _repair_answer_solution_fields,
    _text_or_none,
)
from app.pipeline.splitting.routing import _build_split_chunks as _real_build_split_chunks
from app.pipeline.splitting.routing import _route_page as _real_route_page
from app.pipeline.splitting.routing import _rule_route_decision as _real_rule_route_decision
from app.pipeline.splitting.types import (
    LLM_FAST_FAIL_STATUS_CODES,
    LLM_MAX_ATTEMPTS,
    LLM_RETRY_DELAYS_SECONDS,
    LLM_RETRY_STATUS_CODES,
    PROMPT_VERSION,
    LlmCallMetrics,
    LlmSplitCallError,
    SplitChunk,
    SplitRouteDecision,
)

__all__ = [
    "LLM_FAST_FAIL_STATUS_CODES",
    "LLM_MAX_ATTEMPTS",
    "LLM_RETRY_DELAYS_SECONDS",
    "LLM_RETRY_STATUS_CODES",
    "PROMPT_VERSION",
    "LlmCallMetrics",
    "LlmSplitCallError",
    "SplitChunk",
    "SplitRouteDecision",
    "_SYSTEM_PROMPT",
    "_ROUTER_SYSTEM_PROMPT",
    "_build_chunk_prompt",
    "_build_metrics",
    "_build_page_prompt",
    "_build_prompt",
    "_build_router_prompt",
    "_build_split_chunks",
    "_call_llm_split",
    "_candidate_from_item",
    "_clean_extracted_section",
    "_coerce_options",
    "_coerce_question_no",
    "_exception_message",
    "_extract_cached_tokens",
    "_extract_request_id",
    "_first_present",
    "_parse_llm_questions",
    "_parse_route_decision",
    "_repair_answer_solution_fields",
    "_response_error_message",
    "_route_page",
    "_rule_route_decision",
    "_rule_summary",
    "_should_retry_llm_status",
    "_strip_code_fence",
    "_text_or_none",
    "_transport_error_message",
    "_unpack_llm_call_result",
    "httpx",
    "json",
    "settings",
    "split_markdown_with_llm",
    "split_pages_with_llm",
]


async def _call_llm_split(
    prompt: str,
    *,
    model: str | None = None,
    system_prompt: str = _SYSTEM_PROMPT,
    usage_extra: dict[str, Any] | None = None,
) -> tuple[dict[str, Any], LlmCallMetrics]:
    """调用切题大模型并保留旧模块猴子补丁兼容。

    参数:
    prompt: 用户提示词。
    model: 可选的覆盖模型名。
    system_prompt: 系统提示词。
    usage_extra: 要写入调用日志的业务上下文。

    返回:
    解析后的 JSON 对象和调用指标。
    """
    _llm_gateway.LLM_RETRY_DELAYS_SECONDS = LLM_RETRY_DELAYS_SECONDS
    _llm_gateway.LLM_RETRY_STATUS_CODES = LLM_RETRY_STATUS_CODES
    _llm_gateway.LLM_FAST_FAIL_STATUS_CODES = LLM_FAST_FAIL_STATUS_CODES
    return await _llm_gateway._call_llm_split(
        prompt,
        model=model,
        system_prompt=system_prompt,
        usage_extra=usage_extra,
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
    return _real_rule_route_decision(page_no, page_text, next_page)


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
    return await _real_route_page(
        page_no=page_no,
        page_text=page_text,
        next_page=next_page,
        call_llm_split=_call_llm_split,
    )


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
    return await _real_build_split_chunks(
        pages,
        on_llm_call=on_llm_call,
        on_page_done=on_page_done,
        route_page=_route_page,
    )


async def split_markdown_with_llm(markdown_text: str) -> list[QuestionCandidate]:
    """用大模型对整篇 Markdown 切题。

    参数:
    markdown_text: MinerU 输出的完整 Markdown。

    返回:
    切题候选列表。
    """
    return await _split_markdown_with_llm(
        markdown_text,
        call_llm_split=_call_llm_split,
    )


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
    """
    return await _split_pages_with_llm(
        pages,
        fallback_markdown,
        on_page_done=on_page_done,
        on_llm_call=on_llm_call,
        call_llm_split=_call_llm_split,
        build_split_chunks=_build_split_chunks,
    )
