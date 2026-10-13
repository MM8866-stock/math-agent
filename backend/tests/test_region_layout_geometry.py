"""content-envelope-v3：共享材料、分栏、跨页和留白避让（v4 分组标签输入）。"""

from app.services.imports.layout_geometry import contains, content_diagnostics
from app.services.imports.layout_labels import manifest_from_block_labels
from app.services.imports.question_regions import parse_region_manifest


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
