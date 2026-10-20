"""解析中独立配图/表格的字段归属：只按封存来源、页与版面几何确证。

夹具按真实候选 q0012 的形态匿名化（只保留页码、块顺序与几何关系，不提交真实
原文/ID）：解析图位于独立 figure 裁片，版面夹在解析开头与后续解析之间；保存列表
却是 stem→figure→answer→solution，所以任何“看列表前后”的继承都不成立。

真实候选可用 MATHAGENT_SOLUTION_FIGURE_FIXTURE 指向离线重放夹具。
全部为纯函数验证：不连库、不启动服务、不调用模型、不做发布。
"""

import copy
import hashlib
import json
import os

import pytest

from app.services.imports.block_field_assembly import assemble_fields
from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION

HASH = "cd" * 32


def atom(name):
    return hashlib.sha256(name.encode()).hexdigest()


def make_span(locator, kind, rect, *, atom_name, figure_id=None, start=0, end=None):
    return {"source_atom": atom(atom_name), "source_locator": locator, "type": kind,
            "rect": [float(value) for value in rect], "start": start, "end": end,
            "figure_id": figure_id}


def make_block(block_id, part_id, role, markdown, part_role, *, page_no=1, kind="text",
               locator=None, rect=(0.0, 0.0, 10.0, 10.0), figure_id=None, owner="qx",
               role_locked=None):
    span = make_span(locator or "pdf_info[0].para_blocks[0].lines[0].spans[0]", kind, rect,
                     atom_name=f"{block_id}:0", figure_id=figure_id, end=len(markdown))
    row = {"part_id": part_id, "block_id": block_id, "role": role, "owner_type": "question",
           "owner_key": owner, "page_no": page_no, "part_role": part_role,
           "markdown": markdown, "spans": [span]}
    if role_locked is not None:
        row["role_locked"] = role_locked
    return row


def make_asset(figure_id, part_id, block_id, rect, *, page_no=1):
    return {"figure_id": figure_id, "source_part_id": part_id, "block_ids": [block_id],
            "rect": [float(value) for value in rect], "page_no": page_no,
            "path": f"/api/v1/figures/{figure_id}.png",
            "artifact_id": f"artifact-{figure_id}",
            "sha256": hashlib.sha256(figure_id.encode()).hexdigest()}


def part(part_id, role, rect, block_ids, *, page_no=1):
    return {"part_id": part_id, "role": role, "page_no": page_no,
            "rect": [float(value) for value in rect], "block_ids": list(block_ids)}


def sealed_roles(blocks):
    return [{"part_id": row["part_id"], "block_id": row["block_id"], "owner_type": "question",
             "owner_key": "qx", "role": row["role"]} for row in blocks]


