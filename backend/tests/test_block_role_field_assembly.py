"""按有效块角色确定性组装题目字段：纯对象回归，不出站、不连库。

合同来源 docs/delivery/specs/2026-10-14-按块角色组装题目字段.md：
只移动已确认原文片段，不调用模型、不解题、不推断缺失内容；无法可靠分类时
必须保留可读原文并留下 problems，不得静默漏文或串字段。
"""
from copy import deepcopy
import json
from types import SimpleNamespace
import uuid

import fitz
import pytest

from app.services.imports.block_field_assembly import assemble_fields
from app.services.imports.layout_text_semantics import LABEL_SCHEMA_VERSION_V6
from app.services.imports.mineru_layout_adapter import adapt_mineru_layout, label_leaves
from app.services.imports.mineru_reuse_content import ReuseUnavailable, extract_content, prepare_layout
from app.services.imports.mineru_reuse_labels import question_block_roles, validate_block_roles
from app.services.imports.reuse_versions import (
    BLOCK_FIELDS_VERSION,
    REUSE_POLICY,
    REUSE_VERSION,
    block_fields_enabled,
    reuse_enabled,
    reuse_extraction_version,
)
from app.services.imports.stages import layout as layout_stage
from app.services.imports.stages.extract import validate_visual_result
from app.services.questions.source_review import build_source_comparison
from app.utils.errors import BusinessError


def span(start, end, *, atom, kind="text", figure_id=None, latex=None, rect=(0, 0, 10, 10)):
    row = {"source_atom": atom, "source_locator": f"pdf_info[0].para_blocks[0].spans[{atom}]",
           "type": kind, "rect": list(rect), "start": start, "end": end, "figure_id": figure_id}
    if latex is not None:
        row["latex"] = latex
    return row


def block(part_id, block_id, role, markdown, *, page_no=1, part_role="question", spans=None):
    return {"part_id": part_id, "block_id": block_id, "role": role, "owner_type": "question",
            "owner_key": "q1", "page_no": page_no, "part_role": part_role, "markdown": markdown,
            "spans": spans if spans is not None else [span(0, len(markdown), atom=f"{block_id}:0")]}


def asset(figure_id, part_id, *, block_ids=(), rect=(0, 0, 10, 10), path="/api/v1/figures/verified.png"):
    return {"figure_id": figure_id, "source_part_id": part_id, "block_ids": list(block_ids),
            "rect": list(rect), "path": path, "artifact_id": f"artifact-{figure_id}", "sha256": "f" * 64}


def bundle(*part_ids, roles=(), figures=(), block_roles=()):
    return {"question_key": "q1", "block_role_version": BLOCK_FIELDS_VERSION, "bundle_hash": "bundle-hash",
            "parts": [{"part_id": pid, "role": dict(roles).get(pid, "question"), "page_no": 1,
                       "rect": [0, 0, 100, 100], "block_ids": []} for pid in part_ids],
            "figure_assets": list(figures), "block_roles": list(block_roles)}


def content(blocks, *, issues=None):
    return {"blocks": blocks, "parts": [], "source_atoms": [], "issues": list(issues or [])}


def test_stem_keeps_question_and_shared_material_only():
    blocks = [
        block("p1", "b1", "question_start", "1. 已知集合 $A$"),
        block("p1", "b2", "material", "材料：$x>0$"),
        block("p2", "b3", "subquestion", "（1）求 $A\\cup B$"),
        block("p2", "b4", "option", "A. 甲"),
        block("p3", "b5", "answer", "42"),
        block("p3", "b6", "solution", "因为 $x>0$"),
    ]
    out = assemble_fields(bundle("p1", "p2", "p3"), content(blocks))
    assert out["stem_markdown"] == "1. 已知集合 $A$\n材料：$x>0$\n（1）求 $A\\cup B$"
    assert out["options"] == [{"label": "A", "text": "甲"}]
    assert out["answer"] == "42" and out["solution"] == "因为 $x>0$"
    assert out["source_refs"]["stem_markdown"] == ["p1", "p2"]
    assert out["problems"] == []
    assert out["assembly"]["model_calls"] == 0
    assert out["assembly"]["version"] == BLOCK_FIELDS_VERSION


def test_options_span_blocks_lines_pages_and_continuations():
    blocks = [
        block("p0", "b0", "question_start", "1. 选择"),
        block("p1", "b1", "option", "A. 甲 B. 乙\nC. 丙"),
        block("p2", "b2", "option", "续文\nD. 丁\n戊", page_no=2),
    ]
    out = assemble_fields(bundle("p0", "p1", "p2"), content(blocks))
    assert [(o["label"], o["text"]) for o in out["options"]] == [
        ("A", "甲"), ("B", "乙"), ("C", "丙\n续文"), ("D", "丁\n戊")]
    assert out["source_refs"]["options"] == ["p1", "p2"]
    assert out["problems"] == []
    labels = [m for m in out["assembly"]["field_sources"] if m.get("is_label")]
    assert [m["option_label"] for m in labels] == ["A", "B", "C", "D"]


def test_option_label_forms_are_recognized():
    blocks = [
        block("p0", "b0", "question_start", "1. 选择"),
        block("p1", "b1", "option", "（A）甲\nB、乙\nC：丙\nD）丁"),
    ]
    out = assemble_fields(bundle("p0", "p1"), content(blocks))
    assert [(o["label"], o["text"]) for o in out["options"]] == [
        ("A", "甲"), ("B", "乙"), ("C", "丙"), ("D", "丁")]
    assert out["problems"] == []


def test_math_and_table_letters_never_open_a_choice():
    table = "<table><tr><td>C</td><td>1</td></tr></table>"
    blocks = [
        block("p1", "b1", "question_start", "1. 已知 $A\\cup B$ 与 $\\mathrm{D}$ 的关系"),
        block("p1", "b2", "subquestion", "（A）子问（B）另一子问"),
        block("p1", "b3", "option", f"A. 集合 $A\\cup B$ 的元素\nB. 见下表\n{table}\nD. 以上都不对"),
    ]
    out = assemble_fields(bundle("p1"), content(blocks))
    assert [o["label"] for o in out["options"]] == ["A", "B", "D"]
    assert out["options"][0]["text"] == "集合 $A\\cup B$ 的元素"
    assert table in out["options"][1]["text"]
    # 表格里的 C 不是选项；缺 C 只标记待审，不凭空补一个选项。
    assert "option_labels_incomplete" in out["problems"]
    assert "C" not in [o["label"] for o in out["options"]]


