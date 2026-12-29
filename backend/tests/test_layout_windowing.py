"""第三批：大 PDF 分页滑窗版面定位单测（切窗、跨页续题、分离答案区、单窗重试/修补与合并终验）。"""

from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import httpx
import pytest


from app.services.imports.layout_config import mineru_layout_config
from app.services.imports.layout_labels import manifest_from_block_labels
from app.services.imports.layout_text_semantics import (
    LABEL_CONTRACT_SOURCE_COMPLETE,
    LABEL_SCHEMA_VERSION_V6,
)
from app.services.imports.layout_windowing import (
    LayoutWindow,
    build_prior_context,
    build_window_request_text,
    merge_window_payloads_v6,
    plan_layout_windows,
    validate_window_payload_v6,
)
from app.services.imports.stages import layout


def _block(page_no: int, idx: int, text: str, *, kind: str = "text") -> dict:
    bid = f"p{page_no}b{idx:04d}"
    y = 0.05 + (idx % 12) * 0.07
    return {
        "id": bid,
        "page_no": page_no,
        "kind": kind,
        "reading_order": idx,
        "column": 0,
        "rect": [0.08, round(y, 3), 0.92, round(y + 0.05, 3)],
        "text": text,
        "binding_text": text,
        "label_input": True,
    }


def _make_pages_blocks(page_count: int, blocks_per_page: int) -> list[dict]:
    blocks: list[dict] = []
    for p in range(1, page_count + 1):
        for i in range(blocks_per_page):
            blocks.append(_block(p, i, f"第{p}页第{i + 1}块内容 $x+{i}$"))
    return blocks


# --- 1. 切窗规划 ------------------------------------------------------------


def test_plan_layout_windows_skips_small_docs_and_balances_large_docs():
    # 小文档（9 页 90 块）不触发窗口化，继续走单次整卷定位。
    small = _make_pages_blocks(9, 10)
    assert plan_layout_windows(small) is None
    assert plan_layout_windows(_make_pages_blocks(12, 10), enabled=False) is None

    # 10 页 100 块 -> 触发窗口化且均衡切为 5+5，避免尾部碎片。
    ten_pages = _make_pages_blocks(10, 10)
    wins = plan_layout_windows(ten_pages)
    assert wins is not None
    assert [len(w.page_numbers) for w in wins] == [5, 5]
    assert [w.page_numbers for w in wins] == [(1, 2, 3, 4, 5), (6, 7, 8, 9, 10)]

    # 18 页 216 块（每页 12 块）-> 3 窗均衡 6+6+6。
    eighteen = _make_pages_blocks(18, 12)
    wins18 = plan_layout_windows(eighteen)
    assert wins18 is not None
    assert [len(w.page_numbers) for w in wins18] == [6, 6, 6]
    assert sum(len(w.blocks) for w in wins18) == len(eighteen)

    # 2 页但 200 块（按块数触发）-> 2 窗且绝不拆单页。
    dense = _make_pages_blocks(2, 100)
    wins_dense = plan_layout_windows(dense)
    assert wins_dense is not None
    assert [w.page_numbers for w in wins_dense] == [(1,), (2,)]

    # 30 页 450 块 -> 每窗严守 max_pages=8 & max_blocks=140，且全块无重无漏。
    huge = _make_pages_blocks(30, 15)
    wins30 = plan_layout_windows(huge)
    assert wins30 is not None
    assert all(len(w.page_numbers) <= 8 and len(w.blocks) <= 140 for w in wins30)
    merged_ids = [b["id"] for w in wins30 for b in w.blocks]
    assert merged_ids == [b["id"] for b in huge]


# --- 2. 跨页续题 + 分离式卷尾答案解析区 + 跨窗共享材料 ------------------------


