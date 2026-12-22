"""五维审核结构化契约、原生 Schema、枚举同步与公开 display 投影纯单测。"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import get_args

import pytest
from pydantic import ValidationError

from app.services.imports.ai_review_contract import ReviewFailure, evaluate_response
from app.services.imports.ai_review_display import (
    REPAIR_RULES,
    Action,
    AppliedExclusions,
    DisplayField,
    DisplayStatus,
    FailureReason,
    IssueType,
    Outcome,
    ReviewDisplay,
    applied_exclusions,
    public_review_display,
)
from app.services.imports.ai_review_native_schema import transcription_v7_native_schema
from app.services.imports.ai_review_text import STRUCTURAL_FALLBACK, structural_problem
from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA
from app.services.questions.content_provenance import serialize_ai_review
from app.services.questions.review_consistency import PDF_ISSUES
from tests.test_ai_review_native_transport import assert_strict_objects
from tests.test_transcription_v4_contract import _evidence, _request
from tests.test_transcription_v5_contract import figure_request
from tests.test_transcription_v7_contract import repair, wire


def _typed_repair(value, issue_type: str, action: str):
    return {
        "issue_type": issue_type,
        "action": action,
        "value": value,
        "evidence": _evidence(),
    }


@pytest.mark.parametrize(
    ("field", "req_kwargs", "value", "issue_type", "action"),
    [
        ("stem_text", {"stem_text": "旧题干"}, "新题干", "text_incorrect", "replace"),
        ("notes_text", {}, "【标注】新注记", "text_missing", "add"),
        ("answer_text", {"answer_text": "多余答案"}, None, "text_extra", "remove"),
        (
            "options_json",
            {"options_json": {"options": [{"label": "A", "text": "1"}]}},
            {"options": [{"label": "A", "text": "1"}, {"label": "B", "text": "2"}]},
            "option_missing",
            "add",
        ),
        ("formulas", {}, [r"x^2+y^2=1"], "formula_missing", "add"),
    ],
)
def test_v7_repair_valid_issue_type_and_action(field, req_kwargs, value, issue_type, action):
    req = _request(**req_kwargs)
    data = wire(req)
    data["fields"][field] = _typed_repair(value, issue_type, action)

    decision = evaluate_response(data, req, blockers=[])
    assert decision.status == "passed"
    assert decision.corrections[field] == value
    saved = decision.response["fields"][field]
    assert saved["issue_type"] == issue_type
    assert saved["action"] == action


def test_v7_deduplication_rejects_false_positive_and_allows_real_duplicate():
    # 1. 题干单个数值替换谎报 duplicate_transcription / deduplicate 应拒绝
    req_num = _request(stem_text="已知 $x = 3$，求 $x + 1$。")
    data_num = wire(req_num)
    data_num["fields"]["stem_text"] = _typed_repair(
        "已知 $x = 5$，求 $x + 1$。",
        "duplicate_transcription",
        "deduplicate",
    )
    with pytest.raises(ReviewFailure) as exc_num:
        evaluate_response(data_num, req_num, blockers=[])
    assert exc_num.value.code == "ai_review_invalid_response"

    # 2. 选项数量未减少的 option_duplicate 应拒绝
    req_opt = _request(options_json={"options": [{"label": "A", "text": "1"}, {"label": "B", "text": "2"}]})
    data_opt = wire(req_opt)
    data_opt["fields"]["options_json"] = _typed_repair(
        {"options": [{"label": "A", "text": "1"}, {"label": "B", "text": "3"}]},
        "option_duplicate",
        "deduplicate",
    )
    with pytest.raises(ReviewFailure) as exc_opt:
        evaluate_response(data_opt, req_opt, blockers=[])
    assert exc_opt.value.code == "ai_review_invalid_response"

    # 3. 正确重复段（如第12题重复题干段）应可去重通过
    req_dup = _request(stem_text="12. 已知函数 $f(x)=x^2$。12. 已知函数 $f(x)=x^2$。")
    data_dup = wire(req_dup)
    data_dup["fields"]["stem_text"] = _typed_repair(
        "12. 已知函数 $f(x)=x^2$。",
        "duplicate_transcription",
        "deduplicate",
    )
    decision = evaluate_response(data_dup, req_dup, blockers=[])
    assert decision.status == "passed"
    assert decision.corrections == {"stem_text": "12. 已知函数 $f(x)=x^2$。"}


def test_v7_repair_valid_figure_assignment():
    req = figure_request(options={"options": [{"label": "B", "text": ""}]})
    data = wire(req)
    data["fields"]["options_json"] = _typed_repair({"options": [{"label": "A", "text": ""}]}, "option_label", "replace")
    data["fields"]["figures"] = _typed_repair(
        [{"figure_id": "f1", "role": "stem", "option_label": "A"}],
        "figure_assignment",
        "reassign",
    )

    decision = evaluate_response(data, req, blockers=["option_figure_missing", "figure_binding_unresolved"])
    assert decision.status == "passed"
    assert decision.response["fields"]["figures"]["issue_type"] == "figure_assignment"
    assert decision.response["fields"]["figures"]["action"] == "reassign"


@pytest.mark.parametrize(
    ("mutation", "field", "req_kwargs"),
    [
        ("unknown_issue_type", "stem_text", {"stem_text": "旧题干"}),
        ("unknown_action", "stem_text", {"stem_text": "旧题干"}),
        ("action_mismatch", "stem_text", {"stem_text": "旧题干"}),
        ("field_not_allowed", "stem_text", {"stem_text": "旧题干"}),
        ("missing_action", "stem_text", {"stem_text": "旧题干"}),
        ("missing_issue_type", "stem_text", {"stem_text": "旧题干"}),
        ("empty_field_not_add", "notes_text", {}),
        ("clear_field_not_remove", "answer_text", {"answer_text": "多余答案"}),
    ],
)
def test_v7_repair_rejects_unknown_and_illegal_combinations(mutation, field, req_kwargs):
    req = _request(**req_kwargs)
    data = wire(req)
    if mutation == "unknown_issue_type":
        data["fields"][field] = _typed_repair("新题干", "invented_issue", "replace")
    elif mutation == "unknown_action":
        data["fields"][field] = _typed_repair("新题干", "text_incorrect", "invented_action")
    elif mutation == "action_mismatch":
        data["fields"][field] = _typed_repair("新题干", "text_missing", "remove")
    elif mutation == "field_not_allowed":
        data["fields"][field] = _typed_repair("新题干", "option_missing", "add")
    elif mutation == "missing_action":
        payload = _typed_repair("新题干", "text_incorrect", "replace")
        del payload["action"]
        data["fields"][field] = payload
    elif mutation == "missing_issue_type":
        payload = _typed_repair("新题干", "text_incorrect", "replace")
        del payload["issue_type"]
        data["fields"][field] = payload
    elif mutation == "empty_field_not_add":
        data["fields"][field] = _typed_repair("新注记", "text_incorrect", "replace")
    elif mutation == "clear_field_not_remove":
        data["fields"][field] = _typed_repair(None, "text_incorrect", "replace")

    with pytest.raises(ReviewFailure) as exc:
        evaluate_response(data, req, blockers=[])
    assert exc.value.code == "ai_review_invalid_response"


def test_v7_repair_rejects_mixed_typed_and_untyped_repairs():
    req = _request(stem_text="旧题干")
    data = wire(req)
    data["fields"]["stem_text"] = _typed_repair("新题干", "text_incorrect", "replace")
    data["fields"]["notes_text"] = repair("【标注】注记")

    with pytest.raises(ReviewFailure) as exc:
        evaluate_response(data, req, blockers=[])
    assert exc.value.code == "ai_review_invalid_response"


@pytest.mark.parametrize(
    ("mutation", "expected_code"),
    [
        ("missing_evidence", "ai_review_invalid_response"),
        ("empty_image_ids", "ai_review_invalid_response"),
        ("blank_observation", "ai_review_invalid_response"),
        ("unknown_image_id", "ai_review_image_coverage"),
    ],
)
def test_v7_repair_rejects_missing_or_invalid_evidence(mutation, expected_code):
    req = _request(stem_text="旧题干")
    data = wire(req)
    item = _typed_repair("新题干", "text_incorrect", "replace")
    if mutation == "missing_evidence":
        del item["evidence"]
    elif mutation == "empty_image_ids":
        item["evidence"]["image_ids"] = []
    elif mutation == "blank_observation":
        item["evidence"]["observation"] = "   "
    elif mutation == "unknown_image_id":
        item["evidence"]["image_ids"] = ["not-in-request"]
    data["fields"]["stem_text"] = item

    with pytest.raises(ReviewFailure) as exc:
        evaluate_response(data, req, blockers=[])
    assert exc.value.code == expected_code


def test_v7_legacy_replay_without_issue_type_and_action_preserves_wire_shape():
    req = _request(stem_text="原题干", answer_text="多余答案")
    data = wire(req)
    data["fields"]["stem_text"] = repair("修正题干")
    data["fields"]["answer_text"] = repair(None)

    decision = evaluate_response(data, req, blockers=[])
    assert decision.status == "passed"
    assert decision.corrections == {"stem_text": "修正题干", "answer_text": None}
    assert "issue_type" not in decision.response["fields"]["stem_text"]
    assert "action" not in decision.response["fields"]["stem_text"]
    assert decision.response["fields"]["answer_text"] == {"value": None, "evidence": _evidence()}

    # live=True 时，旧 v7 未编码修复必须拒绝
    with pytest.raises(ReviewFailure) as exc:
        evaluate_response(data, req, blockers=[], live=True)
    assert exc.value.code == "ai_review_invalid_response"


def test_v7_live_accepts_typed_repair():
    req = _request(stem_text="旧题干")
    data = wire(req)
    data["fields"]["stem_text"] = _typed_repair("新题干", "text_incorrect", "replace")

    decision = evaluate_response(data, req, blockers=[], live=True)
    assert decision.status == "passed"
    assert decision.corrections == {"stem_text": "新题干"}


def test_native_schema_projects_repair_rules_strictly():
    schema = transcription_v7_native_schema()
    assert_strict_objects(schema)

    observations = schema["$defs"]["Observations"]["properties"]
    for field, node in observations.items():
        repair_branches = [
            branch for branch in node["anyOf"]
            if isinstance(branch, dict) and "issue_type" in branch.get("properties", {})
        ]
        assert len(repair_branches) == 1
        repair_branch = repair_branches[0]
        props = repair_branch["properties"]
        assert set(repair_branch["required"]) == set(props)
        assert {"value", "evidence", "issue_type", "action"}.issubset(props)

        expected_issues = [kind for kind, (fields, _) in REPAIR_RULES.items() if field in fields]
        expected_actions = sorted({
            act for kind, (fields, actions) in REPAIR_RULES.items() if field in fields for act in actions
        })
        assert props["issue_type"] == {"type": "string", "enum": expected_issues}
        assert props["action"] == {"type": "string", "enum": expected_actions}

    stripped = transcription_v7_native_schema(allow_exclusions=False, check_solution_figure=False, presentation=False)
    assert_strict_objects(stripped)
    assert "figure_exclusions" not in stripped["properties"]
    assert "solution_figure_required" not in stripped["properties"]
    assert "figure_anchors" not in stripped["properties"]
    assert "teaching_sections" not in stripped["properties"]

    with_pres = transcription_v7_native_schema(presentation=True)
    assert_strict_objects(with_pres)
    assert "figure_anchors" in with_pres["properties"]
    assert "teaching_sections" in with_pres["properties"]


def test_display_enum_sync_and_optional_frontend_parity():
    scripts_dir = Path(__file__).resolve().parents[1] / "scripts"
    if str(scripts_dir) not in sys.path:
        sys.path.insert(0, str(scripts_dir))
    import sync_ai_review_display

    rendered = sync_ai_review_display.render()
    for name, enum_type in (
        ("statuses", DisplayStatus),
        ("fields", DisplayField),
        ("issues", IssueType),
        ("actions", Action),
        ("outcomes", Outcome),
        ("failureReasons", FailureReason),
    ):
        assert f"export const {name} = {json.dumps(get_args(enum_type))} as const" in rendered
    for issue, rule in REPAIR_RULES.items():
        assert f"  {issue}: {json.dumps(rule)}," in rendered

    if sync_ai_review_display.TARGET.is_file():
        assert sync_ai_review_display.TARGET.read_text() == rendered


def _exclusion_request_and_figures():
    req = _request(stem_text="已知如图")
    req["source_context"]["pipeline_version"] = "mineru-region-v1"
    req["bundle"]["parts"] = [{"part_id": "p1", "role": "question", "image_sha256": "0" * 64}]
    req["images"][0]["sha256"] = "0" * 64
    req["bundle"]["figure_assets"] = [
        {"figure_id": "f1", "kind": "stem_figure", "artifact_id": "a1", "source_part_id": "p1", "sha256": "1" * 64},
        {"figure_id": "f2", "kind": "stem_figure", "artifact_id": "a2", "source_part_id": "p1", "sha256": "2" * 64},
    ]
    req["candidate"]["figures"] = [
        {"figure_id": "f1", "artifact_id": "a1", "role": "stem", "option_label": None},
        {"figure_id": "f2", "artifact_id": "a2", "role": "stem", "option_label": None},
    ]
    req["images"].extend([
        {"image_id": "figure:f1", "role": "figure:p1", "sha256": "1" * 64, "mime_type": "image/png"},
        {"image_id": "figure:f2", "role": "figure:p1", "sha256": "2" * 64, "mime_type": "image/png"},
    ])
    excluded_figures = [
        {"figure_id": "f1", "artifact_id": "a1", "role": "stem", "option_label": None},
        {
            "figure_id": "f2",
            "artifact_id": "a2",
            "role": "stem",
            "option_label": None,
            "duplicate_of": "a1",
            "duplicate_reason": "重复配图",
            "duplicate_origin": "ai_review",
        },
    ]
    return req, excluded_figures


def test_applied_exclusions_requires_actual_delta_and_proof():
    req, excluded_figures = _exclusion_request_and_figures()
    op = {
        "figure_id": "f2",
        "kept_figure_id": "f1",
        "has_additions": False,
        "evidence": {"image_ids": ["figure:f2", "figure:f1"], "observation": "f2 与 f1 完全重复"},
        "reason": "重复配图",
    }
    # 无实际变化时返回 None
    assert applied_exclusions(req, req["candidate"]["figures"], [op]) is None

    # 有实际排除变化时返回强校验后的 AppliedExclusions
    applied = applied_exclusions(req, excluded_figures, [op])
    # prior 0 个排除, final 1 个排除 => before=2, after=1
    assert applied is not None
    validated = AppliedExclusions.model_validate(applied)
    assert validated.before == 2 and validated.after == 1
    assert len(validated.pairs) == 1 and validated.pairs[0].figure_id == "f2"

    # 缺少配图证据（只给了一张图）应拒绝
    with pytest.raises(ValidationError):
        AppliedExclusions.model_validate({
            "before": 2,
            "after": 1,
            "pairs": [{
                "figure_id": "f2",
                "kept_figure_id": "f1",
                "has_additions": False,
                "evidence": {"image_ids": ["figure:f2"], "observation": "缺保留图证据"},
            }],
        })


def _base_record(*, status: str = "passed", stem_text: str = "原题干", result: dict | None = None, validated: dict | None = None):
    req = _request(stem_text=stem_text)
    return {
        "schema": "question-ai-review-v1",
        "response_schema": TRANSCRIPTION_V7_SCHEMA,
        "status": status,
        "bundle_hash": req["bundle_hash"],
        "input_content_hash": req["input_content_hash"],
        "content_hash": req["input_content_hash"],
        "reviewed_at": "2026-12-14T00:00:00Z",
        "issues": [],
        "checks": {
            "source_completeness": {"status": "passed", "evidence": "完整", "image_ids": ["page:1"]},
            "transcription": {"status": "passed", "evidence": "一致", "image_ids": ["page:1"]},
        },
        "_original_content": req["candidate"],
        "_primary_content": req["candidate"],
        "_validated_response": validated or wire(req),
        **({"result": result} if result is not None else {}),
    }


def test_serialize_ai_review_display_passed_corrected_needs_review_failed_stale():
    # 1. passed
    passed_rec = _base_record(status="passed")
    passed_view = serialize_ai_review(passed_rec)
    assert "failure_reason" not in passed_view["display"]
    passed_display = ReviewDisplay.model_validate(passed_view["display"])
    assert passed_display.status == "passed"
    assert passed_display.failure_reason is None
    assert all(item.outcome == "verified" for item in passed_display.items)

    # 2. corrected with before/after actual proof
    req = _request(stem_text="旧题干")
    data = wire(req)
    data["fields"]["stem_text"] = _typed_repair("新题干", "text_incorrect", "replace")
    decision = evaluate_response(data, req, blockers=[])
    corrected_rec = _base_record(status="passed", stem_text="旧题干", result=decision.result, validated=decision.response)
    corrected_rec["content_hash"] = "new-hash"
    corrected_view = serialize_ai_review(corrected_rec)
    assert "failure_reason" not in corrected_view["display"]
    corrected_display = ReviewDisplay.model_validate(corrected_view["display"])
    assert corrected_display.status == "corrected"
    applied_items = [item for item in corrected_display.items if item.outcome == "applied"]
    assert len(applied_items) == 1
    assert applied_items[0].field == "stem_text"
    assert applied_items[0].issue_type == "text_incorrect"
    assert applied_items[0].action == "replace"
    assert applied_items[0].before == "旧题干"
    assert applied_items[0].after == "新题干"
    assert applied_items[0].evidence is not None

    # 3. needs_review
    needs_rec = _base_record(status="needs_review")
    needs_rec["issues"] = [{"code": "ambiguous", "message": "字迹模糊"}]
    needs_view = serialize_ai_review(needs_rec)
    assert "failure_reason" not in needs_view["display"]
    needs_display = ReviewDisplay.model_validate(needs_view["display"])
    assert needs_display.status == "needs_review"
    assert any(item.outcome == "unresolved" for item in needs_display.items)

    # 4. failed
    failed_rec = _base_record(status="failed")
    failed_rec["issues"] = [{"code": "ai_review_timeout", "message": "超时"}]
    failed_view = serialize_ai_review(failed_rec)
    failed_display = ReviewDisplay.model_validate(failed_view["display"])
    assert failed_display.status == "failed"
    assert failed_display.failure_reason == "timeout"
    assert failed_display.items == []

    # 5. stale (content_changed)
    stale_rec = _base_record(status="stale")
    stale_rec["stale_reason"] = "content_changed"
    stale_view = serialize_ai_review(stale_rec)
    assert "failure_reason" not in stale_view["display"]
    stale_display = ReviewDisplay.model_validate(stale_view["display"])
    assert stale_display.status == "stale"
    assert stale_display.stale_reason == "content_changed"


def test_serialize_ai_review_display_structural_gates_keep_server_detail_per_item():
    # 真实英语阅读题记录：二审已通过，仍有多项结构门禁；每项须单列服务端说明，通用兜底不重复列出。
    rec = _base_record(status="needs_review")
    rec["issues"] = [
        {"code": "ai_review_structural_gate", "message": STRUCTURAL_FALLBACK},
        {"code": "ai_review_structural_gate", "message": structural_problem("cross_source_ownership_unresolved")},
        {"code": "ai_review_structural_gate", "message": structural_problem("shared_material_missing")},
        {"code": "figure_binding", "message": "MODEL_OBSERVATION_TEXT"},
        {"code": "missing_figure", "message": PDF_ISSUES["missing_figure"]},
        {"code": "option_figure_invalid", "message": "被改写的提示"},
    ]
    rec["post_repair_verification"] = {"triggered": True, "verified": True, "reasons": ["primary_review_uncertain"], "issues": []}
    display = ReviewDisplay.model_validate(serialize_ai_review(rec)["display"])

    gates = [item for item in display.items if item.code == "ai_review_structural_gate"]
    assert [item.detail for item in gates] == [
        "跨来源片段归属无法唯一证明，请人工核对",
        "题目缺少所依赖的共享背景或语篇词库材料，请人工核对",
    ]
    by_code = {item.code: item for item in display.items if item.code}
    assert by_code["missing_figure"].detail == PDF_ISSUES["missing_figure"]
    assert by_code["figure_binding"].detail is None
    assert by_code["option_figure_invalid"].detail is None
    assert display.status == "needs_review"


def test_serialize_ai_review_display_keeps_lone_structural_fallback():
    rec = _base_record(status="needs_review")
    rec["issues"] = [{"code": "ai_review_structural_gate", "message": STRUCTURAL_FALLBACK}]
    display = ReviewDisplay.model_validate(serialize_ai_review(rec)["display"])
    assert [item.detail for item in display.items if item.code == "ai_review_structural_gate"] == [STRUCTURAL_FALLBACK]

def test_serialize_ai_review_display_history_does_not_guess_issue_type():
    req = _request(stem_text="旧题干")
    data = wire(req)
    data["fields"]["stem_text"] = repair("新题干")
    decision = evaluate_response(data, req, blockers=[])
    rec = _base_record(status="passed", stem_text="旧题干", result=decision.result, validated=decision.response)
    rec["content_hash"] = "updated-hash"

    view = serialize_ai_review(rec)
    display = ReviewDisplay.model_validate(view["display"])
    assert display.status == "corrected"
    applied = [item for item in display.items if item.outcome == "applied"]
    assert len(applied) == 1
    assert applied[0].field == "stem_text"
    assert applied[0].issue_type is None
    assert applied[0].before == "旧题干"
    assert applied[0].after == "新题干"


def test_serialize_ai_review_display_secondary_rejected_proposals():
    req = _request(stem_text="旧题干")
    data = wire(req)
    data["fields"]["stem_text"] = _typed_repair("建议题干", "text_incorrect", "replace")
    rec = _base_record(status="needs_review", stem_text="旧题干", result=None, validated=data)
    rec["post_repair_verification"] = {
        "triggered": True,
        "verified": False,
        "reasons": ["stem_text"],
        "issues": [{"code": "rejected", "field": "stem_text", "message": "与原图不符"}],
        "failure_kind": "rejected",
    }

    view = serialize_ai_review(rec)
    display = ReviewDisplay.model_validate(view["display"])
    assert display.status == "needs_review"
    proposed = [item for item in display.items if item.field == "stem_text"]
    assert proposed
    assert all(item.outcome == "rejected" for item in proposed)
    assert all("before" not in item.model_fields_set and "after" not in item.model_fields_set for item in proposed)


def test_serialize_ai_review_display_applied_exclusions_and_missing_proof_guard():
    req = _request(stem_text="已知如图")
    data = wire(req)
    data["figure_exclusions"] = [{
        "figure_id": "f2",
        "kept_figure_id": "f1",
        "has_additions": False,
        "evidence": {"image_ids": ["figure:f2", "figure:f1"], "observation": "f2 为 f1 重复图"},
        "reason": "重复图",
    }]

    # 独立核实通过且有 _applied_figure_exclusions 凭证时，展示已应用的 exclude_figure
    rec_with_proof = _base_record(status="passed", validated=data)
    rec_with_proof["post_repair_verification"] = {
        "triggered": True,
        "verified": True,
        "reasons": ["figure_exclusions"],
        "issues": [],
    }
    rec_with_proof["_applied_figure_exclusions"] = {
        "before": 2,
        "after": 1,
        "pairs": [{
            "figure_id": "f2",
            "kept_figure_id": "f1",
            "has_additions": False,
            "evidence": {"image_ids": ["figure:f2", "figure:f1"], "observation": "f2 为 f1 重复图"},
        }],
    }
    view_with_proof = serialize_ai_review(rec_with_proof)
    display_with_proof = ReviewDisplay.model_validate(view_with_proof["display"])
    assert display_with_proof.status == "corrected"
    excl_items = [item for item in display_with_proof.items if item.action == "exclude_figure"]
    assert len(excl_items) == 1
    assert excl_items[0].outcome == "applied"
    assert excl_items[0].issue_type == "figure_duplicate"
    assert excl_items[0].figure_id == "f2"
    assert excl_items[0].kept_figure_id == "f1"
    assert excl_items[0].before == 2 and excl_items[0].after == 1

    # 仅有初审提议与二审通过、但缺 _applied_figure_exclusions 凭证时，禁止伪造 applied
    rec_no_proof = _base_record(status="passed", validated=data)
    rec_no_proof["post_repair_verification"] = {
        "triggered": True,
        "verified": True,
        "reasons": ["figure_exclusions"],
        "issues": [],
    }
    view_no_proof = serialize_ai_review(rec_no_proof)
    display_no_proof = ReviewDisplay.model_validate(view_no_proof["display"])
    assert not any(
        item.action == "exclude_figure" and item.outcome == "applied"
        for item in display_no_proof.items
    )


def test_serialize_ai_review_display_review_only_never_shows_applied():
    req = _request(stem_text="旧题干")
    data = wire(req)
    data["fields"]["stem_text"] = _typed_repair("建议题干", "text_incorrect", "replace")
    decision = evaluate_response(data, req, blockers=[])

    # 仅审核未写入：保留 decision.result 中模拟的 applied_corrections 原样传入，验证 serialize_ai_review 能消除假应用
    assert decision.result["applied_corrections"]
    rec = _base_record(status="needs_review", stem_text="旧题干", result=decision.result, validated=decision.response)
    rec["issues"] = [{"code": "ai_review_correction_requires_human", "message": "仅审核不自动写入"}]

    view = serialize_ai_review(rec)
    assert view["result"]["applied_corrections"] == []
    display = ReviewDisplay.model_validate(view["display"])
    assert display.status == "needs_review"
    assert not any(item.outcome == "applied" for item in display.items)
    assert any(item.field == "stem_text" and item.outcome == "pending" for item in display.items)


def test_serialize_ai_review_display_material_source_incomplete_blocks_typed_repair():
    req = _request(stem_text="旧题干")
    data = wire(req)
    data["material"] = {"problem": "source_incomplete", "evidence": _evidence()}
    data["fields"]["stem_text"] = _typed_repair("新题干", "text_incorrect", "replace")
    decision = evaluate_response(data, req, blockers=[])
    assert decision.status == "needs_review"
    assert decision.corrections == {}

    rec = _base_record(status="needs_review", stem_text="旧题干", result=decision.result, validated=decision.response)
    view = serialize_ai_review(rec)
    display = ReviewDisplay.model_validate(view["display"])
    assert display.status == "needs_review"
    stem_items = [item for item in display.items if item.field == "stem_text"]
    assert len(stem_items) == 1
    assert stem_items[0].outcome == "pending"
    assert stem_items[0].issue_type == "text_incorrect"
    assert stem_items[0].action == "replace"
    assert stem_items[0].evidence is not None
    assert "before" not in stem_items[0].model_fields_set
    assert "after" not in stem_items[0].model_fields_set


def test_serialize_ai_review_display_figure_exclusions_only_secondary_outcomes_and_dedup():
    req, _ = _exclusion_request_and_figures()
    data = wire(req)
    excl_f2 = {
        "figure_id": "f2",
        "kept_figure_id": "f1",
        "has_additions": False,
        "evidence": {"image_ids": ["figure:f2", "figure:f1"], "observation": "f2 为 f1 重复图"},
        "reason": "重复图",
    }
    data["figure_exclusions"] = [excl_f2]

    # 1. 只有 figure_exclusions 且二审否决时，提供 rejected 图对
    rec_rejected = _base_record(status="needs_review", validated=data)
    rec_rejected["_original_content"] = req["candidate"]
    rec_rejected["_bundle"] = req["bundle"]
    rec_rejected["post_repair_verification"] = {
        "triggered": True,
        "verified": False,
        "reasons": ["figure_exclusions"],
        "issues": [{"code": "rejected", "field": "figures", "message": "并非重复图"}],
        "failure_kind": "rejected",
    }
    view_rejected = serialize_ai_review(rec_rejected)
    display_rejected = ReviewDisplay.model_validate(view_rejected["display"])
    assert display_rejected.status == "needs_review"
    rejected_pairs = [i for i in display_rejected.items if i.action == "exclude_figure"]
    assert len(rejected_pairs) == 1
    assert rejected_pairs[0].outcome == "rejected"
    assert rejected_pairs[0].figure_id == "f2" and rejected_pairs[0].kept_figure_id == "f1"

    # 2. 只有 figure_exclusions 且二审超时时，提供 pending 图对
    rec_timeout = _base_record(status="needs_review", validated=data)
    rec_timeout["_original_content"] = req["candidate"]
    rec_timeout["_bundle"] = req["bundle"]
    rec_timeout["post_repair_verification"] = {
        "triggered": True,
        "verified": False,
        "reasons": ["figure_exclusions"],
        "issues": [],
        "failure_code": "ai_review_timeout",
        "failure_kind": "technical",
    }
    view_timeout = serialize_ai_review(rec_timeout)
    display_timeout = ReviewDisplay.model_validate(view_timeout["display"])
    assert display_timeout.status == "needs_review"
    pending_pairs = [i for i in display_timeout.items if i.action == "exclude_figure"]
    assert len(pending_pairs) == 1
    assert pending_pairs[0].outcome == "pending"
    assert pending_pairs[0].figure_id == "f2" and pending_pairs[0].kept_figure_id == "f1"

    # 3. 原有已排除图对与本次已实际应用图对，均不重复作为待确认输出
    rec_dedup = _base_record(status="needs_review", validated=data)
    rec_dedup["_original_content"] = {
        **req["candidate"],
        "figures": [
            {"figure_id": "f1", "artifact_id": "a1", "role": "stem", "option_label": None},
            {"figure_id": "f2", "artifact_id": "a2", "role": "stem", "option_label": None, "duplicate_of": "a1"},
        ],
    }
    rec_dedup["_bundle"] = req["bundle"]
    rec_dedup["post_repair_verification"] = rec_timeout["post_repair_verification"]
    view_existing = serialize_ai_review(rec_dedup)
    display_existing = ReviewDisplay.model_validate(view_existing["display"])
    assert not any(i.action == "exclude_figure" and i.outcome in {"pending", "rejected"} for i in display_existing.items)

    rec_applied = _base_record(status="needs_review", validated=data)
    rec_applied["_original_content"] = req["candidate"]
    rec_applied["_bundle"] = req["bundle"]
    rec_applied["post_repair_verification"] = rec_timeout["post_repair_verification"]
    rec_applied["_applied_figure_exclusions"] = {
        "before": 2,
        "after": 1,
        "pairs": [{
            "figure_id": "f2",
            "kept_figure_id": "f1",
            "has_additions": False,
            "evidence": {"image_ids": ["figure:f2", "figure:f1"], "observation": "f2 为 f1 重复图"},
        }],
    }
    view_applied = serialize_ai_review(rec_applied)
    display_applied = ReviewDisplay.model_validate(view_applied["display"])
    excl_applied = [i for i in display_applied.items if i.action == "exclude_figure"]
    assert len(excl_applied) == 1 and excl_applied[0].outcome == "applied"


def test_serialize_ai_review_display_preserves_applied_exclusions_when_secondary_rejects_text():
    req = _request(stem_text="旧题干")
    data = wire(req)
    data["fields"]["stem_text"] = _typed_repair("建议题干", "text_incorrect", "replace")
    data["figure_exclusions"] = [{
        "figure_id": "f2",
        "kept_figure_id": "f1",
        "has_additions": False,
        "evidence": {"image_ids": ["figure:f2", "figure:f1"], "observation": "f2 为 f1 重复图"},
        "reason": "重复图",
    }]

    rec = _base_record(status="needs_review", stem_text="旧题干", result=None, validated=data)
    rec["post_repair_verification"] = {
        "triggered": True,
        "verified": False,
        "reasons": ["stem_text"],
        "issues": [{"code": "rejected", "field": "stem_text", "message": "题干与原图不符"}],
        "failure_kind": "rejected",
    }
    rec["_applied_figure_exclusions"] = {
        "before": 2,
        "after": 1,
        "pairs": [{
            "figure_id": "f2",
            "kept_figure_id": "f1",
            "has_additions": False,
            "evidence": {"image_ids": ["figure:f2", "figure:f1"], "observation": "f2 为 f1 重复图"},
        }],
    }

    view = serialize_ai_review(rec)
    display = ReviewDisplay.model_validate(view["display"])
    assert display.status == "needs_review"
    assert any(
        item.field == "stem_text" and item.outcome == "rejected"
        and item.issue_type == "text_incorrect" and item.action == "replace"
        for item in display.items
    )
    assert any(
        item.action == "exclude_figure" and item.outcome == "applied"
        and item.figure_id == "f2" and item.kept_figure_id == "f1"
        for item in display.items
    )


def test_serialize_ai_review_display_resolved_confirmed_issue_does_not_turn_needs_review():
    req = figure_request(options={"options": [{"label": "B", "text": ""}]})
    data = wire(req)
    data["fields"]["options_json"] = _typed_repair({"options": [{"label": "A", "text": ""}]}, "option_label", "replace")
    data["fields"]["figures"] = _typed_repair(
        [{"figure_id": "f1", "role": "stem", "option_label": "A"}],
        "figure_assignment",
        "reassign",
    )
    decision = evaluate_response(data, req, blockers=["option_figure_missing", "figure_binding_unresolved"])
    assert decision.status == "passed"
    result = json.loads(json.dumps(decision.result))
    result["issues"] = [{
        "code": "figure_binding",
        "field": "figure_correspondence",
        "certainty": "confirmed",
        "affected_fields": ["figures"],
        "resolved_by": ["figures"],
        "message": "配图归属已修正",
        "evidence": _evidence(),
    }]

    rec = _base_record(status="passed", result=result, validated=decision.response)
    rec["content_hash"] = "updated-hash"
    view = serialize_ai_review(rec)
    display = ReviewDisplay.model_validate(view["display"])
    assert display.status == "corrected"
    assert not any(item.outcome in {"pending", "unresolved", "rejected"} for item in display.items)


@pytest.mark.parametrize("status", ["passed", "corrected", "needs_review", "stale"])
def test_review_display_rejects_failure_reason_when_not_failed(status):
    items = (
        [{"field": "stem_text", "outcome": "applied", "action": "replace", "before": "a", "after": "b", "evidence": _evidence()}]
        if status == "corrected"
        else []
    )
    with pytest.raises(ValidationError, match="只有失败记录可声明失败原因"):
        ReviewDisplay.model_validate({"status": status, "items": items, "failure_reason": "timeout"})


def test_review_display_rejects_unknown_failure_reason():
    with pytest.raises(ValidationError):
        ReviewDisplay.model_validate({"status": "failed", "items": [], "failure_reason": "unknown_reason"})


@pytest.mark.parametrize(
    ("code", "message", "expected_reason"),
    [
        ("ai_review_invalid_response", "AI 审核生成的修正内容存在 LaTeX 语法未闭合，请人工核对", "latex_invalid"),
        ("ai_review_invalid_response", "AI 审核生成的修正内容包含非法控制字符，请人工核对", "latex_invalid"),
        ("ai_review_invalid_response", "AI 审核生成的修正内容包含疑似误转义的 LaTeX 命令，请人工核对", "latex_invalid"),
        ("ai_review_invalid_response", "AI 审核返回格式不完整或无效，请人工核对", "response_invalid"),
        ("ai_review_identity_mismatch", "AI 审核结果与当前题目或材料不一致", "response_invalid"),
        ("ai_review_image_coverage", "AI 审核未核对全部来源图片", "response_invalid"),
        ("ai_review_generation_forbidden", "图文审核不能自动生成答案或解析，请人工核对", "response_invalid"),
        ("ai_review_post_repair_verify_invalid", "修后二轮复核返回格式无效，已转人工核对", "response_invalid"),
        ("ai_review_post_repair_verify_mismatch", "修后二轮复核与当前题目标识不一致，已转人工核对", "response_invalid"),
        ("ai_review_post_repair_verify_coverage", "修后二轮复核未覆盖全部送审图片，已转人工核对", "response_invalid"),
        ("ai_review_timeout", "AI 审核调用超时，请人工核对；其他题目继续审核", "timeout"),
        ("secondary_review_timeout", "独立二审调用超时", "timeout"),
        ("timeout", "调用超时", "timeout"),
        ("ai_review_call_failed", "AI 审核网络调用失败，请人工核对；其他题目继续审核", "service_error"),
        ("secondary_review_call_failed", "独立二审调用失败", "service_error"),
        ("ai_review_internal_error", "AI 审核执行异常，请人工核对并检查服务", "service_error"),
        ("ai_review_receipt_unknown", "审核已预占、已收结果或送达不明，未重复发送", "service_error"),
        ("ai_review_interrupted", "审核中断", "service_error"),
        ("ai_review_model_unavailable", "冻结的独立审核模型已不存在或停用", "model_unavailable"),
        ("ai_review_config_invalid", "AI 审核调用配置无效，请检查配置", "model_unavailable"),
        ("secondary_review_unavailable", "二次审核模型不可用", "model_unavailable"),
        ("secondary_review_unconfigured", "二次审核未启用，已转人工核对", "model_unavailable"),
        ("secondary_review_disabled", "二次审核已禁用", "model_unavailable"),
        ("secondary_review_model_unavailable", "二次审核模型不可用", "model_unavailable"),
        ("ai_review_budget_exhausted", "本题审核调用次数已用尽，请人工核对", "budget_exhausted"),
        ("ai_review_source_missing", "本题没有完整的来源图片", "source_invalid"),
        ("ai_review_source_invalid", "审核来源图片缺失、过大或摘要不符", "source_invalid"),
        ("ai_review_source_too_large", "本题全部审核图片超过容量限制，请人工核对", "source_invalid"),
        ("ai_review_input_too_large", "本题完整审核输入超过冻结容量限制，请人工核对", "source_invalid"),
        ("ai_review_post_repair_verify_input_too_large", "修后二轮复核输入超过冻结容量限制，已转人工核对", "source_invalid"),
        ("ai_review_source_changed", "审核期间来源材料发生变化，请人工核对", "source_invalid"),
        ("ai_review_post_repair_verify_failed", "二次审核未通过，已转人工核对", "secondary_failed"),
    ],
)
def test_serialize_ai_review_display_failed_classifies_reason_without_dummy_items(code, message, expected_reason):
    rec = _base_record(status="failed")
    rec["issues"] = [{"code": code, "message": message}]
    view = serialize_ai_review(rec)
    display = ReviewDisplay.model_validate(view["display"])
    assert display.status == "failed"
    assert display.failure_reason == expected_reason
    assert display.items == []


def test_serialize_ai_review_display_failed_keeps_real_structured_items_and_omits_unknown_reason():
    # 命中 _ISSUES 的真实结构问题应保留条目，并同时给出结构化失败原因
    rec = _base_record(status="failed")
    rec["issues"] = [{"code": "ai_review_figure_mapping_incomplete", "message": "配图映射不确定，不能自动确认"}]
    view = serialize_ai_review(rec)
    display = ReviewDisplay.model_validate(view["display"])
    assert display.status == "failed"
    assert display.failure_reason == "response_invalid"
    assert len(display.items) == 1
    assert display.items[0].field == "figures"
    assert display.items[0].issue_type == "figure_assignment"
    assert display.items[0].outcome == "unresolved"

    # 未知错误码不猜测 failure_reason，且不往 items 塞空兜底条目
    unknown_rec = _base_record(status="failed")
    unknown_rec["issues"] = [{"code": "legacy_unknown_error", "message": "未知失败"}]
    unknown_view = serialize_ai_review(unknown_rec)
    assert "failure_reason" not in unknown_view["display"]
    unknown_display = ReviewDisplay.model_validate(unknown_view["display"])
    assert unknown_display.status == "failed"
    assert unknown_display.failure_reason is None
    assert unknown_display.items == []


def test_serialize_ai_review_display_failed_secondary_technical_modes():
    # 1. 二审技术异常带具体 failure_code 且无初审提议字段：不塞空 DisplayItem
    rec_timeout = _base_record(status="failed")
    rec_timeout["issues"] = [{"code": "ai_review_post_repair_verify_failed", "message": "二次审核未通过：超时"}]
    rec_timeout["post_repair_verification"] = {
        "triggered": True,
        "verified": False,
        "reasons": ["solution_figure_found"],
        "issues": [],
        "failure_code": "ai_review_timeout",
        "failure_kind": "technical",
    }
    view_timeout = serialize_ai_review(rec_timeout)
    display_timeout = ReviewDisplay.model_validate(view_timeout["display"])
    assert display_timeout.status == "failed"
    assert display_timeout.failure_reason == "timeout"
    assert display_timeout.items == []

    # 2. 二审技术异常无更具体 failure_code 且无初审提议：回落 secondary_failed 且 items 为空
    rec_generic = _base_record(status="failed")
    rec_generic["issues"] = [{"code": "ai_review_post_repair_verify_failed", "message": "二次审核未通过"}]
    rec_generic["post_repair_verification"] = {
        "triggered": True,
        "verified": False,
        "reasons": ["large_rewrite:stem_text"],
        "issues": [],
        "failure_kind": "technical",
    }
    view_generic = serialize_ai_review(rec_generic)
    display_generic = ReviewDisplay.model_validate(view_generic["display"])
    assert display_generic.status == "failed"
    assert display_generic.failure_reason == "secondary_failed"
    assert display_generic.items == []

    # 3. 二审技术异常前初审已有具体字段提议 + 真实结构问题：保留真实条目，跳过纯故障码
    req = _request(stem_text="旧题干")
    data = wire(req)
    data["fields"]["stem_text"] = _typed_repair("建议题干", "text_incorrect", "replace")
    rec_proposed = _base_record(status="failed", stem_text="旧题干", validated=data)
    rec_proposed["issues"] = [
        {"code": "ai_review_structural_gate", "message": "题目结构有疑问"},
        {"code": "ai_review_post_repair_verify_failed", "message": "二次审核未通过：模型不可用"},
    ]
    rec_proposed["post_repair_verification"] = {
        "triggered": True,
        "verified": False,
        "reasons": ["large_rewrite:stem_text"],
        "issues": [],
        "failure_code": "secondary_review_unavailable",
        "failure_kind": "technical",
    }
    view_proposed = serialize_ai_review(rec_proposed)
    display_proposed = ReviewDisplay.model_validate(view_proposed["display"])
    assert display_proposed.status == "failed"
    assert display_proposed.failure_reason == "model_unavailable"
    assert any(
        item.field == "stem_text" and item.issue_type == "text_incorrect"
        and item.action == "replace" and item.outcome == "pending"
        for item in display_proposed.items
    )
    assert any(
        item.issue_type == "structure_inconsistent" and item.code == "ai_review_structural_gate"
        for item in display_proposed.items
    )
    assert all(item.code != "ai_review_post_repair_verify_failed" for item in display_proposed.items)
    assert all(item.field is not None or item.issue_type is not None for item in display_proposed.items)


def test_public_review_display_corrupted_record_fallback():
    # 非 stale 损坏记录兜底返回 items=[] + failure_reason="record_invalid"
    broken_non_stale = public_review_display({"result": {"broken": True}}, {"status": "passed"})
    assert broken_non_stale == {"status": "failed", "items": [], "failure_reason": "record_invalid"}
    ReviewDisplay.model_validate(broken_non_stale)

    unknown_status = public_review_display({}, {"status": "unexpected"})
    assert unknown_status == {"status": "failed", "items": [], "failure_reason": "record_invalid"}
    ReviewDisplay.model_validate(unknown_status)

    # stale 损坏记录保持原状（不声明 failure_reason）
    broken_stale = public_review_display({"result": {"broken": True}}, {"status": "stale"})
    assert broken_stale == {
        "status": "stale",
        "items": [{"outcome": "unresolved", "action": "none", "code": "invalid_review_record"}],
    }
    assert "failure_reason" not in broken_stale
    ReviewDisplay.model_validate(broken_stale)
