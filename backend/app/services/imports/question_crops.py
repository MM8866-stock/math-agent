"""按最终显示坐标裁 PNG，再封装 PDF，区域外文字不会随原 PDF 带入。"""

from __future__ import annotations

import math
from typing import Any

import pymupdf

from app.services.imports.layout_config import CROP_PROFILE, LEGACY_CROP_PROFILE
from app.services.imports.limits import (
    CROP_DPI as PREVIEW_DPI,
    MAX_ASSET_BYTES as MAX_IMAGE_BYTES,
    MAX_QUESTION_IMAGE_BYTES,
    MAX_RENDER_PIXELS as MAX_PIXELS,
    MIB,
    PAGE_PREVIEW_DPI as PAGE_PREVIEW_DPI,
)
from app.services.imports.page_preview_cache import cached_page_preview
from app.services.imports.question_regions import question_geometry

PADDING = 14.0  # 仅历史 crop-v2 使用，不得在新清单上再次扩边。
CROP_ALGORITHM_VERSION = CROP_PROFILE


class CropError(ValueError):
    """裁剪输入或结果超出安全边界。"""


def _check_pixels(bounds: pymupdf.Rect, dpi: int) -> None:
    if math.ceil(bounds.width * dpi / 72) * math.ceil(bounds.height * dpi / 72) > MAX_PIXELS:
        raise CropError("裁剪图片像素超出上限")


class QuestionCropper:
    """单次定位/保存复用 PDF 与一页位图；不跨任务缓存，也不同时持有整卷位图。"""

    def __init__(self, pdf_bytes: bytes, *, profile: str = CROP_PROFILE, dpi: int = PREVIEW_DPI):
        if profile not in (CROP_PROFILE, LEGACY_CROP_PROFILE):
            raise CropError("裁剪算法版本不受支持")
        if not isinstance(dpi, int) or isinstance(dpi, bool) or not 72 <= dpi <= 300:
            raise CropError("裁剪分辨率无效")
        try:
            self.source = pymupdf.open(stream=pdf_bytes, filetype="pdf")
        except (pymupdf.mupdf.FzErrorBase, RuntimeError, ValueError, TypeError) as exc:
            raise CropError("标准 PDF 无法裁剪") from exc
        if not self.source.is_pdf or self.source.page_count < 1:
            self.source.close()
            raise CropError("标准 PDF 无法裁剪")
        self.profile = profile
        self.dpi = dpi
        self._cached_page = None
        self._cached_pixmap = None

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        self._cached_pixmap = None
        self.source.close()

    def _render(self, page_no: int, normalized: list[float]) -> pymupdf.Pixmap:
        page = self.source[page_no - 1]
        clip = _clip(page.rect, normalized, profile=self.profile)
        if self.profile == LEGACY_CROP_PROFILE:
            _check_pixels(clip, self.dpi)
            return page.get_pixmap(clip=clip, dpi=self.dpi, alpha=False)
        if self._cached_page != page_no:
            _check_pixels(page.rect, self.dpi)
            self._cached_pixmap = None
            self._cached_pixmap = page.get_pixmap(dpi=self.dpi, alpha=False)
            self._cached_page = page_no
        source = self._cached_pixmap
        bounds = page.rect
        # source 已经应用页面旋转；使用与前端原页相同的显示空间。
        pixels = pymupdf.IRect(
            math.floor((clip.x0 - bounds.x0) / bounds.width * source.width),
            math.floor((clip.y0 - bounds.y0) / bounds.height * source.height),
            math.ceil((clip.x1 - bounds.x0) / bounds.width * source.width),
            math.ceil((clip.y1 - bounds.y0) / bounds.height * source.height),
        ) & source.irect
        target = pymupdf.Pixmap(source.colorspace, pixels, False)
        target.copy(source, pixels)
        return target

    def crop(self, parts: list[dict[str, Any]]) -> tuple[bytes, list[bytes]]:
        """按片段渲染并合并出逐题 PDF，同时返回各片段预览 PNG。"""
        if not parts:
            raise CropError("题目没有可裁剪片段")
        previews: list[bytes] = []
        total_image_bytes = 0
        with pymupdf.open() as output:
            for part in parts:
                page_no = part.get("page_no")
                if not isinstance(page_no, int) or isinstance(page_no, bool) or not 1 <= page_no <= self.source.page_count:
                    raise CropError("裁剪页码无效")
                pixmap = self._render(page_no, part["rect"])
                preview = pixmap.tobytes("png")
                if len(preview) > MAX_IMAGE_BYTES:
                    raise CropError("裁剪图片大小超出上限")
                total_image_bytes += len(preview)
                if total_image_bytes > MAX_QUESTION_IMAGE_BYTES:
                    raise CropError(f"题目裁剪图片累计超过 {MAX_QUESTION_IMAGE_BYTES / MIB:g} MiB，请缩小框选范围或压缩源文件")
                previews.append(preview)
                cropped = output.new_page(width=pixmap.width, height=pixmap.height)
                cropped.insert_image(cropped.rect, stream=preview)
            rendered = output.tobytes(deflate=True, garbage=4)
        if len(rendered) > MAX_IMAGE_BYTES:
            raise CropError("逐题 PDF 大小超出上限")
        _assert_repackaged(rendered, len(parts))
        return rendered, previews


def crop_question(
    pdf_bytes: bytes, parts: list[dict[str, Any]], *, profile: str = CROP_PROFILE,
) -> tuple[bytes, list[bytes]]:
    """打开源 PDF 后裁剪出题目 PDF 与各片段预览图。"""
    with QuestionCropper(pdf_bytes, profile=profile) as cropper:
        return cropper.crop(parts)