def test_windowed_cross_page_continuation_separated_answers_and_shared_material():
    """验证 3 窗场景（跨页续题、跨窗共享材料、卷尾集中答案/解析含图）合并后通过整卷权威校验。"""
    # Window 1 (p1-p2): 封面排除块 + 共享材料 m0001 + q0001 题干 + q0002 题干前半
    w1_blocks = [
        _block(1, 0, "2026年上海市高中数学模拟卷"),
        _block(1, 1, "阅读材料：已知数列满足递推关系 $a_{n+1}=2a_n+1$。"),
        _block(1, 2, "1. 求集合 $A\\cap B$。"),
        _block(2, 0, "2. 已知函数 $f(x)=x^2-2x$，(1) 求最小值；"),
    ]
    w1_payload = {
        "schema_version": LABEL_SCHEMA_VERSION_V6,
        "questions": [
            {
                "question_key": "q0001",
                "question_no": "1",
                "section_key": "s1",
                "shared_material_keys": [],
                "blocks": {"question_start": ["p1b0002"]},
                "graphic_bindings": [],
                "text_bindings": [{"block_id": "p1b0002", "field": "stem"}],
            },
            {
                "question_key": "q0002",
                "question_no": "2",
                "section_key": "s1",
                "shared_material_keys": [],
                "blocks": {"question_start": ["p2b0000"]},
                "graphic_bindings": [],
                "text_bindings": [{"block_id": "p2b0000", "field": "stem"}],
            },
        ],
        "shared_materials": [
            {
                "material_key": "m0001",
                "blocks": {"material": ["p1b0001"]},
                "graphic_bindings": [],
                "text_bindings": [{"block_id": "p1b0001", "field": "stem"}],
            }
        ],
        "excluded": [{"block_id": "p1b0000", "role": "structure", "reason": "试卷标题"}],
        "unresolved": [],
    }

    ok1, err1, _ = validate_window_payload_v6(
        w1_payload, w1_blocks, prior_question_keys=set(), prior_material_keys=set()
    )
    assert ok1 is True, err1

    ctx2 = build_prior_context(w1_payload, w1_blocks, last_window_blocks=w1_blocks)
    assert ctx2 is not None
    assert [q["question_key"] for q in ctx2["prior_questions"]] == ["q0001", "q0002"]
    assert [m["material_key"] for m in ctx2["prior_shared_materials"]] == ["m0001"]
    assert ctx2["previous_window_tail"][-1]["owner_key"] == "q0002"

    # Window 2 (p3-p4): 续接 q0002 的第 (2) 问（无 question_start） + 新建引用 m0001 的 q0003
    w2_blocks = [
        _block(3, 0, "(2) 若 $f(x)\\ge a$ 恒成立，求 $a$ 的范围。"),
        _block(4, 0, "3. 根据上述数列材料，求通项公式 $a_n$。"),
    ]
    w2_payload = {
        "schema_version": LABEL_SCHEMA_VERSION_V6,
        "questions": [
            {
                "question_key": "q0002",
                "question_no": "2",
                "section_key": "s1",
                "shared_material_keys": [],
                "blocks": {"subquestion": ["p3b0000"]},
                "graphic_bindings": [],
                "text_bindings": [{"block_id": "p3b0000", "field": "stem"}],
            },
            {
                "question_key": "q0003",
                "question_no": "3",
                "section_key": "s1",
                "shared_material_keys": ["m0001"],
                "blocks": {"question_start": ["p4b0000"]},
                "graphic_bindings": [],
                "text_bindings": [{"block_id": "p4b0000", "field": "stem"}],
            },
        ],
        "shared_materials": [],
        "excluded": [],
        "unresolved": [],
    }
    ok2, err2, _ = validate_window_payload_v6(
        w2_payload, w2_blocks, prior_question_keys={"q0001", "q0002"}, prior_material_keys={"m0001"}
    )
    assert ok2 is True, err2

    acc2 = merge_window_payloads_v6([w1_payload, w2_payload])
    ctx3 = build_prior_context(acc2, w1_blocks + w2_blocks, last_window_blocks=w2_blocks)
    assert [q["question_key"] for q in ctx3["prior_questions"]] == ["q0001", "q0002", "q0003"]

    # Window 3 (p5-p6): 卷尾集中参考答案与解析区（全部续接前序题，含解析配图）
    w3_blocks = [
        _block(5, 0, "参考答案与解析"),
        _block(5, 1, "【答案】$\\{2\\}$"),
        _block(5, 2, "【解析】配方得 $f(x)=(x-1)^2-1$。"),
        _block(6, 0, "", kind="figure"),
        _block(6, 1, "【答案】$a_n=2^n-1$"),
    ]
    w3_payload = {
        "schema_version": LABEL_SCHEMA_VERSION_V6,
        "questions": [
            {
                "question_key": "q0001",
                "question_no": "1",
                "section_key": "s1",
                "shared_material_keys": [],
                "blocks": {"answer": ["p5b0001"]},
                "graphic_bindings": [],
                "text_bindings": [{"block_id": "p5b0001", "field": "answer", "source_prefix": "【答案】"}],
            },
            {
                "question_key": "q0002",
                "question_no": "2",
                "section_key": "s1",
                "shared_material_keys": [],
                "blocks": {"solution": ["p5b0002"], "figure": ["p6b0000"]},
                "graphic_bindings": [{"block_id": "p6b0000", "field": "solution"}],
                "text_bindings": [{"block_id": "p5b0002", "field": "solution", "source_prefix": "【解析】"}],
            },
            {
                "question_key": "q0003",
                "question_no": "3",
                "section_key": "s1",
                "shared_material_keys": [],
                "blocks": {"answer": ["p6b0001"]},
                "graphic_bindings": [],
                "text_bindings": [{"block_id": "p6b0001", "field": "answer", "source_prefix": "【答案】"}],
            },
        ],
        "shared_materials": [],
        "excluded": [{"block_id": "p5b0000", "role": "structure", "reason": "答案区标题"}],
        "unresolved": [],
    }
    ok3, err3, _ = validate_window_payload_v6(
        w3_payload,
        w3_blocks,
        prior_question_keys={"q0001", "q0002", "q0003"},
        prior_material_keys={"m0001"},
        is_final_window=True,
    )
    assert ok3 is True, err3

    merged = merge_window_payloads_v6([w1_payload, w2_payload, w3_payload])
    all_blocks = w1_blocks + w2_blocks + w3_blocks
    stats: dict = {}
    manifest, extras = manifest_from_block_labels(
        merged,
        all_blocks,
        stats,
        label_schema_version=LABEL_SCHEMA_VERSION_V6,
        label_contract_version=LABEL_CONTRACT_SOURCE_COMPLETE,
    )
    assert manifest is not None, stats
    assert [q["question_key"] for q in manifest["questions"]] == ["q0001", "q0002", "q0003"]
    assert extras["labels"]["p6b0000"]["graphic_field"] == "solution"
    assert extras["labels"]["p5b0001"]["owner_key"] == "q0001"
    assert extras["labels"]["p3b0000"]["owner_key"] == "q0002"
    assert manifest["questions"][2]["shared_material_keys"] == ["m0001"]


