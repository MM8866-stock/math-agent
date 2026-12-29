"""ZJW 解析 V7 整栏纠错、独立复核、历史兼容与显式重审回归测试。"""

from copy import deepcopy

import pytest

from app.models import CandidateStatus
from app.services.imports import ai_review
from app.services.imports.ai_review_contract import ReviewFailure, ReviewReason
from app.services.imports.ai_review_resolution import verification_reasons
from app.services.imports.ai_review_safeguards import (
    POST_REPAIR_VERIFY_SCHEMA,
    ZJW_ANSWER_LAYOUT,
    evaluate_verification_response,
    verification_expectations,
)
from app.services.imports.ai_review_transcription_v7 import (
    TRANSCRIPTION_V7_SCHEMA,
    TranscriptionV7Response,
    ZJW_TEXT_ACTIONS,
    evaluate_transcription_v7_response,
)
from app.services.questions.source_review import content_hash_of
from tests.test_ai_review_zjw_flow import _zjw_v7_response
from tests.test_zjw_reference_review import POLICY, _extract, _gate, _observation, frozen as frozen
from tests.test_zjw_solution_batches import db as db
from tests.test_zjw_solution_figure_detection import SOLUTION
from tests.test_zjw_solution_mineru import _block


def _answer_observation(field: str, **value) -> dict:
    return {field: {**value, "evidence": {"image_ids": ["part:answer"], "observation": "原图末行与转写内容有差异"}}}


def _verified_for(request: dict) -> dict:
    ids = request.get("expected_solution_figure_ids", [])
    return {
        "schema_version": request["schema"],
        "echo_token": request["echo_token"],
        "verified": True,
        "issues": [],
        "checked_fields": list(request["checked_fields"]),
        "inspected_image_ids": [item["image_id"] for item in request["images"]],
        "solution_figure_ids": ids,
        "solution_figures": "complete" if ids else "none",
        "reference_equivalences": [
            {
                "field": field,
                "image_id": "part:answer",
                "observation": "已核对原图，表述与排版差异不改变原意",
            }
            for field in request.get("reference_fields", [])
        ],
    }


def _set_max_attempts(db, job, max_attempts: int) -> None:
    cfg = deepcopy(job.stage_inputs)
    cfg["ai_review"]["binding"]["request_parameters"] = {
        **(cfg["ai_review"]["binding"].get("request_parameters") or {}),
        "max_attempts": max_attempts,
    }
    job.stage_inputs = cfg
    db.commit()


def test_v7_live_nonempty_solution_rejects_add_remove_fragment_and_recovers(db, frozen, monkeypatch):
    job, [candidate] = _extract(db, monkeypatch, frozen, [_block("text", 0)])
    _set_max_attempts(db, job, 2)
    prompts: list[dict] = []
    verifies: list[dict] = []
    full_solution = SOLUTION + "\n补充完整步骤。"

    # 1. 直接单元测试：非空解析收到 add 或非空 remove 片段均须按 R4 拒绝。
    base_req = ai_review.prepare_request(db, job, candidate, binding=job.stage_inputs["ai_review"]["binding"])
    for bad_action, issue_type, bad_val in (
        ("add", "text_missing", "补充片段"),
        ("remove", "text_extra", "保留部分"),
    ):
        raw = _zjw_v7_response(
            base_req, **_observation("solution_text", issue_type=issue_type, action=bad_action, value=bad_val),
        )
        parsed = TranscriptionV7Response.model_validate(raw)
        with pytest.raises(ReviewFailure) as exc_info:
            evaluate_transcription_v7_response(parsed, base_req, blockers=[])
        assert exc_info.value.code == "ai_review_invalid_response"
        assert exc_info.value.reason is ReviewReason.TEXT_ACTION
        assert exc_info.value.fields == ("solution_text",)
        assert ZJW_TEXT_ACTIONS in (exc_info.value.diagnostic or "")

    # 2. 端到端重试纠错：首轮 add 片段被拦截，次轮收到整字段纠错提示并给出完整替换后通过独立复核。
    def reviewer(request: dict) -> dict:
        prompts.append(request)
        if len(prompts) == 1:
            return _zjw_v7_response(
                request, **_observation("solution_text", issue_type="text_missing", action="add", value="补充片段"),
            )
        return _zjw_v7_response(
            request, **_observation("solution_text", issue_type="text_incorrect", action="replace", value=full_solution),
        )

    def verify(request: dict) -> dict:
        verifies.append(request)
        return _verified_for(request)

    ai_review.run_ai_review(db, job.id, reviewer=reviewer, post_repair_verifier=verify)
    db.expire_all()
    assert len(prompts) == 2
    retry_msg = prompts[1]["messages"][-1]["content"]
    assert isinstance(retry_msg, str) and ZJW_TEXT_ACTIONS in retry_msg and "solution_text" in retry_msg
    assert len(verifies) == 1
    assert f"\"original_text_fields\":{{\"solution_text\":\"{SOLUTION}\"}}" in verifies[0]["messages"][1]["content"][0]["text"]
    assert candidate.solution_text == full_solution
    assert ai_review.current_ai_review_passed(candidate, job)
    assert _gate(candidate, job) is None


