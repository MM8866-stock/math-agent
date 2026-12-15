"""定位几何与裁剪的公共回归：留白收缩、分栏、跨页、答案分段与像素级裁剪。

旧 region-v1 的原生 PDF 块抽取、文本分组回退与视觉矩形定位已随旧协议退役删除；
旋转/裁剪框的显示空间映射由 `test_rotation_crop_display_space.py` 走 MinerU 适配器覆盖。
"""

from copy import deepcopy
import math

import pymupdf
import pytest

from app.services.imports.layout_config import CROP_PROFILE, LEGACY_CROP_PROFILE
from app.services.imports.layout_geometry import contains, content_diagnostics
from app.services.imports.layout_labels import manifest_from_block_labels
from app.services.imports.question_crops import CropError, QuestionCropper, crop_question
from app.services.imports.question_regions import parse_region_manifest
from app.services.imports.recognition import recognition_fields


def block(key, rect, text="1. Question", *, page=1, kind="text"):
    """构造带坐标与类型的块输入。"""
    return {"id": key, "page_no": page, "rect": rect, "text": text, "kind": kind, "image": kind != "text"}


def labels(*rows, questions=None):
    """按 (block_id, owner_key, role) 行元组构造 v4 分组标签输入。

    题目条目默认单题 q0001；所有块都归入该题，题目/材料身份由 owner_key 决定。
    """
    groups: dict[str, dict[str, list[str]]] = {}
    for key, owner_key, role in rows:
        groups.setdefault(owner_key, {}).setdefault(role, []).append(key)
    question_rows = questions or [
        {"question_key": owner_key, "question_no": str(index), "section_key": "s1"}
        for index, owner_key in enumerate(groups, 1)
    ]
    return {
        "schema_version": "question-block-labels-v4",
        "questions": [
            {**question, "blocks": groups.get(question["question_key"], {})}
            for question in question_rows
        ],
        "shared_materials": [],
        "excluded": [],
        "unresolved": [],
    }


def sample_pdf(*, text=True, figure=True, rotation=0, cropbox=False, blank_page=False):
    """生成可定制的样例 PDF，可控制文本、图形、旋转与裁剪框。"""
    with pymupdf.open() as doc:
        page = doc.new_page(width=300, height=400)
        if text:
            page.insert_text((40, 80), "1. Question")
        if figure:
            page.draw_rect(pymupdf.Rect(80, 110, 160, 190), color=(1, 0, 0), fill=(1, 0, 0))
            page.draw_line((40, 210), (180, 210))
        if cropbox:
            page.set_cropbox(pymupdf.Rect(10, 20, 290, 390))
        page.set_rotation(rotation)
        if blank_page:
            doc.new_page(width=300, height=400)
        return doc.tobytes()


def test_single_question_and_parenthesized_number_are_valid():
    """验证单题标签与带括号题号可通过校验，并按留白扩张裁剪框。"""
    payload = labels(("a", "q0001", "question_start"))
    payload["questions"][0]["question_no"] = "(3)"
    result, _extras = manifest_from_block_labels(payload, [block("a", [60, 20, 700, 60])])
    assert len(result["questions"]) == 1
    assert result["questions"][0]["question_no"] == "(3)"
    assert result["questions"][0]["parts"][0]["rect"] == [52, 12, 720, 84]


def test_geometry_includes_the_full_figure_and_never_trims_owned_content():
    """验证几何包含完整图形、不裁掉已有内容，且结果与块顺序无关。"""
    blocks = [
        block("a", [120, 180, 860, 225]),
        block("b", [120, 232, 680, 320], "options"),
        block("g", [700, 240, 860, 410], "", kind="vector"),
        block("c", [120, 440, 860, 485], "2. Second"),
    ]
    payload = labels(
        ("a", "q0001", "question_start"),
        ("b", "q0001", "option"),
        ("g", "q0001", "figure"),
        ("c", "q0002", "question_start"),
        questions=[
            {"question_key": "q0001", "question_no": "1", "section_key": "s1"},
            {"question_key": "q0002", "question_no": "2", "section_key": "s1"},
        ],
    )
    result, extras = manifest_from_block_labels(payload, blocks)
    assert result["questions"][0]["parts"][0]["rect"] == [112, 172, 880, 423]
    assert content_diagnostics(parse_region_manifest(result, page_count=1), extras["stats"]["block_evidence"]) == []
    assert result == manifest_from_block_labels(deepcopy(payload), list(reversed(blocks)))[0]


