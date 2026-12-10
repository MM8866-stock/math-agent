"""组卷网图片规范化在保留长图尺寸的同时限制像素总数。"""

import fitz
import pytest

from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.zjw.question_llm import normalize_png


@pytest.mark.parametrize("width,height", [(1768, 4818), (2000, 5000)])
def test_long_bitmap_is_normalized_at_original_dimensions(width, height):
    source = fitz.Pixmap(fitz.csGRAY, fitz.IRect(0, 0, width, height), False)
    source.clear_with(255)

    result = fitz.Pixmap(normalize_png(source.tobytes("png")))

    assert (result.width, result.height) == (width, height)


def test_bitmap_above_normalization_pixel_limit_is_rejected():
    source = fitz.Pixmap(fitz.csGRAY, fitz.IRect(0, 0, 2000, 5001), False)
    source.clear_with(255)

    with pytest.raises(ImportStageError, match="题目图片无效或过大"):
        normalize_png(source.tobytes("png"))


def test_svg_above_normalization_pixel_limit_is_rejected():
    svg = b'<svg xmlns="http://www.w3.org/2000/svg" width="2000" height="5001"></svg>'

    with pytest.raises(ImportStageError, match="题目图片无效或过大"):
        normalize_png(svg)