def test_v7_nonempty_remove_fragment_without_recovery_keeps_original_solution(db, frozen, monkeypatch):
    job, [candidate] = _extract(db, monkeypatch, frozen, [_block("text", 0)])
    _set_max_attempts(db, job, 1)

    def reviewer(request: dict) -> dict:
        return _zjw_v7_response(
            request, **_observation("solution_text", issue_type="text_extra", action="remove", value="截断残留"),
        )

    ai_review.run_ai_review(db, job.id, reviewer=reviewer, post_repair_verifier=_verified_for)
    db.expire_all()
    assert candidate.solution_text == SOLUTION
    assert not ai_review.current_ai_review_passed(candidate, job)
    assert candidate.split_evidence["ai_review"]["status"] == "failed"
    assert _gate(candidate, job)


def test_v7_legal_add_empty_full_replace_and_null_remove_pass_secondary_verification(db, frozen, monkeypatch):
    job, rows = _extract(db, monkeypatch, frozen, [_block("text", i) for i in range(3)], 3)
    rows[2].notes_text = "原多余备注"
    rows[2].split_evidence = {**rows[2].split_evidence, "content_hash": content_hash_of(rows[2])}
    db.commit()
    index = {str(row.id): i for i, row in enumerate(rows)}
    replaced_solution = SOLUTION + "\n完整替换后详解。"

    def reviewer(request: dict) -> dict:
        case = index[request["candidate_id"]]
        if case == 0:
            return _zjw_v7_response(
                request,
                **_observation("analysis_text", issue_type="text_missing", action="add", value="先求导判断单调性。"),
            )
        if case == 1:
            return _zjw_v7_response(
                request,
                **_observation("solution_text", issue_type="text_incorrect", action="replace", value=replaced_solution),
            )
        return _zjw_v7_response(
            request, **_observation("notes_text", issue_type="text_extra", action="remove", value=None),
        )

    verifies: list[dict] = []

    def verify(request: dict) -> dict:
        verifies.append(request)
        return _verified_for(request)

    ai_review.run_ai_review(db, job.id, reviewer=reviewer, post_repair_verifier=verify)
    db.expire_all()
    assert len(verifies) == 3
    assert all(ai_review.current_ai_review_passed(row, job) for row in rows)
    assert rows[0].analysis_text == "先求导判断单调性。"
    assert rows[1].solution_text == replaced_solution
    assert rows[2].notes_text is None


