"""Normalize browser payload input into parser-compatible ZJW HTML."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from html import escape
from typing import Any, Mapping

from bs4 import BeautifulSoup

from app.services.zjw.html_sanitizer import sanitize_html_fragment
from app.services.zjw.url_rules import (
    UnsupportedSourceUrl,
    UrlClassification,
    require_detail_url,
)


MAX_PAYLOAD_QUESTIONS = 200


@dataclass(frozen=True)
class AdaptedPayload:
    """Browser payload converted to safe parser input."""

    source_url: str
    source_site: str
    title: str | None
    document_type: str
    split_strategy: str
    html: str
    question_count: int
    asset_urls: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)


class BrowserPayloadError(ValueError):
    """Raised when a browser payload is invalid before API handling exists."""


def adapt_browser_payload(payload: Mapping[str, Any]) -> AdaptedPayload:
    """Validate and normalize a browser payload for ``parse_zjw_html``."""

    source_url = str(payload.get("source_url") or "").strip()
    classification = require_detail_url(source_url, browser_payload=True)
    normalized_url = classification.normalized_url or source_url

    title = _optional_text(payload.get("title"))
    document_type = _document_type(payload.get("document_type"))
    split_strategy = _split_strategy(payload.get("split_strategy"), document_type)
    questions = list(payload.get("questions") or [])
    if not questions:
        raise BrowserPayloadError("浏览器 payload 至少需要包含一道题")
    if len(questions) > MAX_PAYLOAD_QUESTIONS:
        raise BrowserPayloadError("浏览器 payload 题目数量超过上限")

    paper_html = _strip_question_nodes(str(payload.get("paper_html") or ""))
    sanitized_paper = sanitize_html_fragment(paper_html, base_url=normalized_url)
    assets = list(sanitized_paper.asset_urls)
    warnings = list(sanitized_paper.warnings)
    question_html = []
    for index, question in enumerate(questions, start=1):
        rendered, question_assets, question_warnings = _render_question(
            question,
            order=index,
            paper_source=classification,
        )
        question_html.append(rendered)
        assets.extend(question_assets)
        warnings.extend(question_warnings)

    title_html = f"<h1>{escape(title)}</h1>" if title else ""
    normalized_html = (
        '<main class="zjw-paper" '
        f'data-source-url="{escape(normalized_url, quote=True)}" '
        f'data-document-type="{escape(document_type, quote=True)}">'
        f"{title_html}{sanitized_paper.html}{''.join(question_html)}</main>"
    )
    return AdaptedPayload(
        source_url=normalized_url,
        source_site=classification.source_site,
        title=title,
        document_type=document_type,
        split_strategy=split_strategy,
        html=normalized_html,
        question_count=len(question_html),
        asset_urls=_dedupe(assets),
        warnings=warnings,
    )


def _render_question(
    question: Any,
    *,
    order: int,
    paper_source: UrlClassification,
) -> tuple[str, list[str], list[str]]:
    if not isinstance(question, Mapping):
        raise BrowserPayloadError("题目 payload 必须是对象")
    source_url = _optional_text(question.get("source_url")) or paper_source.normalized_url
    if source_url:
        try:
            question_source = require_detail_url(source_url, browser_payload=True)
        except UnsupportedSourceUrl as exc:
            raise BrowserPayloadError(
                "题目级 source_url 必须是受支持的同站详情页"
            ) from exc
        if question_source.source_site != paper_source.source_site:
            raise BrowserPayloadError("题目级 source_url 必须与整页 source_url 同站")

    content = sanitize_html_fragment(str(question.get("content_html") or ""), base_url=source_url)
    answer = sanitize_html_fragment(str(question.get("answer_html") or ""), base_url=source_url)
    solution = sanitize_html_fragment(str(question.get("solution_html") or ""), base_url=source_url)
    question_no = _optional_text(question.get("question_no")) or str(order)
    attrs = {
        "class": "zjw-question",
        "data-no": question_no,
        "data-type": _optional_text(question.get("question_type_source")),
        "data-difficulty": _decimal_text(question.get("difficulty_coefficient")),
        "data-knowledge": ",".join(str(item) for item in question.get("knowledge_points") or []),
        "data-question-id": _optional_text(question.get("external_question_id")),
    }
    attr_text = " ".join(
        f'{name}="{escape(value, quote=True)}"'
        for name, value in attrs.items()
        if value is not None and value != ""
    )
    html = (
        f"<article {attr_text}>{content.html}"
        f'<div class="answer">{answer.html}</div>'
        f'<div class="solution">{solution.html}</div>'
        "</article>"
    )
    assets = content.asset_urls + answer.asset_urls + solution.asset_urls
    warnings = content.warnings + answer.warnings + solution.warnings
    return html, assets, warnings


def _document_type(value: Any) -> str:
    text = _optional_text(value) or "pure_paper"
    if text not in {"pure_paper", "handout"}:
        raise BrowserPayloadError("document_type 只能是 pure_paper 或 handout")
    return text


def _split_strategy(value: Any, document_type: str) -> str:
    text = _optional_text(value) or ("llm" if document_type == "handout" else "rule")
    if document_type == "pure_paper" and text != "rule":
        raise BrowserPayloadError("pure_paper 只能使用 rule 切题策略")
    if document_type == "handout" and text not in {"llm", "hybrid", "rule"}:
        raise BrowserPayloadError("handout 切题策略不支持")
    return text


def _strip_question_nodes(html: str) -> str:
    """Remove duplicated question DOM from paper_html before parser ingestion."""

    if not html:
        return ""
    soup = BeautifulSoup(html, "html.parser")
    selectors = (
        ".zjw-question",
        "article[data-no]",
        "article[data-question-id]",
        "[data-question-id]",
    )
    for node in soup.select(",".join(selectors)):
        node.decompose()
    return str(soup)


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _decimal_text(value: Any) -> str | None:
    if value is None or value == "":
        return None
    return str(Decimal(str(value)))


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value in seen:
            continue
        seen.add(value)
        result.append(value)
    return result
