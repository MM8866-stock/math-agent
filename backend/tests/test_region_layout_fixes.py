"""块标签定位缺陷回归：真实 PDF 元素、几何不变量、严格协议与精确像素。"""

from copy import deepcopy
import json
import math

import pymupdf
import pytest

from app.services.imports.layout_blocks import MAX_PAGES, extract_blocks, normalized_rect
from app.services.imports.layout_config import CROP_PROFILE, LEGACY_CROP_PROFILE, new_layout_config
from app.services.imports.layout_geometry import contains, content_diagnostics, manifest_from_labels
from app.services.imports.question_crops import CropError, QuestionCropper, crop_question
from app.services.imports.question_regions import parse_region_manifest
from app.services.imports.recognition import recognition_fields
from app.services.imports.stages import layout
from app.services.imports.stages.prepare_pdf import ImportStageError


def block(key, rect, text="1. Question", *, page=1, kind="text"):
    """构造带坐标与类型的 PDF 块输入。"""
    return {"id": key, "page_no": page, "rect": rect, "text": text, "kind": kind, "image": kind != "text"}


def labels(*rows):
    """按块编号、题号与角色元组构造块标签输入。"""
    return {"blocks": [
        {"block_id": key, "question": number, "role": role, **({"question_no": str(number)} if role == "question_start" else {})}
        for key, number, role in rows
    ]}


def sample_pdf(*, text=True, figure=True, rotation=0, cropbox=False, blank_page=False, scanned_page=False):
    """生成可定制的样例 PDF，可控制文本、图形、旋转、裁剪框与附加空白或扫描页。"""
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
        if scanned_page:
            page = doc.new_page(width=300, height=400)
            page.draw_rect(pymupdf.Rect(40, 80, 120, 180), color=(0, 0, 0))
        return doc.tobytes()


def test_empty_text_figures_and_answer_lines_are_sent_to_the_model():
    """验证空文本的图形与答题线也一并提交给模型，且坐标顺序合法。"""
    blocks = extract_blocks(sample_pdf())
    payload = json.loads(layout._blocks_payload(blocks))
    assert {row["id"] for row in payload["blocks"]} == {row["id"] for row in blocks}
    assert {row["kind"] for row in payload["blocks"]} == {"text", "vector", "answer_line"}
    assert all(row["text"] == "" for row in payload["blocks"] if row["kind"] != "text")
    assert all(row["rect"][1] < row["rect"][3] for row in blocks)


def test_text_block_with_two_questions_uses_real_line_boundaries():
    """验证同一文本块内的两题按真实行边界拆开并分配不同编号。"""
    with pymupdf.open() as doc:
        page = doc.new_page()
        page.insert_text((40, 80), "1. First\n2. Second", fontsize=11)
        assert len(page.get_text("blocks")) == 1
        pdf = doc.tobytes()
    blocks = extract_blocks(pdf)
    assert [b["text"] for b in blocks] == ["1. First", "2. Second"]
    assert blocks[0]["rect"][1] < blocks[1]["rect"][1]
    assert blocks[0]["id"] != blocks[1]["id"]


def test_block_and_element_limits_raise_instead_of_returning_a_prefix():
    """验证块数、元素数与字符数超限都直接报错，不返回截断结果。"""
    with pytest.raises(ImportStageError, match="未截断") as exc:
        extract_blocks(sample_pdf(), max_blocks=1)
    assert exc.value.retryable is False
    with pytest.raises(ImportStageError, match="图形"):
        extract_blocks(sample_pdf(), max_page_elements=1)
    with pytest.raises(ImportStageError, match="未截断"):
        layout._blocks_payload(extract_blocks(sample_pdf()), max_chars=10)


def test_page_limit_raises_without_truncation_and_is_not_retryable():
    """验证页数超出上限时报不可重试的尺寸错误。"""
    with pymupdf.open() as doc:
        for _ in range(MAX_PAGES + 1):
            doc.new_page(width=300, height=400)
        pdf = doc.tobytes()
    with pytest.raises(ImportStageError, match="页数超出可校对范围") as exc:
        extract_blocks(pdf)
    assert exc.value.code == "REGION_LAYOUT_TOO_LARGE"
    assert exc.value.retryable is False