def sample():
    """真实 q0012 形态：图在独立 figure 裁片，版面夹在两条解析之间。"""
    stem = "12. 设命题 $p$，则选择（）."
    image = "![f1](/api/v1/figures/f1.png)"
    solution1 = "【解析】由题意可得 $x=1$"
    solution2 = "$$x^{2}=1$$"
    notes = "【标注】【知识点】命题"
    blocks = [
        make_block("b-stem", "p-stem", "question_start", stem, "question",
                   locator="pdf_info[0].para_blocks[0].lines[0].spans[0]",
                   rect=(95.96, 140.2, 873.74, 189.83)),
        make_block("b-fig", "p-fig", "figure", image, "figure", kind="image", figure_id="f1",
                   locator="pdf_info[0].para_blocks[3].blocks[0].lines[0].spans[0]",
                   rect=(186.87, 287.84, 405.72, 352.36)),
        make_block("b-ans", "p-ans", "answer", "【答案】B", "answer",
                   locator="pdf_info[0].para_blocks[1].lines[0].spans[0]",
                   rect=(112.79, 223.33, 196.97, 240.69)),
        make_block("b-sol1", "p-sol1", "solution", solution1, "solution",
                   locator="pdf_info[0].para_blocks[2].lines[0].spans[0]",
                   rect=(112.79, 254.34, 420.88, 276.67)),
        make_block("b-sol2", "p-sol2", "solution", solution2, "solution",
                   kind="interline_equation",
                   locator="pdf_info[0].para_blocks[4].lines[0].spans[0]",
                   rect=(180.13, 352.36, 409.09, 400.74)),
        make_block("b-notes", "p-sol2", "solution", notes, "solution",
                   locator="pdf_info[0].para_blocks[5].lines[0].spans[0]",
                   rect=(112.79, 540.94, 388.89, 559.55)),
    ]
    bundle = {
        "question_key": "qx", "question_no": "12", "bundle_hash": HASH,
        "block_role_version": BLOCK_FIELDS_VERSION,
        "answer_state": "selected", "solution_state": "selected",
        "parts": [
            part("p-stem", "question", (87.96, 132.2, 893.74, 213.83), ["b-stem"]),
            part("p-fig", "figure", (178.87, 279.84, 425.72, 376.36), ["b-fig"]),
            part("p-ans", "answer", (104.79, 215.33, 216.97, 264.69), ["b-ans"]),
            part("p-sol1", "solution", (104.79, 246.34, 440.88, 300.67), ["b-sol1"]),
            part("p-sol2", "solution", (104.79, 344.36, 429.09, 574.92), ["b-sol2", "b-notes"]),
        ],
        "figure_assets": [make_asset("f1", "p-fig", "b-fig", (186.87, 287.84, 405.72, 352.36))],
        "block_roles": sealed_roles(blocks),
        "shared_material_refs": [], "problems": [],
    }
    content = {
        "version": BLOCK_FIELDS_VERSION, "bundle_hash": HASH, "parts": [], "blocks": blocks,
        "source_atoms": [], "issues": [],
        "figure_sources": [{"part_id": "p-fig", "block_id": "b-fig", "figure_id": "f1",
                            "source_atom": atom("b-fig:0")}],
    }
    return bundle, content


def assemble(bundle, content, edition=None):
    return assemble_fields(bundle, content, source_edition=edition)


def block_of(content, block_id):
    return next(row for row in content["blocks"] if row["block_id"] == block_id)


def part_of(bundle, part_id):
    return next(row for row in bundle["parts"] if row["part_id"] == part_id)


def role_of(bundle, block_id):
    return next(row for row in bundle["block_roles"] if row["block_id"] == block_id)


def asset_of(bundle, figure_id):
    return next(row for row in bundle["figure_assets"] if row["figure_id"] == figure_id)


def ref(out, figure_id):
    return next(row for row in out["figure_refs"] if row["figure_id"] == figure_id)


def figure_roles(out):
    return {row["figure_id"]: row["role"] for row in out["figure_refs"]}


def solution_rows(out):
    return [row for row in out["assembly"]["field_sources"]
            if row["field"] == "solution" and row.get("option_label") is None]


def set_ordinal(content, block_id, ordinal, *, line=0):
    block_of(content, block_id)["spans"][0]["source_locator"] = (
        f"pdf_info[0].para_blocks[{ordinal}].lines[{line}].spans[0]")


def assert_not_upgraded(out):
    """证据不足时保持原归属：不把独立图升级成解析配图，也不改来源投影。"""
    assert figure_roles(out).get("f1") != "solution"
    assert "p-fig" not in out["source_refs"]["solution"]
    assert not [row for row in solution_rows(out) if row["block_id"] == "b-fig"]


# ---------------------------------------------------------------------------
# 支持路径：版面确证的解析图/表
# ---------------------------------------------------------------------------


def test_solution_figure_moves_out_of_stem_with_consistent_source_projections():
    bundle, content = sample()
    out = assemble(bundle, content)
    # 图在独立 part，且在 content.blocks 里排在 answer/solution 之前：仍按页源确证。
    assert [row["block_id"] for row in content["blocks"]][:2] == ["b-stem", "b-fig"]
    assert [(row["figure_id"], row["source_part_id"], row["role"])
            for row in out["figure_refs"]] == [("f1", "p-fig", "solution")]
    assert out["stem_markdown"] == "12. 设命题 $p$，则选择（）."
    assert set(out["source_refs"]["solution"]) == {"p-sol1", "p-sol2", "p-fig"}
    assert "p-fig" not in out["source_refs"]["stem_markdown"]
    assert out["answer"] == "B"
    assert out["solution"] == "由题意可得 $x=1$\n$$x^{2}=1$$"
    moved = [row for row in out["assembly"]["field_sources"] if row["block_id"] == "b-fig"]
    assert len(moved) == 1
    assert moved[0]["field"] == "solution" and moved[0]["part_id"] == "p-fig"
    assert moved[0]["source_atoms"] == [atom("b-fig:0")]
    assert "b-fig" not in {row["block_id"] for row in out["assembly"]["field_sources"]
                           if row["field"] == "stem_markdown"}
    assert out["problems"] == []
    assert out["assembly"]["version"] == BLOCK_FIELDS_VERSION


