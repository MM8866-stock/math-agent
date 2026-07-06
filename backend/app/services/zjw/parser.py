"""Parse ZJW HTML into source-paper and source-question structures."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
import hashlib
import html as html_lib
import re
from typing import Any

from bs4 import BeautifulSoup
from bs4.element import Tag

from app.services.content_hash import normalize_question_text
from app.services.zjw.html_sanitizer import sanitize_html_fragment
from app.services.zjw.selector_profiles import DEFAULT_SELECTOR_PROFILE, SelectorProfile
from app.services.zjw.url_rules import source_site_from_url


PARSER_VERSION = DEFAULT_SELECTOR_PROFILE.version
QUESTION_ENTRY_RE = re.compile(
    r"(?P<no>\d{1,3})[\.．、]?\s*(?P<body>.*?)(?=(?:\s|。|；|;)?\d{1,3}[\.．、]|$)"
)


@dataclass(frozen=True)
class DetailTableRow:
    """One parsed detail-table row."""

    question_range: str
    question_numbers: list[int]
    question_type: str | None
    difficulty_text: str | None
    knowledge_points: list[str]
    remark: str | None


@dataclass(frozen=True)
class ParsedSourceQuestion:
    """One source question parsed from a ZJW HTML page."""

    source_order: int
    source_url: str
    source_version: int
    is_current: bool
    external_question_id: str | None
    question_no: str | None
    question_no_norm: int | None
    display_question_no: str | None
    section_title: str | None
    question_type_source: str | None
    question_type_norm: str
    difficulty_coefficient: Decimal | None
    difficulty_hint: str | None
    knowledge_points: list[str]
    remark: str | None
    content_html: str
    answer_html: str | None
    solution_html: str | None
    raw_text: str
    dom_hash: str
    text_hash: str
    metadata: dict[str, Any]
    quality_flags: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class ParsedPaper:
    """Parsed ZJW source paper."""

    title: str | None
    source_site: str
    source_url: str | None
    document_type: str
    split_strategy: str
    parser_version: str
    questions: list[ParsedSourceQuestion]
    detail_table_rows: list[DetailTableRow]
    quality_flags: list[str] = field(default_factory=list)


def parse_zjw_html(
    html: str,
    *,
    source_url: str | None = None,
    source_version: int = 1,
    profile: SelectorProfile = DEFAULT_SELECTOR_PROFILE,
) -> ParsedPaper:
    """Parse one source HTML page into a source-paper object."""

    soup = BeautifulSoup(html, "html.parser")
    paper_root = _first_selected(soup, profile.paper_selector) or soup
    title = _parse_title(soup, paper_root)
    document_type = _get_attr(paper_root, "data-document-type") or _get_attr(
        soup.body, "data-document-type"
    )
    document_type = document_type or "pure_paper"
    split_strategy = "llm" if document_type == "handout" else "rule"
    resolved_source_url = source_url or _get_attr(paper_root, "data-source-url")
    source_site = (
        source_site_from_url(resolved_source_url)
        if resolved_source_url
        else (_get_attr(soup.body, "data-source-site") or "zujuan.xkw.com")
    )
    detail_rows = _parse_detail_table(soup, profile)
    detail_by_no = {
        question_no: row for row in detail_rows for question_no in row.question_numbers
    }
    concentrated_answers = _parse_entry_map(soup.select_one(".zjw-answer-section"))
    concentrated_solutions = _parse_entry_map(soup.select_one(".zjw-solution-section"))

    question_tags = soup.select(profile.question_selector)
    if not question_tags:
        question_tags = _fallback_real_site_question_tags(soup)

    questions: list[ParsedSourceQuestion] = []
    quality_flags: list[str] = []
    for order, question_tag in enumerate(question_tags, start=1):
        parsed = _parse_question(
            question_tag,
            order=order,
            source_url=resolved_source_url,
            source_version=source_version,
            detail_row=detail_by_no,
            concentrated_answers=concentrated_answers,
            concentrated_solutions=concentrated_solutions,
            profile=profile,
        )
        questions.append(parsed)

    if not questions:
        quality_flags.append("no_question_dom")

    return ParsedPaper(
        title=title,
        source_site=source_site,
        source_url=resolved_source_url,
        document_type=document_type,
        split_strategy=split_strategy,
        parser_version=profile.version,
        questions=questions,
        detail_table_rows=detail_rows,
        quality_flags=quality_flags,
    )


def _fallback_real_site_question_tags(soup: BeautifulSoup) -> list[Tag]:
    """Adapt current public ZJW detail-page DOM to the internal fixture shape."""

    fragments: list[str] = []
    for node in soup.select("section.exam-list .tk-quest-item.quesroot"):
        content_node = node.select_one(".exam-item__cnt")
        if not isinstance(content_node, Tag):
            continue
        question_text = content_node.get_text(" ", strip=True)
        question_no = _question_no_from_text(question_text)
        info_values = [item.get_text(" ", strip=True) for item in node.select(".left-msg .info-cnt")]
        question_type = info_values[0] if info_values else None
        difficulty = _difficulty_from_text(" ".join(info_values[1:]))
        knowledge = _real_site_knowledge_points(node)
        section_title = _real_site_section_title(node)
        attrs = {
            "class": "zjw-question",
            "data-question-id": _get_attr(node, "questionid") or "",
            "data-no": question_no or "",
            "data-type": question_type or "",
            "data-difficulty": difficulty or "",
            "data-knowledge": "；".join(knowledge),
        }
        attr_text = " ".join(
            f'{name}="{html_lib.escape(value, quote=True)}"'
            for name, value in attrs.items()
            if value
        )
        section_attr = html_lib.escape(section_title or "", quote=True)
        fragments.append(
            f'<section class="zjw-section" data-section="{section_attr}">'
            f"<article {attr_text}>{str(content_node)}</article>"
            "</section>"
        )
    fallback_soup = BeautifulSoup("\n".join(fragments), "html.parser")
    return [tag for tag in fallback_soup.select(".zjw-question") if isinstance(tag, Tag)]


def _question_no_from_text(value: str) -> str | None:
    match = re.match(r"\s*(\d{1,3})\s*[\.．、]", value or "")
    return match.group(1) if match else None


def _difficulty_from_text(value: str) -> str | None:
    match = re.search(r"\(([0-9]+(?:\.[0-9]+)?)\)", value or "")
    return match.group(1) if match else None


def _real_site_knowledge_points(node: Tag) -> list[str]:
    values: list[str] = []
    for item in node.select(".knowledge-name"):
        text = item.get("cname") or item.get_text(" ", strip=True)
        if text and text not in values:
            values.append(str(text).strip())
    return values


def _real_site_section_title(node: Tag) -> str | None:
    sec_list = node.find_parent("div", class_="sec-list")
    if not isinstance(sec_list, Tag):
        return None
    heading = sec_list.find_previous("h4", class_="sec-title")
    if not isinstance(heading, Tag):
        return None
    title_node = heading.find("span")
    title = title_node.get_text(" ", strip=True) if isinstance(title_node, Tag) else heading.get_text(" ", strip=True)
    return re.sub(r"^[一二三四五六七八九十]+[、.．]\s*", "", title).strip() or title


def map_difficulty_hint(value: Decimal | float | str | None) -> str | None:
    """Map source difficulty coefficient to internal hint labels."""

    coefficient = _to_decimal(value)
    if coefficient is None:
        return None
    if coefficient >= Decimal("0.80"):
        return "基础"
    if coefficient >= Decimal("0.55"):
        return "中等"
    return "拔高"


def _parse_question(
    question_tag: Tag,
    *,
    order: int,
    source_url: str | None,
    source_version: int,
    detail_row: dict[int, DetailTableRow],
    concentrated_answers: dict[int, str],
    concentrated_solutions: dict[int, str],
    profile: SelectorProfile,
) -> ParsedSourceQuestion:
    question_no = _get_attr(question_tag, "data-no")
    question_no_norm = _normalize_question_no(question_no)
    detail = detail_row.get(question_no_norm or -1)
    quality_flags: list[str] = []
    if not question_no:
        quality_flags.append("missing_question_no")
    elif question_no_norm is None:
        quality_flags.append("non_numeric_question_no")

    question_type_source = _get_attr(question_tag, "data-type")
    if detail and not question_type_source:
        question_type_source = detail.question_type
    question_type_norm = _normalize_question_type(question_type_source)
    difficulty = _to_decimal(_get_attr(question_tag, "data-difficulty"))
    if difficulty is None and detail:
        difficulty = _to_decimal(detail.difficulty_text)
    knowledge_points = _split_knowledge(_get_attr(question_tag, "data-knowledge"))
    remark = detail.remark if detail else None
    if detail:
        if not knowledge_points:
            knowledge_points = detail.knowledge_points
        if not question_type_source:
            question_type_source = detail.question_type

    answer_html = _extract_inline_html(question_tag, profile.answer_selector)
    solution_html = _extract_inline_html(question_tag, profile.solution_selector)
    if question_no_norm is not None:
        answer_html = answer_html or _wrap_text(concentrated_answers.get(question_no_norm))
        solution_html = solution_html or _wrap_text(concentrated_solutions.get(question_no_norm))
    if not answer_html:
        quality_flags.append("missing_answer")
    if not solution_html:
        quality_flags.append("missing_solution")

    content_html = _question_content_html(question_tag, profile)
    sanitized_content = sanitize_html_fragment(content_html, base_url=source_url)
    sanitized_answer = sanitize_html_fragment(answer_html, base_url=source_url) if answer_html else None
    sanitized_solution = (
        sanitize_html_fragment(solution_html, base_url=source_url) if solution_html else None
    )
    raw_text = _html_to_text(sanitized_content.html)
    text_hash = _sha256(normalize_question_text(raw_text))

    return ParsedSourceQuestion(
        source_order=order,
        source_url=source_url or "",
        source_version=source_version,
        is_current=True,
        external_question_id=_get_attr(question_tag, "data-question-id"),
        question_no=question_no,
        question_no_norm=question_no_norm,
        display_question_no=question_no,
        section_title=_find_section_title(question_tag),
        question_type_source=question_type_source,
        question_type_norm=question_type_norm,
        difficulty_coefficient=difficulty,
        difficulty_hint=map_difficulty_hint(difficulty),
        knowledge_points=knowledge_points,
        remark=remark,
        content_html=sanitized_content.html,
        answer_html=sanitized_answer.html if sanitized_answer else None,
        solution_html=sanitized_solution.html if sanitized_solution else None,
        raw_text=raw_text,
        dom_hash=_sha256(sanitized_content.html),
        text_hash=text_hash,
        metadata={
            "detail_table": detail.__dict__ if detail else None,
            "sanitizer_warnings": (
                sanitized_content.warnings
                + (sanitized_answer.warnings if sanitized_answer else [])
                + (sanitized_solution.warnings if sanitized_solution else [])
            ),
        },
        quality_flags=quality_flags
        + sanitized_content.warnings
        + (sanitized_answer.warnings if sanitized_answer else [])
        + (sanitized_solution.warnings if sanitized_solution else []),
    )


def _parse_title(soup: BeautifulSoup, paper_root: Tag | BeautifulSoup) -> str | None:
    title_node = paper_root.select_one("h1") if isinstance(paper_root, Tag) else None
    if title_node:
        return title_node.get_text(" ", strip=True)
    if soup.title:
        return soup.title.get_text(" ", strip=True)
    return None


def _parse_detail_table(soup: BeautifulSoup, profile: SelectorProfile) -> list[DetailTableRow]:
    rows: list[DetailTableRow] = []
    for tr in soup.select(f"{profile.detail_table_selector} tr"):
        cells = [cell.get_text(" ", strip=True) for cell in tr.select("td")]
        if len(cells) < 4:
            continue
        question_range = cells[0]
        rows.append(
            DetailTableRow(
                question_range=question_range,
                question_numbers=_expand_question_range(question_range),
                question_type=cells[1] or None,
                difficulty_text=cells[2] or None,
                knowledge_points=_split_knowledge(cells[3]),
                remark=cells[4] if len(cells) > 4 and cells[4] else None,
            )
        )
    return rows


def _parse_entry_map(section: Tag | None) -> dict[int, str]:
    if not section:
        return {}
    text = section.get_text(" ", strip=True)
    entries: dict[int, str] = {}
    for match in QUESTION_ENTRY_RE.finditer(text):
        body = match.group("body").strip()
        if not body:
            continue
        entries[int(match.group("no"))] = body.rstrip("。；; ")
    return entries


def _extract_inline_html(question_tag: Tag, selector: str) -> str | None:
    node = question_tag.select_one(selector)
    return str(node) if node else None


def _question_content_html(question_tag: Tag, profile: SelectorProfile) -> str:
    clone = BeautifulSoup(str(question_tag), "html.parser")
    for node in clone.select(f"{profile.answer_selector}, {profile.solution_selector}, .quality-warning"):
        node.decompose()
    first = clone.find(True)
    return str(first) if first else str(clone)


def _find_section_title(question_tag: Tag) -> str | None:
    section = question_tag.find_parent(class_="zjw-section")
    if isinstance(section, Tag):
        section_title = _get_attr(section, "data-section")
        if section_title:
            return section_title
        heading = section.find(["h2", "h3"])
        if heading:
            return heading.get_text(" ", strip=True)
    return None


def _normalize_question_type(value: str | None) -> str:
    text = (value or "").strip().lower()
    if text in {"choice", "single_choice"} or any(token in text for token in ("选择", "单选", "多选")):
        return "choice"
    if text in {"fill_blank", "blank"} or "填空" in text:
        return "fill_blank"
    if text in {"proof"} or "证明" in text:
        return "proof"
    if text in {"subjective", "solution"} or "解答" in text:
        return "subjective"
    return "unknown"


def _normalize_question_no(value: str | None) -> int | None:
    if not value:
        return None
    match = re.search(r"\d+", value)
    return int(match.group(0)) if match else None


def _expand_question_range(value: str) -> list[int]:
    numbers: list[int] = []
    for part in re.split(r"[,，、]\s*", value):
        range_match = re.fullmatch(r"(\d+)\s*[-~—]\s*(\d+)", part.strip())
        if range_match:
            start, end = (int(range_match.group(1)), int(range_match.group(2)))
            numbers.extend(range(start, end + 1))
            continue
        if part.strip().isdigit():
            numbers.append(int(part.strip()))
    return numbers


def _split_knowledge(value: str | None) -> list[str]:
    if not value:
        return []
    return [item.strip() for item in re.split(r"[,，;；、/]", value) if item.strip()]


def _to_decimal(value: Decimal | float | str | None) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError):
        return None


def _html_to_text(html: str) -> str:
    return BeautifulSoup(html or "", "html.parser").get_text(" ", strip=True)


def _wrap_text(value: str | None) -> str | None:
    return f"<div>{value}</div>" if value else None


def _get_attr(node: Tag | BeautifulSoup | None, attr: str) -> str | None:
    if not isinstance(node, Tag):
        return None
    value = node.get(attr)
    return str(value).strip() if value is not None and str(value).strip() else None


def _first_selected(soup: BeautifulSoup, selector_list: str) -> Tag | None:
    for selector in (item.strip() for item in selector_list.split(",") if item.strip()):
        node = soup.select_one(selector)
        if isinstance(node, Tag):
            return node
    return None


def _sha256(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()
