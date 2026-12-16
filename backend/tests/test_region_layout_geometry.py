"""content-envelope-v3：共享材料、分栏、跨页和留白避让（v4 分组标签输入）。"""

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


def leaf(block_id, rect, text="1.", kind="text", page=1, column=0, order=0):
    """构造单个文本或图形块，含页码、坐标、分栏与阅读顺序。"""
    return {
        "id": block_id, "page_no": page, "rect": rect, "text": text, "kind": kind,
        "image": kind != "text", "column": column, "zone": 0, "reading_order": order, "label_input": True,
    }


def payload(questions, blocks, shared=None):
    """把逐块归属聚成 v4 分组输入：题目/材料各带角色到块编号的分组映射。

    排除与未解决条目按 v4 的逐块清单表达；本文件的用例全部按 v4 线协议提交。
    """

    groups: dict[tuple, dict[str, list[str]]] = {}
    excluded: list[dict] = []
    unresolved: list[dict] = []
    for row in blocks:
        if row["owner_type"] in {"question", "shared_material"}:
            kind = "question" if row["owner_type"] == "question" else "material"
            groups.setdefault((kind, row["owner_key"]), {}).setdefault(row["role"], []).append(row["block_id"])
            continue
        entry = {"block_id": row["block_id"], "role": row["role"]}
        if row.get("reason"):
            entry["reason"] = row["reason"]
        (excluded if row["owner_type"] == "excluded" else unresolved).append(entry)
    return {
        "schema_version": "question-block-labels-v4",
        "questions": [
            {**question, "blocks": groups.get(("question", question["question_key"]), {})}
            for question in questions
        ],
        "shared_materials": [
            {**item, "blocks": groups.get(("material", item["material_key"]), {})}
            for item in (shared or [])
        ],
        "excluded": excluded,
        "unresolved": unresolved,
    }


def question(key, number="1", section="s1", shared_keys=None):
    """构造题目条目，可指定题号、小节与引用的共享材料键。"""
    row = {"question_key": key, "question_no": number, "section_key": section}
    if shared_keys:
        row["shared_material_keys"] = shared_keys
    return row


def block(block_id, owner, key, role, reason=None):
    """构造块归属条目，可附带归属原因。"""
    row = {"block_id": block_id, "owner_type": owner, "owner_key": key, "role": role}
    if reason:
        row["reason"] = reason
    return row


def test_figure_below_text_is_kept_when_the_next_question_is_close():
    """验证下一题紧邻时题内图形仍保留在本题裁剪框内，并记录留白收缩原因。"""
    blocks = [
        leaf("a", [120, 180, 860, 225], "1. Stem", order=1),
        leaf("b", [120, 232, 680, 320], "options", order=2),
        leaf("g", [700, 240, 860, 410], "", kind="figure", order=3),
        leaf("c", [120, 440, 860, 485], "2. Next", order=4),
    ]
    labels = payload(
        [question("q0001"), question("q0002", "2")],
        [
            block("a", "question", "q0001", "question_start"),
            block("b", "question", "q0001", "option"),
            block("g", "question", "q0001", "figure"),
            block("c", "question", "q0002", "question_start"),
        ],
    )
    manifest, extras = manifest_from_block_labels(labels, blocks)
    part = manifest["questions"][0]["parts"][0]
    assert part["rect"] == [112, 172, 880, 423]
    assert contains(part["rect"], blocks[2]["rect"])
    evidence = {item["part_id"]: item for item in extras["part_evidence"]}
    assert evidence[part["part_id"]]["content_rect"][3] == 410
    assert evidence[part["part_id"]]["shrink_reason"] == "band_gap"
    parsed = parse_region_manifest(manifest, page_count=1)
    assert parsed["questions"][0]["valid"] is True


