"""把 MinerU content_list_v2.json 归一化为 OcrBlock 记录。

MinerU 结构约定:
1. content_list_v2 外层是页，内层是块。
2. 常见块类型包括 title、paragraph、list、image、equation_interline、page_number。
3. paragraph_content 内可能包含 equation_inline 行内公式。
4. bbox 是像素坐标 [x1, y1, x2, y2]。
5. 原始块没有显式 page_no，页码由外层数组下标推导。
"""

import logging
import uuid
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.models.ocr_block import BlockType, OcrBlock
from app.models.parsed_page import ParsedPage
from app.models.question_draft import QuestionDraft
from app.models.question_ingestion_issue import QuestionIngestionIssue
from app.models.question_metadata_suggestion import QuestionMetadataSuggestion

logger = logging.getLogger(__name__)

# MinerU 块类型到本系统块类型枚举的映射。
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


def _inline_parts_to_text(items: list[dict[str, Any]]) -> str:
    """把 MinerU 行内片段拼成接近 Markdown 的文本。

    参数:
    items: MinerU 的行内 text 或 equation_inline 片段列表。

    返回:
    可用于切题和展示的文本。
    """
    # MinerU 把段落拆成 text/equation_inline 等片段；这里重新拼回可切题的 Markdown 文本。
    parts: list[str] = []
    for item in items:
        item_type = item.get("type", "text")
        content = item.get("content", "")
        if item_type == "equation_inline":
            parts.append(f"${content}$")
        else:
            parts.append(str(content))
    return "".join(parts)


def _extract_text_from_block(block: dict[str, Any]) -> tuple[str | None, str | None]:
    """从 MinerU 块中提取纯文本和 Markdown 文本。

    参数:
    block: content_list_v2 中的单个原始块。

    返回:
    纯文本和 Markdown 文本二元组。
    """
    # 每种 MinerU block 的 content 结构不同；统一转成 text + markdown_text，供绑定和审核展示。
    block_type = block.get("type", "unknown")

    content_obj = block.get("content")

    if block_type == "title":
        if isinstance(content_obj, dict):
            text = _inline_parts_to_text(content_obj.get("title_content", []))
            level = content_obj.get("level", block.get("level", 1))
        else:
            text = str(content_obj or "")
            level = block.get("level", 1)
        md = f"{'#' * level} {text}" if text else ""
        return text, md

    if block_type == "paragraph":
        items = (
            content_obj.get("paragraph_content", [])
            if isinstance(content_obj, dict)
            else block.get("paragraph_content", [])
        )
        text = _inline_parts_to_text(items)
        return text, text

    if block_type == "list":
        items_text: list[str] = []
        list_items = (
            content_obj.get("list_items", [])
            if isinstance(content_obj, dict)
            else block.get("list_items", [])
        )
        for li in list_items:
            li_content = li.get("item_content", li.get("paragraph_content", []))
            items_text.append(_inline_parts_to_text(li_content))
        text = "\n".join(items_text)
        md = "\n".join(f"- {t}" for t in items_text)
        return text, md

    if block_type == "equation_interline":
        if isinstance(content_obj, dict):
            math_content = content_obj.get("math_content", "")
        else:
            math_content = block.get("math_content", "")
        text = math_content
        md = f"$${math_content}$$"
        return text, md

    if block_type == "image":
        img_src = (
            content_obj.get("image_source", {})
            if isinstance(content_obj, dict)
            else block.get("image_source", {})
        )
        path = img_src.get("path", "")
        text = f"[image: {path}]"
        md = f"![]({path})"
        return text, md

    if block_type == "page_number" and isinstance(content_obj, dict):
        text = _inline_parts_to_text(content_obj.get("page_number_content", []))
        return text, text

    # 页眉页脚或未知类型尽量转成普通文本保留。
    text = block.get("content", "")
    if isinstance(text, dict):
        text = _inline_parts_to_text(
            text.get("paragraph_content", [])
            or text.get("title_content", [])
            or text.get("page_number_content", [])
        )
    elif text is not None:
        text = str(text)
    return text, text