def test_explicit_answer_and_solution_boundaries_split_confirmed_source():
    blocks = [
        block("p1", "b1", "question_body", "1. 求值\n【答案】42\n【解析】由题意可得 $x=1$"),
        block("p2", "b2", "answer", "另一段\n【解答】因为 $x>0$"),
    ]
    out = assemble_fields(bundle("p1", "p2"), content(blocks))
    assert out["stem_markdown"] == "1. 求值"
    assert [line.strip() for line in out["answer"].splitlines() if line.strip()] == ["42", "另一段"]
    assert out["solution"] == "由题意可得 $x=1$\n因为 $x>0$"
    assert out["source_refs"]["answer"] == ["p1", "p2"]


def test_student_edition_hides_answers_without_inventing_them():
    blocks = [
        block("p1", "b1", "question_start", "1. 求值"),
        block("p2", "b2", "answer", "42"),
        block("p2", "b3", "solution", "因为 $x>0$"),
    ]
    figures = [asset("f1", "p2", block_ids=("b3",), rect=(0, 0, 10, 10))]
    student = assemble_fields(bundle("p1", "p2", roles=(("p2", "answer"),), figures=figures),
                              content(blocks), source_edition="student")
    assert student["answer"] == "" and student["solution"] == ""
    assert student["figure_refs"] == []
    assert student["stem_markdown"] == "1. 求值"
    annotated = assemble_fields(bundle("p1", "p2", roles=(("p2", "answer"),), figures=figures),
                                content(blocks), source_edition="annotated")
    assert annotated["answer"] == "42" and annotated["solution"] == "因为 $x>0$"


def test_unresolved_role_and_options_stay_readable_with_problems():
    blocks = [
        block("p1", "b1", "question_start", "1. 求值"),
        block("p1", "b2", "unknown_role", "未归类原文"),
        block("p1", "b3", "option", "（图）见下"),
    ]
    out = assemble_fields(bundle("p1"), content(blocks))
    assert out["stem_markdown"] == "1. 求值"
    assert "block_role_unresolved" in out["problems"]
    assert "option_labels_unresolved" in out["problems"]
    readable = {row["block_id"]: row["markdown"] for row in out["assembly"]["unassigned_content"]}
    assert readable == {"b2": "未归类原文", "b3": "（图）见下"}
    assert "未归类原文" in out["assembly"]["review_note"]
    assert out["options"] == []


def test_missing_stem_is_visible_not_fabricated():
    blocks = [block("p1", "b1", "option", "A. 甲")]
    out = assemble_fields(bundle("p1"), content(blocks))
    assert out["stem_markdown"] == "（题干未识别）"
    assert "missing_stem" in out["problems"]
    assert out["options"] == [{"label": "A", "text": "甲"}]


def test_content_issues_surface_as_problems():
    blocks = [block("p1", "b1", "question_body", "1. 求值")]
    issues = [{"code": "REUSE_CROP_CUT", "message": "确认范围切断了源内容", "recrop": True},
              {"code": "REUSE_CONTENT_MISSING", "message": "确认块缺少原始内容", "recrop": False}]
    out = assemble_fields(bundle("p1"), content(blocks, issues=issues))
    assert "source_crop_incomplete" in out["problems"]
    assert "source_content_unavailable" in out["problems"]
    assert out["assembly"]["issues"] == issues


def test_pure_image_option_binds_by_source_identity():
    markdown = "![f1](/api/v1/figures/verified.png)"
    blocks = [
        block("p1", "b1", "question_start", "1. 看图选择"),
        block("p1", "b2", "option", "A. ", spans=[span(0, 3, atom="b2:0", rect=(10, 10, 30, 20))]),
        block("p1", "b3", "figure", markdown,
              spans=[span(0, len(markdown), atom="b3:0", figure_id="f1", rect=(12, 25, 60, 60))]),
    ]
    figures = [asset("f1", "p1", block_ids=("b3",), rect=(12, 25, 60, 60))]
    out = assemble_fields(bundle("p1", figures=figures), content(blocks))
    assert out["options"] == [{"label": "A", "text": ""}]
    assert out["figure_refs"] == [{"figure_id": "f1", "source_part_id": "p1", "role": "stem", "option_label": "A"}]
    assert "missing_stem" not in out["problems"]
    assert out["stem_markdown"] == "1. 看图选择"
    assert out["problems"] == []


def test_figure_binding_follows_source_not_asset_order():
    image = "![{0}](/api/v1/figures/{0}.png)"
    blocks = [
        block("p1", "b1", "question_start", "1. 题干"),
        block("p1", "b2", "figure", image.format("f0"),
              spans=[span(0, len(image.format("f0")), atom="b2:0", figure_id="f0", rect=(20, 60, 60, 90))]),
        block("p1", "b3", "option", "A. 甲"),
        block("p1", "b4", "option", "B. ", spans=[span(0, 3, atom="b4:0", rect=(10, 200, 30, 220))]),
        block("p1", "b5", "figure", image.format("f1"),
              spans=[span(0, len(image.format("f1")), atom="b5:0", figure_id="f1", rect=(12, 225, 60, 260))]),
    ]
    figures = [asset("f1", "p1", block_ids=("b5",), rect=(12, 225, 60, 260)),
               asset("f0", "p1", block_ids=("b2",), rect=(20, 60, 60, 90))]
    out = assemble_fields(bundle("p1", figures=figures), content(blocks))
    assert [(ref["figure_id"], ref["role"], ref.get("option_label")) for ref in out["figure_refs"]] == [
        ("f1", "stem", "B"), ("f0", "stem", None)]
    assert [o["text"] for o in out["options"]] == ["甲", ""]
    assert out["problems"] == []


