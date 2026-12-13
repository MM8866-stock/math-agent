"""同题图文重印：离线走初审、独立二审、保存与无模型批准重放，不联外网或数据库。"""
from copy import deepcopy
from itertools import count
import json
from unittest.mock import MagicMock

import pytest

from app.clients.split_constants import SECONDARY_REVIEW_PROMPT_VERSION, SECONDARY_REVIEW_PURPOSE
from app.models import CandidateStatus
from app.services.imports import ai_review as review, ai_review_materials as materials
from app.services.imports.ai_review_contract import ReviewFailure, evaluate_response
from app.services.imports.ai_review_native_schema import transcription_v7_native_schema
from app.services.imports.ai_review_safeguards import build_verification_request, evaluate_verification_response
from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA
from app.services.questions.source_review import content_hash_of
from tests.test_review_audit_and_baseline import _frozen_binding, _make_candidate, _make_job
from tests.test_transcription_v5_contract import figure_request
from tests.test_transcription_v7_contract import wire

F2 = "10000000-0000-0000-0000-000000000002"


def _request():
    req = figure_request()
    req["candidate"]["figures"].append({"role": "solution", "path": "/original/f2", "artifact_id": F2})
    req["candidate"]["solution_text"] = "如图，连接 AB。"
    req["bundle"].update(
        question_key=req["question_key"], bundle_hash=req["bundle_hash"],
        parts=[dict(part_id="p1", role="question", image_sha256="a" * 64, page_no=1),
               dict(part_id="p2", role="solution", image_sha256="b" * 64, page_no=20)],
    )
    req["bundle"]["figure_assets"].append(dict(figure_id="f2", source_part_id="p2", artifact_id=F2, sha256="d" * 64))
    req["images"][0]["sha256"] = "a" * 64
    req["images"].extend([dict(image_id="part:p2", role="solution", sha256="b" * 64),
                          dict(image_id="figure:f2", role="figure:p2", sha256="d" * 64)])
    for image in req["images"]:
        image.update(mime_type="image/jpeg", data=image["image_id"].encode())
    req["messages"] = [{}, {"content": [{"type": "text", "text": "初审"}]}]
    req["response_schema"] = TRANSCRIPTION_V7_SCHEMA
    return req


def _proof(source="f2", kept="f1"):
    return dict(figure_id=source, kept_figure_id=kept, has_additions=False,
                evidence=dict(image_ids=[f"figure:{source}", f"figure:{kept}"], observation="两图均为同一三角形，无新增连线"))


def _primary(req):
    return {**wire(req), "figure_exclusions": [{**_proof(), "reason": "解析页重印题干原图"}]}


def _secondary(verify):
    return dict(schema_version=verify["schema"], echo_token=verify["echo_token"], verified=True, issues=[],
                inspected_image_ids=[img["image_id"] for img in verify["images"]],
                confirmed_figure_exclusions=[_proof()])


def test_old_paper_without_hints_keeps_original_roles_images_and_explicit_references():
    req = _request()
    original = deepcopy(req["candidate"]["figures"])
    decision = evaluate_response(_primary(req), req, blockers=[])
    assert decision.status == "passed"
    assert req["candidate"]["figures"] == original
    assert decision.corrections["figures"] == [
        original[0], {**original[1], "duplicate_of": original[0]["artifact_id"],
                      "duplicate_reason": "解析页重印题干原图", "duplicate_origin": "ai"},
    ]
    assert review.verification_reasons(req, decision) == ["figure_exclusions"]
    # 解析引用题干图不要求单独再有一张解析图；显式引用排除图则不得通过。
    req["candidate"]["solution_text"] = "如图 figure:f2 所示。"
    denied = evaluate_response(_primary(req), req, blockers=[])
    assert denied.status == "needs_review" and not denied.corrections


