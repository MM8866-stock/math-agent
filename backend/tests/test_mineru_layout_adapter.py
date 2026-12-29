"""MinerU layout.json 适配器：只用页面 point，缺页或缺框必须失败。"""

from copy import deepcopy
import hashlib
import json
import os
from pathlib import Path
from types import SimpleNamespace

import fitz
import httpx
import pymupdf
import pytest

from app.pipeline.mineru_client import MinerUClient, MinerUError
from app.services.imports.mineru_layout_adapter import (
    MineruLayoutError,
    adapt_mineru_layout,
    label_leaves,
    load_mineru_layout,
)
from app.services.imports.mineru_reuse_content import (
    ReuseUnavailable,
    extract_content,
    prepare_layout,
)
from app.services.imports.recognition import REUSE_POLICY, REUSE_VERSION, recognition_fields
from app.services.imports.reprocessing import reprocess_plan
from app.services.imports.review_mode import automatic_review_enabled


def _pdf(width=300, height=400, *, rotation=0, text="Q1"):
    with pymupdf.open() as document:
        page = document.new_page(width=width, height=height)
        if text:
            page.insert_text((40, 80), text)
        if rotation:
            page.set_rotation(rotation)
        return document.tobytes(), (page.rect.width, page.rect.height)


def _block(kind, bbox, text="", *, spans=None):
    if spans is None:
        spans = [{"bbox": bbox, "content": text, "type": kind}]
    return {"type": kind, "bbox": bbox, "lines": [{"spans": spans}]}


def _layout(pages, *, version="3.4.4", backend="hybrid"):
    return {"_version_name": version, "_backend": backend, "pdf_info": pages}


def _page(index, size, blocks, discarded=None):
    return {
        "page_idx": index,
        "page_size": [size[0], size[1]],
        "para_blocks": blocks,
        "discarded_blocks": discarded or [],
        "preproc_blocks": blocks,
    }


def test_layout_points_map_to_display_space_without_guessing_units():
    """确认 layout.json 的 point 坐标直接映射到页面显示坐标，不猜测单位换算。"""
    pdf, size = _pdf()
    layout = _layout([_page(0, size, [_block("text", [30, 40, 150, 80], "Q1")])])
    result = adapt_mineru_layout(layout, pdf, artifact_id="artifact-1", artifact_sha256="abc")
    assert result["ok"] is True
    assert result["schema_version"] == "mineru-page-blocks-v1"
    assert result["coordinate_space"] == "mineru-page-points-3.4.4"
    assert result["parser"]["verified_locally"] is True
    block = result["blocks"][0]
    assert block["rect"] == [100.0, 100.0, 500.0, 200.0]
    assert block["page_no"] == 1
    assert block["bbox_source"].startswith("layout.json:")
    assert block["label_input"] is True


def test_layout_keeps_point_geometry_and_its_own_block_roles():
    """共享类型后，PDF 的图体、参考文字、页眉和未知块仍按原角色输出。"""
    pdf, size = _pdf(text="")
    blocks = [
        _block("ref_text", [30, 40, 150, 80], "reference"),
        _block("image_body", [30, 100, 150, 180]),
        _block("future_type", [30, 200, 150, 240], "unknown"),
        _block("equation_interline", [30, 260, 150, 280], "y=x"),
    ]
    discarded = [_block("header", [30, 5, 150, 20], "header")]
    result = adapt_mineru_layout(_layout([_page(0, size, blocks, discarded)]), pdf)
    assert result["ok"]
    kinds = {b["source_type"]: b["kind"] for b in result["blocks"]}
    assert kinds == {
        "ref_text": "text", "image_body": "figure", "future_type": "text",
        "equation_interline": "formula", "header": "text",
    }
    assert next(b["rect"] for b in result["blocks"] if b["source_type"] == "image_body") == [100, 250, 500, 450]


def test_vlm_backend_is_accepted_but_not_marked_locally_verified():
    """确认 vlm 后端可被接受但不标记为本地已校验。"""
    pdf, size = _pdf(text="")
    layout = _layout([_page(0, size, [_block("text", [30, 40, 90, 80], "Q1")])], backend="vlm")
    result = adapt_mineru_layout(layout, pdf)
    assert result["ok"] is True
    assert result["parser"]["verified_locally"] is False


