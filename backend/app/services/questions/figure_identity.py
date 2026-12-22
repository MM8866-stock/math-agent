"""数学题图确定性身份、局部图块诊断与规则分类；不修改题库原始配图。"""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import struct

import fitz

from app.services.imports.limits import MAX_RENDER_PIXELS

MATH_SUBJECTS = frozenset({"math", "数学"})
FIGURE_IDENTITY_VERSION = "white-rgb-sha256-v1"
PIXEL_DIGEST_PREFIX = "rgb-sha256:"
MAX_MATH_IMAGE_PIXELS = MAX_RENDER_PIXELS
_BLOCK_GRID = 8
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
# 多帧（APNG）、EXIF/方向、tRNS 透明变换均不做像素归一，回退校验过的原字节哈希。
_FORBIDDEN_PNG_CHUNKS = frozenset({b"acTL", b"fcTL", b"fdAT", b"eXIf", b"tRNS"})
_METADATA_TEXT_CHUNKS = frozenset({b"tEXt", b"iTXt", b"zTXt"})
DIFFERENCE_PRIORITY = (
    "option_figure_target_skipped",
    "option_figure_candidate_skipped",
    "missing_figure_on_candidate",
    "missing_figure_on_target",
    "figure_count_mismatch",
    "figure_order_changed",
    "figure_order_or_label_mismatch",
    "figure_pixel_mismatch",
    "target_figure_unverified",
    "candidate_figure_unverified",
)


@dataclass(frozen=True)
class MathImageFingerprint:
    """单图紧凑摘要：完整像素摘要 + 至多 8x8 分块哈希；不保存像素。"""

    digest: str
    width: int
    height: int
    blocks: tuple[str, ...]


def is_math_subject(subject: object) -> bool:
    return subject in MATH_SUBJECTS


def _png_declared_dimensions(raw: bytes) -> tuple[int, int] | None:
    """只读 PNG 头尺寸；不完整或非常规 RGB/RGBA 头返回 None。"""
    if not isinstance(raw, bytes) or len(raw) < 33 or not raw.startswith(_PNG_SIGNATURE):
        return None
    if raw[12:16] != b"IHDR" or int.from_bytes(raw[8:12], "big") != 13:
        return None
    width, height, bit_depth, color_type, compression, filter_method, interlace = struct.unpack_from(
        ">IIBBBBB", raw, 16
    )
    if (
        width <= 0
        or height <= 0
        or bit_depth != 8
        or color_type not in (2, 6)
        or compression != 0
        or filter_method != 0
        or interlace != 0
    ):
        return None
    return width, height


def png_over_math_pixel_limit(raw: bytes) -> bool:
    """在解码前限制所有 PNG 的声明尺寸，包括调色板、灰度和隔行图片。"""
    if len(raw) < 24 or not raw.startswith(_PNG_SIGNATURE) or raw[12:16] != b"IHDR":
        return False
    width, height = struct.unpack_from(">II", raw, 16)
    return width * height > MAX_MATH_IMAGE_PIXELS


def _safe_png_dimensions(raw: bytes) -> tuple[int, int] | None:
    """仅接受单帧、无 EXIF/方向变换、非隔行的常规 8-bit RGB/RGBA PNG。"""
    dimensions = _png_declared_dimensions(raw)
    if dimensions is None:
        return None
    width, height = dimensions
    if width * height > MAX_MATH_IMAGE_PIXELS:
        return None
    pos = 8
    seen_iend = False
    while pos + 12 <= len(raw):
        length = int.from_bytes(raw[pos : pos + 4], "big")
        chunk_type = raw[pos + 4 : pos + 8]
        data_start = pos + 8
        data_end = data_start + length
        if data_end + 4 > len(raw):
            return None
        if chunk_type in _FORBIDDEN_PNG_CHUNKS:
            return None
        if chunk_type in _METADATA_TEXT_CHUNKS:
            head = raw[data_start : min(data_end, data_start + 4096)].lower()
            if b"exif" in head or b"orientation" in head:
                return None
        if chunk_type == b"IEND":
            seen_iend = True
            break
        pos = data_end + 4
    return (width, height) if seen_iend else None


def _samples_view(pixmap: object) -> memoryview:
    view = getattr(pixmap, "samples_mv", None)
    return view if isinstance(view, memoryview) else memoryview(pixmap.samples)