@pytest.mark.parametrize("variant", ["blocks_figure_last", "blocks_figure_first",
                                     "parts_and_roles_reversed", "all_reversed"])
def test_solution_figure_reassignment_does_not_depend_on_list_order(variant):
    bundle, content = sample()
    figure = block_of(content, "b-fig")
    content["blocks"].remove(figure)
    if variant in {"blocks_figure_first", "all_reversed"}:
        content["blocks"].insert(0, figure)
    else:
        content["blocks"].append(figure)
    if variant in {"parts_and_roles_reversed", "all_reversed"}:
        bundle["parts"].reverse()
        bundle["block_roles"].reverse()
    if variant == "all_reversed":
        bundle["figure_assets"].reverse()
    out = assemble(bundle, content)
    assert ref(out, "f1")["role"] == "solution"
    assert "p-fig" in out["source_refs"]["solution"]
    assert [row["field"] for row in out["assembly"]["field_sources"]
            if row["block_id"] == "b-fig"] == ["solution"]
    assert out["stem_markdown"] == "12. 设命题 $p$，则选择（）."
    assert out["solution"] == "由题意可得 $x=1$\n$$x^{2}=1$$"


def test_true_stem_figure_keeps_stem_role():
    bundle, content = sample()
    set_ordinal(content, "b-stem", 0)
    set_ordinal(content, "b-fig", 1)
    set_ordinal(content, "b-ans", 2)
    set_ordinal(content, "b-sol1", 3)
    set_ordinal(content, "b-sol2", 4)
    set_ordinal(content, "b-notes", 5)
    for block_id in ("b-ans", "b-sol1"):
        block_of(content, block_id)["role"] = "question_body"
        block_of(content, block_id)["part_role"] = "question"
        role_of(bundle, block_id)["role"] = "question_body"
    part_of(bundle, "p-ans")["role"] = "question"
    part_of(bundle, "p-sol1")["role"] = "question"
    out = assemble(bundle, content)
    assert figure_roles(out) == {"f1": "stem"}
    assert "p-fig" in out["source_refs"]["stem_markdown"]
    assert "p-fig" not in out["source_refs"]["solution"]


def test_explicit_solution_part_decides_without_geometric_evidence():
    bundle, content = sample()
    part_of(bundle, "p-fig")["role"] = "solution"
    block_of(content, "b-fig")["part_role"] = "solution"
    far = (600.0, 600.0, 700.0, 650.0)
    block_of(content, "b-fig")["spans"][0]["rect"] = list(far)
    asset_of(bundle, "f1")["rect"] = list(far)
    part_of(bundle, "p-fig")["rect"] = [590.0, 590.0, 710.0, 660.0]
    out = assemble(bundle, content)
    assert figure_roles(out) == {"f1": "solution"}
    assert "p-fig" in out["source_refs"]["solution"]


def test_manual_role_lock_is_not_reclassified():
    bundle, content = sample()
    block_of(content, "b-fig")["role_locked"] = True
    role_of(bundle, "b-fig")["role_locked"] = True
    out = assemble(bundle, content)
    assert figure_roles(out) == {"f1": "stem"}
    assert "p-fig" in out["source_refs"]["stem_markdown"]
    assert "p-fig" not in out["source_refs"]["solution"]
    assert not [row for row in solution_rows(out) if row["block_id"] == "b-fig"]