def test_empty_figure_formula_and_table_stay_in_the_label_input():
    """确认无文本的图、公式与表格块仍进入定位输入并保留资源引用。"""
    pdf, size = _pdf(text="")
    image = _block("image", [40, 100, 120, 180], spans=[{"bbox": [40, 100, 120, 180], "type": "image", "image_path": "images/a.jpg"}])
    formula = _block("interline_equation", [40, 190, 120, 220], spans=[{"bbox": [40, 190, 120, 220], "type": "equation"}])
    table = _block("table", [40, 230, 160, 280], spans=[{"bbox": [40, 230, 160, 280], "type": "table"}])
    result = adapt_mineru_layout(_layout([_page(0, size, [image, formula, table])]), pdf)
    leaves = label_leaves(result)
    assert [block["kind"] for block in leaves] == ["figure", "formula", "table"]
    assert all(block["text"] == "" for block in leaves)
    assert leaves[0]["asset_ref"] == "images/a.jpg"


def test_mineru_chart_body_is_a_graphical_leaf_with_its_asset():
    pdf, size = _pdf(text="")
    rect = [30, 60, 160, 170]
    chart = {"type": "chart", "bbox": [30, 60, 160, 195], "blocks": [
        _block("chart_body", rect, spans=[{"bbox": rect, "type": "chart", "image_path": "images/chart.jpg"}]),
        _block("chart_caption", [30, 175, 160, 195], "图 1"),
    ]}
    result = adapt_mineru_layout(_layout([_page(0, size, [chart])]), pdf)
    assert result["ok"]
    parent, body, caption = result["blocks"]
    assert parent["kind"] == "figure"
    assert body["block_id"] == "p1b0000c00"
    assert body["parent_id"] == parent["block_id"]
    assert (body["kind"], body["text"], body["asset_ref"]) == ("figure", "", "images/chart.jpg")
    assert caption["kind"] == "text"
    assert label_leaves(result) == [body, caption]


def test_real_vertical_spans_split_and_a_single_atom_does_not():
    """确认纵向多行 span 拆分为多题，单一文本块不拆分并给出 multi_question_atom 提示。"""
    pdf, size = _pdf(text="")
    split = _block("text", [30, 40, 200, 120], spans=[
        {"bbox": [30, 40, 200, 70], "content": "1. One"},
        {"bbox": [30, 80, 200, 120], "content": "2. Two"},
    ])
    atom = _block("text", [30, 140, 220, 180], "1. One\n2. Two")
    result = adapt_mineru_layout(_layout([_page(0, size, [split, atom])]), pdf)
    leaves = label_leaves(result)
    assert [block["text"] for block in leaves[:2]] == ["1. One", "2. Two"]
    assert leaves[2]["reason_code"] == "multi_question_atom"
    assert all(block["parent_id"] for block in leaves[:2])


def _two_page_pdf():
    with pymupdf.open() as document:
        for _ in range(2):
            document.new_page(width=300, height=400)
        return document.tobytes(), (300, 400)


def _mixed_bottom_block():
    # 实测 MinerU 3.4.4：上一页页底选项块里夹着下一页页顶题干的 span。
    return _block("text", [30, 280, 200, 300], spans=[
        {"bbox": [30, 280, 200, 300], "content": "A. 选项"},
        {"bbox": [30, 20, 210, 40], "content": "如图，跨页题干"},
    ])


def test_stray_span_moves_back_to_the_empty_block_on_the_next_page():
    """确认越界 span 回落到下一页的空块，且原产物不被改写。"""
    pdf, size = _two_page_pdf()
    empty_host = {"type": "text", "bbox": [30, 20, 210, 40], "lines": []}
    layout = _layout([_page(0, size, [_mixed_bottom_block()]), _page(1, size, [empty_host])])
    result = adapt_mineru_layout(layout, pdf)
    assert result["ok"] is True
    leaves = label_leaves(result)
    first = [block for block in leaves if block["page_no"] == 1]
    second = [block for block in leaves if block["page_no"] == 2]
    assert [block["text"] for block in first] == ["A. 选项"]
    assert first[0]["rect"][1] >= 690  # 不在第 1 页页顶造框
    assert [block["text"] for block in second] == ["如图，跨页题干"]
    relocated = next(item for item in result["diagnostics"] if item["code"] == "mineru_span_relocated")
    assert relocated["severity"] == "warning"
    assert layout["pdf_info"][0]["para_blocks"][0]["lines"][0]["spans"][1]["content"] == "如图，跨页题干"  # 原产物不被改写