def test_unbound_figure_is_reported_not_silently_dropped():
    markdown = "![f9](/api/v1/figures/f9.png)"
    blocks = [
        block("p1", "b1", "question_start", "1. 题干"),
        block("p1", "b2", "figure", markdown,
              spans=[span(0, len(markdown), atom="b2:0", figure_id="f9", rect=(20, 60, 60, 90))]),
    ]
    figures = [asset("f9", "p1", block_ids=("b2",), rect=(20, 60, 60, 90))]
    roles = [{"part_id": "p1", "block_id": "b2", "owner_type": "question", "owner_key": "q1",
              "role": "question_body"}]
    out = assemble_fields(bundle("p1", figures=figures, block_roles=roles), content(blocks))
    # 题干角色已确认到块级，但字段归属未唯一确定：图仍交付并标记待审。
    assert [ref["figure_id"] for ref in out["figure_refs"]] == ["f9"]
    assert out["assembly"]["unassigned_figures"] == []


def test_formula_and_table_source_is_preserved_verbatim():
    equation = "$x_{1} \\leq y$"
    table = "<table><tr><td>1</td><td>2</td></tr></table>"
    markdown = f"计算 {equation} 与 {equation}\n{table}\n重复 重复"
    first = markdown.index(equation)
    second = markdown.index(equation, first + 1)
    table_at = markdown.index(table)
    spans = [
        span(0, first, atom="b1:0"),
        span(first, first + len(equation), atom="b1:1", kind="inline_equation", latex="x_{1} \\leq y"),
        span(first + len(equation), second, atom="b1:2"),
        span(second, second + len(equation), atom="b1:3", kind="inline_equation", latex="x_{1} \\leq y"),
        span(table_at, table_at + len(table), atom="b1:4", kind="table"),
    ]
    out = assemble_fields(bundle("p1"), content([block("p1", "b1", "question_body", markdown, spans=spans)]))
    assert out["stem_markdown"] == markdown
    assert out["formulas"] == ["x_{1} \\leq y", "x_{1} \\leq y"]
    assert out["source_refs"]["formulas"] == ["p1"]
    assert table in out["stem_markdown"]


def test_assembly_evidence_maps_every_field_to_its_source():
    blocks = [
        block("p1", "b1", "question_start", "1. 求值"),
        block("p2", "b2", "option", "A. 甲"),
        block("p3", "b3", "answer", "42"),
    ]
    out = assemble_fields(bundle("p1", "p2", "p3"), content(blocks))
    pairs = {(m["field"], m["option_label"]) for m in out["assembly"]["field_sources"]}
    assert ("stem_markdown", None) in pairs and ("options", "A") in pairs and ("answer", None) in pairs
    assert all(m["part_id"] and m["block_id"] for m in out["assembly"]["field_sources"])
    assert out["assembly"]["unassigned_content"] == []


def test_reuse_extraction_version_is_explicit_and_never_silently_upgraded():
    base = {"pipeline_version": "mineru-region-v1", "reuse_policy": REUSE_POLICY}
    assert reuse_extraction_version({**base, "reuse_extraction_version": REUSE_VERSION}) == REUSE_VERSION
    assert reuse_extraction_version({**base, "reuse_extraction_version": BLOCK_FIELDS_VERSION}) == BLOCK_FIELDS_VERSION
    assert block_fields_enabled({**base, "reuse_extraction_version": BLOCK_FIELDS_VERSION}) is True
    assert reuse_enabled({**base, "reuse_extraction_version": REUSE_VERSION}) is True
    assert reuse_extraction_version({"pipeline_version": "mineru-region-v1"}) is None
    assert reuse_enabled({}) is False
    for broken in ({**base},
                   {**base, "reuse_extraction_version": "confirmed-block-fields-v3"},
                   {**base, "reuse_extraction_version": REUSE_VERSION, "pipeline_version": "region-v1"},
                   {**base, "reuse_extraction_version": None, "reuse_policy": "whole-mineru-reuse-v2"}):
        with pytest.raises(BusinessError):
            reuse_extraction_version(broken)


def test_validate_block_roles_requires_exact_confirmed_coverage():
    parts = [{"part_id": "p1", "block_ids": ["b1", "b2"]}, {"part_id": "p2", "block_ids": ["b3"]}]
    good = [{"part_id": "p1", "block_id": "b1", "owner_type": "question", "owner_key": "q1", "role": "option"},
            {"part_id": "p1", "block_id": "b2", "owner_type": "question", "owner_key": "q1", "role": "question_body"},
            {"part_id": "p2", "block_id": "b3", "owner_type": "question", "owner_key": "q1", "role": "answer"}]
    assert [row["block_id"] for row in validate_block_roles(list(reversed(good)), parts)] == ["b1", "b2", "b3"]
    broken = [
        [row for row in good if row["block_id"] != "b3"],  # 覆盖不全
        good + [good[0]],  # 重复身份
        [{**good[0], "role": "not_a_role"}, *good[1:]],
        [{**good[0], "part_id": "p9"}, *good[1:]],
        [{**good[0], "owner_key": None}, *good[1:]],
        [{**good[0], "owner_type": "layout"}, *good[1:]],
    ]
    for rows in broken:
        with pytest.raises(BusinessError):
            validate_block_roles(rows, parts)


def test_validate_visual_result_preserves_source_text_only_for_block_fields():
    raw = {"question_key": "q1", "stem_markdown": "1. 求值", "options": [], "answer": "42",
           "solution": "因为 $x>0$", "formulas": [], "figure_refs": [],
           "source_refs": {"stem_markdown": ["p1"], "answer": ["p2"], "solution": ["p2"]},
           "problems": [], "assembly": {"version": BLOCK_FIELDS_VERSION}}
    target = bundle("p1", "p2")
    target["parts"][1]["role"] = "answer"
    target["answer_state"] = "source_absent"
    target["solution_state"] = "source_absent"
    result = validate_visual_result(target, raw, source_order=1, source_edition="annotated",
                                    preserve_source_text=True)
    assert result["answer"] == "42" and result["solution"] == "因为 $x>0$"
    assert "answer_source_state_conflict" in result["problems"]
    assert "solution_source_state_conflict" in result["problems"]
    # 历史路线仍按原语义丢弃无来源声明的答案/解析。
    legacy = {**target, "block_role_version": REUSE_VERSION}
    legacy_raw = {**raw, "assembly": {"version": REUSE_VERSION}}
    cleared = validate_visual_result(legacy, legacy_raw, source_order=1, source_edition="annotated")
    assert cleared["answer"] == "" and cleared["solution"] == ""
    # 组装证据版本必须与确认材料版本一致，不能拿旧材料伪装新组装。
    with pytest.raises(Exception):
        validate_visual_result(legacy, raw, source_order=1, preserve_source_text=True)