# --- 3. 单窗违规反例与上下文压缩 ---------------------------------------------


def test_validate_window_rejects_duplicate_prior_start_cross_window_block_and_missing():
    w2_blocks = [_block(5, 0, "1.【答案】A"), _block(5, 1, "2. 新题")]

    # 反例 1：续接前序题 q0001 时误标了 question_start。
    bad_dup_start = {
        "schema_version": LABEL_SCHEMA_VERSION_V6,
        "questions": [
            {
                "question_key": "q0001",
                "question_no": "1",
                "section_key": None,
                "shared_material_keys": [],
                "blocks": {"question_start": ["p5b0000"]},
                "graphic_bindings": [],
                "text_bindings": [{"block_id": "p5b0000", "field": "answer"}],
            },
            {
                "question_key": "q0002",
                "question_no": "2",
                "section_key": None,
                "shared_material_keys": [],
                "blocks": {"question_start": ["p5b0001"]},
                "graphic_bindings": [],
                "text_bindings": [{"block_id": "p5b0001", "field": "stem"}],
            },
        ],
        "shared_materials": [],
        "excluded": [],
        "unresolved": [],
    }
    ok, msg, diag = validate_window_payload_v6(
        bad_dup_start, w2_blocks, prior_question_keys={"q0001"}, prior_material_keys=set()
    )
    assert ok is False and "question_start" in (msg or "")
    assert diag["code"] == "DUPLICATE_PRIOR_QUESTION_START"

    # 反例 2：混入前序窗口旧 block_id "p1b0000"。
    bad_foreign_id = {
        "schema_version": LABEL_SCHEMA_VERSION_V6,
        "questions": [
            {
                "question_key": "q0001",
                "question_no": "1",
                "section_key": None,
                "shared_material_keys": [],
                "blocks": {"answer": ["p1b0000", "p5b0000"]},
                "graphic_bindings": [],
                "text_bindings": [
                    {"block_id": "p1b0000", "field": "answer"},
                    {"block_id": "p5b0000", "field": "answer"},
                ],
            },
        ],
        "shared_materials": [],
        "excluded": [{"block_id": "p5b0001", "role": "structure", "reason": "忽略"}],
        "unresolved": [],
    }
    ok, _, diag = validate_window_payload_v6(
        bad_foreign_id, w2_blocks, prior_question_keys={"q0001"}, prior_material_keys=set()
    )
    assert ok is False
    assert any(i.get("code") == "UNKNOWN_OR_OUT_OF_WINDOW_BLOCK_ID" for i in diag["issues"])
    # 确认模型编造/越窗 ID 不泄露进安全诊断。
    assert "p1b0000" not in json.dumps(diag, ensure_ascii=False)

    # 反例 3：遗漏本窗块 p5b0001。
    bad_missing = {
        "schema_version": LABEL_SCHEMA_VERSION_V6,
        "questions": [
            {
                "question_key": "q0001",
                "question_no": "1",
                "section_key": None,
                "shared_material_keys": [],
                "blocks": {"answer": ["p5b0000"]},
                "graphic_bindings": [],
                "text_bindings": [{"block_id": "p5b0000", "field": "answer"}],
            },
        ],
        "shared_materials": [],
        "excluded": [],
        "unresolved": [],
    }
    ok, _, diag = validate_window_payload_v6(
        bad_missing, w2_blocks, prior_question_keys={"q0001"}, prior_material_keys=set()
    )
    assert ok is False and diag["code"] == "MISSING_WINDOW_BLOCKS"

    # 允许纯封面/说明中间窗 questions=[]，且不截断本窗块编码。
    cover_blocks = [_block(1, 0, "试卷封面说明")]
    cover_payload = {
        "schema_version": LABEL_SCHEMA_VERSION_V6,
        "questions": [],
        "shared_materials": [],
        "excluded": [{"block_id": "p1b0000", "role": "structure", "reason": "封面"}],
        "unresolved": [],
    }
    ok, err, _ = validate_window_payload_v6(
        cover_payload, cover_blocks, prior_question_keys=set(), prior_material_keys=set(), is_final_window=False
    )
    assert ok is True, err

    # 紧凑预算下只压缩 prior_context 预览，不截断本窗块。
    wins = plan_layout_windows(_make_pages_blocks(10, 10))
    assert wins is not None
    big_prior = {
        "prior_questions": [
            {"question_key": f"q{i:04d}", "question_no": str(i), "section_key": "s1", "stem_preview": "很长的题干预览" * 20}
            for i in range(1, 21)
        ],
        "prior_shared_materials": [],
        "previous_window_tail": [{"block_id": "p5b0009", "owner_key": "q0020", "role": "solution", "text_preview": "尾" * 80}],
    }
    compact_text = build_window_request_text(wins[1], max_chars=4500, prior_context=big_prior)
    parsed_req = json.loads(compact_text)
    assert len(parsed_req["blocks"]) == len(wins[1].blocks)
    assert len(parsed_req["prior_context"]["prior_questions"]) == 20