@pytest.mark.parametrize("mutate", [
    lambda p: p["blocks"].pop(),
    lambda p: p["blocks"].append(dict(p["blocks"][0])),
    lambda p: p["blocks"][0].update(block_id="invented"),
    lambda p: p["blocks"][0].update(question=True),
    lambda p: p["blocks"][0].update(question=1.5),
    lambda p: p["blocks"][0].update(role="not_a_role"),
    lambda p: p["blocks"][0].update(role="question_body"),
    lambda p: p["blocks"][1].update(role="question_start", question_no="1"),
    lambda p: p["blocks"][1].update(role="structure"),
    lambda p: p["blocks"][1].update(rect=[0, 0, 1000, 1000]),
    lambda p: p.update(parts=[]),
])
def test_incomplete_or_invented_labels_are_not_accepted(mutate):
    """验证缺块、重复块、伪造编号或非法角色等标签一律不被接受。"""
    blocks = [block("a", [60, 100, 700, 140]), block("b", [60, 150, 500, 180], "body")]
    payload = labels(("a", 1, "question_start"), ("b", 1, "question_body"))
    mutate(payload)
    stats = {}
    assert manifest_from_labels(payload, blocks, stats) is None
    assert stats["invalid_reason"]


def test_single_question_and_parenthesized_number_are_valid():
    """验证单题标签与带括号题号可通过校验，并按留白扩张裁剪框。"""
    payload = labels(("a", 1, "question_start"))
    payload["blocks"][0]["question_no"] = "(3)"
    result = manifest_from_labels(payload, [block("a", [60, 20, 700, 60])])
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
    payload = labels(("a", 1, "question_start"), ("b", 1, "option"), ("g", 1, "figure"), ("c", 2, "question_start"))
    stats = {}
    result = manifest_from_labels(payload, blocks, stats)
    assert result["questions"][0]["parts"][0]["rect"] == [112, 172, 880, 423]
    assert content_diagnostics(parse_region_manifest(result, page_count=1), stats["block_evidence"]) == []
    assert result == manifest_from_labels(deepcopy(payload), list(reversed(blocks)))


def test_tight_spacing_only_removes_padding():
    """验证相邻两题只去掉多余留白，不越界裁掉对方内容。"""
    blocks = [block("a", [60, 100, 700, 120]), block("b", [60, 121, 700, 145], "2. Second")]
    result = manifest_from_labels(labels(("a", 1, "question_start"), ("b", 2, "question_start")), blocks)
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
    result = manifest_from_labels(labels(("a", 1, "question_start"), ("body", 1, "question_body"), ("b", 2, "question_start")), blocks)
    assert [q["question_no"] for q in result["questions"]] == ["1", "2"]
    assert result["questions"][0]["parts"][0]["rect"] == [52, 92, 440, 424]
    assert result["questions"][1]["parts"][0]["rect"] == [542, 82, 970, 264]


def test_same_question_can_continue_in_another_column_on_the_same_page():
    """验证同一题可在同页另一栏延续，续接部分单独成段且清单有效。"""
    blocks = [
        block("a", [60, 700, 420, 820]), block("body", [550, 80, 950, 180], "continued"),
        block("b", [550, 300, 950, 350], "2. Next"),
    ]
    result = manifest_from_labels(labels(("a", 1, "question_start"), ("body", 1, "question_body"), ("b", 2, "question_start")), blocks)
    first = result["questions"][0]
    assert len(first["parts"]) == 2
    assert [p["role"] for p in first["parts"]] == ["question", "continuation"]
    assert first["parts"][0]["rect"][2] < first["parts"][1]["rect"][0]
    assert all(q["valid"] for q in parse_region_manifest(result, page_count=1)["questions"])


def test_separate_answer_does_not_wrap_another_question():
    """验证独立答案段不会把中间的另一题包进本题范围。"""
    blocks = [block("a", [60, 100, 900, 150]), block("b", [60, 250, 900, 300], "2. Next"), block("answer", [60, 400, 900, 450], "answer")]
    result = manifest_from_labels(labels(("a", 1, "question_start"), ("b", 2, "question_start"), ("answer", 1, "answer")), blocks)
    assert [p["role"] for p in result["questions"][0]["parts"]] == ["question", "answer"]
    assert all(q["valid"] for q in parse_region_manifest(result, page_count=1)["questions"])