def para(lines):
    boxes = [box for line in lines for box, _text, _kind in line]
    bbox = [min(b[0] for b in boxes), min(b[1] for b in boxes),
            max(b[2] for b in boxes), max(b[3] for b in boxes)]
    return {"type": "text", "bbox": bbox,
            "lines": [{"spans": [{"bbox": box, "content": text, "type": kind} for box, text, kind in line]}
                      for line in lines]}


def prepared(*paragraphs):
    doc = fitz.open()
    doc.new_page(width=100, height=100)
    pdf = doc.tobytes()
    doc.close()
    blocks = [para(lines) for lines in paragraphs]
    raw = {"_version_name": "3.4.4", "_backend": "hybrid",
           "pdf_info": [{"page_idx": 0, "page_size": [100, 100], "para_blocks": blocks,
                         "preproc_blocks": blocks, "discarded_blocks": []}]}
    return prepare_layout(json.loads(json.dumps(raw)), pdf)


def role_rows(prepared_layout, *, role="question_body", part_id="p1"):
    return [{"part_id": part_id, "block_id": key, "owner_type": "question", "owner_key": "q1",
             "role": role} for key in prepared_layout["by_id"]]


def role_bundle(prepared_layout, *, question_key="q1", part_id="p1", rect=(0, 0, 1000, 1000), role="question_body"):
    return {"question_key": question_key, "figure_assets": [], "block_role_version": BLOCK_FIELDS_VERSION,
            "bundle_hash": "bundle-hash",
            "block_roles": role_rows(prepared_layout, role=role, part_id=part_id),
            "parts": [{"part_id": part_id, "role": "question", "page_no": 1, "rect": list(rect),
                       "block_ids": list(prepared_layout["by_id"])}]}


def test_role_extraction_keeps_identical_text_from_distinct_sources():
    layout = prepared([[[(10, 10, 60, 20), "求值", "text"]]], [[[(10, 60, 60, 70), "求值", "text"]]])
    out = extract_content(role_bundle(layout), layout, block_roles=role_rows(layout))
    atoms = [span["source_atom"] for row in out["blocks"] for span in row["spans"]]
    assert len(set(atoms)) == 2
    assert [row["markdown"] for row in out["blocks"]] == ["求值", "求值"]
    assert out["issues"] == []


def test_role_extraction_reports_cut_span_and_keeps_readable_part():
    layout = prepared([[[(10, 10, 60, 20), "在框内", "text"]], [[(10, 55, 60, 70), "被切断", "text"]]])
    out = extract_content(role_bundle(layout, rect=(0, 0, 1000, 600)), layout, block_roles=role_rows(layout))
    # 被切断的块按原文缺失处理：两处都要求退回裁剪，框内原文照旧可读。
    assert [issue["code"] for issue in out["issues"]] == ["REUSE_CROP_CUT", "REUSE_CONTENT_MISSING"]
    assert all(issue["recrop"] is True for issue in out["issues"])
    assert out["parts"][0]["markdown"] == "在框内"


def test_role_extraction_refuses_cross_question_ownership_without_leaking_text():
    layout = prepared([[[(10, 10, 60, 20), "共享原文", "text"]]])
    rows = role_rows(layout)
    other = {**role_bundle(layout, question_key="q2", part_id="p2"), "block_roles": rows}
    out = extract_content(role_bundle(layout), layout, other_bundles=[other], block_roles=rows)
    assert [issue["code"] for issue in out["issues"]] == ["REUSE_OWNER_CONFLICT"]
    assert out["issues"][0]["recrop"] is True
    assert out["parts"][0]["markdown"] == "" and out["blocks"] == []


@pytest.mark.parametrize("scenario", ["complete", "cut", "missing", "graphic", "other_owner"])
def test_shared_structure_conflict_only_relaxes_complete_uncontested_text(scenario):
    layout = prepared([[[(10, 10, 60, 20), "求值", "text"]], [[(10, 55, 60, 70), "章节标题", "text"]]])
    body, heading = layout["by_id"]
    target = role_bundle(layout)
    target["parts"][0]["block_ids"] = [body]
    target["block_roles"][1].update(part_id="p2", owner_type="shared_material", owner_key="m1", role="structure")
    material_part = {"part_id": "p2", "role": "shared", "page_no": 1, "rect": [0, 0, 1000, 1000], "block_ids": [heading]}
    target["parts"].append(material_part)
    target["shared_material_refs"] = [{"material_key": "m1", "part_ids": ["p2"]}]
    others = []
    if scenario == "cut":
        material_part["rect"][3] = 600
    elif scenario == "missing":
        layout["by_id"][heading]["content_spans"] = []
    elif scenario == "graphic":
        layout["by_id"][heading]["kind"] = "table"
    elif scenario == "other_owner":
        other = role_bundle(layout, question_key="q2", part_id="p3")
        other["parts"][0]["block_ids"] = [heading]
        other["block_roles"] = [{**other["block_roles"][1], "owner_key": "q2"}]
        others.append(other)

    extracted = extract_content(target, layout, block_roles=target["block_roles"], other_bundles=others)
    assembled = assemble_fields(target, extracted)

    assert assembled["stem_markdown"] == "求值"
    assert assembled["assembly"]["issues"] == extracted["issues"]
    assert len(extracted["issues"]) == 1
    if scenario == "complete":
        assert extracted["issues"][0]["code"] == "REUSE_STRUCTURE_IN_OWNER"
        assert extracted["issues"][0]["recrop"] is False
        assert assembled["problems"] == ["source_structure_conflict"]
    else:
        assert extracted["issues"][0]["recrop"] is True
        assert assembled["problems"] == ["source_crop_incomplete"]


