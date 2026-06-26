"""切题流水线对外编排入口。"""

import logging
import os
import time
from collections.abc import Awaitable, Callable
from typing import Any

from app.config import settings
from app.pipeline.markdown_splitter import QuestionCandidate, split_markdown
from app.pipeline.splitting.llm_gateway import _call_llm_split, _unpack_llm_call_result
from app.pipeline.splitting.prompts import _build_chunk_prompt, _build_prompt
from app.pipeline.splitting.response_parser import _parse_llm_questions
from app.pipeline.splitting.routing import _build_split_chunks
from app.pipeline.splitting.types import LlmCallMetrics, LlmSplitCallError, SplitChunk

logger = logging.getLogger(__name__)

LlmSplitCall = Callable[..., Awaitable[tuple[dict[str, Any], LlmCallMetrics]]]
BuildChunksCall = Callable[..., Awaitable[list[SplitChunk]]]


async def split_markdown_with_llm(
    markdown_text: str,
    *,
    call_llm_split: LlmSplitCall = _call_llm_split,
) -> list[QuestionCandidate]:
    """用大模型对整篇 Markdown 切题。

    参数:
    markdown_text: MinerU 输出的完整 Markdown。
    call_llm_split: 切题大模型调用函数，兼容入口可替换。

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
        await call_llm_split(prompt),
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
    *,
    call_llm_split: LlmSplitCall = _call_llm_split,
    build_split_chunks: BuildChunksCall = _build_split_chunks,
) -> list[QuestionCandidate]:
    """按页面分块调用大模型切题，避免提示词过长。

    参数:
    pages: 真实页码和页面 Markdown 组成的列表；没有文本块的页可能不存在。
    fallback_markdown: 测试或兜底规则切题使用的完整 Markdown。
    on_page_done: 页级路由完成回调，用于更新进度。
    on_llm_call: 大模型调用日志回调，用于保存用量和错误。
    call_llm_split: 切题大模型调用函数，兼容入口可替换。
    build_split_chunks: 页面分块函数，兼容入口可替换。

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
    chunks = await build_split_chunks(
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
                await call_llm_split(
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