def _block_hashes(samples: memoryview, width: int, height: int) -> tuple[str, ...]:
    rows = min(_BLOCK_GRID, height)
    cols = min(_BLOCK_GRID, width)
    y_bounds = [index * height // rows for index in range(rows + 1)]
    x_bounds = [index * width // cols for index in range(cols + 1)]
    stride = width * 3
    blocks = []
    for row_index in range(rows):
        y0, y1 = y_bounds[row_index], y_bounds[row_index + 1]
        for col_index in range(cols):
            x0, x1 = x_bounds[col_index], x_bounds[col_index + 1]
            hasher = hashlib.blake2b(digest_size=8)
            hasher.update(f"{x1 - x0}x{y1 - y0}:".encode("ascii"))
            for y in range(y0, y1):
                start = y * stride + x0 * 3
                end = y * stride + x1 * 3
                hasher.update(samples[start:end])
            blocks.append(hasher.hexdigest())
    return tuple(blocks)


def math_image_fingerprint(raw: bytes) -> MathImageFingerprint | None:
    """常规单帧 RGB/RGBA PNG 解码为白底 RGB 后计算尺寸、全像素与分块摘要。"""
    dimensions = _safe_png_dimensions(raw)
    if dimensions is None:
        return None
    width, height = dimensions
    try:
        pixmap = fitz.Pixmap(raw)
        if pixmap.width != width or pixmap.height != height:
            return None
        if pixmap.alpha:
            # 白底页面合成，保留抗锯齿灰度并消除透明黑底；只保留合成后的紧凑摘要。
            with fitz.open() as document:
                page = document.new_page(width=width, height=height)
                page.insert_image(page.rect, stream=raw)
                opaque = page.get_pixmap(alpha=False)
            if opaque.width != width or opaque.height != height or opaque.alpha or opaque.n != 3:
                return None
            view = _samples_view(opaque)
        else:
            if pixmap.n != 3 or pixmap.colorspace != fitz.csRGB:
                pixmap = fitz.Pixmap(fitz.csRGB, pixmap)
            if (
                pixmap.alpha
                or pixmap.n != 3
                or pixmap.width != width
                or pixmap.height != height
            ):
                return None
            view = _samples_view(pixmap)
        if len(view) != width * height * 3:
            return None
        hasher = hashlib.sha256()
        hasher.update(f"{width}x{height}:".encode("ascii"))
        hasher.update(view)
        digest = PIXEL_DIGEST_PREFIX + hasher.hexdigest()
        blocks = _block_hashes(view, width, height)
        return MathImageFingerprint(digest=digest, width=width, height=height, blocks=blocks)
    except (fitz.mupdf.FzErrorBase, OSError, RuntimeError, ValueError):
        return None


def figure_policy(images: object) -> str:
    """按已核验的题干图签名区分：无图 / 纯题干图 / 含选项图。"""
    if images is None:
        return "invalid"
    if not isinstance(images, tuple):
        return "invalid"
    if any(label is not None for label, _ in images):
        return "option"
    return "stem" if images else "none"


def figure_difference_reason(candidate_images: object, target_images: object) -> str:
    """纯规则局部差异诊断；只描述已核验签名差异，不参与任何归并判断。"""
    if candidate_images is None:
        return "candidate_figure_unverified"
    if target_images is None:
        return "target_figure_unverified"
    if figure_policy(target_images) == "option":
        return "option_figure_target_skipped"
    if figure_policy(candidate_images) == "option":
        return "option_figure_candidate_skipped"
    if not candidate_images and target_images:
        return "missing_figure_on_candidate"
    if candidate_images and not target_images:
        return "missing_figure_on_target"
    if len(candidate_images) != len(target_images):
        return "figure_count_mismatch"
    candidate_digests = [digest for _, digest in candidate_images]
    target_digests = [digest for _, digest in target_images]
    if candidate_digests != target_digests and sorted(candidate_digests) == sorted(target_digests):
        return "figure_order_changed"
    if [label for label, _ in candidate_images] != [label for label, _ in target_images]:
        return "figure_order_or_label_mismatch"
    return "figure_pixel_mismatch"


def primary_figure_difference(reasons: object) -> str | None:
    present = set(reasons) if reasons else set()
    for reason in DIFFERENCE_PRIORITY:
        if reason in present:
            return reason
    return next(iter(sorted(present)), None)


def figure_block_difference(candidate_images: object, target_images: object) -> dict[str, int] | None:
    """同尺寸、同序图像比较至多 8x8 分块哈希，返回不同块数与总块数；顺序/尺寸不同返回 None。"""
    if not isinstance(candidate_images, (tuple, list)) or not isinstance(target_images, (tuple, list)):
        return None
    if not candidate_images or len(candidate_images) != len(target_images):
        return None
    candidate_digests = [getattr(item, "digest", None) for item in candidate_images]
    target_digests = [getattr(item, "digest", None) for item in target_images]
    if (
        all(digest is not None for digest in candidate_digests)
        and all(digest is not None for digest in target_digests)
        and candidate_digests != target_digests
        and sorted(candidate_digests) == sorted(target_digests)
    ):
        return None
    total = 0
    differing = 0
    for left, right in zip(candidate_images, target_images):
        if getattr(left, "option_label", None) != getattr(right, "option_label", None):
            return None
        left_width, right_width = getattr(left, "width", 0), getattr(right, "width", 0)
        left_height, right_height = getattr(left, "height", 0), getattr(right, "height", 0)
        left_blocks, right_blocks = getattr(left, "blocks", ()), getattr(right, "blocks", ())
        if (
            left_width <= 0
            or left_width != right_width
            or left_height != right_height
            or not left_blocks
            or len(left_blocks) != len(right_blocks)
        ):
            return None
        total += len(left_blocks)
        differing += sum(1 for a, b in zip(left_blocks, right_blocks) if a != b)
    if total == 0:
        return None
    return {"differing_blocks": differing, "total_blocks": total}