def test_role_extraction_requires_roles_for_block_field_bundles():
    layout = prepared([[[(10, 10, 60, 20), "求值", "text"]]])
    with pytest.raises(ReuseUnavailable) as error:
        extract_content(role_bundle(layout), layout)
    assert error.value.code == "REUSE_LABEL_MISSING" and error.value.recrop


def test_assembly_output_is_json_serializable():
    blocks = [block("p1", "b1", "question_body", "1. 求值")]
    assert json.loads(json.dumps(assemble_fields(bundle("p1"), content(blocks)), ensure_ascii=False))


def test_single_question_block_with_embedded_answer_and_solution_promotes_source_states():
    """单块短题同时包含题干、答案、解析时，组装后不应误报 answer/solution_source_state_conflict。"""
    merged_text = "17. 求概率是 ____。\n【答案】 $\\frac{22}{35}$\n【解析】 $P=\\frac{22}{35}$ ."
    target = {
        "question_key": "q0017",
        "bundle_hash": "bundle-hash",
        "block_role_version": BLOCK_FIELDS_VERSION,
        "answer_state": "source_absent",
        "solution_state": "source_absent",
        "parts": [{"part_id": "p1", "role": "question", "page_no": 1, "rect": [0, 0, 1000, 1000], "block_ids": ["p1b0000"]}],
        "block_roles": [{"part_id": "p1", "block_id": "p1b0000", "owner_type": "question", "owner_key": "q0017", "role": "question_start"}],
        "figure_assets": [],
    }
    raw_content = content([block("p1", "p1b0000", "question_start", merged_text)])
    assembled = assemble_fields(target, raw_content, source_edition="annotated")
    validated = validate_visual_result(
        target,
        {**assembled, "question_key": "q0017"},
        source_order=17,
        source_edition="annotated",
        preserve_source_text=True,
    )
    assert validated["answer_state"] == "selected"
    assert validated["solution_state"] == "selected"
    assert "answer_source_state_conflict" not in validated["problems"]
    assert "solution_source_state_conflict" not in validated["problems"]

    # not_selected 显式排除仍必须保留，绝不因块内文本被偷偷提升。
    excluded = {**target, "answer_state": "not_selected", "solution_state": "not_selected"}
    validated_excluded = validate_visual_result(
        excluded,
        {**assembled, "question_key": "q0017"},
        source_order=17,
        source_edition="annotated",
        preserve_source_text=True,
    )
    assert validated_excluded["answer_state"] == "not_selected"
    assert validated_excluded["solution_state"] == "not_selected"
    assert "answer_source_state_conflict" in validated_excluded["problems"]
    assert "solution_source_state_conflict" in validated_excluded["problems"]


def test_rescued_discarded_figure_block_binds_asset_without_leaking_text_into_stem():
    """MinerU 误把跨页顶图放入 discarded_blocks(header) 并产出英文拒答文本时，救回的 figure 块应绑图且不污染题干。"""
    doc = fitz.open()
    doc.new_page(width=100, height=100)
    pdf = doc.tobytes()
    doc.close()
    stem_raw = para([[[[10, 10, 90, 25], "20. 如图，给4个格子涂色。", "text"]]])
    discarded_fig = {
        "type": "header",
        "bbox": [60, 30, 90, 50],
        "lines": [{"spans": [{"bbox": [60, 30, 90, 50], "type": "text", "content": "The image contains no text or mathematical content."}]}],
    }
    raw_layout = {
        "_version_name": "3.4.4",
        "_backend": "hybrid",
        "pdf_info": [{
            "page_idx": 0,
            "page_size": [100, 100],
            "para_blocks": [stem_raw],
            "preproc_blocks": [stem_raw],
            "discarded_blocks": [discarded_fig],
        }],
    }
    prep = prepare_layout(raw_layout, pdf)
    target = {
        "question_key": "q0020",
        "bundle_hash": "bundle-q20",
        "block_role_version": BLOCK_FIELDS_VERSION,
        "graphic_semantics_version": "llm-graphic-bindings-v1",
        "answer_state": "source_absent",
        "solution_state": "source_absent",
        "parts": [
            {"part_id": "p_stem", "role": "question", "page_no": 1, "rect": [0, 0, 1000, 300], "block_ids": ["p1b0000"]},
            {"part_id": "p_fig", "role": "figure", "page_no": 1, "rect": [550, 250, 950, 550], "block_ids": ["p1x0000"]},
        ],
        "block_roles": [
            {"part_id": "p_stem", "block_id": "p1b0000", "owner_type": "question", "owner_key": "q0020", "role": "question_start"},
            {"part_id": "p_fig", "block_id": "p1x0000", "owner_type": "question", "owner_key": "q0020", "role": "figure", "graphic_field": "stem"},
        ],
        "figure_assets": [{
            "figure_id": "fig_rescued",
            "source_part_id": "p_fig",
            "block_ids": ["p1x0000"],
            "page_no": 1,
            "rect": [600.0, 300.0, 900.0, 500.0],
            "artifact_id": "art-1",
            "sha256": "a" * 64,
            "path": "/api/v1/imports/test/figures/fig_rescued",
        }],
    }
    extracted = extract_content(target, prep, block_roles=target["block_roles"])
    assembled = assemble_fields(target, extracted, source_edition="annotated")
    assert assembled["problems"] == []
    assert assembled["stem_markdown"] == "20. 如图，给4个格子涂色。"
    assert "The image contains" not in assembled["stem_markdown"]
    assert assembled["figure_refs"] == [{"figure_id": "fig_rescued", "source_part_id": "p_fig", "role": "stem"}]


# ------------------------------------------------ 跨字段原文边界与来源状态解析


def mixed_source(field="answer", state="source_absent"):
    opposite = "solution" if field == "answer" else "answer"
    blocks = [
        block("p1", "b1", "question_start", "1. 求值"),
        block("p2", "b2", opposite, "【答案】42【解析】因为原条件。", part_role=opposite),
    ]
    target = bundle("p1", "p2", roles=[("p2", opposite)], block_roles=[
        {k: row[k] for k in ("part_id", "block_id", "owner_type", "owner_key", "role")}
        for row in blocks
    ])
    for part in target["parts"]:
        part["block_ids"] = [b["block_id"] for b in blocks if b["part_id"] == part["part_id"]]
    target.update({f"{field}_state": state, f"{opposite}_state": "selected"})
    return target, assemble_fields(target, content(blocks), source_edition="annotated")