def test_columns_do_not_trim_each_other_and_continuation_is_separate():
    """验证左右分栏互不裁剪，跨栏延续的内容单独成为片段。"""
    blocks = [
        leaf("a", [60, 700, 420, 820], "1. Left", order=1),
        leaf("b", [550, 80, 950, 180], "continued", order=2),
        leaf("c", [550, 300, 950, 360], "2. Right", order=3),
    ]
    labels = payload(
        [question("q0001"), question("q0002", "2")],
        [
            block("a", "question", "q0001", "question_start"),
            block("b", "question", "q0001", "question_body"),
            block("c", "question", "q0002", "question_start"),
        ],
    )
    manifest, _extras = manifest_from_block_labels(labels, blocks)
    first = manifest["questions"][0]
    assert [part["role"] for part in first["parts"]] == ["question", "continuation"]
    assert first["parts"][0]["rect"][3] > 820
    assert first["parts"][1]["rect"][0] > 500


def test_answer_and_distant_figure_do_not_swallow_the_next_question():
    """验证答案与相距较远的图形不会吞并下一题，且图形排在答案之前。"""
    blocks = [
        leaf("a", [60, 100, 800, 160], "1.", order=1),
        leaf("b", [60, 200, 800, 260], "2.", order=2),
        leaf("g", [700, 400, 900, 520], "", kind="figure", order=3),
        leaf("answer", [60, 700, 800, 760], "answer", order=4),
    ]
    labels = payload(
        [question("q0001"), question("q0002", "2")],
        [
            block("a", "question", "q0001", "question_start"),
            block("b", "question", "q0002", "question_start"),
            block("g", "question", "q0001", "figure"),
            block("answer", "question", "q0001", "answer"),
        ],
    )
    manifest, _extras = manifest_from_block_labels(labels, blocks)
    roles = [part["role"] for part in manifest["questions"][0]["parts"]]
    assert roles == ["question", "figure", "answer"]
    assert manifest["questions"][0]["answer_status"] == "linked"
    figure = manifest["questions"][0]["parts"][1]["rect"]
    assert figure[1] > manifest["questions"][1]["parts"][0]["rect"][3]


def test_shared_material_copy_uses_the_shrunk_rect():
    """验证共享材料在每题中的副本统一使用收缩后的矩形，并标明来源。"""
    blocks = [
        leaf("m", [60, 100, 800, 140], "shared", order=1),
        leaf("a", [60, 160, 800, 220], "1.", order=2),
        leaf("b", [60, 360, 800, 420], "2.", order=3),
    ]
    labels = payload(
        [question("q0001", shared_keys=["m0001"]), question("q0002", "2", shared_keys=["m0001"])],
        [
            block("m", "shared_material", "m0001", "material"),
            block("a", "question", "q0001", "question_start"),
            block("b", "question", "q0002", "question_start"),
        ],
        shared=[{"material_key": "m0001"}],
    )
    manifest, extras = manifest_from_block_labels(labels, blocks)
    copies = [part for question in manifest["questions"] for part in question["parts"] if part["role"] == "material"]
    canonical = manifest["shared_materials"][0]["parts"][0]["rect"]
    assert copies[0]["rect"] == copies[1]["rect"] == canonical
    assert canonical[3] < 164
    assert all(item["rect"] == canonical for item in extras["part_evidence"] if item["role"] == "material")
    assert {part["source"] for part in copies} == {"shared_material"}
    assert manifest["shared_materials"][0]["parts"][0]["source"] == "shared_material"
    assert {part["source"] for part in manifest["questions"][0]["parts"] if part["role"] != "material"} == {"blocks"}


def test_cross_page_parts_stay_ordered_and_do_not_cover_the_middle_question():
    """验证跨页片段保持先后顺序，且不覆盖中间题目的区域。"""
    blocks = [
        leaf("a", [60, 700, 800, 820], "1.", page=1, order=1),
        leaf("mid", [60, 200, 800, 280], "2.", page=1, order=2),
        leaf("tail", [60, 80, 800, 160], "continued", page=2, order=3),
    ]
    labels = payload(
        [question("q0001"), question("q0002", "2")],
        [
            block("a", "question", "q0001", "question_start"),
            block("mid", "question", "q0002", "question_start"),
            block("tail", "question", "q0001", "question_body"),
        ],
    )
    manifest, _extras = manifest_from_block_labels(labels, blocks)
    parts = manifest["questions"][0]["parts"]
    assert [part["page_no"] for part in parts] == [1, 2]
    assert parts[0]["rect"][1] > 280
    assert manifest["questions"][0]["parts"][1]["role"] == "continuation"


