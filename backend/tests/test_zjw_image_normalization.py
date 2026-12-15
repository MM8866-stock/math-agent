"""组卷网图片规范化在保留长图尺寸的同时限制像素总数。"""

import fitz
import pytest

from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.zjw.question_llm import normalize_png


def test_valid_png_is_returned_without_reencoding():
    source = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 20, 20), False)
    source.clear_with(127)
    raw = source.tobytes("png")

    result = normalize_png(raw)

    assert result is raw


@pytest.mark.parametrize("damage", ["truncated", "crc"])
def test_damaged_png_is_rejected_even_when_decoder_is_lenient(damage):
    source = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 20, 20), False)
    source.clear_with(127)
    raw = source.tobytes("png")
    broken = raw[:-12] if damage == "truncated" else raw[:-1] + bytes([raw[-1] ^ 1])

    with pytest.raises(ImportStageError, match="题目图片无效或过大"):
        normalize_png(broken)


def test_non_png_bitmap_and_svg_are_still_transcoded_to_png():
    source = fitz.Pixmap(fitz.csRGB, fitz.IRect(0, 0, 20, 20), False)
    source.clear_with(127)
    jpeg = source.tobytes("jpeg")
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20"><rect width="20" height="20"/></svg>'

    assert normalize_png(jpeg).startswith(b"\x89PNG\r\n\x1a\n")
    assert normalize_png(svg).startswith(b"\x89PNG\r\n\x1a\n")


@pytest.mark.parametrize("width,height", [(1768, 4818), (2000, 5001), (2000, 10000)])
def test_long_bitmap_is_normalized_at_original_dimensions(width, height):
    source = fitz.Pixmap(fitz.csGRAY, fitz.IRect(0, 0, width, height), False)
    source.clear_with(255)

    result = fitz.Pixmap(normalize_png(source.tobytes("png")))

    assert (result.width, result.height) == (width, height)


def test_bitmap_above_normalization_pixel_limit_is_rejected():
    source = fitz.Pixmap(fitz.csGRAY, fitz.IRect(0, 0, 2000, 10001), False)
    source.clear_with(255)

    with pytest.raises(ImportStageError, match="题目图片无效或过大"):
        normalize_png(source.tobytes("png"))


def test_svg_above_normalization_pixel_limit_is_rejected():
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="2000" height="10001"></svg>'

    with pytest.raises(ImportStageError, match="题目图片无效或过大"):
        normalize_png(svg)
