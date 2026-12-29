"""v7 图文观察、修复投影及冻结凭证离线回归。"""
from copy import deepcopy
from itertools import count
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from app.models import CandidateStatus
from app.services.imports import ai_review
from app.services.imports.ai_review import current_ai_review_passed
from app.services.imports.ai_review_contract import ReviewFailure, evaluate_response, review_echo_token
from app.services.imports.ai_review_adjudication import build_adjudication_replay_request
from app.services.imports.ai_review_transcription_v7 import (
    BASE_SYSTEM_PROMPT, SYSTEM_PROMPT, TRANSCRIPTION_V7_SCHEMA, ZJW_OBSERVATION_PROMPT,
    serialize_transcription_v7_result,
)
from app.services.imports.recognition import PIPELINE_ZJW_QUESTION
from tests.test_review_audit_and_baseline import _attach_valid_ai_record, _make_candidate, _make_job
from tests.test_transcription_v4_contract import _evidence, _request
from tests.test_transcription_v5_contract import figure_request


FORMULA_FIGURE_ID = "q0010-f0001"
FORMULA_BLOCKER = "content_asset_formula_unconfirmed"


def wire(req):
    req["response_schema"] = TRANSCRIPTION_V7_SCHEMA
    return {"schema_version": TRANSCRIPTION_V7_SCHEMA, "echo_token": review_echo_token(req),
            "inspected_image_ids": [i["image_id"] for i in req["images"]], "material": "complete",
            "fields": {f: "match" if req["candidate"][f] else "absent" for f in (
                "stem_text", "options_json", "answer_text", "solution_text", "notes_text", "formulas", "figures",
            )}}


def repair(value):
    return {"value": value, "evidence": _evidence()}


@pytest.fixture
def zjw_formula_request():
    req = _request(stem_text=r"已知 $\alpha=1$，求 $x$ 的值。")
    req["source_context"]["pipeline_version"] = "zjw-question-llm-v1"
    req["bundle"]["figure_assets"] = [{
        "figure_id": FORMULA_FIGURE_ID, "kind": "content_asset", "source_part_id": "p1", "sha256": "c" * 64,
    }]
    req["bundle"]["extract_asset_decisions"] = [{
        "figure_id": FORMULA_FIGURE_ID, "kind": "formula", "transcription": r"\alpha",
    }]
    req["images"].append({
        "image_id": f"figure:{FORMULA_FIGURE_ID}", "role": "figure:p1", "sha256": "c" * 64, "mime_type": "image/png",
    })
    return req


def test_zjw_missing_formula_confirmation_identifies_asset_and_can_release_gate(zjw_formula_request):
    req = zjw_formula_request
    data = wire(req)
    assert data["fields"]["figures"] == data["fields"]["formulas"] == "absent"
    with pytest.raises(ReviewFailure) as exc:
        evaluate_response(data, req, blockers=[FORMULA_BLOCKER])
    diagnostic = exc.value.diagnostic
    assert exc.value.code == "ai_review_invalid_response"
    assert diagnostic and len(diagnostic) <= 400
    assert all(term in diagnostic for term in (
        "confirmed_formula_figure_ids", FORMULA_FIGURE_ID, "纯公式", "正文", "fields.figures", "problem",
    ))

    data["confirmed_formula_figure_ids"] = [FORMULA_FIGURE_ID]
    decision = evaluate_response(data, req, blockers=[FORMULA_BLOCKER])
    assert decision.status == "passed" and not decision.issues
    assert decision.result["confirmed_formula_figure_ids"] == [FORMULA_FIGURE_ID]


@pytest.mark.parametrize("case", ["non_zjw", "undeclared", "not_content_asset", "digest_mismatch"])
def test_v7_figure_absence_does_not_suggest_ineligible_formula_confirmation(zjw_formula_request, case):
    req = zjw_formula_request
    if case == "non_zjw":
        req["source_context"]["pipeline_version"] = "mineru-region-v1"
    elif case == "undeclared":
        del req["bundle"]["extract_asset_decisions"]
    elif case == "not_content_asset":
        req["bundle"]["figure_assets"][0]["kind"] = "unknown"
    elif case == "digest_mismatch":
        req["images"][-1]["sha256"] = "f" * 64
    with pytest.raises(ReviewFailure) as exc:
        evaluate_response(wire(req), req, blockers=[])
    diagnostic = exc.value.diagnostic
    assert exc.value.code == "ai_review_invalid_response"
    assert diagnostic and "figures" in diagnostic and "confirmed_formula_figure_ids" not in diagnostic


