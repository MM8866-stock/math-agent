"""原始 layout → 坐标适配 → 确认裁框提取；不访问数据库/网络/真实 PDF。"""
from copy import deepcopy
import json
from pathlib import Path

import fitz
import pytest

from app.services.imports.mineru_reuse_content import ReuseUnavailable, extract_content, prepare_layout


def span(content="A", *, bbox=None, kind="text", **extra):
    return {"type": kind, "bbox": bbox or [10, 10, 60, 20], "content": content, **extra}


def block(spans=None, *, bbox=None, kind="text"):
    return {"type": kind, "bbox": bbox or [10, 10, 60, 20], "lines": [{"spans": spans if spans is not None else [span()]}]}


def prepare(pages, *, size=(100, 100), preproc=None):
    raw = {"_version_name": "3.4.4", "_backend": "hybrid", "pdf_info": [
        {"page_idx": index, "page_size": list(size), "para_blocks": blocks,
         "preproc_blocks": preproc[index] if preproc is not None else deepcopy(blocks), "discarded_blocks": []}
        for index, blocks in enumerate(pages)
    ]}
    original = deepcopy(raw)
    with fitz.open() as pdf:
        for _ in pages:
            pdf.new_page(width=size[0], height=size[1])
        prepared = prepare_layout(raw, pdf.tobytes())
    assert raw == original
    return prepared


def part(key, prepared, *, part_id="part1", role="question", rect=None):
    item = prepared["by_id"][key]
    return {"part_id": part_id, "page_no": item["page_no"], "role": role,
            "rect": rect or item["rect"], "block_ids": [key]}


def bundle(*parts, question_key="q1", assets=()):
    return {"question_key": question_key, "parts": list(parts), "figure_assets": list(assets)}


def assert_error(code, material, prepared, *, recrop=False, others=()):
    with pytest.raises(ReuseUnavailable) as error:
        extract_content(material, prepared, other_bundles=others)
    assert error.value.code == code
    assert error.value.recrop is recrop


def test_actual_q6_same_bbox_spans_remain_verbatim():
    fixture = json.loads((Path(__file__).parent / "fixtures/mineru_q6_same_bbox.json").read_text())
    raw = fixture["block"]
    prepared = prepare([[raw]], size=fixture["page_size"])
    result = extract_content(bundle(part("p1b0000", prepared)), prepared)
    expected = (
        r"6. 已知集合 $M=\{1,2,3,\cdots,10\}$ ，集合 $A\subseteq M$ ，定义 $M(A)$"
        r" 为A中元素的最小值，当A取遍M的所有非空子集时，对应的 $M(A)$ 的和记为 $S_{10}$ ，则 $S_{10}=(\quad)$"
        " .\nA. 45 B. 1012 C. 2036 D. 9217"
    )
    assert result["parts"][0]["markdown"] == expected
    assert result["parts"][0]["markdown"].count("$M(A)$") == 2
    assert len(result["source_atoms"]) == len(set(result["source_atoms"])) == 13


@pytest.mark.parametrize("value,kind,expected", [
    ("M(A)", "inline_equation", "$M(A)$ $M(A)$"),
    ("A", "inline_equation", "$A$ $A$"),
    ("A", "text", "AA"), ("1", "text", "11"), ("，", "text", "，，"),
    (" ", "text", "  "), ("\t", "text", "\t\t"), ("\n", "text", "\n\n"),
    (r"x +  y", "interline_equation", r"$$x +  y$$ $$x +  y$$"),
])
def test_same_bbox_equal_occurrences_are_not_duplicates(value, kind, expected):
    # 同一个 Python dict 重用也表示 JSON 数组里的两次出现，不能用对象身份去重。
    atom = span(value, kind=kind)
    prepared = prepare([[block([span("["), atom, atom, span("]")])]])
    material = bundle(part("p1b0000", prepared))
    result = extract_content(material, prepared)
    assert result["parts"][0]["markdown"] == "[" + expected + "]"
    assert len(result["source_atoms"]) == 4
    assert extract_content(deepcopy(material), deepcopy(prepared)) == result