def test_stray_span_is_not_relocated_into_an_oversized_host():
    """确认越界 span 不会被移入超尺寸宿主块，只留警告。"""
    pdf, size = _two_page_pdf()
    oversized_host = {"type": "text", "bbox": [20, 10, 250, 70], "lines": []}
    layout = _layout([_page(0, size, [_mixed_bottom_block()]), _page(1, size, [oversized_host])])

    result = adapt_mineru_layout(layout, pdf)

    assert result["ok"] is True
    leaves = label_leaves(result)
    assert [block["text"] for block in leaves] == ["A. 选项", ""]
    assert not any(item["code"] == "mineru_span_relocated" for item in result["diagnostics"])
    assert any(
        item["code"] == "mineru_span_outside_parent" and item["severity"] == "warning"
        for item in result["diagnostics"]
    )


def test_stray_span_moves_to_a_unique_empty_text_leaf_on_the_same_page():
    """确认越界 span 可移入同页唯一的空文本叶。"""
    pdf, size = _two_page_pdf()
    same_page_host = {"type": "text", "bbox": [25, 15, 220, 50], "lines": []}
    layout = _layout([_page(0, size, [_mixed_bottom_block(), same_page_host]), _page(1, size, [])])

    result = adapt_mineru_layout(layout, pdf)

    assert result["ok"] is True
    leaves = label_leaves(result)
    assert [block["text"] for block in leaves if block["page_no"] == 1] == ["A. 选项", "如图，跨页题干"]
    relocated = next(item for item in result["diagnostics"] if item["code"] == "mineru_span_relocated")
    assert relocated["severity"] == "warning" and relocated["page_no"] == 1


def test_stray_span_bbox_numeric_strings_are_normalized_before_comparison():
    """确认越界 span 的 bbox 数字字符串在比较前被归一化。"""
    pdf, size = _two_page_pdf()
    source = _block("text", [30, 280, 200, 300], spans=[
        {"bbox": [30, 280, 200, 300], "content": "A. 选项"},
        {"bbox": ["30", "20", "210", "40"], "content": "如图，跨页题干"},
    ])
    empty_host = {"type": "text", "bbox": ["30", "20", "210", "40"], "lines": []}
    layout = _layout([_page(0, size, [source]), _page(1, size, [empty_host])])

    result = adapt_mineru_layout(layout, pdf)

    assert result["ok"] is True
    leaves = label_leaves(result)
    assert [block["text"] for block in leaves if block["page_no"] == 2] == ["如图，跨页题干"]
    assert any(item["code"] == "mineru_span_relocated" for item in result["diagnostics"])



def test_multiple_same_page_hosts_prevent_fallback_to_the_next_page():
    """确认同页存在多个候选宿主时不回退到下一页，只记越界警告。"""
    pdf, size = _two_page_pdf()
    first_host = {"type": "text", "bbox": [30, 20, 210, 40], "lines": []}
    second_host = {"type": "title", "bbox": [30, 20, 210, 40], "lines": []}
    next_host = {"type": "text", "bbox": [30, 20, 210, 40], "lines": []}
    layout = _layout([
        _page(0, size, [_mixed_bottom_block(), first_host, second_host]),
        _page(1, size, [next_host]),
    ])

    result = adapt_mineru_layout(layout, pdf)

    assert result["ok"] is True
    assert [block["text"] for block in label_leaves(result)] == ["A. 选项", "", "", ""]
    assert not any(item["code"] == "mineru_span_relocated" for item in result["diagnostics"])
    assert any(item["code"] == "mineru_span_outside_parent" for item in result["diagnostics"])


def test_strays_from_multiple_sources_can_share_one_empty_host():
    """确认多个来源的越界 span 可共用一个空宿主并各记一次重定位。"""
    pdf, size = _two_page_pdf()
    first = _block("text", [30, 280, 200, 300], spans=[
        {"bbox": [30, 280, 200, 300], "content": "A. 选项"},
        {"bbox": [30, 20, 210, 40], "content": "第一段"},
    ])
    second = _block("text", [40, 260, 220, 280], spans=[
        {"bbox": [40, 260, 220, 280], "content": "B. 选项"},
        {"bbox": [30, 20, 210, 40], "content": "第二段"},
    ])
    empty_host = {"type": "text", "bbox": [30, 20, 210, 40], "lines": []}
    layout = _layout([_page(0, size, [first, second]), _page(1, size, [empty_host])])

    result = adapt_mineru_layout(layout, pdf)

    assert result["ok"] is True
    leaves = label_leaves(result)
    assert [block["text"] for block in leaves if block["page_no"] == 2] == ["第一段第二段"]
    assert len([item for item in result["diagnostics"] if item["code"] == "mineru_span_relocated"]) == 2


