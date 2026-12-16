"""T-14 裁图链路证据：0°/90°/180°/270°、非平凡 CropBox、异尺寸页面。

上游契约：适配器只接受已经在**显示空间**给出的 MinerU bbox —— ``page_size`` 必须等于
``page.rect``（应用旋转、按 CropBox 裁剪后的可见区域，见 ``mineru_layout_adapter._take_page``）。
这里用合成 PDF 的已知色块把「渲染图上的位置」当作 MinerU 会报告的 bbox 写进 layout.json，
再走真实的 ``adapt_mineru_layout`` → ``QuestionCropper.crop``，比对裁图中心像素与整页渲染窗口。
"""

from __future__ import annotations

import math

import pymupdf
import pytest

from app.services.imports.mineru_layout_adapter import adapt_mineru_layout
from app.services.imports.question_crops import CropError, QuestionCropper, crop_question

# 色块写在未旋转、Mediabox 绝对坐标里；三者位置不对称，粗粒度错映射会落到别的块或空白上。
MARKERS = (
    ("red", pymupdf.Rect(40, 60, 120, 110), (1.0, 0.0, 0.0)),
    ("green", pymupdf.Rect(150, 200, 200, 260), (0.0, 1.0, 0.0)),
    ("blue", pymupdf.Rect(20, 300, 60, 360), (0.0, 0.0, 1.0)),
)
SMALL_MARKERS = (
    ("red", pymupdf.Rect(10, 20, 60, 50), (1.0, 0.0, 0.0)),
    ("green", pymupdf.Rect(120, 80, 180, 120), (0.0, 1.0, 0.0)),
)
CROPBOX = (10, 20, 290, 390)
CROP_DPI = 170
PREVIEW_DPI = 72  # 1px = 1pt，渲染图坐标直接就是显示空间 point。
TOLERANCE = 24
# 尺寸比对分辨不出坐标空间时只告警：扫描件旋转页没有文字层可核验，硬失败会挡住合法任务。
UNVERIFIED_CODE = "rotated_page_coordinate_space_unverified"


def _rgb(color):
    return tuple(round(value * 255) for value in color)


def _document(specs):
    """specs: [(markers, {width, height, rotation, cropbox})] → 合成 PDF 字节。"""
    with pymupdf.open() as document:
        for markers, options in specs:
            page = document.new_page(width=options.get("width", 300.0), height=options.get("height", 400.0))
            for _name, box, color in markers:
                page.draw_rect(box, color=None, fill=color)
            if options.get("cropbox") is not None:
                page.set_cropbox(pymupdf.Rect(*options["cropbox"]))
            page.set_rotation(options.get("rotation", 0))
        return document.tobytes()


def _pdf(**options):
    return _document([(options.pop("markers", MARKERS), options)])


def _matching_pixel_bytes(pixmap, color, color_counts=None) -> list[bytes]:
    rgb = _rgb(color)
    counts = pixmap.color_count(colors=True) if color_counts is None else color_counts
    return [
        pixel
        for pixel in counts
        if len(pixel) >= 3
        and abs(pixel[0] - rgb[0]) <= TOLERANCE
        and abs(pixel[1] - rgb[1]) <= TOLERANCE
        and abs(pixel[2] - rgb[2]) <= TOLERANCE
    ]


def _find_aligned(data: bytes, needle: bytes, step: int, start: int = 0) -> int:
    pos = data.find(needle, start)
    while pos != -1 and pos % step != 0:
        pos = data.find(needle, pos + 1)
    return pos


def _rfind_aligned(data: bytes, needle: bytes, step: int, end: int | None = None) -> int:
    stop = len(data) if end is None else end
    pos = data.rfind(needle, 0, stop)
    while pos != -1 and pos % step != 0:
        pos = data.rfind(needle, 0, pos + len(needle) - 1)
    return pos


