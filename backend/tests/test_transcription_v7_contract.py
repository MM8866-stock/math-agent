"""v7 图文观察、修复投影及冻结凭证离线回归。"""
from copy import deepcopy

import pytest

from app.models import CandidateStatus
from app.services.imports.ai_review import current_ai_review_passed
from app.services.imports.ai_review_contract import ReviewFailure, evaluate_response, review_echo_token
from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA, serialize_transcription_v7_result
from tests.test_review_audit_and_baseline import _attach_valid_ai_record, _make_candidate, _make_job
from tests.test_transcription_v4_contract import _evidence, _request
from tests.test_transcription_v5_contract import figure_request


def wire(req):
    req["response_schema"] = TRANSCRIPTION_V7_SCHEMA
    return {"schema_version": TRANSCRIPTION_V7_SCHEMA, "echo_token": review_echo_token(req),
            "inspected_image_ids": [i["image_id"] for i in req["images"]], "material": "complete",
            "fields": {f: "match" if req["candidate"][f] else "absent" for f in (
                "stem_text", "options_json", "answer_text", "solution_text", "notes_text", "formulas", "figures",
            )}}


def repair(value):
    return {"value": value, "evidence": _evidence()}


def test_pass_repair_and_unknown_blocker():
    req = _request()
    data = wire(req)
    assert evaluate_response(data, req, blockers=[]).status == "passed"
    data["fields"]["notes_text"] = repair("【标注】【知识点】条件概率")
    d = evaluate_response(data, req, blockers=[])
    assert d.status == "passed" and d.corrections == {"notes_text": "【标注】【知识点】条件概率"}
    assert d.result["source_content"]["notes"] == "present"
    assert evaluate_response(data, req, blockers=["block_role_unresolved"]).status == "needs_review"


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

    monkeypatch.setattr(recognition, "_freeze_binding", freeze)
    frozen = asyncio.run(recognition._freeze_region_selection(None, None, version="zjw-question-llm-v1", source_edition="annotated"))
    assert frozen["ai_review"]["response_schema"] == TRANSCRIPTION_V7_SCHEMA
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
    assert req["messages"][0]["content"] == (new_prompt if version else old_prompt)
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