@pytest.mark.parametrize("placement", ["line", "block", "page"])
def test_same_value_in_distinct_raw_positions_is_preserved(placement):
    first = block()
    if placement == "line":
        first["lines"].append(deepcopy(first["lines"][0]))
        pages = [[first]]
    elif placement == "block":
        pages = [[first, deepcopy(first)]]
    else:
        pages = [[first], [deepcopy(first)]]
    prepared = prepare(pages)
    material = bundle(*(part(key, prepared, part_id=key) for key in prepared["by_id"]))
    result = extract_content(material, prepared)
    assert "".join(p["markdown"] for p in result["parts"]) == "AA"
    assert len(set(result["source_atoms"])) == 2


def test_repeated_block_and_part_references_keep_first_occurrence_order():
    prepared = prepare([[block([span("first")]), block([span("second")])]])
    first = part("p1b0000", prepared)
    first["block_ids"] = ["p1b0001", "p1b0000", "p1b0001", "p1b0000"]
    material = bundle(first, {**deepcopy(first), "part_id": "again"})
    result = extract_content(material, prepared)
    assert [p["markdown"] for p in result["parts"]] == ["second\nfirst", ""]
    assert len(result["source_atoms"]) == 2
    assert extract_content(material, prepare([[block([span("first")]), block([span("second")])]])) == result


def split_with_parent_alias():
    prepared = prepare([[block([span("top"), span("bottom", bbox=[10, 40, 60, 50])], bbox=[10, 10, 60, 50])]])
    # 生产 by_id 只开放叶块。注入适配器自己生成的父节点，验证别名防线，
    # 不把容器变成新的合法确认材料入口。
    parent = next(b for b in prepared["blocks"] if not b["label_input"])
    prepared["by_id"][parent["block_id"]] = parent
    return prepared


def test_split_parent_and_children_refer_to_the_same_source_atoms():
    prepared = split_with_parent_alias()
    result = extract_content(bundle(part("p1b0000", prepared), part("p1b0000c00", prepared, part_id="child")), prepared)
    assert [p["markdown"] for p in result["parts"]] == ["topbottom", ""]
    assert len(result["source_atoms"]) == 2


@pytest.mark.parametrize("alias", [False, True])
@pytest.mark.parametrize("cross_question", [False, True])
def test_role_conflict_cannot_hide_behind_seen_or_parent_alias(alias, cross_question):
    prepared = split_with_parent_alias()
    first = part("p1b0000c00", prepared)
    second = part("p1b0000" if alias else "p1b0000c00", prepared, part_id="conflict", role="solution")
    if cross_question:
        assert_error("REUSE_OWNER_CONFLICT", bundle(first), prepared, others=[bundle(second, question_key="q2")])
    else:
        assert_error("REUSE_OWNER_CONFLICT", bundle(first, second), prepared)


def test_shared_multpage_material_and_other_question_boundaries():
    prepared = prepare([[block()], [block()]])
    parts = [part(key, prepared, part_id=key, role="shared") for key in prepared["by_id"]]
    current = bundle(*parts)
    other = bundle(*deepcopy(parts), question_key="q2")
    result = extract_content(current, prepared, other_bundles=[other])
    assert [p["markdown"] for p in result["parts"]] == ["A", "A"]
    assert len(result["source_atoms"]) == 2
    other["parts"][1]["role"] = "answer"
    assert_error("REUSE_OWNER_CONFLICT", current, prepared, others=[other])
    other["parts"][1]["rect"] = [700, 700, 800, 800]
    assert extract_content(current, prepared, other_bundles=[other]) == result
    # 同题快照不被当作另一题；不同源块内容相同不构成所有权冲突。
    other["question_key"] = "q1"
    assert extract_content(current, prepared, other_bundles=[other]) == result


@pytest.mark.parametrize("change,code,recrop", [
    ("no_ids", "REUSE_BLOCK_MISSING", False), ("unknown", "REUSE_BLOCK_MISSING", False),
    ("page", "REUSE_PAGE_CONFLICT", False), ("cut", "REUSE_CROP_CUT", True),
    ("outside", "REUSE_CONTENT_MISSING", False), ("unmapped", "REUSE_CONTENT_UNMAPPED", False),
    ("no_spans", "REUSE_CONTENT_MISSING", False), ("no_rect", "REUSE_SPAN_UNMAPPED", False),
    ("no_source", "REUSE_SPAN_UNMAPPED", False),
])
def test_missing_mapping_and_crop_errors_fail_closed(change, code, recrop):
    prepared = prepare([[block()]])
    selected = part("p1b0000", prepared)
    item = prepared["by_id"]["p1b0000"]
    if change == "no_ids":
        selected["block_ids"] = []
    elif change == "unknown":
        selected["block_ids"] = ["unknown"]
    elif change == "page":
        selected["page_no"] = 2
    elif change == "cut":
        selected["rect"] = [100, 100, 500, 200]
    elif change == "outside":
        selected["rect"] = [700, 700, 800, 800]
    elif change == "unmapped":
        item["reuse_unmapped"] = True
    elif change == "no_spans":
        item["content_spans"] = []
    elif change == "no_rect":
        item["content_spans"][0]["rect"] = None
    else:
        item["content_spans"][0].pop("source_locator", None)
    assert_error(code, bundle(selected), prepared, recrop=recrop)


