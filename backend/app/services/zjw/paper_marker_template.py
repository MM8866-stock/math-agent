"""Build marker-aware printable HTML for ZJW paper PDFs."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from html import escape
import re
from typing import Any

from app.services.zjw.parser import ParsedPaper, ParsedSourceQuestion, parse_zjw_html


MARKER_VERSION = "zjw-question-markers-v2"
_TOKEN_SAFE_RE = re.compile(r"[^0-9A-Za-z_.:-]+")


@dataclass(frozen=True)
class MarkedPaperHtml:
    """Printable HTML plus non-sensitive marker summary."""

    html: str
    question_count: int
    marker_version: str
    markers: list[dict[str, str | int | None]]


def build_marked_paper_html(
    source_html: str,
    *,
    source_url: str | None,
    paper_external_id: str | None,
) -> MarkedPaperHtml | None:
    """Render parsed ZJW questions into a stable, marker-aware print template.

    Returns ``None`` when the source page cannot be split into parsed questions;
    callers should then fall back to rendering the original source HTML.
    """

    paper = parse_zjw_html(source_html, source_url=source_url)
    if not paper.questions:
        return None
    markers = [_marker_payload(question, paper_external_id) for question in paper.questions]
    return MarkedPaperHtml(
        html=_render_template(paper, markers),
        question_count=len(paper.questions),
        marker_version=MARKER_VERSION,
        markers=markers,
    )


def _render_template(
    paper: ParsedPaper,
    markers: list[dict[str, str | int | None]],
) -> str:
    title = paper.title or "组卷网试卷"
    source = paper.source_site or "zujuan.xkw.com"
    question_blocks = "\n".join(
        _render_question(question, marker)
        for question, marker in zip(paper.questions, markers, strict=True)
    )
    return f"""<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<title>{escape(title)}</title>
<style>
  @page {{ size: A4; margin: 14mm 12mm 16mm; }}
  * {{ box-sizing: border-box; }}
  body {{
    margin: 0;
    color: #111827;
    background: #ffffff;
    font-family: "Microsoft YaHei", "Noto Sans CJK SC", "PingFang SC", sans-serif;
    font-size: 13px;
    line-height: 1.65;
  }}
  .ma-paper-header {{
    margin: 0 0 16px;
    padding: 0 0 10px;
    border-bottom: 2px solid #1f2937;
  }}
  .ma-paper-header h1 {{ margin: 0 0 4px; font-size: 20px; line-height: 1.35; }}
  .ma-paper-meta {{ color: #64748b; font-size: 11px; }}
  .ma-question-block {{
    break-inside: avoid;
    page-break-inside: avoid;
    margin: 0 0 14px;
    padding: 10px 12px 12px;
    border: 1.5px solid #94a3b8;
    border-radius: 8px;
    background: #ffffff;
  }}
  .ma-question-title {{
    margin: 2px 0 8px;
    padding: 4px 8px;
    border-left: 4px solid #2563eb;
    background: #eff6ff;
    color: #1e3a8a;
    font-weight: 700;
  }}
  .ma-question-meta {{ color: #475569; font-weight: 500; }}
  .ma-question-content :is(p, div) {{ margin-top: 0; }}
  .ma-question-content img {{ max-width: 100%; height: auto; }}
  .ma-answer, .ma-solution {{
    margin-top: 8px;
    padding: 7px 9px;
    border-left: 3px solid #cbd5e1;
    background: #f8fafc;
  }}
  .ma-answer-title, .ma-solution-title {{
    margin-bottom: 3px;
    color: #334155;
    font-weight: 700;
  }}
  .ma-marker {{
    margin: 0 0 3px;
    padding: 2px 5px;
    color: #0f172a;
    background: #e2e8f0;
    border-left: 3px solid #475569;
    font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
    font-size: 10px;
    font-weight: 700;
    line-height: 1.35;
    letter-spacing: .04em;
  }}
  table {{ border-collapse: collapse; max-width: 100%; }}
  td, th {{ border: 1px solid #cbd5e1; padding: 2px 4px; }}
</style>
</head>
<body data-marker-version="{MARKER_VERSION}">
<header class="ma-paper-header">
  <h1>{escape(title)}</h1>
  <div class="ma-paper-meta">来源：{escape(source)} ｜ 题块标记：{MARKER_VERSION} ｜ 题目数：{len(paper.questions)}</div>
</header>
<main>
{question_blocks}
</main>
</body>
</html>"""


def _render_question(
    question: ParsedSourceQuestion,
    marker: dict[str, str | int | None],
) -> str:
    begin_marker = _marker_line("MAQBEGIN", marker)
    end_marker = _marker_line("MAQEND", {"order": marker["order"]})
    title_parts = [f"题目 {marker['order']}"]
    if question.display_question_no:
        title_parts.append(f"题号 {question.display_question_no}")
    if question.external_question_id:
        title_parts.append(f"组卷网题ID {_safe_token(question.external_question_id)}")
    if question.question_type_source:
        title_parts.append(question.question_type_source)
    if question.difficulty_hint:
        title_parts.append(question.difficulty_hint)
    if question.section_title:
        title_parts.append(question.section_title)
    answer = _optional_section("ma-answer", "参考答案", question.answer_html)
    solution = _optional_section("ma-solution", "解析", question.solution_html)
    return f"""<article class="ma-question-block" data-source-order="{marker['order']}" data-question-no="{escape(str(question.display_question_no or ''))}" data-external-question-id="{escape(str(question.external_question_id or ''))}">
  <div class="ma-marker">{escape(begin_marker)}</div>
  <div class="ma-question-title">【题目标记】{escape(' ｜ '.join(title_parts))}</div>
  <div class="ma-question-content">{question.content_html}</div>
  {answer}
  {solution}
  <div class="ma-marker">{escape(end_marker)}</div>
</article>"""


def _optional_section(class_name: str, label: str, html: str | None) -> str:
    if not html:
        return ""
    safe_label = escape(label)
    return (
        f'<section class="{class_name}">'
        f'<div class="{class_name}-title">{safe_label}</div>'
        f"{html}"
        "</section>"
    )


def _marker_payload(
    question: ParsedSourceQuestion,
    paper_external_id: str | None,
) -> dict[str, str | int | None]:
    return {
        "order": question.source_order,
        "no": _safe_token(question.display_question_no),
        "external": _safe_token(question.external_question_id),
        "paper": _safe_token(paper_external_id),
        "type": _safe_token(question.question_type_norm),
    }


def _marker_line(marker: str, payload: dict[str, Any]) -> str:
    parts = [marker]
    for key, value in payload.items():
        if value is None or value == "":
            continue
        parts.append(f"{key}={value}")
    return " ".join(parts)


def _safe_token(value: object) -> str | None:
    if value is None:
        return None
    if isinstance(value, Decimal):
        value = str(value)
    token = _TOKEN_SAFE_RE.sub("_", str(value).strip()).strip("._:-")
    return token[:128] or None
