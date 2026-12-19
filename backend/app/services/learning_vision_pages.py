"""私有答卷只在内存里解码。出站只保留重新渲染的页面，不带原文件和元数据。"""

import base64
import math
from threading import Lock
from zlib import crc32

import pymupdf

from app.services.imports.limits import CROP_DPI, MIB
from app.services.imports.question_source_bundle_io import _jpeg_size, _png_size
from app.utils.errors import BusinessError, ErrorCode

MAX_PAGES = 12
MAX_SHEET_BYTES = 15 * MIB
_MAX_SOURCE_PIXELS = 20_000_000
_MAX_SIDE = 2048
_MAX_ENCODED_BYTES = 20 * MIB
_RENDER_LOCK = Lock()


def _check_dimensions(width: int, height: int) -> None:
    if min(width, height) < 1 or max(width, height) > 16_384 or width * height > _MAX_SOURCE_PIXELS:
        raise BusinessError(ErrorCode.INVALID_FILE, "答卷图片尺寸异常或超过 2000 万像素，请缩小后上传")


def _check_png(data: bytes) -> None:
    # MuPDF 可容错解码残缺的图片。批改不能将丢失的作答区域视作空白。
    offset = 8
    seen_pixels = False
    while offset + 12 <= len(data):
        size = int.from_bytes(data[offset:offset + 4], "big")
        end = offset + 8 + size
        if end + 4 > len(data) or crc32(data[offset + 4:end]) != int.from_bytes(data[end:end + 4], "big"):
            raise ValueError("bad PNG chunk")
        kind = data[offset + 4:offset + 8]
        if kind == b"acTL":
            raise BusinessError(ErrorCode.INVALID_FILE, "不支持动画图片，请上传单张静态答卷或 PDF")
        if kind == b"IDAT":
            seen_pixels = True
        offset = end + 4
        if kind == b"IEND" and not size and offset == len(data) and seen_pixels:
            return
    raise ValueError("missing PNG trailer")


def _check_image(data: bytes, media_type: str) -> int:
    png = media_type == "image/png"
    size = _png_size(data) if png else _jpeg_size(data)
    if not size:
        raise BusinessError(ErrorCode.MIME_MISMATCH, "答卷图片的实际格式与声明不符或图片已损坏")
    _check_dimensions(*size)
    if png:
        _check_png(data)
    elif not data.rstrip().endswith(b"\xff\xd9"):
        raise ValueError("missing JPEG trailer")
    # 像素预算已在解码前按文件头检查，再与实际解码尺寸交叉核验。
    pixmap = pymupdf.Pixmap(data)
    if (pixmap.width, pixmap.height) != size:
        raise ValueError("decoded size mismatch")
    return max(size)


def _check_pdf(document: pymupdf.Document) -> None:
    if not document.is_pdf or document.is_repaired or document.xref_length() < 2 or not document.pdf_trailer():
        raise ValueError("bad PDF structure")
    if document.needs_pass or document.xref_get_key(-1, "Encrypt")[0] != "null":
        raise BusinessError(ErrorCode.PDF_ADMISSION_REJECTED, "请解除 PDF 密码保护后再上传答卷")
    if not 1 <= document.page_count <= MAX_PAGES:
        raise BusinessError(ErrorCode.PAGE_LIMIT_EXCEEDED, f"答卷 PDF 须为 1 至 {MAX_PAGES} 页")


def _render(data: bytes, media_type: str) -> list[str]:
    filetype = {"application/pdf": "pdf", "image/png": "png", "image/jpeg": "jpg"}.get(media_type)
    if not filetype:
        raise BusinessError(ErrorCode.UNSUPPORTED_FORMAT, "仅支持 PDF、PNG 或 JPEG 答卷")
    pdf = filetype == "pdf"
    if pdf:
        if not data.startswith(b"%PDF-") or not data[-4096:].rstrip().endswith(b"%%EOF"):
            raise BusinessError(ErrorCode.INVALID_FILE, "答卷 PDF 格式错误或文件不完整")
        longest_side = _MAX_SIDE
    else:
        longest_side = min(_MAX_SIDE, _check_image(data, media_type))

    pages: list[str] = []
    total_bytes = 0
    with pymupdf.open(stream=data, filetype=filetype) as doc:
        if pdf:
            _check_pdf(doc)
        elif doc.is_pdf or doc.page_count != 1:
            raise ValueError("not a single image")
        for page in doc:
            if pdf:
                if page.xref < 1:
                    raise ValueError("bad PDF page")
                for image in page.get_images(full=True):
                    _check_dimensions(image[2], image[3])
            width, height = page.rect.width, page.rect.height
            if not all(math.isfinite(x) and 0 < x <= 32_768 for x in (width, height)):
                raise ValueError("invalid page dimensions")
            scale = longest_side / max(width, height)
            if pdf:
                scale = min(scale, CROP_DPI / 72)
            pix = page.get_pixmap(matrix=pymupdf.Matrix(scale, scale), colorspace=pymupdf.csRGB, alpha=False)
            encoded = base64.b64encode(pix.tobytes("jpeg", jpg_quality=92))
            del pix
            total_bytes += len(encoded)
            # 多模态网关每张图片的 base64 上限为 8 MiB。
            if len(encoded) > 8 * MIB or total_bytes > _MAX_ENCODED_BYTES:
                raise BusinessError(ErrorCode.FILE_TOO_LARGE, "渲染后的答卷图片过大，请压缩后再上传")
            pages.append("data:image/jpeg;base64," + encoded.decode("ascii"))
    return pages


def render_pages(data: bytes, media_type: str) -> list[str]:
    """同步 CPU 入口，调用方放在线程池中执行，同一进程内串行使用答卷渲染器。"""
    if len(data) > MAX_SHEET_BYTES:
        raise BusinessError(ErrorCode.FILE_TOO_LARGE, "答卷不能超过 15 MiB")
    try:
        with _RENDER_LOCK:
            return _render(data, media_type)
    except (pymupdf.mupdf.FzErrorBase, OSError, RuntimeError, ValueError, OverflowError, TypeError):
        raise BusinessError(ErrorCode.INVALID_FILE, "答卷无法完整解码，请检查图片或 PDF 文件") from None