@pytest.mark.parametrize("case", [
    "unknown", "self", "cycle", "double", "annotated", "wrong_images", "missing_part", "altered_sha",
    "other_question", "zjw", "option_orphan", "missing_asset", "distinct", "uncertain", "wrong_hint",
    "wrong_source", "upstream_additions", "student_scope", "target_option",
])
def test_exclusions_fail_closed(case):
    req = _request()
    raw = _primary(req)
    ops = raw["figure_exclusions"]
    if case == "unknown":
        ops[0].update(_proof("other"))
    elif case == "self":
        ops[0].update(_proof("f2", "f2"))
    elif case in ("cycle", "double"):
        ops.append({**_proof("f1" if case == "cycle" else "f2", "f2" if case == "cycle" else "f1"), "reason": "重印"})
    elif case == "annotated":
        ops[0]["has_additions"] = True
    elif case == "wrong_images":
        ops[0]["evidence"]["image_ids"] = ["figure:f2", "part:p1"]
    elif case == "missing_part":
        req["bundle"]["parts"].pop()
    elif case == "altered_sha":
        req["images"][-1]["sha256"] = "0" * 64
    elif case == "other_question":
        req["bundle"]["question_key"] = "q2"
    elif case == "zjw":
        req["source_context"]["pipeline_version"] = "zjw-question-llm-v1"
    elif case in ("student_scope", "target_option"):
        req["candidate"]["figures"][1]["role"] = "stem"
        if case == "student_scope":
            req["candidate"]["figures"][0]["role"] = "solution"
        else:
            req["candidate"]["figures"][0]["option_label"] = "A"
    elif case == "option_orphan":
        req["candidate"]["figures"][1].update(role="stem", option_label="B")
        req["candidate"].update(question_type="choice", options_json={"options": [{"label": "A", "text": "1"},
                                                                                {"label": "B", "text": ""}]})
        raw["fields"]["options_json"] = "match"
    elif case in ("wrong_source", "upstream_additions"):
        req["bundle"]["reprint_review"] = [
            dict(kind="figure", status="duplicate", figure_id="f2", kept_figure_id="f1",
                 source_part_id="p1" if case == "wrong_source" else "p2", has_additions=case == "upstream_additions"),
        ]
    elif case in ("distinct", "uncertain", "wrong_hint"):
        req["bundle"]["reprint_review"] = [
            dict(kind="figure", status="duplicate" if case == "wrong_hint" else case, figure_id="f2", kept_figure_id="f3"),
        ]
    decision = evaluate_response(raw, req, blockers=["figure_asset_missing"] if case == "missing_asset" else [])
    assert decision.status == "needs_review" and not decision.corrections


def test_hints_never_grant_permission_and_unresolved_text_stays_manual():
    req = _request()
    assert evaluate_response(wire(req), req, blockers=[]).status == "passed"
    req["bundle"]["reprint_review"] = [dict(kind="figure", status="duplicate", figure_id="f2", kept_figure_id="f1")]
    assert evaluate_response(wire(req), req, blockers=[]).status == "needs_review"
    req["bundle"]["reprint_review"] = [dict(kind="text", status="uncertain")]
    decision = evaluate_response(_primary(req), req, blockers=["reprint_unresolved"])
    assert decision.status == "needs_review" and not decision.corrections


@pytest.mark.parametrize("case", ["empty", "missing", "reversed", "annotated", "wrong_image", "missing_figure", "double"])
def test_independent_confirmation_must_cover_every_pair(case):
    req = _request()
    decision = evaluate_response(_primary(req), req, blockers=[])
    verify = build_verification_request(req, original=req["candidate"], corrections=decision.corrections,
                                        reasons=review.verification_reasons(req, decision))
    raw = _secondary(verify)
    proof = raw["confirmed_figure_exclusions"]
    if case == "empty":
        proof.clear()
    elif case == "missing":
        del raw["confirmed_figure_exclusions"]
    elif case == "reversed":
        proof[0] = _proof("f1", "f2")
    elif case == "annotated":
        proof[0]["has_additions"] = True
    elif case == "wrong_image":
        proof[0]["evidence"]["image_ids"] = ["figure:f1", "figure:f1"]
    elif case == "missing_figure":
        raw["inspected_image_ids"].pop()
    elif case == "double":
        proof.append(_proof())
    with pytest.raises(ReviewFailure):
        evaluate_verification_response(raw, verify)


def test_controlled_schema_requires_explicit_evidence_no_paths_or_untyped_flags():
    schema = transcription_v7_native_schema()
    assert "figure_exclusions" in schema["required"]
    assert set(schema["$defs"]["FigureExclusion"]["required"]) == set(_proof()) | {"reason"}
    assert "figure_exclusions" not in transcription_v7_native_schema(allow_exclusions=False)["properties"]
    req = _request()
    for change in ({"reason": "  "}, {"reason": "a" * 1001}, {"artifact_id": F2}, {"has_additions": 0}):
        data = _primary(req)
        data["figure_exclusions"][0].update(change)
        with pytest.raises(ReviewFailure):
            evaluate_response(data, req, blockers=[])