def test_v7_preserves_specific_invalid_formula_confirmation_diagnostic(zjw_formula_request):
    req = zjw_formula_request
    data = wire(req)
    data["confirmed_formula_figure_ids"] = ["figures-undeclared"]
    with pytest.raises(ReviewFailure) as exc:
        evaluate_response(data, req, blockers=[])
    diagnostic = exc.value.diagnostic
    assert exc.value.code == "ai_review_invalid_response"
    assert diagnostic and "figures-undeclared" in diagnostic and "未在主识别" in diagnostic


def test_zjw_v7_retry_feedback_repairs_formula_observation_then_confirmation(zjw_formula_request, monkeypatch):
    req = zjw_formula_request
    req["response_schema"] = TRANSCRIPTION_V7_SCHEMA
    req["messages"] = [{"role": "user", "content": [{"type": "text", "text": "送审材料"}]}]
    claim = SimpleNamespace(candidate_id=UUID(req["candidate_id"]), original=req["candidate"], blockers=(FORMULA_BLOCKER,))
    run = ai_review._Run(
        UUID(req["job_id"]), "token", None, "fixture", "config", "source",
        {"request_parameters": {"max_attempts": 5}}, (claim.candidate_id,),
    )
    numbers = count(1)
    save = Mock()
    monkeypatch.setattr(ai_review, "_prepare", lambda *args, **kwargs: (req, None))
    monkeypatch.setattr(ai_review, "_reserve", lambda *args: (next(numbers), "logical-call"))
    monkeypatch.setattr(ai_review, "_note_attempt", Mock())
    monkeypatch.setattr(ai_review, "_save", save)
    feedback = []

    def reviewer(attempt_request):
        messages = attempt_request["messages"]
        note = messages[-1]["content"] if len(messages) > len(req["messages"]) else ""
        feedback.append(note)
        data = wire(attempt_request)
        if not note:
            data["fields"]["formulas"] = "match"
            data["confirmed_formula_figure_ids"] = [FORMULA_FIGURE_ID]
        elif "confirmed_formula_figure_ids" in note and FORMULA_FIGURE_ID in note:
            data["confirmed_formula_figure_ids"] = [FORMULA_FIGURE_ID]
        return data

    ai_review._run_candidate(Mock(), run, claim, reviewer)

    decision, attempts = save.call_args.args[-2:]
    assert decision.status == "passed" and not decision.issues
    assert decision.result["confirmed_formula_figure_ids"] == [FORMULA_FIGURE_ID]
    initial, first_retry, second_retry = feedback
    assert not initial and "fields.formulas" in first_retry and "absent" in first_retry
    assert "confirmed_formula_figure_ids" in second_retry and FORMULA_FIGURE_ID in second_retry
    assert [(attempt["status"], attempt.get("code")) for attempt in attempts] == [
        ("failed", "ai_review_invalid_response"), ("failed", "ai_review_invalid_response"), ("received", None),
    ]


def test_pass_repair_and_unknown_blocker():
    req = _request()
    data = wire(req)
    assert evaluate_response(data, req, blockers=[]).status == "passed"
    data["fields"]["notes_text"] = repair("【标注】【知识点】条件概率")
    d = evaluate_response(data, req, blockers=[])
    assert d.status == "passed" and d.corrections == {"notes_text": "【标注】【知识点】条件概率"}
    assert d.result["source_content"]["notes"] == "present"
    assert evaluate_response(data, req, blockers=["block_role_unresolved"]).status == "needs_review"


def test_subject_structural_gate_reports_specific_message_once():
    req = _request()
    d = evaluate_response(wire(req), req, blockers=["shared_material_missing", "cross_source_ownership_unresolved"])
    gates = [issue["message"] for issue in d.issues if issue["code"] == "ai_review_structural_gate"]
    assert sorted(gates) == sorted(["题目缺少所依赖的共享背景或语篇词库材料，请人工核对", "跨来源片段归属无法唯一证明，请人工核对"])

