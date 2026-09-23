"""把归一化题目区域裁成只含该区域像素的 PDF 和预览图。

不能只改 CropBox。逐题 PDF 由裁剪图片重新封装，避免区域外文本仍被读取。
"""

from __future__ import annotations

from typing import Any

import pymupdf

from app.services.imports.question_regions import question_geometry

PADDING = 14.0
PREVIEW_DPI = 170
CROP_ALGORITHM_VERSION = "crop-v2"
PAGE_PREVIEW_DPI = 130
MAX_PIXELS = 9_000_000
MAX_IMAGE_BYTES = 12 * 1024 * 1024


class CropError(ValueError):
    """裁剪输入或结果超出安全边界。"""


def crop_question(pdf_bytes: bytes, parts: list[dict[str, Any]]) -> tuple[bytes, list[bytes]]:
    """按片段顺序返回逐题 PDF，以及每个片段的 PNG。"""

    if not parts:
        raise CropError("题目没有可裁剪片段")
    try:
        source = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except Exception as exc:
        raise CropError("标准 PDF 无法裁剪") from exc
    output = pymupdf.open()
    previews: list[bytes] = []
    try:
        if source.page_count < 1 or not source.is_pdf:
            raise CropError("标准 PDF 无法裁剪")
        for part in parts:
            page_no = int(part["page_no"])
            if page_no < 1 or page_no > source.page_count:
                raise CropError("裁剪页码无效")
            page = source[page_no - 1]
            clip = _clip(page.rect, part["rect"])
            pixmap = page.get_pixmap(clip=clip, dpi=PREVIEW_DPI, alpha=False)
            if pixmap.width * pixmap.height > MAX_PIXELS:
                raise CropError("裁剪图片像素超出上限")
            preview = pixmap.tobytes("png")
            if len(preview) > MAX_IMAGE_BYTES:
                raise CropError("裁剪图片大小超出上限")
            previews.append(preview)
            cropped = output.new_page(width=pixmap.width, height=pixmap.height)
            cropped.insert_image(cropped.rect, stream=preview)
        rendered = output.tobytes(deflate=True, garbage=4)
    finally:
        output.close()
        source.close()
    _assert_repackaged(rendered, len(parts))
    return rendered, previews


def render_page_preview(pdf_bytes: bytes, page_no: int) -> bytes:
    """渲染整页预览，供校对框选使用。"""

    try:
        source = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except Exception as exc:
        raise CropError("标准 PDF 无法预览") from exc
    try:
        if page_no < 1 or page_no > source.page_count:
            raise CropError("预览页码无效")
        pixmap = source[page_no - 1].get_pixmap(dpi=PAGE_PREVIEW_DPI, alpha=False)
        if pixmap.width * pixmap.height > MAX_PIXELS:
            raise CropError("页面预览像素超出上限")
        preview = pixmap.tobytes("png")
    finally:
        source.close()
    if len(preview) > MAX_IMAGE_BYTES:
        raise CropError("页面预览大小超出上限")
    return preview


def changed_question_keys(previous: dict[str, Any] | None, current: dict[str, Any]) -> set[str]:
    """比较两版清单，返回需要重新裁剪的题目。"""

    if previous is None:
        return {item["question_key"] for item in current["questions"]}
    old = {item["question_key"]: item for item in previous["questions"]}
    changed: set[str] = set()
    for question in current["questions"]:
        prior = old.get(question["question_key"])
        if (
            prior is None
            or question_geometry(prior) != question_geometry(question)
            or prior["valid"] != question["valid"]
        ):
            changed.add(question["question_key"])
    return changed


def _clip(bounds: pymupdf.Rect, normalized: list[float]) -> pymupdf.Rect:
    x0, y0, x1, y1 = normalized
    rect = pymupdf.Rect(
        bounds.x0 + bounds.width * max(0, x0 - PADDING) / 1000,
        bounds.y0 + bounds.height * max(0, y0 - PADDING) / 1000,
        bounds.x0 + bounds.width * min(1000, x1 + PADDING) / 1000,
        bounds.y0 + bounds.height * min(1000, y1 + PADDING) / 1000,
    )
    clipped = rect & bounds
    if clipped.is_empty or clipped.width <= 1 or clipped.height <= 1:
        raise CropError("裁剪区域超出页面")
    return clipped


def _assert_repackaged(pdf_bytes: bytes, page_count: int) -> None:
    try:
        document = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except Exception as exc:
        raise CropError("逐题 PDF 封装失败") from exc
    try:
        if document.page_count != page_count:
            raise CropError("逐题 PDF 片段数量不正确")
        for page in document:
            if page.get_images() == []:
                raise CropError("逐题 PDF 没有封存裁剪图像")
    finally:
        document.close()