def _run_offline(monkeypatch, case):
    req = _request()
    job = _make_job(question_keys=[req["question_key"]])
    secondary = _frozen_binding()
    secondary.update(purpose=SECONDARY_REVIEW_PURPOSE, requested_purpose=SECONDARY_REVIEW_PURPOSE)
    secondary["request_parameters"]["prompt_version"] = SECONDARY_REVIEW_PROMPT_VERSION
    config = job.stage_inputs["ai_review"]
    config.update(response_schema=TRANSCRIPTION_V7_SCHEMA, secondary_review=secondary)
    if case in ("linked", "text_pending", "text_denied", "text_missing_proof"):
        from app.services.imports.ai_review_config import PDF_CONTENT_POLICY, PDF_RECEIPT_POLICY
        from app.services.questions.pdf_presentation import PDF_LINKS
        config.update(content_consistency_policy=PDF_CONTENT_POLICY, presentation_policy=PDF_LINKS, receipt_policy=PDF_RECEIPT_POLICY)
    candidate = _make_candidate(job, question_key=req["question_key"], status=CandidateStatus.review_required)
    candidate.figures = req["candidate"]["figures"]
    evidence = candidate.split_evidence
    evidence.update(pipeline_version="mineru-region-v1", figure_refs=deepcopy(req["bundle"]["figure_assets"]),
                    content_hash=content_hash_of(candidate),
                    reprint_review=[dict(kind="figure", status="duplicate", figure_id="f2", kept_figure_id="f1",
                                         has_additions=False, artifact_id="private")])
    if case.startswith("text_"):
        if case != "text_missing_proof":
            evidence["reprint_review"][0].update(source_part_id="p2", kept_source_part_id="p1")
        evidence["reprint_review"].append(dict(kind="text", status="uncertain", source_part_id="p2", block_id="b1"))
        evidence["problems"] = ["reprint_unresolved"]
    if case == "source_mismatch":
        evidence["figure_refs"][1]["source_part_id"] = "p1"
    binding = config["binding"]
    run = review._Run(job.id, "token", None, "test", review._configuration(job.stage_inputs), "source",
                      binding, (candidate.id,), secondary_review=secondary if case != "disabled" else None)
    original = materials.content_snapshot(candidate)
    claim = review._Claim(candidate.id, candidate.version, evidence["content_hash"], evidence["bundle_hash"],
                          evidence["question_key"], review._material_pointer(candidate, job), "input", original, ())
    state = {"questions": {str(candidate.id): {"attempt_token": "token", "input_fingerprint": "input",
                                              "logical_call_id": str(candidate.id), "model_calls": 0}}}
    db = MagicMock()
    db.get.return_value = candidate
    monkeypatch.setattr(materials, "load_current_bundle", lambda *a, **kw: req["bundle"])
    monkeypatch.setattr(materials, "_read_images", lambda *a: deepcopy(req["images"]))
    monkeypatch.setattr(review, "_lock_run", lambda *a: (job, state))
    monkeypatch.setattr(review, "_prepare", lambda *a, **kw: (materials.prepare_request(db, job, candidate, binding=binding), None))
    numbers = count(1)
    def reserve(*a, **kw):
        number = next(numbers)
        state["questions"][str(candidate.id)]["model_calls"] = number
        return number, str(candidate.id)

    monkeypatch.setattr(review, "_reserve", reserve)
    monkeypatch.setattr(review, "_note_attempt", lambda *a, **kw: None)
    calls = []

    def primary(request):
        calls.append(request["messages"])
        result = _primary({**request, "candidate": {"notes_text": None, **request["candidate"]}})
        if case == "linked":
            result["figure_anchors"] = [dict(field="stem_text", mode="place", figure_id="f1", label=None,
                                               quote=candidate.stem_text, image_id="part:p1")]
        return result

    def verifier(request):
        calls.append(request["messages"])
        raw = _secondary(request)
        if case == "text_missing_proof":
            raw.pop("confirmed_figure_exclusions")
        if case in ("denied", "text_denied"):
            raw.update(verified=False, issues=[dict(field="figures", message="新增辅助线，必须保留")])
        if case == "incomplete":
            raw.pop("confirmed_figure_exclusions")
        if case == "changed":
            req["images"][-1]["sha256"] = "0" * 64
        return raw

    review._run_candidate(db, run, claim, primary, post_repair_verifier=verifier)
    candidate.version += 1  # ORM 增版
    assert len(calls) == (1 if case == "disabled" else 2)
    for messages in calls:
        assert "artifact_id" not in json.dumps(messages) and F2 not in json.dumps(messages)
        assert len([b for b in messages[1]["content"] if b["type"] == "image_url"]) == 4
    hints = json.loads(calls[0][1]["content"][0]["text"].split("\n", 1)[1])["bundle"]["reprint_review"]
    assert hints[0]["has_additions"] is False
    if len(calls) == 2:
        assert calls[0][1]["content"][1:] == calls[1][1]["content"][1:]
        assert "figure_exclusions" in calls[0][0]["content"]
        if case == "text_missing_proof":
            assert "confirmed_figure_exclusions" not in calls[1][0]["content"]
            return candidate, job
        assert "confirmed_figure_exclusions" in calls[1][0]["content"]
        descriptor = json.loads(calls[1][1]["content"][0]["text"].split("\n", 1)[1])
        assert descriptor["original_candidate"]["figures"] == descriptor["repaired_candidate"]["figures"]
        assert descriptor["figure_exclusions"] == [dict(figure_id="f2", kept_figure_id="f1")]
        assert [item["figure_id"] for item in descriptor["visible_before"]] == ["f1", "f2"]
        assert [item["figure_id"] for item in descriptor["visible_after"]] == ["f1"]
    return candidate, job