def test_unknown_figure_is_only_assigned_with_a_unique_spatial_owner():
    """验证未归属图形仅在空间归属唯一时归入某题，否则留作未归属并产生诊断。"""
    blocks = [block("a", [60, 100, 800, 150]), block("g", [200, 160, 500, 230], "", kind="image"), block("b", [60, 300, 800, 340], "2. Next")]
    stats = {}
    result = manifest_from_labels(labels(("a", 1, "question_start"), ("g", None, "unknown"), ("b", 2, "question_start")), blocks, stats)
    assert stats["rule_assigned_elements"] == 1
    assert contains(result["questions"][0]["parts"][0]["rect"], blocks[1]["rect"])
    assert stats["block_evidence"][1]["assignment_source"] == "rule_unique"
    blocks[1]["rect"] = [200, 160, 500, 310]  # 穿过下一题，不能归给最近的第一题。
    stats = {}
    result = manifest_from_labels(labels(("a", 1, "question_start"), ("g", None, "unknown"), ("b", 2, "question_start")), blocks, stats)
    assert stats["unassigned_blocks"] == 1
    assert content_diagnostics(parse_region_manifest(result, page_count=1), stats["block_evidence"])


@pytest.mark.parametrize("payload", [
    {"questions": [{"question_no": "1", "parts": [{"page_no": 1, "rect": [0, 0, 900, 900]}]}]},
    {"questions": [{"block_ids": ["a"], "rect": [0, 0, 900, 900]}]},
    {"questions": [{"block_ids": ["a", "missing"]}]},
    {"questions": [{"block_ids": ["a", "a"]}]},
    {"questions": [{"block_ids": ["a"]}]},
])
def test_text_grouping_fallback_never_accepts_coordinates_or_missing_blocks(payload):
    """验证文本分组回退路径不接受坐标直填、缺失或重复的块编号。"""
    with pytest.raises(ImportStageError):
        layout._manifest_from_blocks(payload, [block("a", [60, 100, 800, 150]), block("b", [60, 200, 800, 240], "body")])