def test_joint_option_figure_repair_and_evidence():
    req = figure_request(options={"options": [{"label": "B", "text": ""}]})
    data = wire(req)
    data["fields"]["options_json"] = repair({"options": [{"label": "A", "text": ""}]})
    data["fields"]["figures"] = repair([{"figure_id": "f1", "role": "stem", "option_label": "A"}])
    d = evaluate_response(data, req, blockers=["option_figure_missing", "figure_binding_unresolved"])
    assert d.status == "passed" and set(d.corrections) == {"options_json", "figures"}
    from app.services.questions.content_provenance import serialize_ai_review
    from app.services.imports.ai_review_transcription_v6 import TRANSCRIPTION_V6_SCHEMA

    view = serialize_ai_review({"response_schema": TRANSCRIPTION_V7_SCHEMA, "result": d.result, "_validated_response": data})
    assert view["response_schema"] == TRANSCRIPTION_V7_SCHEMA and view["result"]["schema_version"] == TRANSCRIPTION_V6_SCHEMA
    assert "_validated_response" not in view and d.result["schema_version"] == TRANSCRIPTION_V7_SCHEMA
    public = serialize_transcription_v7_result(d.result)
    audit = next(row for row in public["applied_corrections"] if row["field"] == "figures")
    assert audit["after"] == data["fields"]["figures"]["value"]
    data["fields"]["figures"]["value"][0]["figure_id"] = "nonexistent"
    invalid = evaluate_response(data, req, blockers=[])
    assert invalid.status == "needs_review" and "figures" not in invalid.corrections


@pytest.mark.parametrize("field", ["answer", "solution"])
@pytest.mark.parametrize(("edition","state","passed"), [
    ("annotated", "source_absent", True), ("student", "source_absent", False), ("annotated","not_selected",False),
])
@pytest.mark.parametrize("clear", [False, True])
def test_source_state_boundary(field, edition, state, passed, clear):
    name = field + "_text"
    req = _request(**{name: "原文"})
    req["source_context"]["source_edition"] = edition
    req["bundle"][field + "_state"] = state
    data = wire(req)
    if clear:
        data["fields"][name] = repair(None)
    d = evaluate_response(data, req, blockers=[field + "_source_state_conflict"])
    assert (d.status == "passed") == passed


@pytest.mark.parametrize(("mutation","code"), [
    ("echo","ai_review_identity_mismatch"), ("duplicate_image","ai_review_image_coverage"),
    ("missing_field","ai_review_invalid_response"), ("extra","ai_review_invalid_response"),
    ("invalid_math","ai_review_invalid_response"), ("unsafe_control","ai_review_invalid_response"),
    ("unknown_image","ai_review_image_coverage"), ("missing_echo","ai_review_invalid_response"),
])
def test_invalid_responses_are_not_approved(mutation, code):
    req = _request()
    data = wire(req)
    if mutation == "echo":
        data["echo_token"] = "0" * 12
    elif mutation == "duplicate_image":
        data["inspected_image_ids"] *= 2
    elif mutation == "missing_field":
        del data["fields"]["notes_text"]
    elif mutation == "extra":
        data["issues"] = []
    elif mutation == "missing_echo":
        del data["echo_token"]
    else:
        data["fields"]["answer_text"] = repair({"invalid_math": "$x", "unsafe_control": "\x0crac", "unknown_image": "C"}[mutation])
        if mutation == "unknown_image":
            data["fields"]["answer_text"]["evidence"]["image_ids"] = ["other"]
    with pytest.raises(ReviewFailure) as exc:
        evaluate_response(data, req, blockers=[])
    assert exc.value.code == code
    if code == "ai_review_invalid_response":
        assert exc.value.diagnostic