def test_last_page_answer_table_does_not_swallow_the_next_question():
    """验证卷末连排答案按归属各自成段，无法归属的答案行留下待审核提示并阻断确认。"""
    blocks = [
        leaf("a", [60, 100, 800, 160], "1. 第一题", order=1),
        leaf("b", [60, 300, 800, 360], "2. 第二题", order=2),
        leaf("head", [60, 100, 800, 130], "参考答案", page=2, order=3),
        leaf("ans1", [60, 140, 800, 170], "1. A", page=2, order=4),
        leaf("ans2", [60, 180, 800, 210], "2. B", page=2, order=5),
        leaf("dup1", [60, 220, 800, 250], "1. C", page=2, order=6),
        leaf("dup2", [60, 260, 800, 290], "2. D", page=2, order=7),
    ]
    labels = payload(
        [question("q0001"), question("q0002", "2")],
        [
            block("a", "question", "q0001", "question_start"),
            block("b", "question", "q0002", "question_start"),
            block("head", "excluded", None, "structure", reason="答案区标题"),
            block("ans1", "question", "q0001", "answer"),
            block("ans2", "question", "q0002", "answer"),
            block("dup1", "unresolved", None, "unknown"),
            block("dup2", "unresolved", None, "unknown"),
        ],
    )
    manifest, extras = manifest_from_block_labels(labels, blocks)
    rects = {item["id"]: item["rect"] for item in blocks}
    first, second = manifest["questions"]
    # 卷末答案连排且与正文重号：答案行按归属各自成片段，不并进最后一题。
    assert [(part["page_no"], part["role"], part["block_ids"]) for part in first["parts"]] == [
        (1, "question", ["a"]), (2, "answer", ["ans1"]),
    ]
    assert [(part["page_no"], part["role"], part["block_ids"]) for part in second["parts"]] == [
        (1, "question", ["b"]), (2, "answer", ["ans2"]),
    ]
    assert not contains(first["parts"][1]["rect"], rects["ans2"])
    assert all(not contains(part["rect"], rects[key]) for part in second["parts"] for key in ("ans1", "dup1", "dup2"))
    # 拆不清的答案行既不归属也不进裁剪，而是留下可审核的显式提示。
    evidence = {item["block_id"]: item for item in extras["stats"]["block_evidence"]}
    assert evidence["dup1"]["question_key"] is None and evidence["dup1"]["question_keys"] == []
    assert evidence["dup1"]["disposition"] == evidence["dup2"]["disposition"] == "unassigned"
    assert extras["stats"]["unassigned_blocks"] == 2
    parsed = parse_region_manifest(manifest, page_count=2)
    assert parsed["valid"] is True
    assert [
        (issue["code"], issue["severity"], issue["block_id"], issue["question_keys"])
        for issue in content_diagnostics(parsed, extras["stats"]["block_evidence"], manual=True)
    ] == [
        ("content_cut", "error", "dup1", ["q0002"]),
        ("unassigned_content", "warning", "dup2", []),
    ]
    # 硬错误进确认门禁：被切到的最后一题在人工处置前无效。
    assert "content_cut" in parsed["questions"][1]["errors"]
    assert parsed["questions"][1]["valid"] is False
    assert parsed["valid"] is False
    assert parsed["errors"] == [{"question_key": "q0002", "code": "content_cut"}]