def test_cross_part_pure_image_option_binding_is_preserved_beside_solution_figures():
    """既有跨片纯图选项保持，新增解析图同时确证：旧通道不被新推断改判。"""
    from tests.test_block_role_cross_part_image_options import (
        EXPECTED, add_figure, bound, sample as cross_sample,
    )

    bundle, content = cross_sample()
    ordinals = {"b-stem": 0, "b-a": 1, "f-a": 2, "b-b": 3, "f-b": 4, "f-d": 5,
                "b-c": 6, "f-c": 7, "b-d": 8, "b-ans": 9, "b-sol": 10, "b-notes": 13}
    for block_id, ordinal in ordinals.items():
        block_of(content, block_id)["spans"][0]["source_locator"] = (
            f"pdf_info[0].para_blocks[{ordinal}].lines[0].spans[0]")
    closing = make_block("b-sol2", "src-sol", "solution", "故选 A。", "solution", owner="q0001",
                         locator="pdf_info[0].para_blocks[12].lines[0].spans[0]",
                         rect=(112.79, 700.0, 400.0, 712.0))
    solution_part = part_of(bundle, "src-sol")
    solution_part["block_ids"].append("b-sol2")
    solution_part["rect"] = [104.79, 527.98, 619.33, 760.0]
    bundle["block_roles"].append({"part_id": "src-sol", "block_id": "b-sol2",
                                  "owner_type": "question", "owner_key": "q0001",
                                  "role": "solution"})
    bundle["parts"].append(part("src-fsol", "figure", (150.0, 640.0, 430.0, 700.0), []))
    add_figure(bundle, content, block_id="f-sol", figure_id="fig-sol", part_id="src-fsol",
               part_role="figure", rect=(200.0, 648.0, 380.0, 690.0), after="b-sol")
    block_of(content, "f-sol")["spans"][0]["source_locator"] = (
        "pdf_info[0].para_blocks[11].blocks[0].lines[0].spans[0]")
    position = next(index for index, row in enumerate(content["blocks"]) if row["block_id"] == "f-sol")
    content["blocks"].insert(position + 1, closing)

    out = assemble(bundle, content)
    # 原有纯图选项的四条跨片唯一绑定全部保持。
    assert bound(out) == EXPECTED
    assert out["options"] == [{"label": label, "text": ""} for label in "ABCD"]
    # 新确证的解析图落在自己的 figure 裁片，选项来源不变。
    assert figure_roles(out)["fig-sol"] == "solution"
    assert "src-fsol" not in out["source_refs"]["options"]
    assert "src-fsol" in out["source_refs"]["solution"]
    assert out["problems"] == []


# ---------------------------------------------------------------------------
# 反例：跨题/跨页/跨栏/缺来源/证据冲突一律不猜
# ---------------------------------------------------------------------------


def test_cross_question_ownership_is_not_guessed():
    bundle, content = sample()
    block_of(content, "b-fig")["owner_key"] = "q-other"
    role_of(bundle, "b-fig")["owner_key"] = "q-other"
    out = assemble(bundle, content)
    assert_not_upgraded(out)


def test_cross_page_figure_is_not_guessed():
    bundle, content = sample()
    block_of(content, "b-fig")["page_no"] = 2
    block_of(content, "b-fig")["spans"][0]["source_locator"] = (
        "pdf_info[1].para_blocks[3].blocks[0].lines[0].spans[0]")
    part_of(bundle, "p-fig")["page_no"] = 2
    asset_of(bundle, "f1")["page_no"] = 2
    out = assemble(bundle, content)
    assert_not_upgraded(out)


def test_cross_column_figure_outside_anchor_span_is_not_guessed():
    bundle, content = sample()
    block_of(content, "b-sol1")["spans"][0]["rect"] = [104.79, 254.34, 200.0, 276.67]
    block_of(content, "b-sol2")["spans"][0]["rect"] = [104.79, 352.36, 200.0, 400.74]
    out = assemble(bundle, content)
    assert_not_upgraded(out)


def test_figure_without_verifiable_source_locator_is_not_guessed():
    bundle, content = sample()
    block_of(content, "b-fig")["spans"][0]["source_locator"] = "pdf_info[0].para_blocks[3]"
    out = assemble(bundle, content)
    assert_not_upgraded(out)


def test_ambiguous_neighbour_block_is_not_guessed():
    bundle, content = sample()
    extra = make_block("b-sol1b", "p-sol1", "solution", "另一种解法。", "solution",
                       locator="pdf_info[0].para_blocks[2].lines[1].spans[0]",
                       rect=(112.79, 258.0, 400.0, 270.0))
    content["blocks"].append(extra)
    part_of(bundle, "p-sol1")["block_ids"].append("b-sol1b")
    bundle["block_roles"].append({"part_id": "p-sol1", "block_id": "b-sol1b",
                                  "owner_type": "question", "owner_key": "qx",
                                  "role": "solution"})
    out = assemble(bundle, content)
    assert_not_upgraded(out)