def test_strays_from_one_source_can_move_to_same_and_following_page_hosts():
    """确认同一来源的越界 span 可分别落到同页与下一页宿主。"""
    pdf, size = _two_page_pdf()
    source = _block("text", [30, 280, 200, 300], spans=[
        {"bbox": [30, 280, 200, 300], "content": "A. 选项"},
        {"bbox": [30, 20, 100, 40], "content": "本页题干"},
        {"bbox": [120, 20, 210, 40], "content": "下一页题干"},
    ])
    local_host = {"type": "text", "bbox": [25, 15, 110, 45], "lines": []}
    next_host = {"type": "text", "bbox": [115, 15, 220, 45], "lines": []}
    layout = _layout([_page(0, size, [source, local_host]), _page(1, size, [next_host])])

    result = adapt_mineru_layout(layout, pdf)

    assert result["ok"] is True
    leaves = label_leaves(result)
    assert [block["text"] for block in leaves if block["page_no"] == 1] == ["A. 选项", "本页题干"]
    assert [block["text"] for block in leaves if block["page_no"] == 2] == ["下一页题干"]
    assert len([item for item in result["diagnostics"] if item["code"] == "mineru_span_relocated"]) == 2


def test_nontext_stray_span_is_not_moved_into_an_empty_text_host():
    """确认非文本越界 span 不会被移入空文本宿主。"""
    pdf, size = _two_page_pdf()
    source = _block("text", [30, 280, 200, 300], spans=[
        {"bbox": [30, 280, 200, 300], "content": "A. 选项"},
        {"bbox": [30, 20, 210, 40], "type": "image", "image_path": "images/figure.jpg"},
    ])
    empty_host = {"type": "text", "bbox": [30, 20, 210, 40], "lines": []}
    layout = _layout([_page(0, size, [source]), _page(1, size, [empty_host])])

    result = adapt_mineru_layout(layout, pdf)

    assert result["ok"] is True
    leaves = label_leaves(result)
    assert [block["text"] for block in leaves] == ["A. 选项", ""]
    assert leaves[1]["kind"] == "text" and leaves[1]["image"] is False and leaves[1]["asset_ref"] is None
    assert not any(item["code"] == "mineru_span_relocated" for item in result["diagnostics"])
    assert any(item["code"] == "mineru_span_outside_parent" for item in result["diagnostics"])
    assert layout["pdf_info"][0]["para_blocks"][0]["lines"][0]["spans"][1]["image_path"] == "images/figure.jpg"


def test_stray_span_without_a_unique_host_is_dropped_with_a_warning():
    """确认没有唯一宿主时越界 span 被丢弃并记录警告。"""
    pdf, size = _two_page_pdf()
    layout = _layout([_page(0, size, [_mixed_bottom_block()]), _page(1, size, [])])
    result = adapt_mineru_layout(layout, pdf)
    assert result["ok"] is True
    leaves = label_leaves(result)
    assert [block["text"] for block in leaves] == ["A. 选项"]
    assert all(block["rect"][1] >= 690 for block in leaves)
    warning = next(item for item in result["diagnostics"] if item["code"] == "mineru_span_outside_parent")
    assert warning["severity"] == "warning" and warning["page_no"] == 1


def test_missing_page_unknown_version_and_unmappable_size_fail_closed():
    """确认缺页、未知版本与无法映射的页面尺寸都失败关闭且不产出块。"""
    pdf, size = _pdf()
    missing = adapt_mineru_layout(_layout([_page(0, size, []), _page(3, size, [])]), pdf)
    assert missing["ok"] is False
    assert missing["error_code"] == "MINERU_LAYOUT_PAGE_MISSING"
    assert missing["blocks"] == []
    unknown = adapt_mineru_layout(_layout([_page(0, size, [])], version="9.9.9"), pdf)
    assert unknown["error_code"] == "MINERU_LAYOUT_VERSION"
    mismatch = adapt_mineru_layout(_layout([_page(0, (size[0] + 20, size[1]), [_block("text", [1, 1, 2, 2], "Q1")])]), pdf)
    assert mismatch["error_code"] == "MINERU_COORDINATES_UNMAPPABLE"