def test_tight_spacing_only_removes_padding():
    """验证相邻两题只去掉多余留白，不越界裁掉对方内容。"""
    blocks = [block("a", [60, 100, 700, 120]), block("b", [60, 121, 700, 145], "2. Second")]
    payload = labels(
        ("a", "q0001", "question_start"),
        ("b", "q0002", "question_start"),
        questions=[
            {"question_key": "q0001", "question_no": "1", "section_key": "s1"},
            {"question_key": "q0002", "question_no": "2", "section_key": "s1"},
        ],
    )
    result, _extras = manifest_from_block_labels(payload, blocks)
    assert result["questions"][0]["parts"][0]["rect"][3] == 120
    assert result["questions"][1]["parts"][0]["rect"][1] == 121
    for question, source in zip(result["questions"], blocks):
        assert contains(question["parts"][0]["rect"], source["rect"])


def test_double_columns_do_not_close_each_others_bottoms():
    """验证双栏排版互不封底，两栏各自按自身内容确定边界。"""
    blocks = [
        block("a", [60, 100, 420, 130]), block("body", [60, 150, 420, 400], "body"),
        block("b", [550, 90, 950, 240], "2. Right column"),
    ]
    payload = labels(
        ("a", "q0001", "question_start"),
        ("body", "q0001", "question_body"),
        ("b", "q0002", "question_start"),
        questions=[
            {"question_key": "q0001", "question_no": "1", "section_key": "s1"},
            {"question_key": "q0002", "question_no": "2", "section_key": "s1"},
        ],
    )
    result, _extras = manifest_from_block_labels(payload, blocks)
    assert [q["question_no"] for q in result["questions"]] == ["1", "2"]
    assert result["questions"][0]["parts"][0]["rect"] == [52, 92, 440, 424]
    assert result["questions"][1]["parts"][0]["rect"] == [542, 82, 970, 264]


def test_same_question_can_continue_in_another_column_on_the_same_page():
    """验证同一题可在同页另一栏延续，续接部分单独成段且清单有效。"""
    blocks = [
        block("a", [60, 700, 420, 820]), block("body", [550, 80, 950, 180], "continued"),
        block("b", [550, 300, 950, 350], "2. Next"),
    ]
    payload = labels(
        ("a", "q0001", "question_start"),
        ("body", "q0001", "question_body"),
        ("b", "q0002", "question_start"),
        questions=[
            {"question_key": "q0001", "question_no": "1", "section_key": "s1"},
            {"question_key": "q0002", "question_no": "2", "section_key": "s1"},
        ],
    )
    result, _extras = manifest_from_block_labels(payload, blocks)
    first = result["questions"][0]
    assert len(first["parts"]) == 2
    assert [p["role"] for p in first["parts"]] == ["question", "continuation"]
    assert first["parts"][0]["rect"][2] < first["parts"][1]["rect"][0]
    assert all(q["valid"] for q in parse_region_manifest(result, page_count=1)["questions"])


def test_separate_answer_does_not_wrap_another_question():
    """验证独立答案段不会把中间的另一题包进本题范围。"""
    blocks = [
        block("a", [60, 100, 900, 150]),
        block("b", [60, 250, 900, 300], "2. Next"),
        block("answer", [60, 400, 900, 450], "answer"),
    ]
    payload = labels(
        ("a", "q0001", "question_start"),
        ("b", "q0002", "question_start"),
        ("answer", "q0001", "answer"),
        questions=[
            {"question_key": "q0001", "question_no": "1", "section_key": "s1"},
            {"question_key": "q0002", "question_no": "2", "section_key": "s1"},
        ],
    )
    result, _extras = manifest_from_block_labels(payload, blocks)
    assert [p["role"] for p in result["questions"][0]["parts"]] == ["question", "answer"]
    assert all(q["valid"] for q in parse_region_manifest(result, page_count=1)["questions"])