@pytest.mark.parametrize("missing", ["before", "after"])
def test_figure_without_both_solution_anchors_is_not_guessed(missing):
    bundle, content = sample()
    if missing == "before":
        set_ordinal(content, "b-fig", 0)
        set_ordinal(content, "b-sol1", 1)
        set_ordinal(content, "b-stem", 2)
        set_ordinal(content, "b-ans", 3)
        set_ordinal(content, "b-sol2", 4)
        set_ordinal(content, "b-notes", 5)
    else:
        set_ordinal(content, "b-stem", 0)
        set_ordinal(content, "b-ans", 1)
        set_ordinal(content, "b-sol1", 2)
        set_ordinal(content, "b-notes", 3)
        set_ordinal(content, "b-sol2", 4)
        set_ordinal(content, "b-fig", 5)
    out = assemble(bundle, content)
    assert_not_upgraded(out)


def test_content_issue_closes_the_reassignment():
    bundle, content = sample()
    content["issues"].append({"code": "REUSE_OWNER_CONFLICT", "message": "来源归属冲突",
                              "part_id": "p-fig", "block_id": "b-fig", "recrop": True})
    out = assemble(bundle, content)
    assert figure_roles(out).get("f1") != "solution"
    assert "p-fig" not in out["source_refs"]["solution"]
    assert "source_crop_incomplete" in out["problems"]


def test_unconfirmed_figure_keeps_stem_projections_consistent():
    bundle, content = sample()
    block_of(content, "b-sol1")["spans"][0]["rect"] = [104.79, 254.34, 200.0, 276.67]
    block_of(content, "b-sol2")["spans"][0]["rect"] = [104.79, 352.36, 200.0, 400.74]
    out = assemble(bundle, content)
    assert ref(out, "f1")["role"] == "stem"
    assert out["source_refs"]["stem_markdown"] == ["p-stem", "p-fig"]
    assert out["source_refs"]["solution"] == ["p-sol1", "p-sol2"]
    assert [row["field"] for row in out["assembly"]["field_sources"]
            if row["block_id"] == "b-fig"] == ["stem_markdown"]
    assert out["answer"] == "B"
    assert out["notes_text"] == "【标注】【知识点】命题"
    assert out["assembly"]["notes_source_refs"] == ["p-sol2"]


# ---------------------------------------------------------------------------
# 版本进出、表格与备注原行为
# ---------------------------------------------------------------------------


def test_student_edition_hides_the_confirmed_solution_figure():
    bundle, content = sample()
    teacher = assemble(bundle, content)
    assert figure_roles(teacher) == {"f1": "solution"}
    student = assemble(bundle, content, edition="student")
    assert student["figure_refs"] == []
    assert student["answer"] == student["solution"] == student["notes_text"] == ""
    assert student["stem_markdown"] == teacher["stem_markdown"]
    assert "b-fig" not in {row["block_id"] for row in student["assembly"]["field_sources"]}
    assert "p-fig" not in student["source_refs"]["solution"]