def render_page_preview(pdf_bytes: bytes, page_no: int) -> bytes:
    """把指定页渲染为限定像素与大小的 PNG，复用同源同参数的本地缓存。"""
    if not isinstance(page_no, int) or isinstance(page_no, bool) or page_no < 1:
        raise CropError("预览页码无效")
    return cached_page_preview(
        pdf_bytes,
        page_no,
        dpi=PAGE_PREVIEW_DPI,
        max_pixels=MAX_PIXELS,
        max_image_bytes=MAX_IMAGE_BYTES,
        render=lambda: _render_page_preview(pdf_bytes, page_no),
    )


def _render_page_preview(pdf_bytes: bytes, page_no: int) -> bytes:
    """缓存失败时也走原有 PDF 打开、页码、像素和字节上限检查。"""
    try:
        source = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except (pymupdf.mupdf.FzErrorBase, RuntimeError, ValueError, TypeError) as exc:
        raise CropError("标准 PDF 无法预览") from exc
    try:
        if not 1 <= page_no <= source.page_count:
            raise CropError("预览页码无效")
        page = source[page_no - 1]
        _check_pixels(page.rect, PAGE_PREVIEW_DPI)
        preview = page.get_pixmap(dpi=PAGE_PREVIEW_DPI, alpha=False).tobytes("png")
    finally:
        source.close()
    if len(preview) > MAX_IMAGE_BYTES:
        raise CropError("页面预览大小超出上限")
    return preview


LAYOUT_REFERENCE_DPI = 120
LAYOUT_REFERENCE_JPEG_QUALITY = 82


def render_layout_reference_page(
    pdf_bytes: bytes,
    page_no: int,
    *,
    dpi: int = LAYOUT_REFERENCE_DPI,
    quality: int = LAYOUT_REFERENCE_JPEG_QUALITY,
) -> bytes:
    """将整页渲染为紧凑 JPEG 供定位阶段视觉参照；人工裁剪界面仍使用高清 PNG 预览。"""
    if not isinstance(page_no, int) or isinstance(page_no, bool) or page_no < 1:
        raise CropError("预览页码无效")
    if not isinstance(dpi, int) or isinstance(dpi, bool) or not 72 <= dpi <= 200:
        raise CropError("参考图分辨率无效")
    if not isinstance(quality, int) or isinstance(quality, bool) or not 40 <= quality <= 95:
        raise CropError("参考图压缩质量无效")
    try:
        source = pymupdf.open(stream=pdf_bytes, filetype="pdf")
    except (pymupdf.mupdf.FzErrorBase, RuntimeError, ValueError, TypeError) as exc:
        raise CropError("标准 PDF 无法预览") from exc
    try:
        if not 1 <= page_no <= source.page_count:
            raise CropError("预览页码无效")
        page = source[page_no - 1]
        _check_pixels(page.rect, dpi)
        image = page.get_pixmap(dpi=dpi, alpha=False).tobytes("jpeg", jpg_quality=quality)
    finally:
        source.close()
    if len(image) > MAX_IMAGE_BYTES:
        raise CropError("页面参考图大小超出上限")
    return image


def changed_question_keys(previous: dict[str, Any] | None, current: dict[str, Any]) -> set[str]:
    """对比前后两次逐题结果，返回新增或几何、有效状态发生变化的题目键。"""
    if previous is None:
        return {item["question_key"] for item in current["questions"]}
    old = {item["question_key"]: item for item in previous["questions"]}
    return {
        question["question_key"] for question in current["questions"]
        if question["question_key"] not in old
        or question_geometry(old[question["question_key"]]) != question_geometry(question)
        or old[question["question_key"]]["valid"] != question["valid"]
    }


def _clip(bounds: pymupdf.Rect, normalized: list[float], *, profile: str = CROP_PROFILE) -> pymupdf.Rect:
    if not isinstance(normalized, list) or len(normalized) != 4:
        raise CropError("裁剪坐标无效")
    try:
        x0, y0, x1, y1 = map(float, normalized)
    except (TypeError, ValueError, OverflowError) as exc:
        raise CropError("裁剪坐标无效") from exc
    if not all(math.isfinite(x) and 0 <= x <= 1000 for x in (x0, y0, x1, y1)) or x0 >= x1 or y0 >= y1:
        raise CropError("裁剪坐标无效")
    padding = PADDING if profile == LEGACY_CROP_PROFILE else 0
    rect = pymupdf.Rect(
        bounds.x0 + bounds.width * max(0, x0 - padding) / 1000,
        bounds.y0 + bounds.height * max(0, y0 - padding) / 1000,
        bounds.x0 + bounds.width * min(1000, x1 + padding) / 1000,
        bounds.y0 + bounds.height * min(1000, y1 + padding) / 1000,
    ) & bounds
    if rect.is_empty or rect.width <= 1 or rect.height <= 1:
        raise CropError("裁剪区域超出页面")
    return rect


def _assert_repackaged(pdf_bytes: bytes, page_count: int) -> None:
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as document:
        if document.page_count != page_count:
            raise CropError("逐题 PDF 片段数量不正确")
        if any(not page.get_images() for page in document):
            raise CropError("逐题 PDF 没有封存裁剪图像")
        if any(page.get_text("text").strip() for page in document):
            raise CropError("逐题 PDF 含有区域外文字")
        if document.embfile_count():
            raise CropError("逐题 PDF 含有附件")