@pytest.mark.parametrize("rotation", [0, 90, 180, 270])
def test_rotated_cropbox_uses_the_same_display_space_for_blocks_and_pixels(rotation):
    """验证旋转与裁剪框下块坐标与像素裁剪使用同一显示坐标系。"""
    pdf = sample_pdf(rotation=rotation, cropbox=True)
    blocks = extract_blocks(pdf)
    figure = next(b for b in blocks if b["id"] == "p1g1")
    with pymupdf.open(stream=pdf, filetype="pdf") as doc:
        page = doc[0]
        expected = normalized_rect(page, pymupdf.Rect(69.5, 89.5, 150.5, 170.5))
        assert figure["rect"] == expected
        full = page.get_pixmap(dpi=170, alpha=False)
    crop_pdf, previews = crop_question(pdf, [{"page_no": 1, "rect": figure["rect"], "role": "figure"}])
    pix = pymupdf.Pixmap(previews[0])
    x0, y0, x1, y1 = figure["rect"]
    left, top = math.floor(x0 / 1000 * full.width), math.floor(y0 / 1000 * full.height)
    right, bottom = math.ceil(x1 / 1000 * full.width), math.ceil(y1 / 1000 * full.height)
    assert (pix.width, pix.height) == (right - left, bottom - top)
    for x, y in [(0, 0), (pix.width // 2, pix.height // 2), (pix.width - 1, pix.height - 1)]:
        assert pix.pixel(x, y) == full.pixel(left + x, top + y)
    assert pix.pixel(pix.width // 2, pix.height // 2) == (255, 0, 0)
    with pymupdf.open(stream=crop_pdf, filetype="pdf") as result:
        assert result[0].get_text() == ""
        image = result.extract_image(result[0].get_images()[0][0])
        embedded = pymupdf.Pixmap(image["image"])
        assert embedded.samples == pix.samples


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


def test_scan_detection_is_based_on_text_not_the_graphic_block_list(monkeypatch):
    """验证扫描件判定依据文本层而非图形块，无文本时走视觉矩形路径。"""
    pdf = sample_pdf(text=False)
    assert extract_blocks(pdf)  # 有图形，但没有文本层。
    monkeypatch.setattr(layout, "frozen_binding_images_ok", lambda *_: (True, None))
    monkeypatch.setattr(layout, "load_frozen_model", lambda *_, **__: object())
    async def vision(*_):
        return {"schema_version": "question-regions-v1", "questions": [{"parts": [{"page_no": 1, "rect": [50, 50, 900, 900]}]}]}
    async def labels_forbidden(*_):
        pytest.fail("无文本扫描件不能走标签路径")
    monkeypatch.setattr(layout, "_request_layout", vision)
    monkeypatch.setattr(layout, "_request_block_labels", labels_forbidden)
    attempt = {"stage_inputs": {}}
    result = layout._locate(None, attempt, pdf, None)
    assert attempt["route"] == "vision_llm"
    assert len(result["questions"]) == 1


def test_mixed_document_is_not_silently_treated_as_text_and_blank_page_is_allowed(monkeypatch):
    """验证文本页与扫描页混合时报错，纯空白页则允许并标记为空白。"""
    with pytest.raises(ImportStageError, match="混合"):
        layout._locate(None, {"stage_inputs": {}}, sample_pdf(scanned_page=True), None)
    states = []
    extract_blocks(sample_pdf(blank_page=True), page_states=states)
    assert [page["text_layer"] for page in states] == ["has_text", "blank"]


def test_failed_image_request_explicitly_retries_text_labels(monkeypatch):
    """验证图片标签请求失败后显式重试文本标签，且不落库敏感信息。"""
    pdf = sample_pdf(figure=False)
    monkeypatch.setattr(layout, "frozen_binding_images_ok", lambda *_: (True, None))
    monkeypatch.setattr(layout, "load_frozen_model", lambda *_, **__: object())
    calls = []
    async def request(_model, blocks, pages):
        calls.append(bool(pages))
        if pages:
            raise RuntimeError("secret URL/token must not be stored")
        return labels((blocks[0]["id"], 1, "question_start"))
    monkeypatch.setattr(layout, "_request_block_labels", request)
    attempt = {"stage_inputs": {}}
    layout._locate(None, attempt, pdf, None)
    assert calls == [True, False]
    assert attempt["route"] == "text_labels" and attempt["external_calls"] == 2
    assert [row["status"] for row in attempt["route_history"]] == ["failed", "succeeded"]
    assert "secret" not in json.dumps(attempt)


def test_all_text_fallbacks_share_the_external_call_budget(monkeypatch):
    """验证各文本回退路径共用同一外部调用预算，超限即失败。"""
    monkeypatch.setattr(layout, "frozen_binding_images_ok", lambda *_: (False, "不支持图片"))
    monkeypatch.setattr(layout, "load_frozen_model", lambda *_, **__: object())
    async def invalid(*_):
        return {"blocks": []}
    monkeypatch.setattr(layout, "_request_block_labels", invalid)
    monkeypatch.setattr(layout, "_request_text_layout", invalid)
    attempt = {"stage_inputs": {}}
    with pytest.raises(ImportStageError):
        layout._locate(None, attempt, sample_pdf(figure=False), None)
    assert attempt["external_calls"] == 3
    assert attempt["route_history"][-1]["route"] == "text_llm_blocks"


def test_batch_copy_preserves_independent_algorithm_snapshot():
    """验证批次复制的算法配置快照相互独立，改动副本不影响原件。"""
    config = new_layout_config()
    copied = recognition_fields({"pipeline_version": "region-v1", "recognition_mode": "mineru_llm", "layout_config": config})
    assert copied["layout_config"]["crop_profile"] == CROP_PROFILE
    config["crop_padding"]["top"] = 999
    assert copied["layout_config"]["crop_padding"]["top"] == 8


def test_formula_paths_inside_text_are_retained_without_exploding_block_count():
    """验证文本内的大量公式图形仍合成一个块，并完整保留来源元素。"""
    with pymupdf.open() as doc:
        page = doc.new_page(width=300, height=400)
        page.insert_text((40, 80), "1. Question with inline formula")
        for index in range(130):
            x = 45 + (index % 65) * 1.5
            y = 74 + (index // 65) * 2
            page.draw_rect(pymupdf.Rect(x, y, x + 0.5, y + 0.5), fill=(0, 0, 0))
        states = []
        blocks = extract_blocks(doc.tobytes(), page_states=states)
    assert len(blocks) == 1
    assert len(blocks[0]["source_elements"]) == 130
    assert states[0]["raw_element_count"] == 130
    stats = {}
    manifest_from_labels(labels((blocks[0]["id"], 1, "question_start")), blocks, stats)
    assert len(stats["block_evidence"][0]["source_elements"]) == 130


def test_compact_input_encoding_keeps_every_id_and_every_character():
    """验证紧凑列式编码完整保留每个块编号与文本，超限时仍报错。"""
    blocks = [block(f"p1b{n}", [60, n * 10, 700, n * 10 + 5], "完整题干" * 20) for n in range(1, 8)]
    verbose = layout._blocks_payload(blocks, max_chars=10000)
    payload = json.loads(layout._blocks_payload(blocks, max_chars=len(verbose) - 1))
    assert "columns" in payload
    decoded = [dict(zip(payload["columns"], row)) for row in payload["blocks"]]
    assert [(b["id"], b["text"], b["rect"]) for b in decoded] == [(b["id"], b["text"], b["rect"]) for b in blocks]
    with pytest.raises(ImportStageError, match="文本"):
        layout._blocks_payload(blocks, max_chars=100)