def test_legacy_passed_record_compatible_with_whole_text_contract(db, frozen, monkeypatch):
    job, [candidate] = _extract(db, monkeypatch, frozen, [_block("text", 0)])
    repaired_solution = SOLUTION + "\n历史已批准版本。"

    def reviewer(request: dict) -> dict:
        return _zjw_v7_response(
            request,
            **_observation("solution_text", issue_type="text_incorrect", action="replace", value=repaired_solution),
        )

    ai_review.run_ai_review(db, job.id, reviewer=reviewer, post_repair_verifier=_verified_for)
    db.expire_all()
    assert ai_review.current_ai_review_passed(candidate, job)

    legacy_evidence = deepcopy(candidate.split_evidence)
    legacy_review = legacy_evidence["ai_review"]
    assert legacy_review.pop("_formula_index_guard") is True
    legacy_review.pop("_whole_text_actions", None)
    # 模拟历史已批准回执：曾允许非空文本字段附带 add 动作并已通过二审进入 passed 状态。
    legacy_sol = {
        "issue_type": "text_missing",
        "action": "add",
        "value": repaired_solution,
        "evidence": {"image_ids": ["part:answer"], "observation": "原图末行与转写内容有差异"},
    }
    legacy_review["_attempts"][0]["raw_result"]["fields"]["solution_text"] = deepcopy(legacy_sol)
    legacy_review["_validated_response"]["fields"]["solution_text"] = deepcopy(legacy_sol)
    stored_req = ai_review._stored_request({**legacy_review, "status": "passed"})
    expected_verify = verification_expectations(
        stored_req,
        {**stored_req["candidate"], "solution_text": repaired_solution},
        verification_reasons(stored_req, ai_review.evaluate_response(legacy_review["_validated_response"], stored_req, blockers=[])),
        primary_fields=legacy_review["_validated_response"]["fields"],
    )
    legacy_review["_attempts"][-1]["raw_result"]["echo_token"] = expected_verify["echo_token"]
    candidate.split_evidence = legacy_evidence
    assert ai_review.current_ai_review_passed(candidate, job)

    # 一旦标记为新整栏契约或非 passed 状态，不再走历史动作兼容。
    new_contract = deepcopy(legacy_evidence)
    new_contract["ai_review"]["_whole_text_actions"] = True
    candidate.split_evidence = new_contract
    assert not ai_review.current_ai_review_passed(candidate, job)

    non_passed = deepcopy(legacy_evidence)
    non_passed["ai_review"]["status"] = "needs_review"
    candidate.split_evidence = non_passed
    assert not ai_review.current_ai_review_passed(candidate, job)


def test_answer_proof_analysis_solution_coordination_and_answer_proof_figure(db, frozen, monkeypatch):
    job, [candidate] = _extract(db, monkeypatch, frozen, [_block("image", 0, [20, 20, 700, 410])])
    candidate.answer_text = "见解析"
    candidate.split_evidence = {**candidate.split_evidence, "content_hash": content_hash_of(candidate)}
    db.commit()
    original_figures = deepcopy(candidate.figures)
    assert len(original_figures) == 1
    assert original_figures[0]["role"] == "solution" and original_figures[0].get("option_label") is None

    verifies: list[dict] = []

    def reviewer(request: dict) -> dict:
        return _zjw_v7_response(
            request,
            **_observation(
                "answer_text",
                issue_type="text_incorrect",
                action="replace",
                value="（1）证明：由对称性可知结论成立；（2）42。",
            ),
            **_answer_observation(
                "analysis_text",
                issue_type="content_assignment",
                action="add",
                value="先利用对称性化简，再结合辅助图求解。",
            ),
            **_observation(
                "solution_text",
                issue_type="text_incorrect",
                action="replace",
                value=SOLUTION + "\n（详解已与答案证明及分析协调）",
            ),
        )

    def verify(request: dict) -> dict:
        verifies.append(request)
        return _verified_for(request)

    ai_review.run_ai_review(db, job.id, reviewer=reviewer, post_repair_verifier=verify)
    db.expire_all()
    assert len(verifies) == 1
    v_req = verifies[0]
    assert ZJW_ANSWER_LAYOUT.strip() in v_req["messages"][0]["content"]
    assert v_req["expected_solution_figure_ids"] == ["solution-crop-001"]
    assert "analysis_text" in v_req["checked_fields"]
    image_roles = {img["image_id"]: img["role"] for img in v_req["images"]}
    assert image_roles.get("figure:solution-crop-001") == "figure:answer"
    assert ai_review.current_ai_review_passed(candidate, job)
    assert candidate.answer_text == "（1）证明：由对称性可知结论成立；（2）42。"
    assert candidate.analysis_text == "先利用对称性化简，再结合辅助图求解。"
    assert candidate.figures == original_figures
    analysis_obs = candidate.split_evidence["ai_review"]["_validated_response"]["fields"]["analysis_text"]
    assert analysis_obs["evidence"]["image_ids"] == ["part:answer"]

    # 二审遗漏答案证明插图或漏报 analysis_text 均须被证据门禁拒绝。
    bad_fig = _verified_for(v_req)
    bad_fig["solution_figure_ids"] = []
    bad_fig["solution_figures"] = "none"
    with pytest.raises(ReviewFailure) as exc_fig:
        evaluate_verification_response(bad_fig, v_req)
    assert exc_fig.value.code == "ai_review_post_repair_verify_coverage"

    bad_fields = _verified_for(v_req)
    bad_fields["checked_fields"].remove("analysis_text")
    with pytest.raises(ReviewFailure) as exc_fields:
        evaluate_verification_response(bad_fields, v_req)
    assert exc_fields.value.code == "ai_review_post_repair_verify_coverage"