def test_window_accepts_empty_excluded_role_placeholders_but_rejects_nonempty_roles():
    blocks = [_block(1, 0, "1. 求函数值")]
    payload = {
        "schema_version": LABEL_SCHEMA_VERSION_V6,
        "questions": [{
            "question_key": "q0001",
            "question_no": "1",
            "section_key": None,
            "shared_material_keys": [],
            "blocks": {
                "question_start": ["p1b0000"],
                "structure": [],
                "page_furniture": [],
            },
            "graphic_bindings": [],
            "text_bindings": [{"block_id": "p1b0000", "field": "stem"}],
        }],
        "shared_materials": [],
        "excluded": [],
        "unresolved": [],
    }
    ok, message, _ = validate_window_payload_v6(
        payload, blocks, prior_question_keys=set(), prior_material_keys=set(), is_final_window=True,
        label_contract_version=LABEL_CONTRACT_SOURCE_COMPLETE,
    )
    assert ok, message

    payload["questions"][0]["blocks"]["structure"] = ["p1b0000"]
    ok, message, diagnostic = validate_window_payload_v6(
        payload, blocks, prior_question_keys=set(), prior_material_keys=set(), is_final_window=True,
        label_contract_version=LABEL_CONTRACT_SOURCE_COMPLETE,
    )
    assert not ok and message.startswith("EXCLUDED_ROLE_IN_OWNER：")
    assert diagnostic["code"] == "EXCLUDED_ROLE_IN_OWNER"