@pytest.mark.parametrize("case", ["denied", "disabled", "incomplete", "source_mismatch", "changed"])
def test_no_exclusion_written_on_denial_or_changed_material(monkeypatch, case):
    candidate, job = _run_offline(monkeypatch, case)
    assert candidate.figures == _request()["candidate"]["figures"]
    assert candidate.status == CandidateStatus.review_required
    assert not review.current_ai_review_passed(candidate, job)


def test_linked_presentation_replays_only_with_verified_anchor_and_figure_relation(monkeypatch):
    candidate, job = _run_offline(monkeypatch, "linked")
    assert review.current_ai_review_passed(candidate, job)
    evidence = candidate.split_evidence
    anchor = evidence["content_provenance"]["presentation"]["anchors"][0]
    assert anchor["artifact_id"] == candidate.figures[0]["artifact_id"] and anchor["quote"] == candidate.stem_text
    anchor["quote"] = "失效的原文"
    assert not review.current_ai_review_passed(candidate, job)


@pytest.mark.parametrize("case", ["text_pending", "text_denied", "text_missing_proof"])
def test_verified_pair_can_be_saved_but_uncertain_text_never_passes(monkeypatch, case):
    candidate, job = _run_offline(monkeypatch, case)
    assert candidate.split_evidence["ai_review"]["status"] == "needs_review"
    assert bool(candidate.figures[1].get("duplicate_of")) == (case == "text_pending")
    assert not review.current_ai_review_passed(candidate, job)


def test_persist_and_replay_require_source_plus_both_receipts(monkeypatch):
    candidate, job = _run_offline(monkeypatch, "passed")
    record = candidate.split_evidence["ai_review"]
    assert record["status"] == "passed" and candidate.figures[1]["duplicate_origin"] == "ai"
    assert review.current_ai_review_passed(candidate, job)
    attempts = deepcopy(record["_attempts"])
    for container, field, value in (
        (record, "model_calls", 0), (record, "logical_call_id", str(job.id)),
        (record["_attempts"][-1], "number", 1), (record["post_repair_verification"], "model_name", "different"),
        (record, "_secondary_receipt", "0" * 64),
    ):
        before, container[field] = container[field], value
        assert not review.current_ai_review_passed(candidate, job)
        container[field] = before
    record["_attempts"][-1]["raw_result"]["confirmed_figure_exclusions"] = []
    assert not review.current_ai_review_passed(candidate, job)
    record["_attempts"] = deepcopy(attempts)
    record["_attempts"][0]["raw_result"]["figure_exclusions"][0]["has_additions"] = True
    assert not review.current_ai_review_passed(candidate, job)
    record["_attempts"] = attempts
    assert review.current_ai_review_passed(candidate, job)
    candidate.split_evidence["reprint_review"][0]["status"] = "uncertain"
    assert not review.current_ai_review_passed(candidate, job)
    candidate.figures[1]["duplicate_origin"] = "manual"
    assert review._write_protected(candidate)


