"""有效修订：手改框、共享材料和答案/解析状态不能被重算清掉。"""

import copy

from app.services.imports.layout_evidence import recompute_effective_regions
from app.services.imports.layout_labels import manifest_from_block_labels
from app.services.imports.question_regions import parse_region_manifest


def leaf(block_id, rect, text="1.", kind="text", page=1, order=0):
    """构造带页码、坐标与阅读顺序的块输入。"""
    return {
        "id": block_id, "page_no": page, "rect": rect, "text": text, "kind": kind,
        "image": kind != "text", "column": 0, "zone": 0, "reading_order": order, "label_input": True,
    }


def labelled(blocks, questions, rows, shared=None):
    """把块、题目与共享材料声明聚成 v4 分组标签输入，并返回生成的区域清单。"""

    groups: dict[tuple, dict[str, list[str]]] = {}
    excluded: list[dict] = []
    unresolved: list[dict] = []
    for row in rows:
        if row["owner_type"] in {"question", "shared_material"}:
            kind = "question" if row["owner_type"] == "question" else "material"
            groups.setdefault((kind, row["owner_key"]), {}).setdefault(row["role"], []).append(row["block_id"])
            continue
        entry = {"block_id": row["block_id"], "role": row["role"]}
        if row.get("reason"):
            entry["reason"] = row["reason"]
        (excluded if row["owner_type"] == "excluded" else unresolved).append(entry)
    payload = {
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
    return manifest_from_block_labels(payload, blocks)


def question(key, number="1", section="s1", shared_keys=None):
    """构造题目条目，可指定题号、小节与引用的共享材料键。"""
    row = {"question_key": key, "question_no": number, "section_key": section}
    if shared_keys:
        row["shared_material_keys"] = shared_keys
    return row


def block(block_id, owner, key, role):
    """构造块归属条目。"""
    return {"block_id": block_id, "owner_type": owner, "owner_key": key, "role": role}


def _part(part_id, rect, role="question", **extra):
    part = {
        "part_id": part_id, "page_no": 1, "rect": rect, "role": role,
        "block_ids": extra.pop("block_ids", []), "source": extra.pop("source", "blocks"), "column": 0,
    }
    part.update(extra)
    return part


# C 组可按这个形状读取人工共享框。question_key 仍兼容旧调用，归属以 owner_* 为准。
SHARED_MANUAL_REGION = {
    "manual_id": "sharebox",
    "page_no": 1,
    "rect": [40, 20, 860, 100],
    "question_key": "q0001",
    "owner_type": "shared_material",
    "owner_key": "m0001",
    "role": "material",
    "reason": "扩大共享题干",
    "replaces_block_ids": ["m"],
}


def test_manual_rect_is_kept_across_recompute():
    """验证人工改过的裁剪框与来源在重算后保留，且再次重算仍有效。"""
    blocks = [leaf("a", [60, 100, 400, 160], "1.")]
    manifest, extras = labelled(
        blocks, [question("q0001")], [block("a", "question", "q0001", "question_start")],
    )
    previous = copy.deepcopy(manifest)
    part = manifest["questions"][0]["parts"][0]
    part["rect"] = [40, 80, 500, 220]
    part["source"] = "manual_override"
    part["reason"] = "按手改框保存"
    updated = recompute_effective_regions(
        manifest, blocks, extras["labels"], page_count=1, previous_manifest=previous,
    )
    question_row = updated["manifest"]["questions"][0]
    assert question_row["parts"][0]["rect"] == [40, 80, 500, 220]
    assert question_row["parts"][0]["source"] == "manual_override"
    assert updated["manifest"]["valid"] is True
    assert updated["hard_errors"] == []
    again = recompute_effective_regions(updated["manifest"], blocks, extras["labels"], page_count=1)
    assert again["manifest"]["questions"][0]["parts"][0]["rect"] == [40, 80, 500, 220]
    assert again["manifest"]["valid"] is True


def test_part_order_is_kept():
    """验证人工调整的片段顺序与片段编号在重算后保留。"""
    blocks = [
        leaf("a", [60, 100, 800, 160], "1.", order=1),
        leaf("g", [700, 400, 900, 520], "", kind="figure", order=3),
    ]
    manifest, extras = labelled(
        blocks,
        [question("q0001")],
        [block("a", "question", "q0001", "question_start"), block("g", "question", "q0001", "figure")],
    )
    previous = copy.deepcopy(manifest)
    parts = manifest["questions"][0]["parts"]
    assert [part["role"] for part in parts] == ["question", "figure"]
    manifest["questions"][0]["parts"] = [parts[1], parts[0]]
    for part in manifest["questions"][0]["parts"]:
        part["source"] = "manual_override"
        part["reason"] = "按阅读顺序调整"
    updated = recompute_effective_regions(
        manifest, blocks, extras["labels"], page_count=1, previous_manifest=previous,
    )
    saved = updated["manifest"]["questions"][0]["parts"]
    assert [part["role"] for part in saved] == ["figure", "question"]
    assert [part["part_id"] for part in saved] == [parts[1]["part_id"], parts[0]["part_id"]]
    assert updated["manifest"]["valid"] is True


def test_shared_manual_box_syncs_every_question_copy():
    """验证共享材料的人工框同步到每个引用题目的副本，且清单有效。"""
    blocks = [
        leaf("m", [60, 40, 800, 90], "stem", order=1),
        leaf("a", [60, 140, 400, 200], "1.", order=2),
        leaf("b", [60, 360, 800, 420], "2.", order=3),
    ]
    manifest, extras = labelled(
        blocks,
        [question("q0001", shared_keys=["m0001"]), question("q0002", "2", shared_keys=["m0001"])],
        [
            block("m", "shared_material", "m0001", "material"),
            block("a", "question", "q0001", "question_start"),
            block("b", "question", "q0002", "question_start"),
        ],
        shared=[{"material_key": "m0001"}],
    )
    manifest["manual_regions"] = [dict(SHARED_MANUAL_REGION)]
    updated = recompute_effective_regions(manifest, blocks, extras["labels"], page_count=1)
    canonical = updated["manifest"]["shared_materials"][0]["parts"][0]
    assert canonical["rect"] == SHARED_MANUAL_REGION["rect"]
    assert canonical["role"] == "material"
    assert canonical["part_id"] == "sharebox"
    copies = []
    for question_row in updated["manifest"]["questions"]:
        material_parts = [part for part in question_row["parts"] if part["role"] == "material"]
        assert len(material_parts) == 1
        copies.append(material_parts[0])
    assert len(copies) == 2
    for shared_part in copies:
        assert shared_part["rect"] == canonical["rect"]
        assert shared_part["page_no"] == canonical["page_no"]
        assert shared_part["part_id"] == canonical["part_id"]
        assert shared_part["shared_part_id"] == canonical["part_id"]
        assert shared_part["role"] == "material"
        assert "m" in shared_part["replaces_block_ids"]
    assert updated["manifest"]["valid"] is True
    assert updated["hard_errors"] == []


def test_shared_copy_mismatch_is_rejected():
    """验证共享材料副本与主记录不一致时判为无效并给出硬错误。"""
    canonical = [10, 10, 200, 80]
    copy_rect = [10, 10, 200, 120]
    parsed = parse_region_manifest({
        "schema_version": "question-regions-v2",
        "questions": [{
            "question_key": "q0001", "source_order": 1, "question_no": "1", "confidence": 1,
            "shared_material_keys": ["m0001"],
            "answer_status": "source_absent", "solution_status": "not_selected",
            "parts": [
                _part("m0001p01", copy_rect, "material", material_key="m0001", shared_part_id="m0001p01", source="shared_material"),
                _part("q0001p01", [10, 160, 220, 240], "question", block_ids=["a"]),
            ],
        }],
        "shared_materials": [{
            "material_key": "m0001",
            "question_keys": ["q0001"],
            "parts": [_part("m0001p01", canonical, "material", block_ids=["m"])],
        }],
    }, page_count=1)
    assert parsed["valid"] is False
    assert "shared_material_mismatch" in parsed["questions"][0]["errors"]
    assert any(item["code"] == "shared_material_mismatch" for item in parsed["errors"])

    blocks = [
        leaf("m", [60, 40, 800, 90], "stem", order=1),
        leaf("a", [60, 160, 400, 220], "1.", order=2),
        leaf("b", [60, 360, 800, 420], "2.", order=3),
    ]
    manifest, extras = labelled(
        blocks,
        [question("q0001", shared_keys=["m0001"]), question("q0002", "2", shared_keys=["m0001"])],
        [
            block("m", "shared_material", "m0001", "material"),
            block("a", "question", "q0001", "question_start"),
            block("b", "question", "q0002", "question_start"),
        ],
        shared=[{"material_key": "m0001"}],
    )
    material = next(part for part in manifest["questions"][0]["parts"] if part["role"] == "material")
    material["rect"] = [material["rect"][0], material["rect"][1], material["rect"][2], material["rect"][3] + 30]
    material["source"] = "manual_override"
    material["reason"] = "只改这一题的共享副本"
    updated = recompute_effective_regions(manifest, blocks, extras["labels"], page_count=1)
    canonical_rect = updated["manifest"]["shared_materials"][0]["parts"][0]["rect"]
    saved = next(part for part in updated["manifest"]["questions"][0]["parts"] if part.get("material_key") == "m0001")
    assert saved["rect"] != canonical_rect
    assert updated["manifest"]["valid"] is False
    assert "shared_material_mismatch" in updated["manifest"]["questions"][0]["errors"]
    assert any(item["code"] == "shared_material_mismatch" for item in updated["hard_errors"])


def test_manual_split_of_multi_question_atom_keeps_the_source_block():
    """验证把一个块拆成两题时保留来源块引用，并各自生成片段。"""
    blocks = [leaf("atom", [60, 100, 700, 300], "1. 上题 2. 下题")]
    blocks[0]["reason_code"] = "multi_question_atom"
    manifest, extras = labelled(
        blocks, [question("q0001")], [block("atom", "question", "q0001", "question_start")],
    )
    original = manifest["questions"][0]["parts"][0]["rect"]
    manifest["questions"].append({
        "question_key": "q0002", "source_order": 2, "question_no": "2", "section_key": "s1",
        "shared_material_keys": [], "answer_status": "source_absent", "solution_status": "source_absent",
        "confidence": 1, "parts": [],
    })
    manifest["manual_regions"] = [
        {
            "manual_id": "q1top", "page_no": 1, "rect": [60, 100, 700, 200],
            "question_key": "q0001", "owner_type": "question", "owner_key": "q0001",
            "role": "question", "reason": "拆出上题", "replaces_block_ids": ["atom"],
        },
        {
            "manual_id": "q2bot", "page_no": 1, "rect": [60, 200, 700, 300],
            "question_key": "q0002", "owner_type": "question", "owner_key": "q0002",
            "role": "question", "reason": "拆出下题", "replaces_block_ids": ["atom"],
        },
    ]
    updated = recompute_effective_regions(manifest, blocks, extras["labels"], page_count=1)
    rows = updated["manifest"]["questions"]
    assert [row["question_key"] for row in rows] == ["q0001", "q0002"]
    assert rows[1]["valid"] is True
    assert updated["manifest"]["valid"] is True
    for row, manual_id in zip(rows, ("q1top", "q2bot")):
        assert [part["part_id"] for part in row["parts"]] == [manual_id]
        assert row["parts"][0]["replaces_block_ids"] == ["atom"]
        assert "atom" in row["parts"][0]["block_ids"]
        assert row["parts"][0]["rect"] != original
    assert any(item["block_id"] == "atom" for item in updated["evidence"])
    assert any(item["code"] == "block_replaced" and item["block_id"] == "atom" for item in updated["diagnostics"])


def test_deleted_question_leaves_an_undisposed_block_unconfirmed():
    """验证删掉题目后遗留的块判为未处置，清单不能确认。"""
    blocks = [
        leaf("a", [60, 100, 400, 160], "1.", order=1),
        leaf("b", [60, 400, 400, 460], "2.", order=2),
    ]
    manifest, extras = labelled(
        blocks,
        [question("q0001"), question("q0002", "2")],
        [block("a", "question", "q0001", "question_start"), block("b", "question", "q0002", "question_start")],
    )
    manifest["questions"] = [manifest["questions"][0]]
    updated = recompute_effective_regions(manifest, blocks, extras["labels"], page_count=1)
    assert updated["manifest"]["valid"] is False
    assert updated["manifest"]["questions"][0]["valid"] is False
    assert "undisposed_block" in updated["manifest"]["questions"][0]["errors"]
    assert any(item["code"] == "undisposed_block" and item["block_id"] == "b" for item in updated["hard_errors"])
    assert any(item["block_id"] == "b" and item["owner_key"] == "q0002" for item in updated["evidence"])


def test_answer_and_solution_choices_are_preserved_separately():
    """验证答案与解析的选择状态各自保留，状态与片段不一致时报错。"""
    blocks = [
        leaf("a", [60, 100, 400, 160], "1.", order=1),
        leaf("ans", [60, 400, 400, 460], "A", order=2),
        leaf("sol", [60, 620, 400, 680], "解析", order=3),
    ]
    manifest, extras = labelled(
        blocks,
        [question("q0001")],
        [
            block("a", "question", "q0001", "question_start"),
            block("ans", "question", "q0001", "answer"),
            block("sol", "question", "q0001", "solution"),
        ],
    )
    assert manifest["questions"][0]["answer_status"] == "linked"
    assert manifest["questions"][0]["solution_status"] == "linked"
    manifest["questions"][0]["answer_status"] = "not_selected"
    manifest["questions"][0]["solution_status"] = "linked"
    updated = recompute_effective_regions(manifest, blocks, extras["labels"], page_count=1)
    row = updated["manifest"]["questions"][0]
    assert row["answer_status"] == "not_selected"
    assert row["solution_status"] == "linked"
    assert [part["role"] for part in row["parts"] if part["role"] in {"answer", "solution"}] == ["solution"]
    assert row["valid"] is True
    inconsistent = parse_region_manifest({
        "schema_version": "question-regions-v2",
        "questions": [{
            "question_key": "q0001", "source_order": 1, "question_no": "1", "confidence": 1,
            "answer_status": "linked", "solution_status": "source_absent",
            "parts": [_part("q0001p01", [40, 80, 420, 180], "question", block_ids=["a"])],
        }],
    }, page_count=1)
    assert inconsistent["questions"][0]["answer_status"] == "linked"
    assert inconsistent["questions"][0]["solution_status"] == "source_absent"
    assert inconsistent["valid"] is False
    assert "answer_status_inconsistent" in inconsistent["questions"][0]["errors"]


def test_reviewed_or_material_role_cannot_hide_exclusive_content():
    """验证已复核标记或改成材料角色都无法隐藏独占内容，仍报硬错误。"""
    blocks = [
        leaf("a", [60, 100, 400, 160], "1.", order=1),
        leaf("b", [60, 220, 400, 280], "2.", order=2),
    ]
    manifest, extras = labelled(
        blocks,
        [question("q0001"), question("q0002", "2")],
        [block("a", "question", "q0001", "question_start"), block("b", "question", "q0002", "question_start")],
    )
    part = manifest["questions"][1]["parts"][0]
    part["role"] = "material"
    part["source"] = "manual_override"
    part["reason"] = "伪造成材料"
    manifest["questions"][1]["reviewed"] = True
    forged = recompute_effective_regions(manifest, blocks, extras["labels"], page_count=1)
    row = forged["manifest"]["questions"][1]
    assert row["reviewed"] is True
    assert row["valid"] is False
    assert forged["manifest"]["valid"] is False
    assert "exclusive_as_material" in row["errors"]
    assert any(item["code"] == "exclusive_as_material" for item in forged["hard_errors"])

    manifest, extras = labelled(
        blocks,
        [question("q0001"), question("q0002", "2")],
        [block("a", "question", "q0001", "question_start"), block("b", "question", "q0002", "question_start")],
    )
    manifest["questions"][1]["shared_material_keys"] = ["m0001"]
    manifest["questions"][1]["reviewed"] = True
    manifest["block_overrides"] = [{
        "block_id": "b", "owner_type": "shared_material", "owner_key": "m0001",
        "role": "material", "rect": [60, 100, 420, 290], "reason": "改成共享材料",
    }]
    polluted = recompute_effective_regions(manifest, blocks, extras["labels"], page_count=1)
    assert polluted["manifest"]["questions"][1]["reviewed"] is True
    assert polluted["manifest"]["valid"] is False
    assert any(item["code"] == "exclusive_pollution" for item in polluted["hard_errors"])
    assert any(item["code"] == "exclusive_pollution" for item in polluted["manifest"]["errors"])


def test_hard_diagnostics_and_empty_manifest_cannot_be_confirmed():
    """验证缺失标签、未知覆盖项与空清单都产生硬错误且不能确认。"""
    blocks = [leaf("a", [60, 100, 400, 160], "1."), leaf("b", [60, 180, 400, 240], "body")]
    manifest, extras = labelled(
        blocks,
        [question("q0001")],
        [block("a", "question", "q0001", "question_start"), block("b", "question", "q0001", "question_body")],
    )
    labels = dict(extras["labels"])
    del labels["b"]
    missing = recompute_effective_regions(manifest, blocks, labels, page_count=1)
    assert missing["manifest"]["valid"] is False
    assert any(item["code"] == "missing_block_label" for item in missing["hard_errors"])
    assert any(item["code"] == "missing_block_label" for item in missing["manifest"]["errors"])

    manifest["block_overrides"] = [{"block_id": "missing", "suppressed": True, "reason": "不存在"}]
    unknown = recompute_effective_regions(manifest, blocks, extras["labels"], page_count=1)
    assert unknown["manifest"]["valid"] is False
    assert any(item["code"] == "unknown_block_override" for item in unknown["hard_errors"])

    empty = recompute_effective_regions(
        {"schema_version": "question-regions-v2", "questions": []}, [], {}, page_count=1,
    )
    assert empty["manifest"]["valid"] is False
    assert empty["manifest"]["questions"] == []
    assert any(item["code"] == "no_questions" for item in empty["manifest"]["errors"])
    assert any(item["code"] == "no_questions" for item in empty["hard_errors"])


def test_manual_question_for_a_missed_region_needs_no_replaced_block():
    """验证为漏检区域人工补题无需替换原块，覆盖后未归属警告随之消失。"""
    blocks = [
        leaf("a", [60, 100, 400, 160], "1.", order=1),
        leaf("missed", [60, 320, 700, 480], "3. 漏检整题", order=2),
        leaf("b", [60, 600, 400, 660], "2.", order=3),
    ]
    manifest, extras = labelled(
        blocks,
        [question("q0001"), question("q0002", "2")],
        [
            block("a", "question", "q0001", "question_start"),
            block("missed", "unresolved", None, "unknown"),
            block("b", "question", "q0002", "question_start"),
        ],
    )
    # 补题前：漏检区域留下的块没被任何题覆盖，按显式警告暴露，需要逐题显式接受。
    before = recompute_effective_regions(copy.deepcopy(manifest), blocks, extras["labels"], page_count=1)
    assert before["manifest"]["valid"] is True
    assert before["hard_errors"] == []
    assert [
        (issue["code"], issue["severity"], issue["block_id"]) for issue in before["diagnostics"]
    ] == [("unassigned_content", "warning", "missed")]
    assert all("low_confidence" in row["warnings"] for row in before["manifest"]["questions"])
    # 人工补一道完全不由原块派生的题：区域不替代任何原块，也没有 block_ids。
    manifest["questions"].append({
        "question_key": "q0003", "source_order": 3, "question_no": "3", "section_key": "s1",
        "shared_material_keys": [], "answer_status": "source_absent", "solution_status": "source_absent",
        "confidence": 1, "parts": [],
    })
    manifest["manual_regions"] = [{
        "manual_id": "q0003box", "page_no": 1, "rect": [40, 300, 720, 500],
        "question_key": "q0003", "owner_type": "question", "owner_key": "q0003",
        "role": "question", "reason": "MinerU 漏检整题，人工补框",
    }]
    updated = recompute_effective_regions(manifest, blocks, extras["labels"], page_count=1)
    rows = updated["manifest"]["questions"]
    assert [row["question_key"] for row in rows] == ["q0001", "q0002", "q0003"]
    added = rows[2]
    assert added["valid"] is True and added["errors"] == [] and added["warnings"] == []
    assert len(added["parts"]) == 1
    part = added["parts"][0]
    assert part["part_id"] == "q0003box"
    assert part["page_no"] == 1 and part["role"] == "question" and part["source"] == "manual_region"
    assert part["block_ids"] == [] and "replaces_block_ids" not in part
    # 覆盖关系就足以处置旧 OCR 未归属的块：没有硬错误，也不再要求逐题接受警告。
    assert updated["diagnostics"] == []
    assert updated["hard_errors"] == []
    assert updated["manifest"]["errors"] == []
    assert updated["manifest"]["valid"] is True
    assert all(row["valid"] is True and row["warnings"] == [] for row in rows)
    assert any(item["block_id"] == "missed" for item in updated["evidence"])


def _stray_start_case():
    # 实测形状：q0002 的起点被错放到 q0001 上方，其余片段在 q0001 之后。
    blocks = [
        leaf("stray", [60, 40, 800, 70], "如图，题干", order=0),
        leaf("a", [60, 100, 800, 150], "1.", order=1),
        leaf("no", [60, 200, 120, 220], "2", order=2),
        leaf("stem", [60, 300, 800, 340], "题干续", order=3),
        leaf("opt", [60, 420, 800, 440], "A. B. C. D.", order=4),
    ]
    return labelled(
        blocks,
        [question("q0001"), question("q0002", "2")],
        [
            block("a", "question", "q0001", "question_start"),
            block("stray", "question", "q0002", "question_start"),
            block("no", "question", "q0002", "question_body"),
            block("stem", "question", "q0002", "question_body"),
            block("opt", "question", "q0002", "option"),
        ],
    ), blocks


def test_start_crossing_another_question_is_flagged():
    """验证题目起点跨到另一题上方时给出题目交错的警告。"""
    (manifest, extras), _blocks = _stray_start_case()
    flagged = [item for item in extras["diagnostics"] if item["code"] == "question_interleaved"]
    assert [item["question_keys"] for item in flagged] == [["q0002"]]
    assert flagged[0]["severity"] == "warning"


def test_deleting_leading_parts_with_suppressed_blocks_recomputes_cleanly():
    """验证删掉前导片段并抑制对应块后重算干净，编号仍唯一。"""
    (manifest, extras), blocks = _stray_start_case()
    previous = copy.deepcopy(manifest)
    row = manifest["questions"][1]
    assert [part["block_ids"] for part in row["parts"]] == [["stray"], ["no"], ["stem"], ["opt"]]
    row["parts"] = row["parts"][2:]
    manifest["block_overrides"] = [
        {"block_id": "stray", "suppressed": True, "reason": "MinerU 串页错块"},
        {"block_id": "no", "suppressed": True, "reason": "误归片段"},
    ]
    updated = recompute_effective_regions(manifest, blocks, extras["labels"], page_count=1, previous_manifest=previous)
    saved = updated["manifest"]["questions"][1]
    assert [part["block_ids"] for part in saved["parts"]] == [["stem"], ["opt"]]
    ids = [part["part_id"] for part in saved["parts"]]
    assert len(set(ids)) == len(ids)
    assert updated["hard_errors"] == []
    assert updated["manifest"]["valid"] is True
    assert not any(item["code"] == "question_interleaved" for item in updated["diagnostics"])


def test_recompute_keeps_uncovered_option_when_old_parts_merge():
    """验证旧片段合并后，未被覆盖的选项仍被保留且不报未归属。"""
    blocks = [
        leaf("a", [60, 100, 200, 130], "A", order=1),
        leaf("b", [60, 220, 200, 250], "B", order=2),
    ]
    manifest, extras = labelled(
        blocks,
        [question("q0001")],
        [block("a", "question", "q0001", "question_start"), block("b", "question", "q0001", "option")],
    )
    assert [part["block_ids"] for part in manifest["questions"][0]["parts"]] == [["a"], ["b"]]
    previous = copy.deepcopy(manifest)
    first = manifest["questions"][0]["parts"][0]
    first["rect"] = [50, 90, 220, 145]
    first["source"] = "manual_override"
    first["reason"] = "只调整 A 的裁剪框"
    blocks[1]["rect"] = [260, 100, 410, 130]

    updated = recompute_effective_regions(
        manifest, blocks, extras["labels"], page_count=1, previous_manifest=previous,
    )

    row = updated["manifest"]["questions"][0]
    assert any("b" in part["block_ids"] for part in row["parts"])
    assert updated["manifest"]["valid"] is True
    assert not any(item["code"] == "unassigned_content" and item["block_id"] == "b" for item in updated["diagnostics"])


def test_recompute_assigns_unique_part_ids_when_a_block_is_inserted_between_parts():
    """验证片段之间插入新块后重算仍分配唯一且连续的片段编号。"""
    blocks = [
        leaf("a", [60, 100, 200, 130], "1.", order=1),
        leaf("x", [60, 260, 200, 290], "inserted", order=2),
        leaf("b", [60, 420, 200, 450], "body", order=3),
    ]
    manifest, extras = labelled(
        blocks,
        [question("q0001")],
        [
            block("a", "question", "q0001", "question_start"),
            block("x", "unresolved", None, "unknown"),
            block("b", "question", "q0001", "question_body"),
        ],
    )
    assert [part["block_ids"] for part in manifest["questions"][0]["parts"]] == [["a"], ["b"]]
    manifest["block_overrides"] = [{
        "block_id": "x", "owner_type": "question", "owner_key": "q0001", "role": "option",
    }]

    updated = recompute_effective_regions(manifest, blocks, extras["labels"], page_count=1)

    assert "invalid_part_id" not in [item["code"] for item in updated["hard_errors"]]
    assert "invalid_part_id" not in [item["code"] for item in updated["manifest"]["errors"]]
    parts = updated["manifest"]["questions"][0]["parts"]
    assert any("b" in part["block_ids"] for part in parts)
    part_ids = [part["part_id"] for part in parts]
    assert len(part_ids) == len(set(part_ids))
    assert next(part["part_id"] for part in parts if "b" in part["block_ids"]) == "q0001p02"