def test_window_distinguishes_caption_and_footnote_text_from_graphics_without_guessing_owner():
    blocks = [
        {**_block(1, 0, "统计图"), "source_type": "chart_caption"},
        {**_block(1, 1, "", kind="figure"), "source_type": "chart_body"},
        {**_block(1, 2, "注：单位为人"), "source_type": "table_footnote"},
        {**_block(1, 3, "<table/>", kind="table"), "source_type": "table_body"},
        _block(1, 4, "统计图"),
    ]
    window = LayoutWindow(0, 1, (1,), tuple(blocks), 0)
    old = build_window_request_text(window, max_chars=5000)
    current = build_window_request_text(window, max_chars=5000, label_contract_version=LABEL_CONTRACT_SOURCE_COMPLETE)
    hints = json.loads(current)["binding_kinds"]
    assert hints["caption_and_footnote_text"] == ["p1b0000", "p1b0002"]
    assert hints["graphics"] == ["p1b0001", "p1b0003"]
    assert "binding_kinds" not in json.loads(old)
    assert json.loads(current)["blocks"] == json.loads(old)["blocks"]
    assert build_window_request_text(
        window, max_chars=len(old), label_contract_version=LABEL_CONTRACT_SOURCE_COMPLETE,
    ) == old
    owner = {
        "question_key": "q1", "blocks": {"question_start": ["p1b0004"], "figure": ["p1b0000", "p1b0001"],
                                       "table": ["p1b0002", "p1b0003"]},
        "text_bindings": [{"block_id": b["id"], "field": "stem"} for b in blocks if b["kind"] == "text"],
        "graphic_bindings": [{"block_id": b["id"], "field": "stem"} for b in blocks[:4]],
    }
    payload = {"schema_version": LABEL_SCHEMA_VERSION_V6, "questions": [owner],
               "shared_materials": [], "excluded": [], "unresolved": []}
    ok, _, diag = validate_window_payload_v6(
        payload, blocks, prior_question_keys=set(), prior_material_keys=set(),
        is_final_window=True, label_contract_version=LABEL_CONTRACT_SOURCE_COMPLETE,
    )
    assert not ok and diag["issues"] == [{
        "code": "TEXT_AND_GRAPHIC_BINDING_CONFLICT", "path": "$.questions[0]",
        "count": 2, "block_ids": ["p1b0000", "p1b0002"],
    }]


def test_window_binding_feedback_keeps_only_trusted_ids_and_does_not_guess_ownership():
    blocks = [_block(1, 0, "1. 求值"), _block(1, 1, "图", kind="figure")]
    owner = {
        "question_key": "q1", "question_no": "1", "section_key": None, "shared_material_keys": [],
        "blocks": {"question_start": ["p1b0000"], "figure": ["p1b0001"]},
        "text_bindings": [{"block_id": "p1b0000", "field": "stem"}], "graphic_bindings": [],
    }
    payload = {"schema_version": LABEL_SCHEMA_VERSION_V6, "questions": [owner],
               "shared_materials": [], "excluded": [], "unresolved": []}

    def rejected(code):
        before = json.dumps(payload)
        ok, _, diag = validate_window_payload_v6(
            payload, blocks, prior_question_keys=set(), prior_material_keys=set(),
            is_final_window=True, label_contract_version=LABEL_CONTRACT_SOURCE_COMPLETE,
        )
        assert not ok and json.dumps(payload) == before
        assert "fabricated" not in json.dumps(diag)
        return next(issue for issue in diag["issues"] if issue["code"] == code)

    assert rejected("GRAPHIC_BINDING_MISSING")["block_ids"] == ["p1b0001"]
    graphic = {"block_id": "p1b0001", "field": "stem"}
    owner["graphic_bindings"] = [graphic, {**graphic, "field": "solution"}]
    assert rejected("GRAPHIC_BINDING_DUPLICATE")["block_ids"] == ["p1b0001"]
    owner["graphic_bindings"] = [{**graphic, "block_id": "fabricated"}]
    assert rejected("GRAPHIC_BINDING_WRONG_OWNER_OR_KIND")["block_ids"] == []
    owner["graphic_bindings"] = [graphic]
    owner["text_bindings"].append({"block_id": "fabricated", "field": "stem"})
    rejected("TEXT_BINDING_WRONG_OWNER_OR_KIND")
    owner["text_bindings"].pop()
    owner["blocks"]["structure"] = ["p1b0001", "fabricated"]
    rejected("EXCLUDED_ROLE_IN_OWNER")
    del owner["blocks"]["structure"]
    owner["text_bindings"][0]["segments"] = []
    rejected("TEXT_SOURCE_COVERAGE_INVALID")