def test_missing_bbox_and_normalized_units_are_not_invented():
    """确认缺失 bbox 与归一化单位坐标不会被臆造，统一报 MINERU_BBOX_MISSING。"""
    pdf, size = _pdf(text="")
    missing = adapt_mineru_layout(_layout([_page(0, size, [{"type": "text", "lines": []}])]), pdf)
    assert missing["error_code"] == "MINERU_BBOX_MISSING"
    assert missing["blocks"] == []
    unit = adapt_mineru_layout(_layout([_page(0, size, [_block("text", [0.1, 0.1, 0.4, 0.2], "Q1")])]), pdf)
    assert unit["error_code"] == "MINERU_BBOX_MISSING"


def test_rotated_page_uses_display_size_and_rejects_unrotated_mismatch():
    """确认旋转页面按显示尺寸映射，未旋转尺寸不匹配时被拒绝。"""
    pdf, _media = _pdf(rotation=90, text="")
    with pymupdf.open(stream=pdf, filetype="pdf") as document:
        display = (document[0].rect.width, document[0].rect.height)
    mapped = adapt_mineru_layout(_layout([_page(0, display, [_block("text", [20, 30, 80, 90], "Q1")])]), pdf)
    assert mapped["ok"] is True
    assert mapped["pages"][0]["rotation"] == 90
    rejected = adapt_mineru_layout(_layout([_page(0, (300, 400), [_block("text", [20, 30, 80, 90], "Q1")])]), pdf)
    assert rejected["error_code"] == "MINERU_COORDINATES_UNMAPPABLE"


def test_content_list_is_not_a_coordinate_source_and_duplicate_layouts_conflict():
    """确认 content_list 不能作为坐标来源，多个 layout.json 冲突时报歧义。"""
    pdf, size = _pdf(text="")
    layout = _layout([_page(0, size, [_block("text", [30, 40, 90, 80], "Q1")])])
    body = b'{"pdf_info":[]}'
    artifacts = [
        {"artifact_id": "layout", "relative_path": "layout.json", "content": __import__("json").dumps(layout).encode()},
        {"artifact_id": "content", "relative_path": "auto/content_list.json", "content": b'[{"bbox":[1,2,3,4]}]'},
        {"artifact_id": "other", "relative_path": "nested/layout.json", "content": body},
    ]
    result = load_mineru_layout(None, None, pdf, artifacts=artifacts)
    assert result["ok"] is True
    assert result["source_artifact_id"] == "layout"
    assert any(item["code"] == "content_list_not_coordinate_source" for item in result["diagnostics"])
    conflict = [
        {"relative_path": "a/layout.json", "content": b"{}"},
        {"relative_path": "b/layout.json", "content": b"[]"},
    ]
    with pytest.raises(MineruLayoutError) as exc:
        load_mineru_layout(None, None, pdf, artifacts=conflict)
    assert exc.value.code == "MINERU_LAYOUT_AMBIGUOUS"


def test_block_limit_fails_instead_of_returning_a_prefix():
    """确认块数超限时整体失败、不返回前缀结果，并保留产物摘要。"""
    pdf, size = _pdf(text="")
    blocks = [_block("text", [30, 40 + index, 80, 41 + index], "Q1") for index in range(5)]
    layout = _layout([_page(0, size, blocks)])
    artifacts = [{"relative_path": "layout.json", "content": __import__("json").dumps(layout).encode()}]
    result = load_mineru_layout(None, None, pdf, artifacts=artifacts, max_blocks=2)
    assert result["ok"] is False
    assert result["error_code"] == "REGION_LAYOUT_TOO_LARGE"
    assert result["blocks"] == []
    assert hashlib.sha256(artifacts[0]["content"]).hexdigest() == result["artifact_sha256"]


def test_page_limit_fails_instead_of_truncating_pages():
    """确认页数超限时整体失败且不截断任何页面。"""
    with pymupdf.open() as document:
        for _ in range(2):
            page = document.new_page(width=300, height=400)
            page.insert_text((40, 80), "Q1")
        pdf = document.tobytes()
        size = (document[0].rect.width, document[0].rect.height)
    pages = [_page(index, size, [_block("text", [30, 40, 150, 80], "Q1")]) for index in range(2)]
    artifacts = [{"relative_path": "layout.json", "content": __import__("json").dumps(_layout(pages)).encode()}]
    assert load_mineru_layout(None, None, pdf, artifacts=artifacts)["ok"] is True
    result = load_mineru_layout(None, None, pdf, artifacts=artifacts, max_pages=1)
    assert result["ok"] is False
    assert result["error_code"] == "REGION_LAYOUT_TOO_LARGE"
    assert "超过 1 页" in result["error_message"] and "未截断任何页面" in result["error_message"]
    assert result["blocks"] == []
    assert label_leaves(result) == []
    assert [item["code"] for item in result["diagnostics"] if item["severity"] == "error"] == ["REGION_LAYOUT_TOO_LARGE"]
    assert hashlib.sha256(artifacts[0]["content"]).hexdigest() == result["artifact_sha256"]