def validate(target, raw):
    return validate_visual_result(target, raw, source_order=1, source_edition="annotated", preserve_source_text=True)


@pytest.mark.parametrize("field", ["answer", "solution"])
def test_explicit_boundary_in_confirmed_opposite_field_resolves_coarse_absence(field):
    target, raw = mixed_source(field)
    before = deepcopy(target)
    result = validate(target, raw)
    assert result["answer"] == "42" and result["solution"] == "因为原条件。"
    assert result["problems"] == []
    assert result[f"{field}_state"] == "selected"
    assert target == before and target[f"{field}_state"] == "source_absent"
    candidate = SimpleNamespace(id=uuid.uuid4(), version=1, split_evidence={**result, "assembly": raw["assembly"]})
    comparison = build_source_comparison(candidate, uuid.uuid4(), target)
    assert comparison[f"{field}_state"] == "selected"
    assert target == before


@pytest.mark.parametrize("field", ["answer", "solution"])
def test_explicit_not_selected_state_remains_a_conflict(field):
    target, raw = mixed_source(field, state="not_selected")
    result = validate(target, raw)
    assert result[field].strip(), "原文仍保留可读，不能为消除冲突而删除"
    assert f"{field}_source_state_conflict" in result["problems"]
    assert result[f"{field}_state"] == "not_selected"


@pytest.mark.parametrize("damage", ["no_mappings", "no_atoms", "wrong_block", "wrong_part", "other_owner", "unknown_method"])
def test_absence_is_not_overridden_without_exact_confirmed_block_evidence(damage):
    target, raw = mixed_source()
    mappings = raw["assembly"]["field_sources"]
    answer = next(m for m in mappings if m["field"] == "answer")
    if damage == "no_mappings":
        raw["assembly"]["field_sources"] = []
    elif damage == "no_atoms":
        answer["source_atoms"] = []
    elif damage == "wrong_block":
        answer["block_id"] = "unconfirmed-block"
    elif damage == "wrong_part":
        answer["part_id"] = "p1"
        raw["source_refs"]["answer"] = ["p1"]
    elif damage == "other_owner":
        target["block_roles"][1]["owner_key"] = "other-question"
    else:
        raw["assembly"]["method"] = "unverified"
    result = validate(target, raw)
    assert result["answer"] == "42"
    assert "answer_source_state_conflict" in result["problems"]
    assert result["answer_state"] == "source_absent"
    candidate = SimpleNamespace(id=uuid.uuid4(), version=1, split_evidence={**result, "assembly": raw["assembly"]})
    assert build_source_comparison(candidate, uuid.uuid4(), target)["answer_state"] == "source_absent"


def test_model_result_without_program_evidence_keeps_original_absence_contract():
    target, raw = mixed_source()
    raw.pop("assembly")
    result = validate_visual_result(target, raw, source_order=1, source_edition="annotated")
    assert result["answer"] == ""
    assert result["answer_state"] == "source_absent"


# ------------------------------------------------------- 选项标签与配图邻接绑定


def assemble_graphics(label_rect, graphic_rects, *, second_anchor=None):
    blocks = [
        block("p1", "stem", "question_start", "题干"),
        block("p1", "label-a", "option", "A.",
              spans=[span(0, 2, atom="label-a:0", rect=label_rect)]),
    ]
    figures = []
    for index, rect in enumerate(graphic_rects):
        figure_id = f"figure-{index}"
        block_id = f"graphic-{index}"
        markdown = f"![{figure_id}](/api/v1/figures/{figure_id}.png)"
        blocks.append(block("p1", block_id, "figure", markdown,
                            spans=[span(0, len(markdown), atom=f"{block_id}:0",
                                        figure_id=figure_id, rect=rect)]))
        figures.append(asset(figure_id, "p1", block_ids=(block_id,), rect=rect))
    if second_anchor is not None:
        blocks.append(block("p1", "label-b", "option", "B.",
                            spans=[span(0, 2, atom="label-b:0", rect=second_anchor)]))
        blocks.append(block("p1", "remaining", "option", "C. 丙 D. 丁"))
    else:
        blocks.append(block("p1", "remaining", "option", "B. 乙 C. 丙 D. 丁"))
    return assemble_fields(bundle("p1", figures=figures), content(blocks))


@pytest.mark.parametrize("graphic_rect", [
    (10, 40, 20, 50),  # 评审复现：相隔很远且不在同栏。
    (0, 40, 10, 50),  # 同栏但远在下方。
    (10, 3, 20, 4),   # 同行但跨越数个标签高度，不能猜为右侧选项图。
])
def test_distant_graphic_remains_visible_without_an_option_binding(graphic_rect):
    result = assemble_graphics((0, 3, 1, 4), [graphic_rect])
    assert result["figure_refs"] == [{
        "figure_id": "figure-0", "source_part_id": "p1", "role": "stem",
    }]
    assert result["options"] == [
        {"label": "A", "text": ""}, {"label": "B", "text": "乙"},
        {"label": "C", "text": "丙"}, {"label": "D", "text": "丁"},
    ]
    assert "figure_binding_unresolved" in result["problems"]
    assert result["stem_markdown"] == "题干"


@pytest.mark.parametrize("graphic_rect", [
    (12, 25, 60, 60),  # 同栏紧接下方。
    (35, 8, 75, 35),  # 同行紧接右侧。
])
def test_unique_adjacent_graphic_preserves_pure_image_option(graphic_rect):
    result = assemble_graphics((10, 10, 30, 20), [graphic_rect])
    assert result["figure_refs"] == [{
        "figure_id": "figure-0", "source_part_id": "p1", "role": "stem", "option_label": "A",
    }]
    assert result["problems"] == []


def test_graphic_adjacent_to_two_labels_is_not_bound_by_reading_order():
    result = assemble_graphics((10, 10, 30, 20), [(35, 15, 65, 28)],
                               second_anchor=(10, 22, 30, 32))
    assert all("option_label" not in ref for ref in result["figure_refs"])
    assert len(result["figure_refs"]) == 1
    assert "figure_binding_unresolved" in result["problems"]