def test_window_start_and_role_feedback_uses_fixed_paths_and_only_verified_blocks():
    blocks = [_block(1, i, str(i)) for i in range(10)]
    ids = [b["id"] for b in blocks]
    owner = {
        "question_key": "invented_key", "blocks": {"question_body": ids}, "graphic_bindings": [],
        "text_bindings": [{"block_id": bid, "field": "stem"} for bid in ids],
    }
    payload = {"schema_version": LABEL_SCHEMA_VERSION_V6, "questions": [owner],
               "shared_materials": [], "excluded": [], "unresolved": []}

    def rejected(code, *, patchable=False):
        before = json.dumps(payload)
        ok, message, diag = validate_window_payload_v6(
            payload, blocks, prior_question_keys={"prior"}, prior_material_keys=set(),
            is_final_window=True, label_contract_version=LABEL_CONTRACT_SOURCE_COMPLETE,
        )
        assert not ok and json.dumps(payload) == before
        assert "invented" not in json.dumps([message, diag])
        assert diag["code"] == code
        assert layout._build_targeted_patch_plan(payload, blocks, diag) is None
        plan = layout._build_targeted_patch_plan(payload, blocks, diag, allow_start_conflict=True)
        assert (plan is not None) == patchable
        if plan:
            assert plan["block_ids"] == ids[:2]
            assert plan["owners"] == [("questions", 0)]
        return next(issue for issue in diag["issues"] if issue["code"] == code)

    code = "NEW_QUESTION_REQUIRES_ONE_START"
    assert rejected(code) == {"code": code, "path": "$.questions[0].blocks.question_start",
                              "count": 0, "block_ids": ids[:8]}
    owner["blocks"] = {"question_start": ids[:2], "question_body": ids[2:]}
    assert rejected(code, patchable=True) == {"code": code, "path": "$.questions[0].blocks.question_start",
                              "count": 2, "block_ids": ids[:2]}
    owner["blocks"] = {"question_start": ids[:9], "question_body": ids[9:]}
    assert rejected(code)["count"] == 9
    owner["blocks"] = {"invented_role": [ids[0], "invented_block", {}]}
    assert rejected("QUESTION_BLOCK_ROLE_INVALID")["block_ids"] == ids[:1]
    owner["blocks"] = {"question_body": "invented_block"}
    assert rejected("QUESTION_BLOCK_ROLE_INVALID")["path"] == "$.questions[0].blocks"
    assert code in layout._window_instruction(LABEL_CONTRACT_SOURCE_COMPLETE)
    assert code not in layout._window_instruction("source-complete-v1")


def test_current_window_and_targeted_repair_explain_binding_shapes_only_for_v3():
    assert "GRAPHIC_BINDING_MISSING" in layout._window_instruction(LABEL_CONTRACT_SOURCE_COMPLETE)
    assert "GRAPHIC_BINDING_MISSING" not in layout._window_instruction("source-complete-v1")
    prompt = layout._patch_instruction('{"text_targets":["p1b0000"]}')
    assert "text_targets" in prompt and "source_text" in prompt and "segments" in prompt
    assert "text_targets" not in layout._patch_instruction('{}')


def test_start_conflict_keeps_bindings_and_rejects_ambiguous_or_cross_owner_edits():
    blocks = [_block(4, 7, "1. 设平行四边形 ABCD"), _block(4, 8, "求角 A。")]
    ids = [b["id"] for b in blocks]
    owner = {"question_key": "q1", "blocks": {"question_start": ids}, "graphic_bindings": [],
             "text_bindings": [{"block_id": bid, "field": "stem"} for bid in ids]}
    payload = {"schema_version": LABEL_SCHEMA_VERSION_V6, "questions": [owner],
               "shared_materials": [], "excluded": [], "unresolved": []}
    code = "NEW_QUESTION_REQUIRES_ONE_START"
    issue = {"code": code, "path": "$.questions[0].blocks.question_start", "count": 2, "block_ids": ids}
    diag = {"code": code, "issues": [issue]}

    def plan_for(data, diagnostic=diag):
        return layout._build_targeted_patch_plan(data, blocks, diagnostic, allow_start_conflict=True)

    plan = plan_for(payload)
    prompt = layout._targeted_patch_prompt(payload, blocks, plan, contract=LABEL_CONTRACT_SOURCE_COMPLETE)
    assert plan_for({**payload, "excluded": ids[:1]}) is None
    assert plan_for({**payload, "questions": [owner, owner]}) is None
    assert plan_for(payload, {**diag, "issues": [issue, {"code": "DUPLICATE_BLOCK_ID"}]}) is None
    start = {"keep_role": "question_start"}
    body = {"keep_role": "question_body"}
    for invalid in ([start, start], [body, body], [start], [start, {"keep_role": "answer"}], [start, {**body, "index": 1}]):
        with pytest.raises(layout.ImportStageError, match="修补"):
            layout._apply_label_patch(payload, {"block_fixes": dict(zip(ids, invalid, strict=False))},
                                      plan["owners"], patch_text=prompt)
    fixed = layout._apply_label_patch(payload, {"block_fixes": {ids[0]: start, ids[1]: body}},
                                      plan["owners"], patch_text=prompt)
    assert fixed["questions"][0] == {**owner, "blocks": {"question_start": ids[:1], "question_body": ids[1:]}}
    assert owner["blocks"] == {"question_start": ids}