@pytest.mark.parametrize("version", [None, TRANSCRIPTION_V7_SCHEMA])
def test_new_job_freezes_wire_and_historical_job_keeps_v6_prompt(monkeypatch, version):
    import asyncio
    from app.services.imports import ai_review_materials as materials, recognition
    from app.services.imports.ai_review_config import ai_review_enabled
    from app.services.imports.ai_review_transcription_v6 import SYSTEM_PROMPT as old_prompt, TRANSCRIPTION_V6_SCHEMA
    from app.services.imports.ai_review_transcription_v7 import SYSTEM_PROMPT as new_prompt
    from app.utils.errors import BusinessError

    job = _make_job()
    candidate = _make_candidate(job)
    binding = job.stage_inputs["ai_review"]["binding"]

    async def freeze(*args, **kwargs):
        return binding

    async def resolve_secondary(db, purpose, *, images):
        assert purpose == "question_secondary_review" and images is True
        return None, "secondary_review_unconfigured"

    monkeypatch.setattr(recognition, "_freeze_binding", freeze)
    monkeypatch.setattr(recognition, "_resolve_binding", resolve_secondary)
    monkeypatch.setattr(recognition.settings, "MINERU_MODEL_VERSION", "vlm")
    monkeypatch.setattr(recognition.settings, "MINERU_TOKEN", "offline-test-token")
    monkeypatch.setattr(recognition.settings, "MINERU_REGION_ENABLED", True)
    frozen = asyncio.run(recognition._freeze_region_selection(
        None, None, version=job.stage_inputs["pipeline_version"], source_edition="annotated",
    ))
    assert frozen["ai_review"]["response_schema"] == TRANSCRIPTION_V7_SCHEMA
    assert "resolution_policy" not in frozen["ai_review"]
    if version:
        job.stage_inputs["ai_review"] = frozen["ai_review"]
    monkeypatch.setattr(materials, "load_current_bundle", lambda *a, **kw: {
        "bundle_hash": "a" * 64, "parts": [{"part_id": "p1", "role": "question"}], "figure_assets": [],
    })
    monkeypatch.setattr(materials, "_read_images", lambda *a: [
        {"image_id": "part:p1", "role": "question", "sha256": "c" * 64, "mime_type": "image/png", "data": b"png"},
    ])
    req = materials.prepare_request(None, job, candidate, binding=binding)
    assert req["response_schema"] == (version or TRANSCRIPTION_V6_SCHEMA)
    from app.services.questions.pdf_presentation import PDF_LINK_PROMPT, PDF_LINKS
    assert frozen["ai_review"]["presentation_policy"] == PDF_LINKS
    assert req["messages"][0]["content"] == (new_prompt + PDF_LINK_PROMPT if version else old_prompt)
    if version:
        from app.services.imports.ai_review_safeguards import build_verification_request
        from app.services.imports.english_recognition import ENGLISH_AI_REVIEW_SUPPLEMENT, ENGLISH_VERIFY_SUPPLEMENT

        assert "subject" not in req["source_context"]
        assert ENGLISH_AI_REVIEW_SUPPLEMENT not in req["messages"][0]["content"]
        job.stage_inputs["subject"] = "english"
        english = materials.prepare_request(None, job, candidate, binding=binding)
        assert english["source_context"]["subject"] == "english"
        assert ENGLISH_AI_REVIEW_SUPPLEMENT in english["messages"][0]["content"]
        for request, is_english in ((req, False), (english, True)):
            verification = build_verification_request(
                request, original=request["candidate"], corrections={"stem_text": "Read the text."},
                reasons=["stem_modified"],
            )
            assert (ENGLISH_VERIFY_SUPPLEMENT in verification["messages"][0]["content"]) is is_english
    job.stage_inputs["ai_review"]["response_schema"] = "unknown"
    with pytest.raises(BusinessError):
        ai_review_enabled(job.stage_inputs)


def test_incomplete_figure_mapping_cannot_pass_as_match_without_blockers():
    req = figure_request()
    req["bundle"]["figure_assets"][0]["artifact_id"] = "different"
    decision = evaluate_response(wire(req), req, blockers=[])
    assert decision.status == "needs_review"
    assert any(item["code"] == "ai_review_figure_mapping_incomplete" for item in decision.issues)