@pytest.mark.parametrize("violation", ["omit_image", "omit_checked_field", "verified_with_issue", "omit_equivalence"])
def test_explicit_rereview_secondary_evidence_limits_reject_insufficient_verification(
    db, frozen, monkeypatch, violation,
):
    job, [candidate] = _extract(db, monkeypatch, frozen, [_block("text", 0)])
    _set_max_attempts(db, job, 2)
    candidate.status = CandidateStatus.review_required
    db.commit()

    attempts_seen: list[dict] = []
    verify_requests: list[dict] = []
    updated_solution = SOLUTION + "\n显式重审完整纠错。"

    def reviewer(request: dict) -> dict:
        attempts_seen.append(request)
        if len(attempts_seen) == 1:
            return _zjw_v7_response(
                request, **_observation("solution_text", issue_type="text_missing", action="add", value="片段"),
            )
        return _zjw_v7_response(
            request,
            **_observation("solution_text", issue_type="text_incorrect", action="replace", value=updated_solution),
            **_observation("notes_text", problem="ambiguous"),
        )

    def bad_verify(request: dict) -> dict:
        verify_requests.append(request)
        assert request["schema"] == POST_REPAIR_VERIFY_SCHEMA
        assert request["resolution_policy"] == POLICY
        res = _verified_for(request)
        if violation == "omit_image":
            res["inspected_image_ids"] = res["inspected_image_ids"][:-1]
        elif violation == "omit_checked_field":
            res["checked_fields"].remove("answer_text")
        elif violation == "verified_with_issue":
            res["issues"] = [{"field": "solution_text", "message": "步骤与原图存在实质偏差"}]
        elif violation == "omit_equivalence":
            res["reference_equivalences"] = []
        return res

    ai_review.run_ai_review(db, job.id, reviewer=reviewer, post_repair_verifier=bad_verify)
    db.expire_all()
    assert len(attempts_seen) == 2
    assert len(verify_requests) == 1
    assert ZJW_TEXT_ACTIONS in attempts_seen[1]["messages"][-1]["content"]
    assert candidate.solution_text == SOLUTION
    assert not ai_review.current_ai_review_passed(candidate, job)
    assert candidate.split_evidence["ai_review"]["status"] == "needs_review"

    bad_res = bad_verify(verify_requests[0])
    if violation == "verified_with_issue":
        verified, issues = evaluate_verification_response(bad_res, verify_requests[0])
        assert not verified
        assert issues == [{"field": "solution_text", "message": "步骤与原图存在实质偏差"}]
    else:
        with pytest.raises(ReviewFailure) as exc_info:
            evaluate_verification_response(bad_res, verify_requests[0])
        assert exc_info.value.code == "ai_review_post_repair_verify_coverage"


def test_explicit_rereview_passes_when_retry_and_secondary_evidence_complete(db, frozen, monkeypatch):
    job, [candidate] = _extract(db, monkeypatch, frozen, [_block("text", 0)])
    _set_max_attempts(db, job, 2)
    candidate.status = CandidateStatus.review_required
    db.commit()

    calls = 0
    updated_solution = SOLUTION + "\n显式重审通过版本。"

    def reviewer(request: dict) -> dict:
        nonlocal calls
        calls += 1
        assert request["response_schema"] == TRANSCRIPTION_V7_SCHEMA
        if calls == 1:
            return _zjw_v7_response(
                request, **_observation("solution_text", issue_type="text_missing", action="add", value="片段"),
            )
        return _zjw_v7_response(
            request,
            **_observation("solution_text", issue_type="text_incorrect", action="replace", value=updated_solution),
        )

    ai_review.run_ai_review(db, job.id, reviewer=reviewer, post_repair_verifier=_verified_for)
    db.expire_all()
    assert calls == 2
    assert candidate.solution_text == updated_solution
    assert ai_review.current_ai_review_passed(candidate, job)
    assert _gate(candidate, job) is None
