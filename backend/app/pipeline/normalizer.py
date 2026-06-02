"""OCRResultNormalizer — convert MinerU content_list_v2.json into OcrBlock records.

Based on Task 0 spike findings:
  - content_list_v2: List[List[Block]], outer = pages, inner = blocks
  - Block types: title, paragraph, list, image, equation_interline, page_number
  - paragraph.paragraph_content may contain equation_inline (inline LaTeX)
  - bbox = pixel coordinates [x1, y1, x2, y2]
  - No explicit page_no — derived from outer array index (0-based → page_no = idx + 1)
"""

import logging
import uuid
from typing import Any

from sqlalchemy.orm import Session

from app.models.ocr_block import BlockType, OcrBlock
from app.models.parsed_page import ParsedPage

logger = logging.getLogger(__name__)

# Map MinerU content_list_v2 block types → our BlockType enum
_BLOCK_TYPE_MAP: dict[str, BlockType] = {
    "title": BlockType.title,
    "paragraph": BlockType.text,
    "list": BlockType.text,
    "image": BlockType.image,
    "equation_interline": BlockType.formula,
    "page_number": BlockType.footer,
    "table": BlockType.table,
    "header": BlockType.header,
    "footer": BlockType.footer,
}


def _extract_text_from_block(block: dict[str, Any]) -> tuple[str | None, str | None]:
    """Extract plain text and markdown text from a content_list_v2 block.

    Returns (text, markdown_text).
    """
    block_type = block.get("type", "unknown")

    if block_type == "title":
        text = block.get("content", "")
        level = block.get("level", 1)
        md = f"{'#' * level} {text}" if text else ""
        return text, md

    if block_type == "paragraph":
        parts: list[str] = []
        for item in block.get("paragraph_content", []):
            item_type = item.get("type", "text")
            content = item.get("content", "")
            if item_type == "equation_inline":
                parts.append(f"${content}$")
            else:
                parts.append(content)
        text = "".join(parts)
        return text, text

    if block_type == "list":
        items_text: list[str] = []
        for li in block.get("list_items", []):
            li_parts: list[str] = []
            for item in li.get("paragraph_content", []):
                item_type = item.get("type", "text")
                content = item.get("content", "")
                if item_type == "equation_inline":
                    li_parts.append(f"${content}$")
                else:
                    li_parts.append(content)
            items_text.append("".join(li_parts))
        text = "\n".join(items_text)
        md = "\n".join(f"- {t}" for t in items_text)
        return text, md

    if block_type == "equation_interline":
        math_content = block.get("math_content", "")
        text = math_content
        md = f"$${math_content}$$"
        return text, md

    if block_type == "image":
        img_src = block.get("image_source", {})
        path = img_src.get("path", "")
        text = f"[image: {path}]"
        md = f"![]({path})"
        return text, md

    # page_number or unknown
    text = block.get("content", "")
    return text, text


def _extract_asset_path(block: dict[str, Any]) -> str | None:
    """Extract image/formula asset path from block."""
    if block.get("type") == "image":
        return block.get("image_source", {}).get("path")
    if block.get("type") == "equation_interline":
        # equation_interline has both LaTeX and screenshot
        content = block.get("content", {})
        if isinstance(content, dict):
            return content.get("image_source", {}).get("path")
    return None


def _bbox_to_dict(bbox: Any) -> dict | None:
    """Convert bbox array [x1,y1,x2,y2] to dict."""
    if isinstance(bbox, (list, tuple)) and len(bbox) == 4:
        return {
            "x1": int(bbox[0]),
            "y1": int(bbox[1]),
            "x2": int(bbox[2]),
            "y2": int(bbox[3]),
        }
    return None


def normalize_content_list(
    content_list: list[list[dict[str, Any]]],
    file_id: uuid.UUID,
) -> list[OcrBlock]:
    """Convert content_list_v2 JSON into OcrBlock ORM instances.

    Args:
        content_list: Parsed content_list_v2.json data.
        file_id: UUID of the file these blocks belong to.

    Returns:
        List of OcrBlock instances (not yet persisted).
    """
    blocks: list[OcrBlock] = []

    for page_idx, page_blocks in enumerate(content_list):
        page_no = page_idx + 1
        for order, raw_block in enumerate(page_blocks):
            block_type_str = raw_block.get("type", "unknown")
            block_type = _BLOCK_TYPE_MAP.get(block_type_str, BlockType.unknown)

            text, md_text = _extract_text_from_block(raw_block)
            bbox = _bbox_to_dict(raw_block.get("bbox"))
            asset_path = _extract_asset_path(raw_block)

            # Generate a stable source_block_id from page + position
            source_block_id = raw_block.get("id") or f"p{page_no}_b{order}"

            block = OcrBlock(
                id=uuid.uuid4(),
                file_id=file_id,
                page_no=page_no,
                source_block_id=source_block_id,
                block_type=block_type,
                text=text,
                markdown_text=md_text,
                bbox=bbox,
                reading_order=order,
                confidence=raw_block.get("confidence"),
                asset_path=asset_path,
            )
            blocks.append(block)

    logger.info("Normalized %d blocks from %d pages", len(blocks), len(content_list))
    return blocks


def persist_blocks(session: Session, blocks: list[OcrBlock]) -> int:
    """Bulk-insert OcrBlock records into the database.

    Args:
        session: Sync SQLAlchemy session (for Celery worker).
        blocks: List of OcrBlock instances.

    Returns:
        Number of records inserted.
    """
    if not blocks:
        return 0
    session.add_all(blocks)
    session.flush()
    logger.info("Persisted %d OcrBlock records", len(blocks))
    return len(blocks)


def persist_parsed_pages(
    session: Session,
    file_id: uuid.UUID,
    content_list: list[list[dict[str, Any]]],
    full_md: str,
    output_dir: str,
) -> int:
    """Create ParsedPage records for each page.

    Args:
        session: Sync SQLAlchemy session.
        file_id: File UUID.
        content_list: Parsed content_list_v2 data (for page count).
        full_md: Raw markdown content.
        output_dir: Path to extracted MinerU output.

    Returns:
        Number of ParsedPage records created.
    """
    pages: list[ParsedPage] = []
    total_pages = len(content_list)

    for page_idx in range(total_pages):
        page_no = page_idx + 1
        page = ParsedPage(
            id=uuid.uuid4(),
            file_id=file_id,
            page_no=page_no,
            page_image_path=f"{output_dir}/pages/page_{page_no}.png",
            markdown_path=f"{output_dir}/full.md",
            json_path=f"{output_dir}/content_list_v2.json",
            model_json_path=f"{output_dir}/model.json",
            raw_markdown=full_md if page_no == 1 else None,  # store full md once
        )
        pages.append(page)

    session.add_all(pages)
    session.flush()
    logger.info("Created %d ParsedPage records", len(pages))
    return len(pages)
