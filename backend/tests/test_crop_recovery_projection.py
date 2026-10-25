"""恢复投影的合成反例：畸形模型输出必须安全降级为未分配，绝不整份抛错。"""
from __future__ import annotations

import pytest

from app.services.imports.crop_recovery_projection import project_response

START_TEXT = "1. 已知函数 f(x)=x+1，求 f(2)。"


def blocks() -> list[dict]:
    return [{"id": "p0b0", "page_no": 1, "kind": "text", "reading_order": 0, "column": None,
             "rect": [60, 120, 500, 180], "text": START_TEXT, "binding_text": START_TEXT, "label_input": True}]


def payload(*, extra_questions: list | None = None) -> dict:
    body = {
        "schema_version": "question-block-labels-v6",
        "questions": [{"question_key": "q0001", "question_no": "1", "section_key": None, "blocks": {"question_start": ["p0b0"]},
                       "text_bindings": [{"block_id": "p0b0", "segments": [{"field": "stem", "source_text": START_TEXT}]}]}],
        "shared_materials": [], "excluded": [], "unresolved": [],
    }
    if extra_questions:
        body["questions"].extend(extra_questions)
    return body


def call_project(payload_obj: dict, block_list: list[dict]) -> dict:
    # V6 线输出只有 schema/questions/shared/excluded/unresolved；来源绑定由 locate 响应边界冻结，不在模型 payload 里。
    return project_response(payload_obj, block_list)


def test_explicit_claims_and_suggestions_are_kept_for_a_valid_payload():
    result = call_project(payload(), blocks())
    assert [q["question_key"] for q in result["questions"]] == ["q0001"]
    assert result["labels"]["p0b0"]["owner_type"] == "question"
    assert result["suggestions"]["q0001"][0]["source_text"] == START_TEXT
    assert result["conflicting_block_ids"] == []


def test_excluded_and_unresolved_truthy_non_lists_are_ignored():
    body = payload()
    body["excluded"] = 3
    body["unresolved"] = {"p0b0": "truthy dict"}
    result = call_project(body, blocks())
    assert [q["question_key"] for q in result["questions"]] == ["q0001"]
    assert result["labels"]["p0b0"]["owner_type"] == "question"


def test_excluded_row_with_list_role_degrades_to_unassigned():
    body = payload()
    body["excluded"] = [{"block_id": "p0b0", "role": ["stem"], "reason": "无法判断"}]
    result = call_project(body, blocks())
    assert result["questions"] == []
    assert result["labels"]["p0b0"]["owner_type"] == "unresolved"
    assert "p0b0" in result["conflicting_block_ids"]


@pytest.mark.parametrize("owner_key", [["dup"], {"k": "v"}])
def test_duplicate_claim_with_unhashable_owner_key_is_all_unassigned(owner_key):
    duplicate = {"question_key": owner_key, "question_no": "2", "section_key": None,
                 "blocks": {"question_start": ["p0b0"]},
                 "text_bindings": [{"block_id": "p0b0", "segments": [{"field": "stem", "source_text": START_TEXT}]}]}
    result = call_project(payload(extra_questions=[duplicate]), blocks())
    assert result["questions"] == []
    assert result["suggestions"] == {}
    assert result["labels"]["p0b0"]["owner_type"] == "unresolved"
    assert result["conflicting_block_ids"] == ["p0b0"]


def test_one_bad_segment_keeps_the_independent_valid_suggestion():
    """同一块一段可信精确来源 + 一段非法前缀：合法建议保留，残文不得被静默归属。"""
    text = "1. 已知函数 f(x)=x+1，求 f(2)。备注：草稿"
    block = {**blocks()[0], "text": text, "binding_text": text}
    body = payload()
    body["questions"][0]["text_bindings"][0]["segments"] = [
        {"field": "stem", "source_text": START_TEXT},
        {"field": "stem", "source_text": "备注：草稿", "source_prefix": "1. "},
    ]
    result = call_project(body, [block])
    assert [q["question_key"] for q in result["questions"]] == ["q0001"]
    label = result["labels"]["p0b0"]
    assert (label["owner_type"], label["role"]) == ("question", "question_start")
    suggestions = result["suggestions"]["q0001"]
    kept = [item for item in suggestions if item["source_text"] == START_TEXT]
    assert len(kept) == 1
    assert (kept[0]["start"], kept[0]["end"]) == (0, len(START_TEXT))
    assert kept[0]["field"] == "stem"
    # 残文只能显式标为 unknown 或留在未分配状态，不能借用相邻 stem 字段。
    for item in suggestions:
        if item["source_text"] == "备注：草稿":
            assert item["field"] == "unknown"
    assert any(issue["code"] == "text_binding_invalid" and issue["block_id"] == "p0b0" for issue in result["issues"])
    residual = [seg for seg in (label["text_segments"] or []) if seg.get("source_text") == "备注：草稿"]
    assert all(seg["field"] == "unknown" for seg in residual)


def test_overlapping_claims_from_two_owners_are_a_conflict_without_winner():
    """同一块被两题分别认领时不得挑一个赢家：两块都保持未分配并显式冲突。"""
    second = {"question_key": "q0002", "question_no": "2", "section_key": None,
              "blocks": {"question_body": ["p0b0"]},
              "text_bindings": [{"block_id": "p0b0", "segments": [{"field": "stem", "source_text": START_TEXT}]}]}
    result = call_project(payload(extra_questions=[second]), blocks())
    assert result["questions"] == []
    assert result["suggestions"] == {}
    assert result["conflicting_block_ids"] == ["p0b0"]
    assert result["labels"]["p0b0"]["owner_type"] == "unresolved"