def test_figure_below_another_question_start_does_not_interleave_text():
    """验证图形落在另一题起始之后时不会被误判为题目交错。"""
    blocks = [
        leaf("a", [60, 100, 800, 140], "1.", order=1),
        leaf("b", [60, 200, 800, 240], "2.", order=2),
        leaf("g", [600, 300, 900, 420], "", kind="figure", order=3),
    ]
    labels = payload(
        [question("q0001"), question("q0002", "2")],
        [
            block("a", "question", "q0001", "question_start"),
            block("b", "question", "q0002", "question_start"),
            block("g", "question", "q0001", "figure"),
        ],
    )

    _manifest, extras = manifest_from_block_labels(labels, blocks)

    assert not any(item["code"] == "question_interleaved" for item in extras["diagnostics"])


def test_question_text_after_another_question_start_is_interleaved():
    """验证题目正文出现在另一题起始之后时被标记为交错并指出所属题。"""
    blocks = [
        leaf("a", [60, 100, 800, 140], "1.", order=1),
        leaf("b", [60, 200, 800, 240], "2.", order=2),
        leaf("c", [60, 300, 800, 340], "continued", order=3),
    ]
    labels = payload(
        [question("q0001"), question("q0002", "2")],
        [
            block("a", "question", "q0001", "question_start"),
            block("b", "question", "q0002", "question_start"),
            block("c", "question", "q0001", "question_body"),
        ],
    )

    _manifest, extras = manifest_from_block_labels(labels, blocks)

    flagged = [item for item in extras["diagnostics"] if item["code"] == "question_interleaved"]
    assert [item["question_keys"] for item in flagged] == [["q0001"]]


def _leaf(block_id, rect, text="", kind="text"):
    return {
        "id": block_id, "block_id": block_id, "page_no": 1, "rect": rect, "text": text, "kind": kind,
        "image": kind != "text", "column": 0, "zone": 0, "reading_order": 0, "label_input": True,
    }


def _one_question(blocks, roles):
    """单题 v4 分组输入：按角色分组显式列出全部块编号。"""
    from app.services.imports.layout_labels import manifest_from_block_labels

    groups: dict[str, list[str]] = {}
    for block, role in zip(blocks, roles):
        groups.setdefault(role, []).append(block["id"])
    payload = {
        "schema_version": "question-block-labels-v4",
        "questions": [{"question_key": "q0001", "question_no": "1", "section_key": "s1", "blocks": groups}],
        "shared_materials": [],
        "excluded": [],
        "unresolved": [],
    }
    return manifest_from_block_labels(payload, blocks)


def test_options_on_one_row_form_a_single_part():
    """验证同一行的多个选项合并为单个片段。"""
    blocks = [_leaf("s", [60, 100, 900, 130], "1. 题干")] + [
        _leaf(f"o{i}", [100 + i * 200, 200, 200 + i * 200, 220], "A") for i in range(4)
    ]
    manifest, _extras = _one_question(blocks, ["question_start", *["option"] * 4])
    parts = manifest["questions"][0]["parts"]
    assert [part["block_ids"] for part in parts] == [["s"], ["o0", "o1", "o2", "o3"]]


def test_parts_follow_reading_order_not_role_rank():
    """验证片段顺序按阅读顺序而非角色优先级排列。"""
    blocks = [
        _leaf("s", [60, 100, 900, 140], "1. 题干"),
        _leaf("g", [600, 200, 900, 300], kind="figure"),
        _leaf("o", [60, 320, 500, 340], "A. B."),
    ]
    manifest, _extras = _one_question(blocks, ["question_start", "figure", "option"])
    parts = manifest["questions"][0]["parts"]
    assert [part["block_ids"] for part in parts] == [["s"], ["g"], ["o"]]
    assert [part["role"] for part in parts] == ["question", "figure", "continuation"]