def _color_bbox(pixmap, color, *, samples=None, channels=None, color_counts=None):
    """整页渲染图里该纯色的像素 bbox；1px=1pt 渲染时同时是显示空间的 point bbox。"""
    rgb = _rgb(color)
    width, height = pixmap.width, pixmap.height
    step = pixmap.n if channels is None else channels
    stride = width * step
    raw = pixmap.samples if samples is None else samples
    left = top = max(width, height)
    right = bottom = -1
    for needle in _matching_pixel_bytes(pixmap, color, color_counts):
        first_byte = _find_aligned(raw, needle, step)
        if first_byte == -1:
            continue
        last_byte = _rfind_aligned(raw, needle, step)
        first_y = first_byte // stride
        last_y = last_byte // stride
        top = min(top, first_y)
        bottom = max(bottom, last_y)
        for y in range(first_y, last_y + 1):
            row = raw[y * stride : (y + 1) * stride]
            row_left = _find_aligned(row, needle, step)
            if row_left == -1:
                continue
            row_right = _rfind_aligned(row, needle, step)
            left = min(left, row_left // step)
            right = max(right, row_right // step)
    assert right >= 0, f"渲染图里找不到色块 {rgb}"
    return pymupdf.Rect(left, top, right + 1, bottom + 1)


def _truth(page, markers=MARKERS):
    """按渲染像素得到每个色块在显示空间的位置（MinerU 取框用的那套坐标）。"""
    pixmap = page.get_pixmap(dpi=PREVIEW_DPI, alpha=False)
    samples = pixmap.samples
    channels = pixmap.n
    color_counts = pixmap.color_count(colors=True)
    return {
        name: _color_bbox(
            pixmap, color, samples=samples, channels=channels, color_counts=color_counts
        )
        for name, _box, color in markers
    }


def _layout(pages):
    return {"_version_name": "3.4.4", "_backend": "hybrid", "pdf_info": pages}


def _page(index, display, boxes):
    blocks = [
        {"type": "image", "bbox": [round(float(value), 2) for value in box], "lines": [], "angle": 0}
        for box in boxes
    ]
    return {
        "page_idx": index,
        "page_size": [round(display.width, 2), round(display.height, 2)],
        "para_blocks": blocks,
        "discarded_blocks": [],
        "preproc_blocks": blocks,
    }


def _display_vector(box, display):
    """显示空间 point bbox → 0..1000 清单坐标（适配器对外承诺的那一步）。"""
    values = (box.x0 - display.x0, box.y0 - display.y0, box.x1 - display.x0, box.y1 - display.y0)
    spans = (display.width, display.height, display.width, display.height)
    return [round(min(1000.0, max(0.0, 1000.0 * value / span)), 2) for value, span in zip(values, spans)]


def _assert_display_rect(rect):
    assert len(rect) == 4
    assert all(0.0 <= value <= 1000.0 for value in rect), rect
    assert rect[0] < rect[2] and rect[1] < rect[3], f"面积必须为正：{rect}"


def _unverified_warnings(mapped):
    """适配器对「显示空间与未旋转空间尺寸相同」的页面给出的告警；只告警，不失败关闭。"""
    return [item for item in mapped["diagnostics"] if item["code"] == UNVERIFIED_CODE]


def _present_markers(pixmap, markers=MARKERS):
    """一次扫描列出裁图里出现的色块名；用来证明既没有裁偏也没有裁到重复区域。"""
    colors = {name: _rgb(color) for name, _box, color in markers}
    present: set[str] = set()
    for pixel in pixmap.color_count(colors=True):
        if len(pixel) < 3:
            continue
        for name, rgb in colors.items():
            if name in present:
                continue
            if (
                abs(pixel[0] - rgb[0]) <= TOLERANCE
                and abs(pixel[1] - rgb[1]) <= TOLERANCE
                and abs(pixel[2] - rgb[2]) <= TOLERANCE
            ):
                present.add(name)
    return present


def _pixel_window(pixmap, left, top, right, bottom):
    channels = pixmap.n
    stride = pixmap.width * channels
    samples = pixmap.samples
    left_offset = left * channels
    right_offset = right * channels
    return b"".join(
        samples[row * stride + left_offset : row * stride + right_offset]
        for row in range(top, bottom)
    )


@pytest.mark.parametrize("cropbox", [None, CROPBOX], ids=["mediabox", "cropbox"])
@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_adapted_rects_crop_to_the_rendered_block(rotation, cropbox):
    """校验适配后的区域框按渲染块裁剪，覆盖各旋转角与 cropbox。"""
    pdf = _pdf(rotation=rotation, cropbox=cropbox)
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        page = document[0]
        display, cropbox_values, truth = page.rect, list(page.cropbox), _truth(page)
        layout = _layout([_page(0, display, [*truth.values(), display])])
        full = page.get_pixmap(dpi=CROP_DPI, alpha=False)

    mapped = adapt_mineru_layout(layout, pdf, artifact_id="layout", artifact_sha256="0" * 64)
    assert mapped["ok"] is True, mapped["error_message"]
    assert mapped["pages"][0]["display_size"] == [round(display.width, 2), round(display.height, 2)]
    assert mapped["pages"][0]["rotation"] == rotation
    assert mapped["pages"][0]["cropbox"] == [round(float(value), 2) for value in cropbox_values]
    blocks = [block for block in mapped["blocks"] if block["label_input"]]
    assert len(blocks) == len(MARKERS) + 1
    # 只有「旋转或 CropBox 原点把显示空间挪开，且尺寸比对分辨不出」的页面才需要人工核对：
    # rotation=0 且原点为 (0,0) 时显示空间就是 MediaBox 空间；300x400 的 90°/270° 未旋转尺寸
    # 声明会失败关闭（正方形/近正方形页面分辨不出，由本文件末尾的用例覆盖）。
    warnings = _unverified_warnings(mapped)
    if rotation == 180 or cropbox is not None:
        assert [(item["severity"], item["page_no"], item["block_id"]) for item in warnings] == [("warning", 1, "page-1")]
    else:
        assert warnings == []
    for block in blocks:
        _assert_display_rect(block["rect"])

    with QuestionCropper(pdf, dpi=CROP_DPI) as cropper:
        for block, (name, _box, color) in zip(blocks, MARKERS):
            expected = _display_vector(truth[name], display)
            assert block["rect"] == pytest.approx(expected, abs=0.5), (rotation, cropbox, name)
            _pdf_bytes, previews = cropper.crop([{"page_no": 1, "rect": block["rect"], "role": "figure"}])
            crop = pymupdf.Pixmap(previews[0])
            left = math.floor(block["rect"][0] / 1000 * full.width)
            top = math.floor(block["rect"][1] / 1000 * full.height)
            right = math.ceil(block["rect"][2] / 1000 * full.width)
            bottom = math.ceil(block["rect"][3] / 1000 * full.height)
            assert (crop.width, crop.height) == (right - left, bottom - top), (rotation, cropbox, name)
            assert crop.samples == _pixel_window(full, left, top, right, bottom)
            assert crop.pixel(crop.width // 2, crop.height // 2) == _rgb(color), (rotation, cropbox, name)
            assert _present_markers(crop) == {name}, (rotation, cropbox, name)

        assert blocks[-1]["rect"] == [0.0, 0.0, 1000.0, 1000.0], (rotation, cropbox)
        _pdf_bytes, previews = cropper.crop([{"page_no": 1, "rect": blocks[-1]["rect"], "role": "question"}])
        whole_page = pymupdf.Pixmap(previews[0])
        assert (whole_page.width, whole_page.height) == (full.width, full.height)
        assert whole_page.samples == full.samples


def test_mixed_page_sizes_map_per_page_and_reject_a_neighbour_size():
    """校验混排页面逐页映射坐标，并拒绝相邻页尺寸。"""
    pdf = _document([
        (MARKERS, {"rotation": 90, "cropbox": CROPBOX}),
        (SMALL_MARKERS, {"width": 200.0, "height": 140.0, "rotation": 270}),
    ])
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        first, second = document[0], document[1]
        assert (first.rect.width, first.rect.height) == (370.0, 280.0)
        assert (second.rect.width, second.rect.height) == (140.0, 200.0)
        first_display, second_display = first.rect, second.rect
        first_truth, small_truth = _truth(first), _truth(second, SMALL_MARKERS)
        layout = _layout([
            _page(0, first_display, [*first_truth.values()]),
            _page(1, second_display, [*small_truth.values()]),
        ])

    mapped = adapt_mineru_layout(layout, pdf, artifact_id="layout", artifact_sha256="0" * 64)
    assert mapped["ok"] is True, mapped["error_message"]
    assert mapped["page_count"] == 2
    assert [page["rotation"] for page in mapped["pages"]] == [90, 270]
    assert [page["display_size"] for page in mapped["pages"]] == [[370.0, 280.0], [140.0, 200.0]]
    blocks = [block for block in mapped["blocks"] if block["label_input"]]
    assert [block["page_no"] for block in blocks] == [1, 1, 1, 2, 2]
    for block in blocks:
        _assert_display_rect(block["rect"])
    for index, (name, _box, color) in enumerate(SMALL_MARKERS):
        rect = blocks[len(MARKERS) + index]["rect"]
        assert rect == pytest.approx(_display_vector(small_truth[name], second_display), abs=0.5)
        _pdf_bytes, previews = crop_question(pdf, [{"page_no": 2, "rect": rect, "role": "figure"}])
        crop = pymupdf.Pixmap(previews[0])
        assert crop.pixel(crop.width // 2, crop.height // 2) == _rgb(color)
        assert _present_markers(crop, SMALL_MARKERS) == {name}

    # 异尺寸页面不能顶替别页的 page_size：显式失败，不套用别页比例也不返回半份清单。
    swapped = _layout([
        _page(0, first_display, [*first_truth.values()]),
        _page(1, first_display, [*small_truth.values()]),
    ])
    rejected = adapt_mineru_layout(swapped, pdf)
    assert rejected["ok"] is False
    assert rejected["error_code"] == "MINERU_COORDINATES_UNMAPPABLE"
    assert rejected["blocks"] == []


@pytest.mark.parametrize("rotation", [90, 270])
def test_unrotated_cropbox_size_on_a_rotated_page_fails_closed(rotation):
    """校验旋转页上用未旋转 cropbox 尺寸时按失败关闭处理。"""
    pdf = _pdf(rotation=rotation, cropbox=CROPBOX)
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        page = document[0]
        unrotated = pymupdf.Rect(0.0, 0.0, page.cropbox.width, page.cropbox.height)
        assert (unrotated.width, unrotated.height) != (page.rect.width, page.rect.height)
        layout = _layout([_page(0, unrotated, [pymupdf.Rect(30, 40, 120, 110)])])
    mapped = adapt_mineru_layout(layout, pdf)
    assert mapped["ok"] is False
    assert mapped["error_code"] == "MINERU_COORDINATES_UNMAPPABLE"
    assert mapped["blocks"] == []


@pytest.mark.parametrize("rotation, caught", [(90, True), (270, True), (180, False)])
def test_unrotated_parser_space_needs_manual_check_when_the_display_size_matches(rotation, caught):
    """宽度交换的页面失败关闭；尺寸相同的页面无法自动分辨，只能告警要求人工核对。

    MinerU 在渲染图上取框（显示空间），但本地没有旋转页真实产物（实施记录：旋转页 0 例），
    ``page_size`` 与 ``page.rect`` 尺寸一致时分不出 MinerU 报的是显示空间还是未旋转坐标。
    180° 正好尺寸一致：适配器不失败关闭，而是给出 rotated_page_coordinate_space_unverified
    告警，要求第一次审核对照原页确认题框位置。下面记录的像素后果说明未经人工核对不能采信。
    """
    pdf = _pdf(rotation=rotation)
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        page = document[0]
        truth = _truth(page)
        layout = _layout([_page(0, pymupdf.Rect(0.0, 0.0, 300.0, 400.0), [MARKERS[0][1]])])
        display_vector = _display_vector(truth["red"], page.rect)

    mapped = adapt_mineru_layout(layout, pdf)
    if caught:
        # 宽高交换：尺寸比对能识破 → 失败关闭，也不需要「无法核验」告警。
        assert mapped["ok"] is False
        assert mapped["error_code"] == "MINERU_COORDINATES_UNMAPPABLE"
        assert mapped["blocks"] == []
        assert _unverified_warnings(mapped) == []
        return
    assert mapped["ok"] is True, mapped["error_message"]
    warnings = _unverified_warnings(mapped)
    assert len(warnings) == 1
    warning = warnings[0]
    assert (warning["severity"], warning["block_id"], warning["page_no"], warning["question_keys"]) == (
        "warning", "page-1", 1, [],
    )
    assert "无法自动核验" in warning["message"] and "对照原页" in warning["message"]
    rect = mapped["blocks"][0]["rect"]
    _assert_display_rect(rect)
    assert rect != pytest.approx(display_vector, abs=0.5)
    mirror = [1000 - display_vector[2], 1000 - display_vector[3], 1000 - display_vector[0], 1000 - display_vector[1]]
    assert rect == pytest.approx(mirror, abs=0.5), "180° 的坐标空间错配正好是页面点镜像"
    # 记录的像素后果：镜像位置的窗口拿不到原色块，中心是白的。
    _pdf_bytes, previews = crop_question(pdf, [{"page_no": 1, "rect": rect, "role": "figure"}])
    crop = pymupdf.Pixmap(previews[0])
    assert crop.pixel(crop.width // 2, crop.height // 2) != _rgb(MARKERS[0][2])
    assert _present_markers(crop) == set()


@pytest.mark.parametrize("rotation", [90, 270])
def test_square_rotated_page_cannot_be_told_apart_by_size_and_needs_manual_check(rotation):
    """正方形页面 90°/270°：未旋转尺寸与显示尺寸都能通过尺寸比对，必须告警而不是静默接受。

    300x300 的页面交换宽高后还是 300x300，「上游按未旋转尺寸声明 page_size、报未旋转原始
    坐标」与「按显示尺寸声明」在尺寸比对下同样合法，本地分辨不出这套坐标空间，只能给出
    rotated_page_coordinate_space_unverified 告警；下面记录的像素后果说明未经人工核对不能采信。
    """
    pdf = _pdf(markers=MARKERS[:1], width=300.0, height=300.0, rotation=rotation)
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        page = document[0]
        display = page.rect
        assert (display.width, display.height) == (300.0, 300.0)
        truth = _truth(page, MARKERS[:1])
        display_vector = _display_vector(truth["red"], display)
        unrotated = pymupdf.Rect(0.0, 0.0, page.cropbox.width, page.cropbox.height)
        layout = _layout([_page(0, unrotated, [MARKERS[0][1]])])

    mapped = adapt_mineru_layout(layout, pdf)
    assert mapped["ok"] is True, mapped["error_message"]
    warnings = _unverified_warnings(mapped)
    assert len(warnings) == 1
    warning = warnings[0]
    assert (warning["severity"], warning["block_id"], warning["page_no"], warning["question_keys"]) == (
        "warning", "page-1", 1, [],
    )
    assert "无法自动核验" in warning["message"] and "对照原页" in warning["message"]
    rect = mapped["blocks"][0]["rect"]
    _assert_display_rect(rect)
    assert rect == pytest.approx(_display_vector(MARKERS[0][1], display), abs=0.5), "未旋转 bbox 被直接当成显示空间 point"
    assert rect != pytest.approx(display_vector, abs=0.5), "错配的窗口不是题框在显示空间的位置"
    # 记录的像素后果：窗口里没有目标色块，中心是白的。
    _pdf_bytes, previews = crop_question(pdf, [{"page_no": 1, "rect": rect, "role": "figure"}])
    crop = pymupdf.Pixmap(previews[0])
    assert crop.pixel(crop.width // 2, crop.height // 2) != _rgb(MARKERS[0][2])
    assert _present_markers(crop, MARKERS[:1]) == set()


def test_near_square_rotated_page_within_the_size_tolerance_needs_manual_check():
    """300x302 旋转 90°：交换后的宽高差 2pt，仍在尺寸比对容差内，同样只能告警。

    容差内的近正方形页面与正方形页面同属「尺寸比对分辨不出坐标空间」；3pt 以上的差异
    （见下面 300x303 的用例）才会在尺寸比对处失败关闭。
    """
    pdf = _pdf(markers=MARKERS[:1], width=300.0, height=302.0, rotation=90)
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        page = document[0]
        display = page.rect
        assert (display.width, display.height) == (302.0, 300.0)
        truth = _truth(page, MARKERS[:1])
        display_vector = _display_vector(truth["red"], display)
        unrotated = pymupdf.Rect(0.0, 0.0, page.cropbox.width, page.cropbox.height)
        layout = _layout([_page(0, unrotated, [MARKERS[0][1]])])

    mapped = adapt_mineru_layout(layout, pdf)
    assert mapped["ok"] is True, mapped["error_message"]
    warnings = _unverified_warnings(mapped)
    assert [(item["severity"], item["page_no"], item["block_id"]) for item in warnings] == [("warning", 1, "page-1")]
    rect = mapped["blocks"][0]["rect"]
    _assert_display_rect(rect)
    assert rect != pytest.approx(display_vector, abs=0.5), "错配的窗口不是题框在显示空间的位置"
    _pdf_bytes, previews = crop_question(pdf, [{"page_no": 1, "rect": rect, "role": "figure"}])
    assert _present_markers(pymupdf.Pixmap(previews[0]), MARKERS[:1]) == set()


def test_a_square_page_beyond_the_size_tolerance_still_fails_closed_without_the_warning():
    """300x303 旋转 90°：宽高差 3pt 超出容差，尺寸比对能识破未旋转声明 → 失败关闭且不告警。"""
    pdf = _pdf(markers=MARKERS[:1], width=300.0, height=303.0, rotation=90)
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        page = document[0]
        assert (page.rect.width, page.rect.height) == (303.0, 300.0)
        unrotated = pymupdf.Rect(0.0, 0.0, page.cropbox.width, page.cropbox.height)
        display = pymupdf.Rect(0.0, 0.0, page.rect.width, page.rect.height)
        unrotated_layout = _layout([_page(0, unrotated, [MARKERS[0][1]])])
        display_layout = _layout([_page(0, display, [MARKERS[0][1]])])

    rejected = adapt_mineru_layout(unrotated_layout, pdf)
    assert rejected["ok"] is False
    assert rejected["error_code"] == "MINERU_COORDINATES_UNMAPPABLE"
    assert rejected["blocks"] == []
    assert _unverified_warnings(rejected) == []
    # 尺寸比对能分辨这两套空间：按显示尺寸声明是正常输入，不该被新条件误告警。
    resolved = adapt_mineru_layout(display_layout, pdf)
    assert resolved["ok"] is True, resolved["error_message"]
    assert _unverified_warnings(resolved) == []


@pytest.mark.parametrize("size", [(300.0, 400.0), (300.0, 300.0)], ids=["portrait", "square"])
def test_unrotated_page_without_cropbox_offset_keeps_no_warning(size):
    """rotation=0 且 CropBox 原点为 (0,0)：显示空间就是未旋转坐标空间本身，没有坐标歧义。

    正方形页面尺寸同样「一致」，但旋转为 0 时既没有宽高交换也没有平移，不该新增告警。
    """
    width, height = size
    pdf = _pdf(markers=MARKERS[:1], width=width, height=height, rotation=0)
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        page = document[0]
        display = page.rect
        assert (page.cropbox.x0, page.cropbox.y0) == (0.0, 0.0)
        assert (page.cropbox.width, page.cropbox.height) == (display.width, display.height)
        truth = _truth(page, MARKERS[:1])
        layout = _layout([_page(0, display, [MARKERS[0][1]])])
        display_vector = _display_vector(truth["red"], display)

    mapped = adapt_mineru_layout(layout, pdf)
    assert mapped["ok"] is True, mapped["error_message"]
    assert _unverified_warnings(mapped) == []
    assert mapped["blocks"][0]["rect"] == pytest.approx(display_vector, abs=0.5)


def test_a_page_ambiguous_for_two_reasons_still_reports_a_single_warning():
    """180° 加 CropBox 偏移同时命中两条「分辨不出」的原因，每页仍只有一条告警，不重复。"""
    pdf = _pdf(markers=MARKERS[:1], rotation=180, cropbox=CROPBOX)
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        page = document[0]
        assert page.rotation == 180 and (page.cropbox.x0, page.cropbox.y0) != (0.0, 0.0)
        unrotated = pymupdf.Rect(0.0, 0.0, page.cropbox.width, page.cropbox.height)
        layout = _layout([_page(0, unrotated, [MARKERS[0][1]])])

    mapped = adapt_mineru_layout(layout, pdf)
    assert mapped["ok"] is True, mapped["error_message"]
    warnings = _unverified_warnings(mapped)
    assert [(item["severity"], item["page_no"], item["block_id"]) for item in warnings] == [("warning", 1, "page-1")]


def test_the_warning_points_at_the_rotated_square_page_of_a_multi_page_layout():
    """多页时告警要落在真正分辨不出的那一页：第 1 页正常不告警，第 2 页正方形旋转页告警。"""
    pdf = _document([
        (MARKERS[:1], {"width": 300.0, "height": 400.0}),
        (MARKERS[:1], {"width": 300.0, "height": 300.0, "rotation": 90}),
    ])
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        first, second = document[0], document[1]
        layout = _layout([
            _page(0, first.rect, [MARKERS[0][1]]),
            _page(1, pymupdf.Rect(0.0, 0.0, second.cropbox.width, second.cropbox.height), [MARKERS[0][1]]),
        ])

    mapped = adapt_mineru_layout(layout, pdf)
    assert mapped["ok"] is True, mapped["error_message"]
    assert [page["rotation"] for page in mapped["pages"]] == [0, 90]
    warnings = _unverified_warnings(mapped)
    assert [(item["severity"], item["page_no"], item["block_id"]) for item in warnings] == [("warning", 2, "page-2")]


def test_offset_cropbox_of_a_same_size_page_also_needs_manual_coordinate_check():
    """rotation=0 但 CropBox 原点不为 (0,0)：显示空间是 CropBox 区域，尺寸比对同样分辨不出
    「按 CropBox 尺寸声明、却报 MediaBox 绝对坐标」的输入，适配器只告警交人工核对。

    与 180° 那条用例同属「无法自动分辨、必须人工核对」的边界：ok=True 不等于坐标已经核验，
    记录的像素后果说明未经人工对照原页不能直接采信这张裁图。
    """
    pdf = _pdf(rotation=0, cropbox=CROPBOX)
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        page = document[0]
        assert (page.cropbox.x0, page.cropbox.y0) != (0.0, 0.0)
        truth = _truth(page)
        display_vector = _display_vector(truth["red"], page.rect)
        # 上游按 CropBox 尺寸声明 page_size，但 bbox 是 MediaBox 绝对坐标（未旋转的原始坐标空间）。
        declared = pymupdf.Rect(0.0, 0.0, page.cropbox.width, page.cropbox.height)
        unrotated_vector = _display_vector(MARKERS[0][1], page.rect)
        layout = _layout([_page(0, declared, [MARKERS[0][1]])])

    mapped = adapt_mineru_layout(layout, pdf)
    assert mapped["ok"] is True, mapped["error_message"]
    warnings = _unverified_warnings(mapped)
    assert len(warnings) == 1
    warning = warnings[0]
    assert (warning["severity"], warning["block_id"], warning["page_no"], warning["question_keys"]) == (
        "warning", "page-1", 1, [],
    )
    rect = mapped["blocks"][0]["rect"]
    _assert_display_rect(rect)
    assert rect != pytest.approx(display_vector, abs=0.5), "错配时拿到的是未旋转绝对坐标，不是题框的显示位置"
    assert rect == pytest.approx(unrotated_vector, abs=0.5), "未旋转绝对坐标被直接当成显示空间 point"
    # 记录的像素后果：窗口整体偏移了一个 CropBox 原点，与题框窗口不是同一块像素。
    _pdf_bytes, previews = crop_question(pdf, [{"page_no": 1, "rect": rect, "role": "figure"}])
    _pdf_bytes, correct = crop_question(pdf, [{"page_no": 1, "rect": display_vector, "role": "figure"}])
    assert pymupdf.Pixmap(previews[0]).samples != pymupdf.Pixmap(correct[0]).samples


def test_sub_point_block_is_refused_by_the_cropper_instead_of_guessing_pixels():
    """适配器只按页面 point 判正面积；显示空间不足 1pt 的块由裁剪端失败关闭，不猜像素。"""
    pdf = _pdf(rotation=90)
    layout = _layout([_page(0, pymupdf.Rect(0.0, 0.0, 400.0, 300.0), [pymupdf.Rect(290, 40, 340, 40.5)])])
    mapped = adapt_mineru_layout(layout, pdf)
    assert mapped["ok"] is True, mapped["error_message"]
    rect = mapped["blocks"][0]["rect"]
    _assert_display_rect(rect)
    with pytest.raises(CropError):
        crop_question(pdf, [{"page_no": 1, "rect": rect, "role": "figure"}])


@pytest.mark.parametrize("nested", [False, True], ids=["block", "child"])
@pytest.mark.parametrize("angle", [90, 1.5])
def test_nonzero_block_angle_is_not_mapped_as_axis_aligned(nested, angle):
    """解析端纠偏角度无法逆映射：带 angle 的块必须失败关闭，不当作轴对齐矩形裁图。

    ``mineru_layout_adapter._nonzero_angle`` 覆盖 para_blocks/discarded_blocks 及其子块：
    父块（``blocks`` 容器）保持 angle=0，只有子块角度非零时也必须拒绝。
    """
    pdf = _pdf(rotation=90)
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        display = document[0].rect
    raw = {"type": "image", "bbox": [290, 40, 340, 120], "angle": 0, "lines": []}
    block = {"type": "image", "bbox": [290, 40, 340, 120], "angle": 0, "lines": [], "blocks": [raw]} if nested else raw
    page = _page(0, display, [])  # 空块列表，后面按 raw 结构手工放入带角度的块。
    page["para_blocks"] = page["preproc_blocks"] = [block]
    assert adapt_mineru_layout(_layout([page]), pdf)["ok"] is True  # angle 全为 0 的正向对照，失败只来自角度。
    if nested:
        # 父块保持 angle=0：只看顶层块的实现会漏过这条「只有子块带角度」的回归。
        raw["angle"] = angle
        assert block["angle"] == 0
    else:
        block["angle"] = angle
    mapped = adapt_mineru_layout(_layout([page]), pdf)
    assert mapped["ok"] is False
    assert mapped["error_code"] == "MINERU_COORDINATES_UNMAPPABLE"
    assert mapped["blocks"] == []