def test_span_source_locators_survive_splitting_and_are_not_upstream_ids():
    pdf, size = _pdf(text="")
    atom = {"bbox": [30, 40, 200, 70], "content": "A", "source_locator": "forged", "_source_locator": "forged"}
    raw = _block("text", [30, 40, 200, 120], spans=[
        atom, atom, {"bbox": [30, 80, 200, 120], "content": "A"},
    ])
    layout = _layout([_page(0, size, [raw])])
    result = adapt_mineru_layout(layout, pdf)
    parent, first, second = result["blocks"]
    expected = [f"pdf_info[0].para_blocks[0].lines[0].spans[{i}]" for i in range(3)]
    assert [s["source_locator"] for s in parent["content_spans"]] == expected
    assert [s["source_locator"] for s in first["content_spans"]] == expected[:2]
    assert [s["source_locator"] for s in second["content_spans"]] == expected[2:]
    assert adapt_mineru_layout(layout, pdf)["blocks"] == result["blocks"]
    assert atom["_source_locator"] == "forged"  # 不改原始结构，也不信任上游自带身份。


def test_relocated_span_keeps_original_raw_page_line_and_span_position():
    pdf, size = _two_page_pdf()
    layout = _layout([
        _page(0, size, [_mixed_bottom_block()]),
        _page(1, size, [{"type": "text", "bbox": [30, 20, 210, 40], "lines": []}]),
    ])
    result = adapt_mineru_layout(layout, pdf)
    spans = [s for b in label_leaves(result) for s in b["content_spans"]]
    assert [s["source_locator"] for s in spans] == [
        "pdf_info[0].para_blocks[0].lines[0].spans[0]",
        "pdf_info[0].para_blocks[0].lines[0].spans[1]",
    ]
    assert label_leaves(result)[1]["page_no"] == 2


def test_nested_and_discarded_spans_have_distinct_raw_paths():
    pdf, size = _pdf(text="")
    child = _block("image_body", [30, 40, 200, 70], "A")
    parent = {"type": "image", "bbox": [30, 40, 200, 70], "blocks": [child]}
    result = adapt_mineru_layout(_layout([_page(0, size, [parent], discarded=[child])]), pdf)
    spans = [s for b in label_leaves(result) for s in b["content_spans"]]
    assert [s["source_locator"] for s in spans] == [
        "pdf_info[0].para_blocks[0].blocks[0].lines[0].spans[0]",
        "pdf_info[0].discarded_blocks[0].lines[0].spans[0]",
    ]


def test_missing_span_coordinates_are_not_hidden_by_row_splitting():
    pdf, size = _pdf(text="")
    raw = _block("text", [30, 40, 200, 120], spans=[
        {"bbox": [30, 40, 200, 70], "content": "top"},
        {"content": "unmapped"},
        {"bbox": [30, 80, 200, 120], "content": "bottom"},
    ])
    result = adapt_mineru_layout(_layout([_page(0, size, [raw])]), pdf)
    assert result["ok"] is True
    assert all(b["reuse_unmapped"] for b in label_leaves(result))


def test_digital_pdf_uncovered_text_lines_are_supplemented_deterministically():
    """确认数字 PDF 中与全部 MinerU 块无重叠的水平正文会被确定性补齐，旋转水印与已覆盖正文不重复补齐。"""
    with pymupdf.open() as document:
        page = document.new_page(width=400, height=500)
        page.insert_text((40, 60), "Q1 stem covered by mineru")
        page.insert_text((40, 180), "Answer line one")
        page.insert_text((40, 198), "Answer line two")
        page.insert_text((40, 320), "Watermark diagonal", rotate=90)
        pdf = document.tobytes()
        size = (page.rect.width, page.rect.height)
    layout = _layout([_page(0, size, [_block("text", [30, 40, 260, 80], "Q1 stem covered by mineru")])])
    result = adapt_mineru_layout(layout, pdf)
    assert result["ok"] is True
    leaves = label_leaves(result)
    supplements = [b for b in leaves if b["bbox_source"].startswith("pdf_text_supplement:")]
    assert len(supplements) == 1
    assert supplements[0]["block_id"] == "p1s0000"
    assert "Answer line one" in supplements[0]["text"]
    assert "Answer line two" in supplements[0]["text"]
    assert "Watermark" not in supplements[0]["text"]
    assert "covered" not in supplements[0]["text"]
    assert any(item["code"] == "pdf_text_supplement_added" for item in result["diagnostics"])
    # 重复执行结果完全一致（同源复用依赖确定性 block_id 与 source_locator）。
    assert adapt_mineru_layout(layout, pdf)["blocks"] == result["blocks"]