def test_overlap_only_conflicts_across_questions():
    """验证同一题内部片段重叠不算冲突，只有跨题重叠才判为无效。"""
    from app.services.imports.question_regions import parse_region_manifest

    def part(part_id, rect, role="question", block="b"):
        return {"part_id": part_id, "page_no": 1, "rect": rect, "role": role, "block_ids": [block], "source": "blocks", "column": 0}

    def row(key, order, parts):
        return {
            "question_key": key, "source_order": order, "question_no": str(order), "confidence": 0.95,
            "answer_status": "source_absent", "solution_status": "source_absent", "parts": parts,
        }

    same = parse_region_manifest({
        "schema_version": "question-regions-v2",
        "questions": [row("q0001", 1, [part("q0001p01", [60, 100, 900, 300]), part("q0001p02", [600, 150, 900, 320], "figure", "g")])],
    }, page_count=1)
    assert same["valid"] is True
    across = parse_region_manifest({
        "schema_version": "question-regions-v2",
        "questions": [
            row("q0001", 1, [part("q0001p01", [60, 100, 900, 300])]),
            row("q0002", 2, [part("q0002p01", [60, 150, 900, 320], block="c")]),
        ],
    }, page_count=1)
    assert across["valid"] is False


def _fix_block(key, rect, text="1. Question", *, page=1, kind="text"):
    """构造带坐标与类型的块输入。"""
    return {"id": key, "page_no": page, "rect": rect, "text": text, "kind": kind, "image": kind != "text"}


def _fix_labels(*rows, questions=None):
    """按 (block_id, owner_key, role) 行元组构造 v4 分组标签输入。"""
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
            {**question_item, "blocks": groups.get(question_item["question_key"], {})}
            for question_item in question_rows
        ],
        "shared_materials": [],
        "excluded": [],
        "unresolved": [],
    }


def _sample_pdf(*, text=True, figure=True, rotation=0, cropbox=False, blank_page=False):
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
    data = _fix_labels(("a", "q0001", "question_start"))
    data["questions"][0]["question_no"] = "(3)"
    result, _extras = manifest_from_block_labels(data, [_fix_block("a", [60, 20, 700, 60])])
    assert len(result["questions"]) == 1
    assert result["questions"][0]["question_no"] == "(3)"
    assert result["questions"][0]["parts"][0]["rect"] == [52, 12, 720, 84]


def test_geometry_includes_the_full_figure_and_never_trims_owned_content():
    """验证几何包含完整图形、不裁掉已有内容，且结果与块顺序无关。"""
    blocks = [
        _fix_block("a", [120, 180, 860, 225]),
        _fix_block("b", [120, 232, 680, 320], "options"),
        _fix_block("g", [700, 240, 860, 410], "", kind="vector"),
        _fix_block("c", [120, 440, 860, 485], "2. Second"),
    ]
    data = _fix_labels(
        ("a", "q0001", "question_start"),
        ("b", "q0001", "option"),
        ("g", "q0001", "figure"),
        ("c", "q0002", "question_start"),
        questions=[
            {"question_key": "q0001", "question_no": "1", "section_key": "s1"},
            {"question_key": "q0002", "question_no": "2", "section_key": "s1"},
        ],
    )
    result, extras = manifest_from_block_labels(data, blocks)
    assert result["questions"][0]["parts"][0]["rect"] == [112, 172, 880, 423]
    assert (
        content_diagnostics(
            parse_region_manifest(result, page_count=1), extras["stats"]["block_evidence"]
        )
        == []
    )
    assert result == manifest_from_block_labels(deepcopy(data), list(reversed(blocks)))[0]


def test_tight_spacing_only_removes_padding():
    """验证相邻两题只去掉多余留白，不越界裁掉对方内容。"""
    blocks = [_fix_block("a", [60, 100, 700, 120]), _fix_block("b", [60, 121, 700, 145], "2. Second")]
    data = _fix_labels(
        ("a", "q0001", "question_start"),
        ("b", "q0002", "question_start"),
        questions=[
            {"question_key": "q0001", "question_no": "1", "section_key": "s1"},
            {"question_key": "q0002", "question_no": "2", "section_key": "s1"},
        ],
    )
    result, _extras = manifest_from_block_labels(data, blocks)
    assert result["questions"][0]["parts"][0]["rect"][3] == 120
    assert result["questions"][1]["parts"][0]["rect"][1] == 121
    for q_row, source in zip(result["questions"], blocks):
        assert contains(q_row["parts"][0]["rect"], source["rect"])


