"""MinerU 产物完整性与硬质量门禁。"""

from __future__ import annotations

import json
from pathlib import Path, PurePosixPath
import re
import stat

from app.pipeline.mineru_client import MinerUResult
from app.services.imports.stages.prepare_pdf import ImportStageError


_IMAGE_RE = re.compile(r"!\[[^\]]*\]\(([^)]+)\)")
_TRUNCATION_RE = re.compile(r"(?:\.\.\.|…|未完待续)\s*$")
_FORMULA_DELIMITER_RE = re.compile(r"(?<!\\)(?:\\\(|\\\)|\\\[|\\\]|\$)")
_MEANINGFUL_TYPES = {
    "text",
    "title",
    "paragraph",
    "equation",
    "formula",
    "interline_equation",
    "image",
    "figure",
    "table",
    "list",
}
_TEXT_KEYS = ("text", "content", "latex", "html", "caption")
_RICH_TEXT_CONTENT_KEYS = ("paragraph_content", "title_content")


def validate_mineru_result(result: MinerUResult, *, pdf_page_count: int) -> dict:
    """校验 MinerU 输出完整且未被截断，不合格时抛出带错误码的质量异常。"""
    markdown_path = result.markdown_path
    content_path = result.content_list_path
    if not markdown_path or not markdown_path.is_file() or not content_path or not content_path.is_file():
        raise _quality_error("MINERU_OUTPUT_INCOMPLETE", "MinerU 输出缺少 Markdown 或结构化 JSON")
    try:
        markdown = markdown_path.read_text(encoding="utf-8")
        content = json.loads(content_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise _quality_error("MINERU_OUTPUT_INCOMPLETE", "MinerU 输出损坏") from exc
    if len(markdown.strip()) < 12 or not isinstance(content, list) or not content:
        raise _quality_error("MINERU_OUTPUT_INCOMPLETE", "MinerU 输出内容不完整")
    asset_root = (result.asset_dir or markdown_path.parent).resolve()
    blocks = _content_blocks(content)
    meaningful = [block for block in blocks if _is_meaningful(block, asset_root)]
    if not meaningful:
        raise _quality_error("MINERU_QUALITY_FAILED", "MinerU 结构化结果缺少有效题面内容")
    pages = {_block_page(block) for block in meaningful}
    if not pages or min(pages) < 1 or max(pages) > pdf_page_count or pages != set(range(1, pdf_page_count + 1)):
        raise _quality_error("MINERU_QUALITY_FAILED", "MinerU 页码覆盖不完整")
    if any(_explicitly_truncated(block) for block in blocks):
        raise _quality_error("MINERU_QUALITY_FAILED", "MinerU 结构化结果标记为截断")
    last_page_blocks = [block for block in meaningful if _block_page(block) == pdf_page_count]
    if not last_page_blocks:
        raise _quality_error("MINERU_QUALITY_FAILED", "MinerU 末页缺少有效内容证据")
    last_block = last_page_blocks[-1]
    last_text = _block_text(last_block)
    if last_text and not _tail_present(markdown, last_text):
        raise _quality_error("MINERU_QUALITY_FAILED", "MinerU Markdown 缺少末页最终内容")
    if _TRUNCATION_RE.search(markdown.rstrip()) or _last_block_looks_cut(last_block):
        raise _quality_error("MINERU_QUALITY_FAILED", "MinerU Markdown 疑似被截断")
    if not _formula_delimiters_balanced(markdown):
        raise _quality_error("MINERU_QUALITY_FAILED", "MinerU 公式引用损坏")
    image_count = 0
    for raw_reference in _IMAGE_RE.findall(markdown):
        reference = raw_reference.split()[0].strip("<>")
        _validate_image_reference(reference, asset_root)
        image_count += 1
    return {
        "markdown_chars": len(markdown),
        "content_items": len(content),
        "content_blocks": len(meaningful),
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


def _content_blocks(content: list) -> list[dict]:
    blocks: list[dict] = []
    for page_index, item in enumerate(content):
        if isinstance(item, list):
            for block in item:
                if isinstance(block, dict):
                    normalized = dict(block)
                    normalized.setdefault("_page_no", page_index + 1)
                    blocks.append(normalized)
        elif isinstance(item, dict):
            normalized = dict(item)
            normalized.setdefault("_page_no", _page_from_item(item, page_index))
            blocks.append(normalized)
    return blocks


def _page_from_item(item: dict, fallback_index: int) -> int:
    raw = item.get("page_idx", item.get("page_index", item.get("page_no")))
    if isinstance(raw, int):
        return raw if raw >= 1 and "page_no" in item else raw + 1
    return fallback_index + 1


def _block_page(block: dict) -> int:
    raw = block.get("_page_no")
    return raw if isinstance(raw, int) else 0


def _block_text(block: dict) -> str:
    for key in _TEXT_KEYS:
        value = block.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    content = block.get("content")
    if not isinstance(content, dict):
        return ""
    parts: list[str] = []
    direct_content = content.get("content")
    if isinstance(direct_content, str) and direct_content.strip():
        parts.append(direct_content.strip())
    for key in _RICH_TEXT_CONTENT_KEYS:
        fragments = content.get(key)
        if not isinstance(fragments, list):
            continue
        for fragment in fragments:
            if not isinstance(fragment, dict):
                continue
            value = fragment.get("content")
            if isinstance(value, str) and value.strip():
                parts.append(value.strip())
    return "\n".join(parts)


def _is_meaningful(block: dict, asset_root: Path) -> bool:
    block_type = str(block.get("type") or block.get("category") or "").lower()
    if block_type not in _MEANINGFUL_TYPES:
        return False
    if block_type in {"image", "figure"}:
        for key in ("img_path", "image_path", "path"):
            reference = block.get(key)
            if isinstance(reference, str) and reference.strip():
                _validate_image_reference(reference.strip(), asset_root)
                return True
    return bool(_block_text(block))


def _validate_image_reference(reference: str, asset_root: Path) -> None:
    path = PurePosixPath(reference)
    if path.is_absolute() or ".." in path.parts or ":" in reference:
        raise _quality_error("MINERU_QUALITY_FAILED", "MinerU 图片引用路径不安全")
    target = asset_root.joinpath(*path.parts)
    try:
        resolved = target.resolve(strict=True)
        resolved.relative_to(asset_root)
        mode = target.lstat().st_mode
    except (FileNotFoundError, OSError, ValueError):
        raise _quality_error("MINERU_QUALITY_FAILED", "MinerU 图片引用不存在或越界") from None
    if not stat.S_ISREG(mode):
        raise _quality_error("MINERU_QUALITY_FAILED", "MinerU 图片引用不是普通文件")


def _quality_error(code: str, message: str) -> ImportStageError:
    return ImportStageError(code, message, retryable=False)


def _explicitly_truncated(block: dict) -> bool:
    return block.get("is_truncated") is True or block.get("truncated") is True or str(
        block.get("finish_reason") or ""
    ).lower() in {"length", "max_tokens", "truncated"}


def _tail_present(markdown: str, block_text: str) -> bool:
    normalized_markdown = _normalize_evidence(markdown)
    normalized_text = _normalize_evidence(block_text)
    if len(normalized_text) < 6:
        return True
    return normalized_text[-min(24, len(normalized_text)) :] in normalized_markdown


def _normalize_evidence(value: str) -> str:
    return "".join(character.lower() for character in value if character.isalnum())


def _last_block_looks_cut(block: dict) -> bool:
    text = _block_text(block)
    if not text:
        return False
    bbox = block.get("bbox")
    page_size = block.get("page_size")
    if not (
        isinstance(bbox, list)
        and len(bbox) >= 4
        and isinstance(page_size, list)
        and len(page_size) >= 2
        and isinstance(bbox[3], (int, float))
        and isinstance(page_size[1], (int, float))
        and page_size[1] > 0
    ):
        return False
    near_bottom = bbox[3] / page_size[1] >= 0.97
    closed = text.rstrip().endswith(("。", "！", "？", ".", "!", "?", ")", "]", "}", "：", ":"))
    return near_bottom and not closed


def _formula_delimiters_balanced(markdown: str) -> bool:
    stack: list[str] = []
    for match in _FORMULA_DELIMITER_RE.finditer(markdown):
        token = match.group(0)
        if token == "$":
            if stack and stack[-1] == "$":
                stack.pop()
            else:
                stack.append(token)
        elif token in {"\\(", "\\["}:
            stack.append(token)
        else:
            expected = "\\(" if token == "\\)" else "\\["
            if not stack or stack.pop() != expected:
                return False
    return not stack