def test_unreadable_material_blocks_confirmed_correction():
    req = _request()
    data = wire(req)
    data["material"] = {"problem": "source_incomplete", "evidence": _evidence()}
    data["fields"]["answer_text"] = repair("A")
    d = evaluate_response(data, req, blockers=[])
    assert d.status == "needs_review" and not d.corrections


def test_high_risk_replay_requires_verified_second_response_for_repaired_content():
    from app.services.imports.ai_review import _apply_transcription_corrections, _apply_verify_outcome
    from app.services.imports.ai_review_safeguards import POST_REPAIR_VERIFY_SCHEMA, high_risk_repair_reasons, verification_identity
    from app.services.questions.source_review import content_hash_of

    job = _make_job()
    candidate = _make_candidate(job, question_key="q1", status=CandidateStatus.approved, version=2)
    record = _attach_valid_ai_record(candidate, job, response_schema=TRANSCRIPTION_V7_SCHEMA)
    req = {k: record[k] for k in ("candidate_id", "bundle_hash", "input_content_hash", "model", "response_schema")}
    req.update(candidate=record["_original_content"], bundle=record["_bundle"], images=record["_image_manifest"],
               source_context=record["_source_context"])
    original = req["candidate"]
    data = deepcopy(record["_validated_response"])
    data["fields"]["solution_text"] = repair("原图已给出的完整解析文字。" * 8)
    decision = evaluate_response(data, req, blockers=[])
    reasons = high_risk_repair_reasons(original, decision.corrections)
    assert reasons == ["large_rewrite:solution_text"]
    denied, _ = _apply_verify_outcome(decision, reasons=reasons, thinking_level=None, verified=False, issues=[])
    assert denied.status == "needs_review" and not denied.corrections and denied.result is None
    evidence = candidate.split_evidence
    provenance = evidence.setdefault("content_provenance", {})
    _apply_transcription_corrections(None, candidate, evidence, provenance, decision, request=req)
    evidence["content_hash"] = content_hash_of(candidate)
    record.update(_validated_response=decision.response, result=decision.result, checks=decision.checks,
                  content_hash=evidence["content_hash"])
    assert not current_ai_review_passed(candidate, job)
    _, meta = _apply_verify_outcome(decision, reasons=reasons, thinking_level=None, verified=True, issues=[])
    record["post_repair_verification"] = meta
    assert not current_ai_review_passed(candidate, job)
    _, token = verification_identity(req, {**original, **decision.corrections})
    verify = {"schema_version": POST_REPAIR_VERIFY_SCHEMA, "echo_token": token, "verified": True, "issues": [],
              "inspected_image_ids": data["inspected_image_ids"]}
    record["_attempts"].append({"phase": "verify", "status": "received", "raw_result": verify})
    assert current_ai_review_passed(candidate, job)
    verify["inspected_image_ids"] = ["part:wrong"]
    assert not current_ai_review_passed(candidate, job)


def test_replay_verifies_wire_and_server_projection():
    job = _make_job(question_keys=["q1"], ai_enabled=True)
    candidate = _make_candidate(job, question_key="q1", status=CandidateStatus.approved, version=2)
    _attach_valid_ai_record(candidate, job, response_schema=TRANSCRIPTION_V7_SCHEMA)
    assert current_ai_review_passed(candidate, job)
    for key, field, value in (("_validated_response", "echo_token", "0"*12), ("result", "issues", [{}])):
        changed = deepcopy(candidate)
        changed.split_evidence["ai_review"][key][field] = value
        assert not current_ai_review_passed(changed, job)


def _annotated_request():
    # 模拟解析 OCR 产出了正文，但漏掉原图独立一行的短答案。
    req = _request(solution_text="原图已有的解析正文。")
    req["source_context"]["pipeline_version"] = PIPELINE_ZJW_QUESTION
    req["bundle"].update(answer_state="selected", solution_state="selected")
    req["images"].append(
        {"image_id": "part:answer", "role": "answer_solution", "mime_type": "image/png"}
    )
    return req