def _reuse_fixture():
    doc = fitz.open()
    doc.new_page(width=100, height=100)
    pdf = doc.tobytes()
    doc.close()
    spans = [
        {"bbox": [10, 10, 35, 20], "type": "text", "content": "1. 题干"},
        {"bbox": [40, 10, 60, 20], "type": "inline_equation", "content": r"x^{2} \leq 3"},
        {"bbox": [10, 50, 60, 60], "type": "text", "content": "2. 框外另一题"},
    ]
    block = {"type": "text", "bbox": [10, 10, 60, 60], "lines": [{"spans": spans}]}
    raw = {
        "_version_name": "3.4.4",
        "_backend": "hybrid",
        "pdf_info": [
            {
                "page_idx": 0,
                "page_size": [100, 100],
                "para_blocks": [block],
                "preproc_blocks": [block],
                "discarded_blocks": [],
            }
        ],
    }
    prepared = prepare_layout(raw, pdf)
    parts = [
        {
            "part_id": "part1",
            "page_no": 1,
            "rect": [90, 90, 610, 210],
            "role": "question",
            "block_ids": [b["block_id"] for b in prepared["by_id"].values()],
        }
    ]
    return {"question_key": "q1", "parts": parts, "figure_assets": []}, prepared


def test_confirmed_rect_selects_spans_not_whole_block():
    bundle, prepared = _reuse_fixture()
    text = extract_content(bundle, prepared)["parts"][0]["markdown"]
    assert "题干" in text and r"$x^{2} \leq 3$" in text
    assert "框外" not in text


def test_cut_span_requires_recrop_no_guess():
    bundle, prepared = _reuse_fixture()
    bundle["parts"][0]["rect"][2] = 550
    with pytest.raises(ReuseUnavailable) as error:
        extract_content(bundle, prepared)
    assert error.value.recrop and error.value.code == "REUSE_CROP_CUT"


def test_duplicate_atoms_and_declared_shared_material():
    bundle, prepared = _reuse_fixture()
    bundle["parts"][0]["role"] = "shared"
    bundle["parts"].append({**bundle["parts"][0], "part_id": "part2"})
    other = deepcopy(bundle)
    other["question_key"] = "q2"
    text = extract_content(bundle, prepared, other_bundles=[other])
    assert "".join(p["markdown"] for p in text["parts"]).count("题干") == 1
    other["parts"][0]["role"] = "question"
    with pytest.raises(ReuseUnavailable, match="多题"):
        extract_content(bundle, prepared, other_bundles=[other])


def test_historical_snapshots_are_not_upgraded_and_reuse_closes_automatic():
    def _binding(requested_purpose: str) -> dict:
        return {
            "purpose": "question_extract_vision",
            "requested_purpose": requested_purpose,
            "provider_version": 1,
            "process_policy_version": 1,
            "request_parameters": {},
        }

    legacy = {
        "pipeline_version": "mineru-region-v1",
        "recognition_mode": "vision_llm",
        "review_policy": "two-human-gates-v1",
        "layout_binding": _binding("question_layout"),
        "extract_binding": _binding("question_extract_vision"),
        "mineru_config": {},
        "layout_config": {},
    }
    original = deepcopy(legacy)
    fields = recognition_fields(legacy)
    assert "reuse_policy" not in fields
    assert fields["recognition_mode"] == "vision_llm"
    # 这里只规划路线；完整配置继承由 execution_config 独立校验，
    # 不再用已移除的 copy_parent_snapshot 标记推断可继承性。
    assert reprocess_plan(legacy, None, "reparse") == {"pipeline_version": "mineru-region-v1"}
    assert legacy == original
    current = {
        **legacy,
        "recognition_mode": "mineru_llm",
        "extract_binding": _binding("question_extract_text"),
        "reuse_policy": REUSE_POLICY,
        "reuse_extraction_version": REUSE_VERSION,
        "review_mode": "automatic",
    }
    from app.utils.errors import BusinessError, ErrorCode

    with pytest.raises(BusinessError, match="已退役") as retired:
        recognition_fields(current)
    assert retired.value.code == ErrorCode.TASK_NOT_RETRYABLE
    assert not automatic_review_enabled(SimpleNamespace(stage_inputs=current))