def test_new_crop_does_not_export_color_outside_the_saved_rectangle():
    """验证新裁剪配置不会导出保存矩形之外的颜色，旧配置才会带出。"""
    with pymupdf.open() as doc:
        page = doc.new_page(width=300, height=400)
        # 原题在 y=100..180；第二题标记在最终框 y=200 之外、旧扩边 5.6pt 之内。
        page.draw_rect(pymupdf.Rect(60, 100, 240, 180), fill=(0, 1, 0), color=(0, 1, 0))
        page.draw_rect(pymupdf.Rect(60, 202, 240, 204), fill=(1, 0, 0), color=(1, 0, 0))
        pdf = doc.tobytes()
    parts = [{"page_no": 1, "rect": [150, 200, 850, 500], "role": "question"}]
    _, exact = crop_question(pdf, parts)
    _, legacy = crop_question(pdf, parts, profile=LEGACY_CROP_PROFILE)
    def has_red(image):
        pix = pymupdf.Pixmap(image)
        return any(pix.pixel(pix.width // 2, y)[0] > 200 and pix.pixel(pix.width // 2, y)[1] < 80 for y in range(pix.height))
    assert has_red(exact[0]) is False
    assert has_red(legacy[0]) is True
    assert exact[0] != legacy[0]


def test_rotated_cropbox_uses_the_same_display_space_for_blocks_and_pixels():
    """验证旋转与裁剪框下，块的显示空间坐标与像素裁剪窗口一致。"""
    rotation = 90
    pdf = sample_pdf(rotation=rotation, cropbox=True)
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        page = doc[0]
        bounds = page.rect
        box = pymupdf.Rect(69.5, 89.5, 150.5, 170.5) * page.rotation_matrix
        rect = [
            round(max(0.0, (box.x0 - bounds.x0) / bounds.width * 1000), 2),
            round(max(0.0, (box.y0 - bounds.y0) / bounds.height * 1000), 2),
            round(min(1000.0, (box.x1 - bounds.x0) / bounds.width * 1000), 2),
            round(min(1000.0, (box.y1 - bounds.y0) / bounds.height * 1000), 2),
        ]
        full = page.get_pixmap(dpi=170, alpha=False)
    crop_pdf, previews = crop_question(pdf, [{"page_no": 1, "rect": rect, "role": "figure"}])
    pix = pymupdf.Pixmap(previews[0])
    x0, y0, x1, y1 = rect
    left, top = math.floor(x0 / 1000 * full.width), math.floor(y0 / 1000 * full.height)
    right, bottom = math.ceil(x1 / 1000 * full.width), math.ceil(y1 / 1000 * full.height)
    assert (pix.width, pix.height) == (right - left, bottom - top)
    for x, y in [(0, 0), (pix.width // 2, pix.height // 2), (pix.width - 1, pix.height - 1)]:
        assert pix.pixel(x, y) == full.pixel(left + x, top + y)
    with pymupdf.open(stream=crop_pdf, filetype="pdf") as result:
        assert result[0].get_text() == ""
        image = result.extract_image(result[0].get_images()[0][0])
        embedded = pymupdf.Pixmap(image["image"])
        assert embedded.samples == pix.samples


def test_pixel_budget_is_checked_before_rendering(monkeypatch):
    """验证像素预算在渲染前校验，超限时不做大图分配。"""
    with pymupdf.open() as doc:
        doc.new_page(width=10000, height=10000)
        pdf = doc.tobytes()
    def forbidden(*args, **kwargs):
        pytest.fail("必须在分配大图前检查预算")
    monkeypatch.setattr(pymupdf.Page, "get_pixmap", forbidden)
    with pytest.raises(CropError, match="像素"):
        crop_question(pdf, [{"page_no": 1, "rect": [0, 0, 1000, 1000]}])


def test_cropper_caches_only_the_current_page():
    """验证裁剪器只缓存当前页，切换页面后缓存被替换。"""
    pdf = sample_pdf(blank_page=True)
    with QuestionCropper(pdf) as cropper:
        cropper.crop([{"page_no": 1, "rect": [0, 0, 1000, 1000]}])
        first = cropper._cached_pixmap
        cropper.crop([{"page_no": 1, "rect": [0, 0, 500, 500]}])
        assert first is cropper._cached_pixmap
        cropper.crop([{"page_no": 2, "rect": [0, 0, 500, 500]}])
        assert first is not cropper._cached_pixmap


def test_batch_copy_preserves_independent_algorithm_snapshot():
    """验证批次复制的算法配置快照相互独立，改动副本不影响原件。"""
    from app.services.imports.layout_config import mineru_layout_config

    config = mineru_layout_config()
    copied = recognition_fields({
        "pipeline_version": "mineru-region-v1",
        "recognition_mode": "vision_llm",
        "review_policy": "two-human-gates-v1",
        "layout_config": config,
        "layout_binding": {
            "purpose": "question_extract_vision",
            "requested_purpose": "question_layout",
            "provider_version": 1,
            "process_policy_version": 1,
            "request_parameters": {},
        },
        "extract_binding": {
            "purpose": "question_extract_vision",
            "requested_purpose": "question_extract_vision",
            "provider_version": 1,
            "process_policy_version": 1,
            "request_parameters": {},
        },
        "mineru_config": {},
    })
    assert copied["layout_config"]["crop_profile"] == CROP_PROFILE
    config["crop_padding"]["top"] = 999
    assert copied["layout_config"]["crop_padding"]["top"] == 8
