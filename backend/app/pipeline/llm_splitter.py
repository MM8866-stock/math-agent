"""基于大模型的 MinerU Markdown 切题器兼容入口。

生产环境中规则切题只作为提示词上下文；如果大模型调用失败，导入流程会失败，
避免静默生成低质量规则切题草稿。
"""

import json
import logging
import os
import re
import time
from collections.abc import Callable
from typing import Any

import httpx

from app.config import settings
from app.pipeline.markdown_splitter import QuestionCandidate, split_markdown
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

logger = logging.getLogger(__name__)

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
        # 每个 chunk 都带规则切题结果作为参考，但最终以 LLM 输出为准。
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
