"""MinerU 产物完整性与硬质量门禁。"""

from __future__ import annotations

import json
from pathlib import PurePosixPath
import re

from app.pipeline.mineru_client import MinerUResult
from app.services.imports.stages.prepare_pdf import ImportStageError


_IMAGE_RE = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")
_TRUNCATION_RE = re.compile(r"(?:\.\.\.|…|未完待续)\s*$")


def validate_mineru_result(result: MinerUResult, *, pdf_page_count: int) -> dict:
    markdown_path = result.markdown_path
    content_path = result.content_list_path
    if not markdown_path or not markdown_path.is_file() or not content_path or not content_path.is_file():
        raise ImportStageError("MINERU_OUTPUT_INCOMPLETE", "MinerU 输出缺少 Markdown 或结构化 JSON")
    try:
        markdown = markdown_path.read_text(encoding="utf-8")
        content = json.loads(content_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ImportStageError("MINERU_OUTPUT_INCOMPLETE", "MinerU 输出损坏") from exc
    if len(markdown.strip()) < 12 or not isinstance(content, list) or not content:
        raise ImportStageError("MINERU_OUTPUT_INCOMPLETE", "MinerU 输出内容不完整")
    pages = _page_numbers(content)
    if not pages or min(pages) < 1 or max(pages) > pdf_page_count or pages != set(range(1, pdf_page_count + 1)):
        raise ImportStageError("MINERU_QUALITY_FAILED", "MinerU 页码覆盖不完整")
    if _TRUNCATION_RE.search(markdown.rstrip()):
        raise ImportStageError("MINERU_QUALITY_FAILED", "MinerU Markdown 疑似被截断")
    if markdown.count("$") % 2 or markdown.count("\\[") != markdown.count("\\]"):
        raise ImportStageError("MINERU_QUALITY_FAILED", "MinerU 公式引用损坏")
    image_count = 0
    for raw_reference in _IMAGE_RE.findall(markdown):
        reference = raw_reference.split()[0].strip("<>")
        path = PurePosixPath(reference)
        if path.is_absolute() or ".." in path.parts or ":" in reference:
            raise ImportStageError("MINERU_QUALITY_FAILED", "MinerU 图片引用路径不安全")
        target = (result.asset_dir or markdown_path.parent).joinpath(*path.parts)
        if not target.is_file():
            raise ImportStageError("MINERU_QUALITY_FAILED", "MinerU 图片引用不存在")
        image_count += 1
    return {
        "markdown_chars": len(markdown),
        "content_items": len(content),
        "covered_pages": sorted(pages),
        "pdf_pages": pdf_page_count,
        "image_count": image_count,
        "formula_markers": markdown.count("$") // 2,
    }


def _page_numbers(content: list) -> set[int]:
    pages: set[int] = set()
    for page_index, item in enumerate(content):
        if isinstance(item, list):
            if item:
                pages.add(page_index + 1)
            continue
        if not isinstance(item, dict):
            continue
        raw = item.get("page_idx", item.get("page_index", item.get("page_no")))
        if isinstance(raw, int):
            pages.add(raw if raw >= 1 and "page_no" in item else raw + 1)
    return pages