@pytest.mark.parametrize("has_visible_answer", [True, False])
def test_mineru_missing_short_answer_requires_original_image_evidence(has_visible_answer):
    req = _annotated_request()
    data = wire(req)
    evidence = {"image_ids": ["part:answer"], "observation": "解析原图独立一行清楚写有答案 A"}
    if has_visible_answer:
        data["fields"]["answer_text"] = {"value": "A", "evidence": evidence}
    else:
        data["fields"]["answer_text"] = {
            "problem": "source_unreadable",
            "evidence": {**evidence, "observation": "解析原图的独立答案行不可辨认"},
        }
    decision = evaluate_response(data, req, blockers=["answer_expected_missing"])
    assert decision.status == ("passed" if has_visible_answer else "needs_review")
    assert decision.corrections == ({"answer_text": "A"} if has_visible_answer else {})
@pytest.mark.parametrize("field", ["stem_text", "answer_text", "analysis_text", "solution_text", "key_point_text", "notes_text"])
def test_v7_replace_severe_truncation_guards_medium_text_across_all_text_fields(field):
    original_text = "已知函数 $f(x)=x^2+2ax+1$ 在区间 $[1,2]$ 上单调递增，求实数 $a$ 的范围。"
    req = _request(**{field: original_text})
    req["response_schema"] = TRANSCRIPTION_V7_SCHEMA
    data = wire(req)
    data["fields"][field] = {
        **repair("$[-1,+\\infty)$"),
        "issue_type": "text_incorrect",
        "action": "replace",
    }
    with pytest.raises(ReviewFailure) as exc:
        evaluate_response(data, req, blockers=[])
    assert exc.value.code == "ai_review_invalid_response"
    assert exc.value.diagnostic and "疑似仅提交局部片段" in exc.value.diagnostic
    assert "duplicate_transcription" in exc.value.diagnostic

    # 真实重复段落使用 deduplicate 不被 replace 截断阈值误拦；30 字以下短字段正常替换也不被误拦。
    dedup_req = _request(**{field: original_text + original_text})
    dedup_req["response_schema"] = TRANSCRIPTION_V7_SCHEMA
    dedup_data = wire(dedup_req)
    dedup_data["fields"][field] = {
        **repair(original_text),
        "issue_type": "duplicate_transcription",
        "action": "deduplicate",
    }
    assert evaluate_response(dedup_data, dedup_req, blockers=[]).corrections == {field: original_text}

    short_req = _request(answer_text="x = 1 或 x = 2（舍去）")
    short_req["response_schema"] = TRANSCRIPTION_V7_SCHEMA
    short_data = wire(short_req)
    short_data["fields"]["answer_text"] = {
        **repair("1"),
        "issue_type": "text_incorrect",
        "action": "replace",
    }
    assert evaluate_response(short_data, short_req, blockers=[]).corrections == {"answer_text": "1"}


def _zjw_request(**candidate):
    req = _request(**candidate)
    req["source_context"] = {"pipeline_version": PIPELINE_ZJW_QUESTION, "source_edition": "student"}
    return req


def _rejected(data, req):
    with pytest.raises(ReviewFailure) as exc:
        evaluate_response(data, req, blockers=[])
    assert exc.value.code == "ai_review_invalid_response"
    assert len(exc.value.diagnostic) <= 360
    return exc.value.diagnostic


@pytest.mark.parametrize(("top", "fields", "expected"), [
    ({"issues": []}, {}, ("删除顶层 issues",)),
    ({"issues": []}, {"formulas": "absent"}, ("删除顶层 issues", "fields.formulas", "填 match", "不能填 absent")),
    ({"issues": []}, {"stem_text": "mismatch"}, ("删除顶层 issues", "fields.stem_text", "只能是 match 或 absent")),
    ({}, {"stem_text": "text_incorrect", "formulas": "incorrect"},
     ("fields.stem_text、fields.formulas", "problem", "填 match")),
    ({"figures": [], "asset_decisions": []}, {}, ("删除顶层 figures、asset_decisions",)),
    ({}, {"confirmed_formula_figure_ids": []}, ("confirmed_formula_figure_ids 只能放顶层",)),
    ({}, {"figures": {"confirmed_formula_figure_ids": []}}, ("confirmed_formula_figure_ids 只能放顶层",)),
])
def test_v7_structure_errors_give_one_shot_correction_and_stay_rejected(top, fields, expected):
    req = _zjw_request(formulas={"items": ["x=1"]})
    data = wire(req)
    data.update(top)
    data["fields"].update(fields)
    diagnostic = _rejected(data, req)
    assert all(text in diagnostic for text in expected), diagnostic
    assert evaluate_response(wire(req), req, blockers=[]).status == "passed"