def test_two_graphics_adjacent_to_one_label_are_retained_as_unresolved():
    result = assemble_graphics((10, 10, 30, 20), [(12, 25, 40, 40), (14, 26, 55, 50)])
    assert {ref["figure_id"] for ref in result["figure_refs"]} == {"figure-0", "figure-1"}
    assert all("option_label" not in ref for ref in result["figure_refs"])
    assert "figure_binding_unresolved" in result["problems"]


# ------------------------------------------------------- 粗粒度混排块与人工锁角色


@pytest.mark.parametrize("role", ["question_start", "question_body"])
@pytest.mark.parametrize("separator", ["\n", " "])
def test_explicit_complete_options_split_inside_one_mixed_source_block(role, separator):
    prefix = r"问题中的 $A.B.C.D.$ 是数学原文，选择正确命题。"
    choices = [r"A. $x^{2}=1$", r"B. $x=1$", r"C. $x<y$", r"D. $x^{2}<y^{2}$"]
    text = prefix + separator + separator.join(choices)
    result = assemble_fields(bundle("p1"), content([block("p1", "b1", role, text)]))
    assert result["stem_markdown"] == prefix
    assert result["options"] == [
        {"label": label, "text": text[3:]} for label, text in zip("ABCD", choices)
    ]
    assert result["problems"] == []
    assert result["source_refs"]["stem_markdown"] == ["p1"]
    assert result["source_refs"]["options"] == ["p1"]
    # 同一原块仅按字符边界分字段，不复制或重新生成原文。
    sources = result["assembly"]["field_sources"]
    assert all(row["block_id"] == "b1" for row in sources)
    assert any(row["field"] == "options" and row["option_label"] == "D" for row in sources)


def test_mixed_abc_and_confirmed_cross_page_d_form_four_options():
    blocks = [
        block("p1", "b1", "question_start", "26. 命题的否定是？\nA. 甲\nB. 乙\nC. 丙"),
        block("p2", "b2", "option", "D. 丁", page_no=2, part_role="continuation"),
    ]
    result = assemble_fields(bundle("p1", "p2"), content(blocks))
    assert result["stem_markdown"] == "26. 命题的否定是？"
    assert result["options"] == [
        {"label": label, "text": text} for label, text in zip("ABCD", "甲乙丙丁")
    ]
    assert result["source_refs"]["options"] == ["p1", "p2"]
    assert result["problems"] == []


def test_uncertain_mixed_option_order_keeps_readable_original_and_problem():
    text = "问题\nA. 甲\nC. 丙"
    result = assemble_fields(bundle("p1"), content([block("p1", "b1", "question_start", text)]))
    assert result["stem_markdown"] == text
    assert result["options"] == []
    assert "option_labels_unresolved" in result["problems"]


def test_explicit_manual_role_is_not_reclassified_by_mixed_block_rules():
    text = "人工确认全部属于题干\nA. 甲 B. 乙 C. 丙 D. 丁"
    row = {**block("p1", "b1", "question_body", text), "role_locked": True}
    result = assemble_fields(bundle("p1"), content([row]))
    assert result["stem_markdown"] == text
    assert result["options"] == []
    assert result["problems"] == []


def test_math_and_table_option_like_letters_remain_in_the_stem():
    text = r"证明 $A. B. C. D.$ 与表格" + "<table><tr><td>A. B. C. D.</td></tr></table>"
    result = assemble_fields(bundle("p1"), content([block("p1", "b1", "question_start", text)]))
    assert result["stem_markdown"] == text
    assert result["options"] == []
    assert result["problems"] == []


def test_teacher_annotations_do_not_leak_into_answer_after_explicit_boundary():
    """教师备注独立成 notes_text：不进答案、也不混进解析正文。"""

    text = "【备注】量词说明。\n【答案】（1）假命题；（2）真命题。\n【标注】【知识点】命题的真假判断"
    result = assemble_fields(bundle("p1", "p2"), content([
        block("p1", "b1", "question_start", "13. 判断命题"),
        block("p2", "b2", "solution", text, part_role="solution"),
    ]))
    assert result["answer"] == "（1）假命题；（2）真命题。"
    assert result["solution"] == ""
    assert result["notes_text"] == "【备注】量词说明。\n\n【标注】【知识点】命题的真假判断"
    assert "【备注】量词说明。" not in result["solution"]
    assert result["assembly"]["notes_source_refs"] == ["p2"]
    assert "notes_text" not in result["source_refs"]
    assert result["problems"] == []


@pytest.mark.parametrize("kind,delimiter", [("inline_equation", "$"), ("interline_equation", "$$")])
def test_formula_text_is_preserved_when_mineru_also_returns_an_image_path(kind, delimiter):
    latex = r"- 1, - 2, - 3"
    layout = prepared([[[(10, 10, 40, 20), latex, kind]]])
    next(iter(layout["by_id"].values()))["content_spans"][0]["image_path"] = "redundant-ocr-formula.jpg"
    selected = role_bundle(layout)
    source = extract_content(selected, layout, block_roles=role_rows(layout))
    assert source["issues"] == []
    assert source["blocks"][0]["markdown"] == delimiter + latex + delimiter
    result = assemble_fields(selected, source)
    assert result["formulas"] == [latex]
    assert result["figure_refs"] == []
    assert result["problems"] == []


def test_manual_role_lock_is_sealed_and_strictly_validated():
    part = {"part_id": "p1", "role": "question", "block_ids": ["b1"]}
    question = {"question_key": "q1", "parts": [{"source": "blocks"}]}
    labels = {"b1": {"role": "question_body", "owner_type": "question", "owner_key": "q1"}}
    original = question_block_roles(question, [part], labels, {})
    locked = question_block_roles(question, [part], labels, {
        "block_overrides": [{"block_id": "b1", "role": "question_body"}],
    })
    assert "role_locked" not in original[0]
    assert locked[0]["role_locked"] is True
    assert original != locked  # 进入材料摘要，不能把人工明确分类视为相同输入。
    with pytest.raises(BusinessError):
        validate_block_roles([{**locked[0], "role_locked": "true"}], [part])