def test_exclusion_does_not_turn_unrelated_formula_doubt_into_approval():
    req = _request()
    raw = _primary(req)
    doubt = {"problem": "ambiguous", "evidence": {"image_ids": ["part:p1"], "observation": "上标不清"}}
    raw["fields"]["formulas"] = doubt
    decision = evaluate_response(raw, req, blockers=[])
    assert decision.status == "needs_review"
    assert decision.corrections["figures"][1]["duplicate_origin"] == "ai"
    raw["material"] = {**doubt, "problem": "source_incomplete"}
    decision = evaluate_response(raw, req, blockers=[])
    assert decision.status == "needs_review" and not decision.corrections


def test_role_repairs_still_require_the_full_mapping_and_independent_exclusion_evidence():
    req = _request()
    raw = _primary(req)
    raw["fields"]["figures"] = {
        "value": [dict(figure_id=fid, role="stem", option_label=None) for fid in ("f1", "f2")],
        "evidence": _proof()["evidence"],
    }
    decision = evaluate_response(raw, req, blockers=[])
    assert decision.status == "passed"
    assert set(review.verification_reasons(req, decision)) == {"figure_exclusions", "figures_modified"}
    assert decision.corrections["figures"][1]["role"] == "stem"
    assert decision.corrections["figures"][1]["duplicate_origin"] == "ai"
    raw["fields"]["figures"]["value"].pop()
    incomplete = evaluate_response(raw, req, blockers=[])
    assert incomplete.status == "needs_review" and not incomplete.corrections


def test_reconfirmed_exclusion_still_requires_independent_verification():
    req = _request()
    first = evaluate_response(_primary(req), req, blockers=[])
    req["candidate"]["figures"] = first.corrections["figures"]
    again = evaluate_response(_primary(req), req, blockers=[])
    assert not again.corrections and review.verification_reasons(req, again) == ["figure_exclusions"]
    assert evaluate_response(wire(req), req, blockers=[]).status == "needs_review"


def test_frozen_legacy_protocol_never_auto_approves_new_duplicate_hints():
    job = _make_job()
    candidate = _make_candidate(job)
    assert "reprint_unresolved" not in review._blockers(candidate, job)
    candidate.split_evidence["reprint_review"] = [
        dict(kind="figure", status="duplicate", figure_id="f2", kept_figure_id="f1"),
    ]
    assert "reprint_unresolved" in review._blockers(candidate, job)
    job.stage_inputs["ai_review"]["response_schema"] = TRANSCRIPTION_V7_SCHEMA
    assert "reprint_unresolved" not in review._blockers(candidate, job)


