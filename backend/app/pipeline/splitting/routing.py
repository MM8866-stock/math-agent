"""切题流水线的页级路由和页面分块。"""

import re
from collections.abc import Awaitable, Callable
from typing import Any

from app.config import settings
from app.pipeline.markdown_splitter import split_markdown
from app.pipeline.splitting.llm_gateway import _call_llm_split
from app.pipeline.splitting.prompts import _ROUTER_SYSTEM_PROMPT, _build_router_prompt
from app.pipeline.splitting.response_parser import _parse_route_decision
from app.pipeline.splitting.types import LlmCallMetrics, LlmSplitCallError, SplitChunk, SplitRouteDecision

RoutePageCall = Callable[..., Awaitable[tuple[SplitRouteDecision, LlmCallMetrics | None]]]
LlmSplitCall = Callable[..., Awaitable[tuple[dict[str, Any], LlmCallMetrics]]]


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
    call_llm_split: LlmSplitCall = _call_llm_split,
) -> tuple[SplitRouteDecision, LlmCallMetrics | None]:
    """获取单页切题路由决策。

    参数:
    page_no: 当前页码。
    page_text: 当前页 Markdown。
    next_page: 下一页 Markdown。
    call_llm_split: 切题大模型调用函数，测试或兼容入口可替换。

    返回:
    路由决策和可选的大模型调用指标。
    """
    if not settings.LLM_SPLIT_ROUTER_ENABLED:
        return _rule_route_decision(page_no, page_text, next_page), None
    prompt = _build_router_prompt(page_no=page_no, current_page=page_text, next_page=next_page)
    usage_extra = {"route_stage": "router", "page_no": page_no}
    data, metrics = await call_llm_split(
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
    route_page: RoutePageCall = _route_page,
) -> list[SplitChunk]:
    """按页路由结果构建切题分块。

    参数:
    pages: 页码和页面 Markdown 列表。
    on_llm_call: 大模型路由调用日志回调。
    on_page_done: 页级路由进度回调。
    route_page: 页级路由函数，兼容入口可替换以承接猴子补丁。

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
            decision, metrics = await route_page(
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