# ---------------------------------------------- 数字 PDF 漏检补齐与局部修补围栏


def _pdf_with_lines(lines: list[tuple[float, float, str]], *, width=400, height=500):
    with fitz.open() as document:
        page = document.new_page(width=width, height=height)
        for x, y, text in lines:
            page.insert_text((x, y), text)
        return document.tobytes(), (page.rect.width, page.rect.height)


def _mineru_layout(size, blocks):
    return {
        "_version_name": "3.4.4",
        "_backend": "hybrid",
        "pdf_info": [
            {
                "page_idx": 0,
                "page_size": [size[0], size[1]],
                "para_blocks": blocks,
                "discarded_blocks": [],
                "preproc_blocks": blocks,
            }
        ],
    }


def _mineru_text_block(bbox, text="covered header"):
    return {"type": "text", "bbox": bbox, "lines": [{"spans": [{"bbox": bbox, "content": text, "type": "text"}]}]}


def _supplements(result):
    return [b for b in label_leaves(result) if b["bbox_source"].startswith("pdf_text_supplement:")]


def test_two_columns_same_height_are_not_merged_across_gutter():
    """双栏同高的两行即使纵中心一致，也不得合并成同一补充行。"""
    pdf, size = _pdf_with_lines([(20, 150, "left column"), (220, 150, "right column")])
    result = adapt_mineru_layout(_mineru_layout(size, [_mineru_text_block([30, 40, 300, 80])]), pdf)

    assert result["ok"] is True
    supplements = _supplements(result)
    assert len(supplements) == 2
    texts = sorted(b["text"] for b in supplements)
    assert texts == ["left column", "right column"]
    assert all(("left column" in text) ^ ("right column" in text) for text in texts)


def test_two_column_rows_are_not_clustered_into_one_cross_column_block():
    """左右两栏并排的多行不得因纵向间距接近而聚成跨栏块。"""
    pdf, size = _pdf_with_lines(
        [
            (20, 150, "left one"),
            (20, 164, "left two"),
            (220, 150, "right one"),
            (220, 164, "right two"),
        ]
    )
    result = adapt_mineru_layout(_mineru_layout(size, [_mineru_text_block([30, 40, 300, 80])]), pdf)

    assert result["ok"] is True
    supplements = _supplements(result)
    assert len(supplements) == 4
    for row in supplements:
        text = row["text"]
        assert not ("left" in text and "right" in text), text


def test_whole_page_miss_is_supplemented_when_no_mineru_leaves():
    """整页没有 MinerU 叶子块时仍要用原生文字层补齐，而不是整页跳过。"""
    pdf, size = _pdf_with_lines([(40, 120, "whole page answer")])
    result = adapt_mineru_layout(_mineru_layout(size, []), pdf)

    assert result["ok"] is True
    supplements = _supplements(result)
    assert len(supplements) == 1
    assert "whole page answer" in supplements[0]["text"]
    assert result["pages"][0]["block_count"] == 1


def test_single_character_answers_are_kept_but_punctuation_is_filtered():
    """单字符选项字母/数字是有效答案，必须保留；孤立标点仍应过滤。"""
    pdf, size = _pdf_with_lines([(40, 120, "A"), (40, 220, "0"), (40, 320, ".")])
    result = adapt_mineru_layout(_mineru_layout(size, []), pdf)

    assert result["ok"] is True
    texts = [row["text"] for row in _supplements(result)]
    assert "A" in texts
    assert "0" in texts
    assert "." not in texts


def test_p1_layout_targeted_patch_rejects_excluded_conflict():
    """P1-2: 重复块涉及 excluded 时必须回退整卷纠错，不得在题目单侧误删真实题干。"""
    leaves = [
        {"id": f"b{i}", "page_no": 1, "kind": "text", "rect": [0, i * 10, 100, i * 10 + 9], "text": f"t{i}"}
        for i in range(1, 8)
    ]
    payload = {
        "schema_version": LABEL_SCHEMA_VERSION_V6,
        "questions": [
            {
                "blocks": {"question_start": ["b1"], "question_body": ["b2", "b3"]},
                "graphic_bindings": [],
                "text_bindings": [],
            }
        ],
        "shared_materials": [],
        "excluded": [{"block_id": "b3", "reason": "header"}],
    }
    diagnostic_with_excluded_path = {
        "issues": [
            {
                "code": "DUPLICATE_BLOCK_ID",
                "count": 1,
                "examples": [
                    {
                        "block_id": "b3",
                        "paths": ["$.questions[0].blocks.question_body", "$.excluded[0]"],
                    }
                ],
            }
        ]
    }
    assert layout_stage._build_targeted_patch_plan(payload, leaves, diagnostic_with_excluded_path) is None

    # 即使 diagnostic 只给了 block_ids 未给 paths，只要该块出现在 excluded 中也必须拒绝局部修补。
    diagnostic_block_ids_only = {
        "issues": [{"code": "DUPLICATE_BLOCK_ID", "count": 1, "block_ids": ["b3"]}],
    }
    assert layout_stage._build_targeted_patch_plan(payload, leaves, diagnostic_block_ids_only) is None


def test_p2_malformed_excluded_entry_falls_back_to_full_correction_without_type_error():
    """P2: excluded 结构畸形（如 block_ids=42）时返回 None 回退整卷纠错，不抛 TypeError。"""
    leaves = [
        {"id": f"b{i}", "page_no": 1, "kind": "text", "rect": [0, i * 10, 100, i * 10 + 9], "text": f"t{i}"}
        for i in range(1, 8)
    ]
    payload = {
        "schema_version": LABEL_SCHEMA_VERSION_V6,
        "questions": [
            {"blocks": {"question_start": ["b1"], "question_body": ["b2", "b3"]}, "graphic_bindings": [], "text_bindings": []}
        ],
        "shared_materials": [],
        "excluded": [{"block_ids": 42}],
    }
    diagnostic = {"issues": [{"code": "TEXT_BINDING_MISSING", "count": 1, "block_ids": ["b2"]}]}
    assert layout_stage._build_targeted_patch_plan(payload, leaves, diagnostic) is None