@pytest.mark.parametrize("scenario", ["rate_limit", "start_conflict", "bad_start_patch", "repeated_diagnostic"])
def test_locate_mineru_windowed_retries_and_patches_single_window_without_rerunning_prior(monkeypatch, scenario):
    """已通过的窗口不重跑，合法的不同诊断可接续修补，无效补丁和重复诊断回退整窗。"""
    leaves = [_block(p, 0, f"{p}. 第{p}题完整题干内容。") for p in range(1, 13)]
    if scenario in {"start_conflict", "bad_start_patch"}:
        leaves.append(_block(12, 1, "本题题干的第二段。"))
    adapted = {
        "ok": True,
        "schema_version": "mineru-page-blocks-v1",
        "artifact_hash": "a" * 64,
        "artifact_sha256": "b" * 64,
        "source_artifact_id": str(uuid.uuid4()),
        "coordinate_space": "mineru-display-space-v1",
        "coordinate_transform_version": "v1",
        "pages": [{"page_no": p, "width": 1000, "height": 1400} for p in range(1, 13)],
        "page_count": 12,
        "parser": "mineru",
        "diagnostics": [],
        "blocks": leaves,
    }
    rendered_batches: list[list[int]] = []
    window_calls: list[tuple[int, int, dict | None]] = []
    patch_calls: list[str] = []
    sleeps: list[float] = []
    recorded_diags: list[tuple[str, dict]] = []

    monkeypatch.setattr(layout, "load_mineru_layout", lambda *a, **kw: adapted)
    monkeypatch.setattr(layout, "label_leaves", lambda _a: leaves)
    monkeypatch.setattr(
        layout,
        "load_frozen_model",
        lambda _db, _snap, *, purpose, images=False: SimpleNamespace(
            api_url="https://example.invalid/v1",
            api_key="k",
            model_name="m",
            temperature=0.0,
            top_p=1.0,
            max_output_tokens=8192,
            response_format="json_object",
            api_path="/chat/completions",
            timeout_seconds=120.0,
            api_style="chat_completions",
            custom_headers={},
            max_input_chars=200_000,
        ),
    )
    monkeypatch.setattr(layout, "frozen_binding_images_ok", lambda _db, _snap: (True, None))
    monkeypatch.setattr(
        layout,
        "_reference_pages",
        lambda _pdf, *, max_bytes=0, page_numbers=None: (
            rendered_batches.append(list(page_numbers or [])),
            [b"\x89PNG" for _ in (page_numbers or [])],
        )[1],
    )
    monkeypatch.setattr(
        layout,
        "_reserve_label_call",
        lambda _db, attempt, *, call_budget=None: attempt.__setitem__("external_calls", attempt.get("external_calls", 0) + 1),
    )
    monkeypatch.setattr(layout, "_current_label_attempt", lambda _db, _attempt: (None, {}))
    monkeypatch.setattr(
        layout,
        "_record_label_diagnostic",
        lambda _db, attempt, obs, stats, *, code: recorded_diags.append((code, dict(obs))),
    )
    monkeypatch.setattr(layout, "_sleep", lambda sec: sleeps.append(sec))

    def build_valid_window_payload(win, *, break_last_text: bool = False, conflicting_starts: bool = False) -> dict:
        qs = []
        for idx, b in enumerate(win.blocks):
            q_num = b["page_no"]
            if break_last_text and idx == len(win.blocks) - 1:
                tb = [{"block_id": b["id"], "segments": [{"field": "stem", "source_text": "故意缺字"}]}]
            else:
                tb = [{"block_id": b["id"], "field": "stem"}]
            if q_num == 12 and b["id"].endswith("0001"):
                owner = qs[-1]
                owner["blocks"].setdefault("question_start" if conflicting_starts else "question_body", []).append(b["id"])
                owner["text_bindings"].extend(tb)
                continue
            qs.append(
                {
                    "question_key": f"q{q_num:04d}",
                    "question_no": str(q_num),
                    "section_key": None,
                    "shared_material_keys": [],
                    "blocks": {"question_start": [b["id"]]},
                    "graphic_bindings": [],
                    "text_bindings": tb,
                }
            )
        return {
            "schema_version": LABEL_SCHEMA_VERSION_V6,
            "questions": qs,
            "shared_materials": [],
            "excluded": [],
            "unresolved": [],
        }

    w2_state = {"calls": 0}

    async def fake_request_window(model, window, pages, *, max_chars, prior_context=None, feedback=None, label_contract_version=None):
        del model, max_chars, feedback
        assert label_contract_version == LABEL_CONTRACT_SOURCE_COMPLETE
        assert len(pages) == len(window.page_numbers)
        window_calls.append((window.index, len(window.blocks), prior_context))
        if window.index == 0:
            assert prior_context is None
            return build_valid_window_payload(window)
        w2_state["calls"] += 1
        assert prior_context is not None
        assert len(prior_context["prior_questions"]) == 6
        if scenario == "rate_limit" and w2_state["calls"] == 1:
            raise httpx.HTTPStatusError("limited", request=httpx.Request("POST", "https://example.invalid"), response=httpx.Response(429))
        if scenario in {"start_conflict", "bad_start_patch"} and w2_state["calls"] == 1:
            payload = build_valid_window_payload(window, conflicting_starts=True)
            # Window 2 先在前一题暴露原文覆盖问题，修好才会继续验到最后一题的双起点。
            if scenario == "start_conflict":
                payload["questions"][0]["text_bindings"][0] = {
                    "block_id": "p7b0000", "segments": [{"field": "stem", "source_text": "故意缺字"}],
                }
            return payload
        if scenario != "rate_limit" and w2_state["calls"] > 1:
            return build_valid_window_payload(window)
        return build_valid_window_payload(window, break_last_text=True)

    async def fake_request_patch(model, patch_text: str):
        del model
        patch_calls.append(patch_text)
        req = json.loads(patch_text)
        if "start_conflict" in req:
            assert req["start_conflict"] == {
                "collection": "questions", "index": 5, "block_ids": ["p12b0000", "p12b0001"],
                "blocks": {"question_start": ["p12b0000", "p12b0001"]},
            }
            assert req["block_binding_texts"]["p12b0001"] == "本题题干的第二段。"
            fixes = {"p12b0000": {"keep_role": "question_start"}, "p12b0001": {"keep_role": "question_body"}}
            if scenario == "bad_start_patch":
                fixes["p11b0000"] = {"keep_role": "question_body"}
            return {"block_fixes": fixes}
        target = req["targets"][0]
        bid = target["blocks"]["question_start"][0]
        return {
            "patches": [
                {
                    "collection": target["collection"],
                    "index": target["index"],
                    "blocks": target["blocks"],
                    "text_bindings": target["text_bindings"] if scenario == "repeated_diagnostic" else [{"block_id": bid, "field": "stem"}],
                }
            ]
        }

    monkeypatch.setattr(layout, "_request_window_labels", fake_request_window)
    monkeypatch.setattr(layout, "_request_label_patch", fake_request_patch)

    class _DummyDB:
        def commit(self):
            pass

    attempt = {
        "job_id": uuid.uuid4(),
        "token": "tok",
        "stage_inputs": {"layout_config": mineru_layout_config(), "layout_binding": {"binding_id": str(uuid.uuid4())}},
        "route_history": [],
        "external_calls": 0,
    }

    manifest = layout._locate_mineru(_DummyDB(), attempt, b"%PDF-1.4")

    assert len(manifest["questions"]) == 12
    # 确认按窗渲染参考图（每窗 6 页，非一次 12 页）。
    assert rendered_batches == [[1, 2, 3, 4, 5, 6], [7, 8, 9, 10, 11, 12]]
    assert [c[0] for c in window_calls] == ([0, 1] if scenario == "start_conflict" else [0, 1, 1])
    assert len(patch_calls) == (2 if scenario == "start_conflict" else 1)
    assert len(sleeps) == (1 if scenario == "rate_limit" else 0)
    if scenario == "rate_limit":
        assert sleeps[0] > 0
    assert attempt["external_calls"] == 4
    assert attempt["layout_stats"]["windowed"] is True
    assert attempt["layout_stats"]["window_count"] == 2
    assert attempt["layout_stats"]["window_page_ranges"] == [[1, 6], [7, 12]]
    assert attempt["route"] == "mineru_block_labels"
    assert recorded_diags[-1][0] == "LABELS_ACCEPTED"