def replay_samples(root):
    manifest = json.loads((root / "frozen.json").read_text())
    source = (root / "source.pdf").read_bytes()
    layout = (root / "whole-layout.json").read_bytes()
    assert hashlib.sha256(source).hexdigest() == manifest["source_sha256"]
    assert hashlib.sha256(layout).hexdigest() == manifest["whole_layout_sha256"]
    prepared = prepare_layout(json.loads(layout), source)
    outputs = {}
    for sample in manifest["samples"]:
        parts, figures = [], []
        for index, part in enumerate(sample["parts"]):
            keys = [
                b["block_id"]
                for b in prepared["by_id"].values()
                if b["page_no"] == part["page_no"]
                and any(
                    b["source_locator"].startswith(
                        f"pdf_info[{s['page']-1}].para_blocks[{s['para_index']}]"
                    )
                    for s in sample["blocks"]
                    if s["page"] == part["page_no"]
                )
            ]
            pid = f"part{index}"
            parts.append({**part, "part_id": pid, "role": "question", "block_ids": keys})
            for key in keys:
                block = prepared["by_id"][key]
                if any(
                    s.get("image_path") and s.get("type") != "table"
                    for s in block["content_spans"]
                ):
                    figures.append(
                        {
                            "figure_id": f"f{len(figures)}",
                            "source_part_id": pid,
                            "block_ids": [key],
                            "rect": block["rect"],
                            "path": "/api/v1/verified-figure",
                            "artifact_id": "offline",
                            "sha256": "offline",
                        }
                    )
        bundle = {"question_key": f"q{sample['question']}", "parts": parts, "figure_assets": figures}
        outputs[sample["question"]] = extract_content(bundle, prepared)
    return outputs


def test_saved_six_questions_actual_span_mapping():
    root = Path(os.environ.get("PI_SCRATCH_DIR", "/nonexistent")) / "mineru-reuse-eval"
    if not root.joinpath("source.pdf").exists():
        pytest.skip("本地六题离线产物未提供")
    outputs = replay_samples(root)
    text = {
        n: "\n".join(p["markdown"] for p in result["parts"])
        for n, result in outputs.items()
    }
    assert set(text) == {5, 9, 14, 17, 19, 21}
    assert "平均数" in text[9].replace("\n", "")
    assert text[19].count("<table>") == 1
    for number in (8, 12, 2, 3):
        assert f"<td>{number}</td>" in text[19]
    assert text[17].index("![") < text[17].index("17.")
    assert "\\begin{cases}" in text[5]
    assert "![" in text[14]
    for n, content in text.items():
        (root / f"q{n}" / "automapped.md").write_text(content)


@pytest.mark.asyncio
@pytest.mark.parametrize("method", ["POST", "PUT", "GET"])
async def test_no_retry_option_delivers_only_one_http_attempt(method, monkeypatch):
    calls = []
    client = MinerUClient(token="test", request_attempts=1)

    async def safe(url, **kwargs):
        return httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: calls.append(request.method) or httpx.Response(503)
            )
        )

    monkeypatch.setattr(client, "_safe_client", safe)
    with pytest.raises(MinerUError):
        await client._request_with_retry(None, method, "https://mineru.net/api/v4/file-urls/batch")
    assert calls == [method]
    assert MinerUClient(token="test").request_attempts == 3


@pytest.mark.asyncio
async def test_download_no_retry_and_cleanup(tmp_path, monkeypatch):
    calls = []
    client = MinerUClient(token="test", request_attempts=1)

    async def safe(url, **kwargs):
        return httpx.AsyncClient(
            transport=httpx.MockTransport(
                lambda request: calls.append(request.method) or httpx.Response(503)
            )
        )

    monkeypatch.setattr(client, "_safe_client", safe)
    with pytest.raises(MinerUError):
        await client._download_bounded(None, "https://mineru.net/archive", None, tmp_path)
    assert calls == ["GET"] and list(tmp_path.iterdir()) == []