@pytest.mark.parametrize("edition,visible", [("annotated", True), ("student", False)])
def test_confirmed_solution_table_and_its_asset_follow_the_edition(edition, visible):
    bundle, content = sample()
    table = "<table><tr><td>1</td><td>2</td></tr></table>"
    block = make_block("b-table", "p-table", "table", table, "table", kind="table",
                       locator="pdf_info[0].para_blocks[3].blocks[0].lines[0].spans[0]",
                       rect=(186.87, 287.84, 405.72, 352.36))
    block["spans"][0]["start"] = 0
    block["spans"][0]["end"] = len(table)
    bundle["parts"] = [row for row in bundle["parts"] if row["part_id"] != "p-fig"]
    bundle["parts"].append(part("p-table", "table", (178.87, 279.84, 425.72, 376.36), ["b-table"]))
    bundle["block_roles"] = [row for row in bundle["block_roles"] if row["block_id"] != "b-fig"]
    bundle["block_roles"].append({"part_id": "p-table", "block_id": "b-table",
                                  "owner_type": "question", "owner_key": "qx", "role": "table"})
    content["blocks"] = [row for row in content["blocks"] if row["block_id"] != "b-fig"] + [block]
    bundle["figure_assets"] = [make_asset("f-table", "p-table", "b-table",
                                          (186.87, 287.84, 405.72, 352.36))]
    content["figure_sources"] = [{"part_id": "p-table", "block_id": "b-table",
                                  "figure_id": "f-table", "source_atom": atom("b-table:0")}]
    out = assemble(bundle, content, edition=edition)
    loaded = [row["field"] for row in out["assembly"]["field_sources"] if row["block_id"] == "b-table"]
    if visible:
        assert loaded == ["solution"]
        assert "p-table" in out["source_refs"]["solution"]
        assert [(row["figure_id"], row["role"]) for row in out["figure_refs"]] == [("f-table", "solution")]
        assert table in out["solution"]
    else:
        # 学生版隐藏解析：表原文与它的资产都不出现，也不留半条来源。
        assert out["figure_refs"] == []
        assert out["solution"] == ""
        assert "p-table" not in out["source_refs"]["solution"]
        assert loaded == []


def test_notes_headings_keep_their_original_behavior_next_to_a_solution_figure():
    bundle, content = sample()
    out = assemble(bundle, content)
    assert out["notes_text"] == "【标注】【知识点】命题"
    assert out["assembly"]["notes_source_refs"] == ["p-sol2"]
    assert "notes_text" not in out["source_refs"]
    assert "b-fig" not in out["assembly"]["notes_source_refs"]
    assert "【标注】" not in out["solution"]


# ---------------------------------------------------------------------------
# 真实只读候选离线重放（夹具不提交，仅 scratch 指向）
# ---------------------------------------------------------------------------

FIXTURE = os.environ.get("MATHAGENT_SOLUTION_FIGURE_FIXTURE")


def real_fixture():
    if not FIXTURE or not os.path.exists(FIXTURE):
        pytest.skip("需要 MATHAGENT_SOLUTION_FIGURE_FIXTURE 指向真实候选离线夹具")
    with open(FIXTURE, encoding="utf-8") as handle:
        return json.load(handle)


def test_real_q0012_solution_figure_replays_and_hides_for_student():
    data = real_fixture()
    bundle, content = copy.deepcopy(data["bundle"]), copy.deepcopy(data["content"])
    source_part = content["figure_sources"][0]["part_id"]
    figure_block = content["figure_sources"][0]["block_id"]
    teacher = assemble(bundle, content, edition=data["source_edition"])
    roles = {row["figure_id"]: row["role"] for row in teacher["figure_refs"]}
    assert set(roles.values()) == {"solution"}
    assert len(roles) == 1
    figure_id = next(iter(roles))
    assert "![" not in teacher["stem_markdown"]
    assert "由" in teacher["solution"] and "故选" in teacher["solution"]
    # 图块的字段与来源必须一致地落到解析，且在解析来源里以图所在裁片为准。
    figure_rows = [row for row in teacher["assembly"]["field_sources"]
                   if row["block_id"] == figure_block]
    assert [(row["field"], row["part_id"]) for row in figure_rows] == [("solution", source_part)]
    assert teacher["figure_refs"][0]["source_part_id"] == source_part
    assert source_part in teacher["source_refs"]["solution"]
    assert source_part not in teacher["source_refs"]["stem_markdown"]
    assert teacher["problems"] == []
    # 保存列表/parts/资产顺序扰动后结果不变。
    bundle["parts"].reverse()
    bundle["block_roles"].reverse()
    bundle["figure_assets"].reverse()
    shuffled = assemble(bundle, content, edition=data["source_edition"])
    assert {row["figure_id"]: row["role"] for row in shuffled["figure_refs"]} == roles
    assert shuffled["solution"] == teacher["solution"]
    student = assemble(copy.deepcopy(data["bundle"]), copy.deepcopy(data["content"]), edition="student")
    assert student["figure_refs"] == []
    assert student["answer"] == student["solution"] == ""
    assert figure_id not in json.dumps(student["options"], ensure_ascii=False)
