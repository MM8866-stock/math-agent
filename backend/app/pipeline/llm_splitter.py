"""LLM-backed question splitter for MinerU Markdown.

The rule splitter is still used as a fallback and as context for the LLM. The
LLM output becomes the final draft source only when it returns a valid question
array.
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


@dataclass(frozen=True)
class LlmCallMetrics:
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
    def __init__(self, original: Exception, metrics: LlmCallMetrics):
        super().__init__(str(original))
        self.original = original
        self.metrics = metrics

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


def _rule_summary(candidates: list[QuestionCandidate]) -> str:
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


def _strip_code_fence(content: str) -> str:
    content = content.strip()
    if not content.startswith("```"):
        return content
    content = content.split("\n", 1)[-1]
    if content.endswith("```"):
        content = content[:-3]
    return content.strip()


def _extract_request_id(resp: httpx.Response, body: dict[str, Any]) -> str | None:
    return (
        resp.headers.get("x-request-id")
        or resp.headers.get("request-id")
        or resp.headers.get("x-openai-request-id")
        or body.get("id")
    )


def _extract_cached_tokens(usage: dict[str, Any]) -> int | None:
    details = usage.get("prompt_tokens_details")
    if isinstance(details, dict):
        value = details.get("cached_tokens")
        return int(value) if isinstance(value, int) else None
    return None


def _response_error_message(resp: httpx.Response, body: dict[str, Any] | None) -> str:
    if isinstance(body, dict):
        error = body.get("error")
        if isinstance(error, dict):
            message = error.get("message") or error.get("code") or resp.text
            return f"{resp.status_code} {message}"
    return f"{resp.status_code} {resp.text[:1000]}"


def _build_metrics(
    *,
    prompt: str,
    started_at: float,
    status_code: int | None,
    body: dict[str, Any] | None = None,
    request_id: str | None = None,
    error_message: str | None = None,
) -> LlmCallMetrics:
    usage = body.get("usage") if isinstance(body, dict) else None
    usage_json = usage if isinstance(usage, dict) else None
    return LlmCallMetrics(
        model=settings.LLM_MODEL,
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
    if isinstance(result, tuple) and len(result) == 2:
        data, metrics = result
        if isinstance(metrics, LlmCallMetrics):
            return data, metrics
    return result, _build_metrics(prompt=prompt, started_at=started_at, status_code=None)


async def _call_llm_split(prompt: str) -> tuple[dict[str, Any], LlmCallMetrics]:
    if os.environ.get("E2E_TEST"):
        raise RuntimeError("E2E_TEST skips LLM splitter")

    if not settings.LLM_API_URL:
        raise RuntimeError("LLM_API_URL not configured")

    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {settings.LLM_API_KEY}",
    }
    payload = {
        "model": settings.LLM_MODEL,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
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
                        if resp.status_code in LLM_RETRY_STATUS_CODES and attempt < LLM_MAX_ATTEMPTS:
                            continue
                        raise RuntimeError("; ".join(attempt_errors))
                    request_id = _extract_request_id(resp, body or {})
                    break
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    attempt_errors.append(f"attempt {attempt}: {exc}")
                    if attempt < LLM_MAX_ATTEMPTS:
                        continue
                    raise RuntimeError("; ".join(attempt_errors)) from exc
            if body is None:
                raise RuntimeError("; ".join(attempt_errors) or "LLM response body is empty")

        content = body["choices"][0]["message"]["content"]
        data = json.loads(_strip_code_fence(content))
        metrics = _build_metrics(
            prompt=prompt,
            started_at=started_at,
            status_code=status_code,
            body=body,
            request_id=request_id,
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
            started_at=started_at,
            status_code=resp.status_code if resp is not None else None,
            body=body,
            request_id=_extract_request_id(resp, body) if resp is not None and body else request_id,
            error_message=str(exc),
        )
        raise LlmSplitCallError(exc, metrics) from exc


def _coerce_question_no(value: Any) -> int | None:
    if value is None or value == "":
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        match = re.search(r"\d{1,3}", str(value))
        return int(match.group(0)) if match else None


def _coerce_options(value: Any) -> dict[str, str] | None:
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
    """Move inline teacher-edition answer/solution markers out of the stem."""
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

    # Remove answer/solution blocks only from the displayed stem. raw_markdown keeps traceability.
    repaired_stem = _INLINE_SOLUTION_PATTERN.sub("", repaired_stem)
    repaired_stem = _INLINE_ANSWER_PATTERN.sub("", repaired_stem)
    repaired_stem = _text_or_none(repaired_stem) or stem_text
    return repaired_stem, repaired_answer, repaired_solution


def _candidate_from_item(item: dict[str, Any], index: int, line_cursor: int) -> QuestionCandidate | None:
    raw_markdown = _text_or_none(item.get("raw_markdown"))
    stem_text = _text_or_none(item.get("stem_text")) or raw_markdown
    if not stem_text:
        return None

    options = _coerce_options(item.get("options_json"))
    answer_text = _text_or_none(item.get("answer_text"))
    solution_text = _text_or_none(item.get("solution_text"))
    question_type = str(item.get("question_type") or "").strip()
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
        question_no=_coerce_question_no(item.get("question_no")) or index,
        raw_markdown=raw_markdown,
        stem_text=stem_text,
        options_json=options,
        answer_text=answer_text,
        solution_text=solution_text,
        question_type=question_type,
        source_line_start=line_cursor,
        source_line_end=line_cursor + line_count - 1,
    )


def _parse_llm_questions(data: Any) -> list[QuestionCandidate]:
    items = data if isinstance(data, list) else data.get("questions") if isinstance(data, dict) else None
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

    if not candidates:
        raise ValueError("LLM split output contains no usable questions")
    return candidates


async def split_markdown_with_llm(markdown_text: str) -> list[QuestionCandidate]:
    """Split markdown with LLM when configured, otherwise fall back to rules."""
    rule_candidates = split_markdown(markdown_text)
    if os.environ.get("E2E_TEST") or not settings.LLM_API_URL:
        return rule_candidates

    prompt = _build_prompt(markdown_text, rule_candidates)
    try:
        started_at = time.perf_counter()
        data, _metrics = _unpack_llm_call_result(
            await _call_llm_split(prompt),
            prompt,
            started_at,
        )
        candidates = _parse_llm_questions(data)
        logger.info(
            "LLM split produced %d candidates (rule fallback had %d)",
            len(candidates),
            len(rule_candidates),
        )
        return candidates
    except Exception as exc:
        logger.warning("LLM split failed, falling back to rules: %r", exc)
        return rule_candidates


async def split_pages_with_llm(
    pages: list[tuple[int, str]],
    fallback_markdown: str,
    on_page_done: Callable[[int, int], None] | None = None,
    on_llm_call: Callable[[dict[str, Any]], None] | None = None,
) -> list[QuestionCandidate]:
    """Split page-by-page with LLM to avoid oversized prompts.

    `pages` carries real document page numbers as (page_no, markdown) pairs —
    pages without text blocks may be absent, so list position must never be
    used as a page number.
    """
    if os.environ.get("E2E_TEST") or not settings.LLM_API_URL:
        return split_markdown(fallback_markdown)

    all_candidates: list[QuestionCandidate] = []
    line_offset = 0
    failed_pages = 0

    for position, (page_no, page_markdown) in enumerate(pages):
        page_text = page_markdown.strip()
        if not page_text:
            if on_page_done:
                on_page_done(position + 1, len(pages))
            continue

        rule_candidates = split_markdown(page_text)
        next_page_no: int | None = None
        next_page = ""
        if position + 1 < len(pages):
            next_page_no = pages[position + 1][0]
            next_page = pages[position + 1][1].strip()
        prompt = _build_page_prompt(
            page_no=page_no,
            current_page=page_text,
            next_page=next_page,
            rule_candidates=rule_candidates,
        )
        try:
            started_at = time.perf_counter()
            data, metrics = _unpack_llm_call_result(
                await _call_llm_split(prompt),
                prompt,
                started_at,
            )
            if on_llm_call:
                on_llm_call(metrics.to_log_dict(stage="splitting", page_no=page_no))
            page_candidates = _parse_llm_questions(data)
            logger.info(
                "LLM page split page=%d produced %d candidates (rule had %d)",
                page_no,
                len(page_candidates),
                len(rule_candidates),
            )
        except LlmSplitCallError as exc:
            failed_pages += 1
            if on_llm_call:
                on_llm_call(exc.metrics.to_log_dict(stage="splitting", page_no=page_no))
            page_candidates = rule_candidates
            logger.warning(
                "LLM page split failed page=%d, falling back to page rules: %r",
                page_no,
                exc.original,
            )
        except Exception as exc:
            failed_pages += 1
            page_candidates = rule_candidates
            logger.warning(
                "LLM page split failed page=%d, falling back to page rules: %r",
                page_no,
                exc,
            )

        for candidate in page_candidates:
            local_start = candidate.source_line_start
            local_end = candidate.source_line_end
            candidate.source_line_start = line_offset + local_start
            candidate.source_line_end = line_offset + local_end
            candidate.source_page_start = page_no
            # Cross-page continuations are merged from the next text page's
            # context, so the binding window must cover that real page number.
            candidate.source_page_end = next_page_no if next_page_no is not None else page_no
            all_candidates.append(candidate)

        line_offset += page_text.count("\n") + 1
        if on_page_done:
            on_page_done(position + 1, len(pages))

    if all_candidates:
        logger.info(
            "LLM page split produced %d total candidates (%d failed pages)",
            len(all_candidates),
            failed_pages,
        )
        return all_candidates

    return split_markdown(fallback_markdown)