@pytest.mark.parametrize("kind,value", [("text", ""), ("text", None), ("text", "  "), ("inline_equation", ""), ("interline_equation", "")])
def test_empty_content_is_not_made_nonempty_by_math_delimiters(kind, value):
    prepared = prepare([[block([span(value, kind=kind)])]])
    assert_error("REUSE_CONTENT_MISSING", bundle(part("p1b0000", prepared)), prepared)


def merged_table():
    def table(html, *, deleted=False):
        body = block([span(None, kind="table", html=html, image_path="images/table.jpg")], kind="table_body")
        if deleted:
            body.update(lines=[], lines_deleted=True, cell_merge=[])
        return {"type": "table", "bbox": [10, 10, 60, 20], "blocks": [body]}
    first = "<tr><td>first</td></tr>"
    second = "<tr><td>second</td></tr>"
    html = "<table>" + first + second + "</table>"
    prepared = prepare([[table(html)], [table("", deleted=True)]], preproc=[
        [table("<table>" + first + "</table>")], [table("<table>" + second + "</table>")],
    ])
    return prepared, html


def test_merged_table_requires_physical_continuation_and_emits_html_once():
    prepared, html = merged_table()
    assert prepared["by_id"]["p1b0000c00"]["required_block_ids"] == ["p1b0000c00", "p2b0000c00"]
    assert prepared["by_id"]["p2b0000c00"]["merged_into"] == "p1b0000c00"
    parts = [part(key, prepared, part_id=key) for key in prepared["by_id"]]
    result = extract_content(bundle(*parts, deepcopy(parts[0])), prepared)
    assert [p["markdown"] for p in result["parts"]] == [html, "", ""]
    assert len(result["source_atoms"]) == 1
    assert not any("images/table.jpg" in p["markdown"] for p in result["parts"])
    for single in parts:
        assert_error("REUSE_TABLE_INCOMPLETE", bundle(single), prepared, recrop=True)
    parts[1]["rect"] = [100, 100, 500, 200]
    assert_error("REUSE_TABLE_INCOMPLETE", bundle(*parts), prepared, recrop=True)


@pytest.mark.parametrize("cross_question", [False, True])
def test_merged_table_continuation_does_not_bypass_ownership(cross_question):
    prepared, _ = merged_table()
    parts = [part(key, prepared, part_id=key) for key in prepared["by_id"]]
    conflict = {**deepcopy(parts[1]), "part_id": "conflict", "role": "answer"}
    if cross_question:
        assert_error("REUSE_OWNER_CONFLICT", bundle(*parts), prepared, others=[bundle(conflict, question_key="q2")])
    else:
        assert_error("REUSE_OWNER_CONFLICT", bundle(*parts, conflict), prepared)


def test_merged_table_wrong_role_and_unverifiable_merge_are_rejected():
    prepared, _ = merged_table()
    parts = [part(key, prepared, part_id=key) for key in prepared["by_id"]]
    parts[1]["role"] = "solution"
    assert_error("REUSE_TABLE_INCOMPLETE", bundle(*parts), prepared, recrop=True)
    prepared = prepare([[block([span(None, kind="table", html="<table><tr><td>x</td></tr></table>")])]], preproc=[[block([span(None, kind="table", html="<table><tr><td>y</td></tr></table>")])]])
    assert_error("REUSE_CONTENT_UNMAPPED", bundle(part("p1b0000", prepared)), prepared)