@pytest.mark.parametrize("case", [
    "unrelated_formula_rejected",
    "unrelated_solution_rejected",
    "options_rejected",
    "transcription_rejected",
    "missing_confirmed_pair",
    "unverified_role_required",
])
def test_confirmed_figure_exclusions_isolated_from_unrelated_secondary_rejections(monkeypatch, case):
    from app.services.imports.ai_review_config import PDF_CONTENT_POLICY, PDF_RECEIPT_POLICY
    from app.services.questions.content_provenance import serialize_ai_review

    req = _request()
    req["candidate"]["formulas"] = {"items": ["x=1"]}
    job = _make_job(question_keys=[req["question_key"]])
    secondary = _frozen_binding()
    secondary.update(purpose=SECONDARY_REVIEW_PURPOSE, requested_purpose=SECONDARY_REVIEW_PURPOSE)
    secondary["request_parameters"]["prompt_version"] = SECONDARY_REVIEW_PROMPT_VERSION
    config = job.stage_inputs["ai_review"]
    config.update(
        response_schema=TRANSCRIPTION_V7_SCHEMA, secondary_review=secondary,
        content_consistency_policy=PDF_CONTENT_POLICY, receipt_policy=PDF_RECEIPT_POLICY,
    )
    candidate = _make_candidate(job, question_key=req["question_key"], status=CandidateStatus.review_required)
    candidate.figures = deepcopy(req["candidate"]["figures"])
    if case == "unverified_role_required":
        candidate.figures[1]["role"] = "unknown"
    candidate.formulas = deepcopy(req["candidate"]["formulas"])
    candidate.solution_text = req["candidate"]["solution_text"]
    evidence = candidate.split_evidence
    evidence.update(
        pipeline_version="mineru-region-v1", figure_refs=deepcopy(req["bundle"]["figure_assets"]),
        content_hash=content_hash_of(candidate),
        reprint_review=[dict(kind="figure", status="duplicate", figure_id="f2", kept_figure_id="f1",
                             has_additions=False, source_part_id="p2", kept_source_part_id="p1")],
    )
    binding = config["binding"]
    run = review._Run(job.id, "token", None, "test", review._configuration(job.stage_inputs), "source",
                      binding, (candidate.id,), secondary_review=secondary)
    original = materials.content_snapshot(candidate)
    claim = review._Claim(candidate.id, candidate.version, evidence["content_hash"], evidence["bundle_hash"],
                          evidence["question_key"], review._material_pointer(candidate, job), "input", original, ())
    state = {"questions": {str(candidate.id): {"attempt_token": "token", "input_fingerprint": "input",
                                              "logical_call_id": str(candidate.id), "model_calls": 0}}}
    db = MagicMock()
    db.get.return_value = candidate
    monkeypatch.setattr(materials, "load_current_bundle", lambda *a, **kw: req["bundle"])
    monkeypatch.setattr(materials, "_read_images", lambda *a: deepcopy(req["images"]))
    monkeypatch.setattr(review, "_lock_run", lambda *a: (job, state))
    monkeypatch.setattr(review, "_prepare", lambda *a, **kw: (materials.prepare_request(db, job, candidate, binding=binding), None))
    numbers = count(1)

    def reserve(*a, **kw):
        number = next(numbers)
        state["questions"][str(candidate.id)]["model_calls"] = number
        return number, str(candidate.id)

    monkeypatch.setattr(review, "_reserve", reserve)
    monkeypatch.setattr(review, "_note_attempt", lambda *a, **kw: None)

    def primary(request):
        raw = _primary({**request, "candidate": {"notes_text": None, **request["candidate"]}})
        raw["fields"]["formulas"] = {
            "value": ["x=2"], "evidence": {"image_ids": ["part:p2"], "observation": "修正公式"},
        }
        if case == "unverified_role_required":
            raw["fields"]["figures"] = {
                "value": [dict(figure_id="f1", role="stem", option_label=None),
                          dict(figure_id="f2", role="solution", option_label=None)],
                "evidence": _proof()["evidence"],
            }
        return raw

    def verifier(request):
        raw = _secondary(request)
        issue_field = {
            "unrelated_formula_rejected": "formulas",
            "unrelated_solution_rejected": "solution_text",
            "options_rejected": "options_json",
            "transcription_rejected": "transcription",
        }.get(case, "formulas")
        raw.update(verified=False, issues=[dict(field=issue_field, message="该字段仍存疑")])
        if case == "missing_confirmed_pair":
            raw["confirmed_figure_exclusions"] = []
        return raw

    review._run_candidate(db, run, claim, primary, post_repair_verifier=verifier)
    candidate.version += 1
    record = candidate.split_evidence["ai_review"]
    assert candidate.status == CandidateStatus.review_required
    assert record["status"] == "needs_review" and record.get("result") is None
    assert candidate.formulas == {"items": ["x=1"]}
    assert not review.current_ai_review_passed(candidate, job)
    public = serialize_ai_review(record)
    assert public["post_repair_verification"]["verified"] is False
    expected_preserved = case in {"unrelated_formula_rejected", "unrelated_solution_rejected"}
    assert bool(candidate.figures[1].get("duplicate_of")) is expected_preserved
    if expected_preserved:
        assert candidate.figures[1]["duplicate_origin"] == "ai"
        assert candidate.figures[1]["duplicate_of"] == req["candidate"]["figures"][0]["artifact_id"]
    else:
        assert candidate.figures == original["figures"]