def _extract_asset_path(block: dict[str, Any]) -> str | None:
    """从图片或公式块中提取资源路径。

    参数:
    block: content_list_v2 中的单个原始块。

    返回:
    图片或公式截图路径；没有资源时返回 None。
    """
    content = block.get("content", {})
    if not isinstance(content, dict):
        content = {}

    if block.get("type") == "image":
        return content.get("image_source", block.get("image_source", {})).get("path")
    if block.get("type") == "equation_interline":
        # 行间公式同时有 LaTeX 文本和截图资源。
        return content.get("image_source", {}).get("path")
    return None


def _bbox_to_dict(bbox: Any) -> dict | None:
    """把 bbox 数组转换成命名坐标字典。

    参数:
    bbox: MinerU 输出的 [x1, y1, x2, y2] 数组。

    返回:
    包含 x1、y1、x2、y2 的字典；格式不合法时返回 None。
    """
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
    """把 content_list_v2 转换成 OcrBlock ORM 对象。

    参数:
    content_list: 已解析的 content_list_v2.json 数据。
    file_id: 这些 OCR 块所属文件编号。

    返回:
    尚未持久化的 OcrBlock 对象列表。
    """
    # content_list_v2 外层就是页序；这里把页号、阅读顺序、bbox、图片/公式路径固化成 OcrBlock。
    blocks: list[OcrBlock] = []

    for page_idx, page_blocks in enumerate(content_list):
        page_no = page_idx + 1
        for order, raw_block in enumerate(page_blocks):
            block_type_str = raw_block.get("type", "unknown")
            block_type = _BLOCK_TYPE_MAP.get(block_type_str, BlockType.unknown)

            text, md_text = _extract_text_from_block(raw_block)
            bbox = _bbox_to_dict(raw_block.get("bbox"))
            asset_path = _extract_asset_path(raw_block)

            # 没有原始块 id 时，用页码和块顺序生成稳定来源编号。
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
    """批量写入 OCR 块记录。

    参数:
    session: Celery 任务使用的同步数据库会话。
    blocks: 待写入的 OcrBlock 对象列表。

    返回:
    实际写入的记录数量。
    """
    if not blocks:
        return 0
    session.add_all(blocks)
    session.flush()
    logger.info("Persisted %d OcrBlock records", len(blocks))
    return len(blocks)


def clear_file_parse_artifacts(session: Session, file_id: uuid.UUID) -> None:
    """重跑解析前清理指定文件的旧解析产物。

    参数:
    session: 同步数据库会话。
    file_id: 要清理的文件编号。
    """
    # 重跑 MinerU 前必须删除旧解析链路数据，避免旧草稿引用已过期的 OCR 块。
    draft_ids = select(QuestionDraft.id).where(QuestionDraft.file_id == file_id)
    session.execute(
        delete(QuestionMetadataSuggestion).where(
            QuestionMetadataSuggestion.draft_id.in_(draft_ids)
        )
    )
    session.execute(delete(QuestionIngestionIssue).where(QuestionIngestionIssue.file_id == file_id))
    session.execute(delete(QuestionDraft).where(QuestionDraft.file_id == file_id))
    session.execute(delete(OcrBlock).where(OcrBlock.file_id == file_id))
    session.execute(delete(ParsedPage).where(ParsedPage.file_id == file_id))
    session.flush()


def persist_parsed_pages(
    session: Session,
    file_id: uuid.UUID,
    content_list: list[list[dict[str, Any]]],
    full_md: str,
    output_dir: str,
) -> int:
    """为每一页创建 ParsedPage 记录。

    参数:
    session: 同步数据库会话。
    file_id: 文件编号。
    content_list: 已解析的 content_list_v2 数据，用于确定页数。
    full_md: MinerU 输出的完整 Markdown。
    output_dir: MinerU 解压产物目录。

    返回:
    创建的 ParsedPage 记录数量。
    """
    # ParsedPage 是审核页“源文档定位”的页级入口，页面图片和 full.md 路径都从这里返回。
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
            raw_markdown=full_md if page_no == 1 else None,  # 完整 Markdown 只在第一页记录一次。
        )
        pages.append(page)

    session.add_all(pages)
    session.flush()
    logger.info("Created %d ParsedPage records", len(pages))
    return len(pages)