@pytest.mark.parametrize("problem", [None, "absent", "duplicate", "artifact", "sha", "part"])
def test_figure_child_uses_only_unique_confirmed_resource(problem):
    image = block([span(None, kind="image", image_path="images/untrusted.jpg")], kind="image_body")
    parent = {"type": "image", "bbox": [10, 10, 60, 20], "blocks": [image]}
    prepared = prepare([[parent]])
    assert list(prepared["by_id"]) == ["p1b0000c00"]  # 父容器不重复输出图
    selected = part("p1b0000c00", prepared)
    asset = {"figure_id": "f1", "source_part_id": "part1", "block_ids": ["p1b0000c00"],
             "rect": selected["rect"], "path": "/api/v1/verified-figure", "artifact_id": "verified", "sha256": "verified"}
    assets = [asset]
    if problem == "absent":
        assets = []
    elif problem == "duplicate":
        assets.append(deepcopy(asset))
    elif problem == "artifact":
        asset["artifact_id"] = None
    elif problem == "sha":
        asset["sha256"] = None
    elif problem == "part":
        asset["source_part_id"] = "wrong"
    material = bundle(selected, assets=assets)
    if problem:
        assert_error("REUSE_RESOURCE_MISSING", material, prepared)
    else:
        result = extract_content(material, prepared)
        assert result["parts"][0]["markdown"] == "![f1](/api/v1/verified-figure)"
        assert len(result["source_atoms"]) == 1


def test_equal_values_in_distinct_blocks_can_have_different_roles_and_owners():
    prepared = prepare([[block([span("M(A)", kind="inline_equation")]), block([span("M(A)", kind="inline_equation")])]])
    question = part("p1b0000", prepared)
    answer = part("p1b0001", prepared, part_id="answer", role="answer")
    result = extract_content(bundle(question, answer), prepared)
    assert [(p["role"], p["markdown"]) for p in result["parts"]] == [("question", "$M(A)$"), ("answer", "$M(A)$")]
    assert len(result["source_atoms"]) == 2
    result = extract_content(bundle(question), prepared, other_bundles=[bundle(answer, question_key="q2")])
    assert result["parts"][0]["markdown"] == "$M(A)$"


def test_overlapping_fragments_deduplicate_only_shared_source_occurrences():
    prepared = prepare([[block([
        span("A", bbox=[10, 10, 20, 20]), span("A", bbox=[30, 10, 40, 20]),
        span("A", bbox=[50, 10, 60, 20]),
    ])]])
    left = part("p1b0000", prepared, rect=[100, 100, 400, 200])
    right = part("p1b0000", prepared, part_id="right", rect=[300, 100, 600, 200])
    result = extract_content(bundle(left, right), prepared)
    assert [p["markdown"] for p in result["parts"]] == ["AA", "A"]
    assert len(result["source_atoms"]) == 3
    right["role"] = "answer"
    assert_error("REUSE_OWNER_CONFLICT", bundle(left, right), prepared)
    right["rect"] = [500, 100, 600, 200]
    assert [p["markdown"] for p in extract_content(bundle(left, right), prepared)["parts"]] == ["AA", "A"]


@pytest.mark.parametrize("rect", [[100, 100, 500, 200], [700, 700, 800, 800]])
def test_extra_continuation_reference_cannot_hide_a_cut_or_outside_crop(rect):
    prepared, _ = merged_table()
    parts = [part(key, prepared, part_id=key) for key in prepared["by_id"]]
    incomplete = {**deepcopy(parts[1]), "part_id": "cut", "rect": rect}
    assert_error("REUSE_TABLE_INCOMPLETE", bundle(*parts, incomplete), prepared, recrop=True)


def test_missing_physical_table_mapping_is_a_controlled_error():
    prepared, _ = merged_table()
    first = part("p1b0000c00", prepared)
    del prepared["by_id"]["p2b0000c00"]
    assert_error("REUSE_TABLE_INCOMPLETE", bundle(first), prepared, recrop=True)


def test_shared_merged_table_is_allowed_for_multiple_questions():
    prepared, html = merged_table()
    parts = [part(key, prepared, part_id=key, role="shared") for key in prepared["by_id"]]
    result = extract_content(bundle(*parts), prepared, other_bundles=[bundle(*deepcopy(parts), question_key="q2")])
    assert [p["markdown"] for p in result["parts"]] == [html, ""]


def test_plain_table_html_is_not_replaced_by_its_image_path():
    html = "<table><tr><td> A </td><td>A</td></tr></table>"
    prepared = prepare([[block([span(None, kind="table", html=html, image_path="images/table.jpg")])]])
    result = extract_content(bundle(part("p1b0000", prepared)), prepared)
    assert result["parts"][0]["markdown"] == html
    assert len(result["source_atoms"]) == 1