def test_double_columns_do_not_close_each_others_bottoms():
    """验证双栏排版互不封底，两栏各自按自身内容确定边界。"""
    blocks = [
        _fix_block("a", [60, 100, 420, 130]),
        _fix_block("body", [60, 150, 420, 400], "body"),
        _fix_block("b", [550, 90, 950, 240], "2. Right column"),
    ]
    data = _fix_labels(
        ("a", "q0001", "question_start"),
        ("body", "q0001", "question_body"),
        ("b", "q0002", "question_start"),
        questions=[
            {"question_key": "q0001", "question_no": "1", "section_key": "s1"},
            {"question_key": "q0002", "question_no": "2", "section_key": "s1"},
        ],
    )
    result, _extras = manifest_from_block_labels(data, blocks)
    assert [q["question_no"] for q in result["questions"]] == ["1", "2"]
    assert result["questions"][0]["parts"][0]["rect"] == [52, 92, 440, 424]
    assert result["questions"][1]["parts"][0]["rect"] == [542, 82, 970, 264]


def test_same_question_can_continue_in_another_column_on_the_same_page():
    """验证同一题可在同页另一栏延续，续接部分单独成段且清单有效。"""
    blocks = [
        _fix_block("a", [60, 700, 420, 820]),
        _fix_block("body", [550, 80, 950, 180], "continued"),
        _fix_block("b", [550, 300, 950, 350], "2. Next"),
    ]
    data = _fix_labels(
        ("a", "q0001", "question_start"),
        ("body", "q0001", "question_body"),
        ("b", "q0002", "question_start"),
        questions=[
            {"question_key": "q0001", "question_no": "1", "section_key": "s1"},
            {"question_key": "q0002", "question_no": "2", "section_key": "s1"},
        ],
    )
    result, _extras = manifest_from_block_labels(data, blocks)
    first = result["questions"][0]
    assert len(first["parts"]) == 2
    assert [p["role"] for p in first["parts"]] == ["question", "continuation"]
    assert first["parts"][0]["rect"][2] < first["parts"][1]["rect"][0]
    assert all(q["valid"] for q in parse_region_manifest(result, page_count=1)["questions"])


def test_separate_answer_does_not_wrap_another_question():
    """验证独立答案段不会把中间的另一题包进本题范围。"""
    blocks = [
        _fix_block("a", [60, 100, 900, 150]),
        _fix_block("b", [60, 250, 900, 300], "2. Next"),
        _fix_block("answer", [60, 400, 900, 450], "answer"),
    ]
    data = _fix_labels(
        ("a", "q0001", "question_start"),
        ("b", "q0002", "question_start"),
        ("answer", "q0001", "answer"),
        questions=[
            {"question_key": "q0001", "question_no": "1", "section_key": "s1"},
            {"question_key": "q0002", "question_no": "2", "section_key": "s1"},
        ],
    )
    result, _extras = manifest_from_block_labels(data, blocks)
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
        return any(
            pix.pixel(pix.width // 2, y)[0] > 200 and pix.pixel(pix.width // 2, y)[1] < 80
            for y in range(pix.height)
        )

    assert has_red(exact[0]) is False
    assert has_red(legacy[0]) is True
    assert exact[0] != legacy[0]


def test_rotated_cropbox_uses_the_same_display_space_for_blocks_and_pixels():
    """验证旋转与裁剪框下，块的显示空间坐标与像素裁剪窗口一致。"""
    rotation = 90
    pdf = _sample_pdf(rotation=rotation, cropbox=True)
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
    pdf = _sample_pdf(blank_page=True)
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
    copied = recognition_fields(
        {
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
        }
    )
    assert copied["layout_config"]["crop_profile"] == CROP_PROFILE
    config["crop_padding"]["top"] = 999
    assert copied["layout_config"]["crop_padding"]["top"] == 8