def test_v7_structure_diagnostic_never_echoes_unknown_upstream_keys_or_values():
    req = _zjw_request()
    data = wire(req)
    data["PRIVATE_KEY"] = 1
    data["fields"]["stem_text"] = "PRIVATE_VALUE"
    diagnostic = _rejected(data, req)
    assert "未声明键" in diagnostic and "PRIVATE" not in diagnostic


@pytest.mark.parametrize("formulas", [{"items": ["x=1"]}, ["x=1"]])
@pytest.mark.parametrize(("observation", "expected"), [
    ("absent", "不能填 absent"),
    (repair(None), "不能因正文内嵌而清空"),
    (repair([]), "不能因正文内嵌而清空"),
    (repair({"items": []}), "不能因正文内嵌而清空"),
])
def test_zjw_v7_keeps_nonempty_formula_index(formulas, observation, expected):
    req = _zjw_request(formulas=formulas)
    data = wire(req)
    data["fields"]["formulas"] = observation
    assert expected in _rejected(data, req)


@pytest.mark.parametrize(("formulas", "rewrapped"), [({"items": ["x=1"]}, ["x=1"]), (["x=1"], {"items": ["x=1"]})])
def test_zjw_v7_rejects_formula_repackaging(formulas, rewrapped):
    req = _zjw_request(formulas=formulas)
    data = wire(req)
    data["fields"]["formulas"] = repair(rewrapped)
    assert "禁止仅改写" in _rejected(data, req)


def test_zjw_v7_still_corrects_spurious_formula_items_or_reports_doubt():
    req = _zjw_request(formulas={"items": ["x=1", "y=9"]})
    data = wire(req)
    data["fields"]["formulas"] = repair(["x=1"])
    assert evaluate_response(data, req, blockers=[]).corrections["formulas"] == ["x=1"]
    data["fields"]["formulas"] = {"problem": "ambiguous", "evidence": _evidence()}
    assert evaluate_response(data, req, blockers=[]).status == "needs_review"


def test_formula_index_guard_keeps_historical_approved_receipts_replayable():
    req = _zjw_request(formulas={"items": ["x=1"]})
    data = wire(req)
    data["fields"]["formulas"] = repair(None)
    stored = {
        "status": "passed", "candidate_id": req["candidate_id"], "bundle_hash": req["bundle_hash"],
        "input_content_hash": req["input_content_hash"], "_original_content": req["candidate"],
        "_bundle": req["bundle"], "_image_manifest": req["images"], "_source_context": req["source_context"],
        "_input_provenance": req["content_provenance"], "model": req["model"],
        "response_schema": TRANSCRIPTION_V7_SCHEMA, "_whole_text_actions": True,
    }
    legacy = ai_review._stored_request(stored)
    legacy["echo_token"] = data["echo_token"]
    decision = evaluate_response(data, legacy, blockers=[])
    assert decision.corrections["formulas"] is None
    secondary = build_adjudication_replay_request(legacy, primary_decision=decision, secondary_model=req["model"])
    assert secondary["_legacy_formula_index"] is True
    assert "_legacy_formula_index" not in ai_review._stored_request({**stored, "_formula_index_guard": True})
    assert "_legacy_formula_index" not in ai_review._stored_request({**stored, "status": "needs_review"})


def test_v7_prompts_state_formula_index_and_output_shape_once():
    for prompt in (BASE_SYSTEM_PROMPT, SYSTEM_PROMPT):
        assert prompt.count("逐项核对索引") == 1
        assert "严禁因公式已内嵌正文而填 absent 或清空" in prompt
        assert "严禁输出 issues、figures、asset_decisions" in prompt
        assert "字符串值只能是 match 或 absent" in prompt
    assert "issues" not in ZJW_OBSERVATION_PROMPT and "formulas 为" not in ZJW_OBSERVATION_PROMPT
