"""在接纳上传任务前执行可确定的容量检查，不创建任务或调用外部服务。"""

from dataclasses import asdict, dataclass
import math

import pymupdf

from app.config import settings
from app.services.imports.limits import (
    CROP_DPI,
    MAX_ASSET_BYTES,
    MAX_LAYOUT_BLOCKS,
    MAX_LAYOUT_INPUT_CHARS,
    MAX_PDF_BYTES,
    MAX_PDF_PAGES,
    MAX_QUESTION_IMAGE_BYTES,
    MAX_QUESTIONS,
    MAX_RENDER_PIXELS,
    MIB,
    PAGE_PREVIEW_DPI,
)
from app.utils.errors import BusinessError, ErrorCode


@dataclass(frozen=True)
class PdfUploadLimits:
    """PDF 上传与解析的各类容量上限配置。"""
    max_file_bytes: int
    max_pages: int
    max_render_pixels: int = MAX_RENDER_PIXELS
    crop_dpi: int = CROP_DPI
    page_preview_dpi: int = PAGE_PREVIEW_DPI
    max_asset_bytes: int = MAX_ASSET_BYTES
    max_question_image_bytes: int = MAX_QUESTION_IMAGE_BYTES
    max_questions: int = MAX_QUESTIONS
    max_layout_blocks: int = MAX_LAYOUT_BLOCKS
    max_layout_input_chars: int = MAX_LAYOUT_INPUT_CHARS

    def public(self) -> dict[str, int]:
        """以字典形式导出各项上限，供接口返回前端。"""
        return asdict(self)


def pdf_upload_limits() -> PdfUploadLimits:
    """应用可以收紧入口，但不能放宽到高于下游支持的容量。"""
    max_bytes = min(settings.MAX_FILE_SIZE_MB * MIB, MAX_PDF_BYTES)
    max_pages = min(settings.MAX_PAGES, MAX_PDF_PAGES)
    if max_bytes < 1 or max_pages < 1:
        raise BusinessError(ErrorCode.VALIDATION_ERROR, "PDF 导入容量配置无效，请联系管理员")
    return PdfUploadLimits(max_file_bytes=max_bytes, max_pages=max_pages)


def validate_pdf_admission(document: pymupdf.Document, limits: PdfUploadLimits) -> None:
    """逐页释放位图，复用裁剪显示空间/DPI，避免上传后才发现页面无法渲染。

    块数、题数、定位token和人工裁剪组合只能在后续获得，不能用PDF文本层猜测。
    """
    # 空用户密码会被 MuPDF 自动解锁；仍需检查文件本身的加密声明。
    if document.needs_pass or document.xref_get_key(-1, "Encrypt")[0] != "null":
        raise BusinessError(ErrorCode.PDF_ADMISSION_REJECTED, "PDF 已加密，请先解除密码保护后再上传")
    if document.page_count > limits.max_pages:
        raise BusinessError(
            ErrorCode.PDF_ADMISSION_REJECTED,
            f"PDF 共 {document.page_count} 页，当前导入流程最多支持 {limits.max_pages} 页；"
            "请按完整题目或章节拆分后上传，尚未创建导入任务",
        )
    for number, page in enumerate(document, 1):
        for dpi in dict.fromkeys((limits.crop_dpi, limits.page_preview_dpi)):
            bounds = page.rect
            dimensions = (bounds.width, bounds.height)
            if any(not math.isfinite(value) or value <= 0 for value in dimensions):
                raise BusinessError(ErrorCode.PDF_ADMISSION_REJECTED, f"PDF 第 {number} 页尺寸无效")
            pixels = math.ceil(bounds.width * dpi / 72) * math.ceil(bounds.height * dpi / 72)
            if pixels > limits.max_render_pixels:
                raise BusinessError(
                    ErrorCode.PDF_ADMISSION_REJECTED,
                    f"PDF 第 {number} 页在 {dpi} DPI 下为 {pixels:,} 像素，"
                    f"超过裁剪上限 {limits.max_render_pixels:,}；请缩小页面尺寸后上传，尚未创建导入任务",
                )
            try:
                pixmap = page.get_pixmap(dpi=dpi, alpha=False)
                size = len(pixmap.tobytes("png"))
                del pixmap
            except Exception as exc:
                raise BusinessError(ErrorCode.PDF_ADMISSION_REJECTED, f"PDF 第 {number} 页无法生成审核预览") from exc
            if size > limits.max_asset_bytes:
                raise BusinessError(
                    ErrorCode.PDF_ADMISSION_REJECTED,
                    f"PDF 第 {number} 页的 {dpi} DPI 图片为 {size / MIB:.1f} MiB，"
                    f"超过材料上限 {limits.max_asset_bytes / MIB:g} MiB；请压缩页面内容后上传，尚未创建导入任务",
                )
