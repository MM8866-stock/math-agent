"""真实显示语义贯穿文字绑定、组装、审核输入和终态裁决；不调用模型。"""
from copy import deepcopy
import json

import pytest

from app.services.imports import ai_review_materials
from app.services.imports.ai_review_contract import evaluate_response
from app.services.imports.ai_review_safeguards import (
    build_verification_request, evaluate_verification_response, high_risk_repair_reasons,
)
from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA
from app.services.imports.block_field_assembly import assemble_fields
from app.services.imports.option_prefixes import PREFIX_PROBLEM
from tests.test_layout_text_bindings import assembly_sample, wire as layout_wire
from tests.test_review_audit_and_baseline import _make_candidate, _make_job
from tests.test_transcription_v6_contract import request as v6_request, response as v6_response
from tests.test_transcription_v7_contract import repair, wire as review_wire


@pytest.mark.parametrize(("first", "prefix", "next_page", "expected", "suspect"), [
    ("A. 3/10", "", "", "A. 3/10", True),
    ("B. 3/10", "", "", "B. 3/10", True),
    ("（A） A∩B", "（A）", "", "A∩B", False),
    ("A. A∩B", "A.", "", "A∩B", False),
    ("A. A. Einstein", "A.", "", "A. Einstein", True),
    ("A. A. 3/10", "A.", "", "A. 3/10", True),
    ("A.", "A.", "A. Einstein 提出", "A. Einstein 提出", False),
    ("A. 第一行", "A.", "A. 第二行", "第一行\nA. 第二行", False),
])
def test_bound_option_text_and_source_labels(first, prefix, next_page, expected, suspect):
    blocks, data = layout_wire()
    question = data["questions"][0]
    first_segment = {"field": "option", "option_label": "A", "source_text": first}
    if prefix:
        first_segment["source_prefix"] = prefix
    question["text_bindings"][0]["segments"].append(first_segment)
    blocks[0]["text"] += " " + first
    second_segments = question["text_bindings"][1]["segments"][2:]  # B–D
    if next_page:
        second_segments.insert(0, {"field": "option", "option_label": "A", "source_text": next_page})
    question["text_bindings"][1]["segments"] = second_segments
    blocks[1]["text"] = " ".join(s["source_text"] for s in second_segments)
    bundle, content = assembly_sample((blocks, data))
    result = assemble_fields(bundle, content)
    assert result["options"][0] == {"label": "A", "text": expected}
    assert (PREFIX_PROBLEM in result["problems"]) == suspect


def test_question_11_from_sealed_binding_to_review_and_joint_repair(monkeypatch):
    blocks, payload = layout_wire()
    segments = payload["questions"][0]["text_bindings"][1]["segments"]
    fractions = ["3/10", "3/5", "1/2", "1/4"]
    for segment, fraction in zip(segments[1:], fractions, strict=True):
        del segment["source_prefix"]
        segment["source_text"] = f"{segment['option_label']}. {fraction}"
    blocks[1]["text"] = " ".join(s["source_text"] for s in segments)
    bundle, content = assembly_sample((blocks, payload))
    assembled = assemble_fields(bundle, content)
    assert PREFIX_PROBLEM in assembled["problems"]

    job = _make_job()
    job.stage_inputs["ai_review"]["response_schema"] = TRANSCRIPTION_V7_SCHEMA
    job.stage_inputs["source_edition"] = "annotated"
    candidate = _make_candidate(job)
    candidate.options_json = {"options": assembled["options"]}
    candidate.answer_text = "C"
    candidate.solution_text = "故选 C。\n【标注】【知识点】条件概率；古典概型"
    monkeypatch.setattr(ai_review_materials, "load_current_bundle", lambda *a, **kw: bundle)
    monkeypatch.setattr(ai_review_materials, "_read_images", lambda *a: [
        {"image_id": "part:p1", "role": "question", "sha256": "a"*64, "mime_type": "image/png", "data": b"png"},
    ])
    req = ai_review_materials.prepare_request(None, job, candidate, binding=job.stage_inputs["ai_review"]["binding"])
    descriptor = json.loads(req["messages"][1]["content"][0]["text"].split("\n", 1)[1])
    assert descriptor["check_option_prefixes"] == list("ABCD")
    assert descriptor["option_display_preview"][0] == "[A] A. 3/10"
    # 空备注在真实候选快照中省略；构造测试用模型观察时显式表示缺失。
    data = review_wire({**req, "candidate": {**req["candidate"], "notes_text": None}})
    data["fields"]["solution_text"] = repair("故选 C。")
    data["fields"]["notes_text"] = repair("【标注】【知识点】条件概率；古典概型")
    for blockers in (assembled["problems"], []):  # 旧候选可能尚无组装告警。
        miss = evaluate_response(data, req, blockers=blockers)
        assert miss.status == "needs_review"
        assert any(i["code"] == PREFIX_PROBLEM for i in miss.issues)
    fixed = {"options": [{"label": label, "text": value} for label, value in zip("ABCD", fractions, strict=True)]}
    data["fields"]["options_json"] = repair(fixed)
    result = evaluate_response(data, req, blockers=assembled["problems"])
    assert result.status == "passed" and not result.issues
    assert result.corrections == {"options_json": fixed, "solution_text": "故选 C。",
                                  "notes_text": "【标注】【知识点】条件概率；古典概型"}
    reasons = high_risk_repair_reasons(req["candidate"], result.corrections)
    assert "options_modified" in reasons
    verify = build_verification_request(req, original=req["candidate"], corrections=result.corrections, reasons=reasons)
    repaired = json.loads(verify["messages"][1]["content"][0]["text"].split("\n", 1)[1])["repaired_candidate"]
    assert repaired["options_json"] == fixed and repaired["notes_text"] == result.corrections["notes_text"]
    confirmation = {"schema_version": verify["schema"], "echo_token": verify["echo_token"],
                    "verified": True, "issues": [], "inspected_image_ids": data["inspected_image_ids"]}
    assert evaluate_verification_response(confirmation, verify) == (True, [])
    partial = deepcopy(fixed)
    partial["options"][-1]["text"] = "D. 1/4"
    data["fields"]["options_json"] = repair(partial)
    denied = evaluate_response(data, req, blockers=assembled["problems"])
    assert denied.status == "needs_review" and "options_json" not in denied.corrections
    data["fields"]["options_json"] = repair({"options": fixed["options"][:-1]})
    dropped = evaluate_response(data, req, blockers=assembled["problems"])
    assert dropped.status == "needs_review" and "options_json" not in dropped.corrections


def test_live_v6_and_historical_replay_use_their_own_prefix_evidence():
    req = v6_request(question_type="choice", options_json={"options": [{"label": "A", "text": "A. Einstein"}]})
    data = v6_response(req)
    data["field_checks"]["options_json"] = "ok"

    def status():
        return evaluate_response(data, req, blockers=[PREFIX_PROBLEM]).status

    assert status() == "passed"  # 历史快照可以重放。
    req["bundle"]["option_body_markers"] = {}
    assert status() == "needs_review"
    req["bundle"]["option_body_markers"] = {"A": "A"}  # 已消费独立标签，正文另外印有 A.
    assert status() == "passed"


@pytest.mark.parametrize("options", [
    ["A. 3/10"], {"options": ["A. 3/10"]}, [{"key": "A", "text": "A. 3/10"}],
])
def test_new_reviews_of_legacy_option_formats_check_the_visible_prefix(options):
    req = v6_request(question_type="choice", options_json=options)
    req["bundle"]["option_body_markers"] = {}
    data = review_wire(req)
    decision = evaluate_response(data, req, blockers=[])
    assert decision.status == "needs_review"
    assert any(i["code"] == PREFIX_PROBLEM for i in decision.issues)


def test_repair_cannot_remove_a_body_initial_with_its_own_source_label():
    req = v6_request(question_type="choice", options_json=[{"label": "A", "text": "A. Einstein"}])
    req["bundle"]["option_body_markers"] = {"A": "A"}
    data = review_wire(req)
    data["fields"]["options_json"] = repair([{"label": "A", "text": "Einstein"}])
    decision = evaluate_response(data, req, blockers=[])
    assert decision.status == "needs_review" and "options_json" not in decision.corrections


def test_routing_only_approves_verified_prefix_repair(sync_session_factory, clean_business_tables, tmp_path, monkeypatch):
    from sqlalchemy import select
    from app.models import CandidateStatus, Question, QuestionCandidate
    from app.models.question import QuestionType
    from app.services.imports.ai_review import current_ai_review_passed, run_ai_review
    from tests.test_ai_review_engine import _seed_secondary_review_binding
    from tests.test_rule_assembly_review import (
        _FakeEmbeddingClient, _seed_rule_region, run_embedding, run_extracting_questions, run_import_job, run_route,
    )

    with sync_session_factory() as db:
        job, *_ = _seed_rule_region(db, tmp_path, monkeypatch)
        _seed_secondary_review_binding(db, job)
        inputs = deepcopy(job.stage_inputs)
        inputs["ai_review"]["response_schema"] = TRANSCRIPTION_V7_SCHEMA
        inputs["ai_review"]["binding"]["request_parameters"]["max_attempts"] = 2
        job.stage_inputs = inputs
        db.commit()
        run_extracting_questions(db, job.id)
        rows = db.scalars(select(QuestionCandidate).where(
            QuestionCandidate.import_job_id == job.id).order_by(QuestionCandidate.source_order)).all()
        pending, repaired = rows
        for row in rows:
            row.options_json = {"options": [{"label": "A", "text": "A. 3/10"}, {"label": "B", "text": "B. 1/2"}]}
            row.question_type = QuestionType.choice
            row.split_evidence = {**row.split_evidence, "problems": [PREFIX_PROBLEM]}
        db.commit()
        fixed = {"options": [{"label": "A", "text": "3/10"}, {"label": "B", "text": "1/2"}]}

        def reviewer(req):
            data = review_wire({**req, "candidate": {"notes_text": None, **req["candidate"]}})
            if req["candidate_id"] == str(repaired.id):
                data["fields"]["options_json"] = {"value": fixed, "evidence": {
                    "image_ids": data["inspected_image_ids"], "observation": "选项序号在原图只出现一次",
                }}
            return data

        def verifier(req):
            return {"schema_version": req["schema"], "echo_token": req["echo_token"], "verified": True,
                    "issues": [], "inspected_image_ids": [i["image_id"] for i in req["images"]]}

        run_ai_review(db, job.id, reviewer=reviewer, post_repair_verifier=verifier)
        db.expire_all()
        assert pending.split_evidence["ai_review"]["status"] == "needs_review"
        record = repaired.split_evidence["ai_review"]
        assert record["status"] == "passed", record["issues"]
        assert record["post_repair_verification"]["verified"] is True
        assert PREFIX_PROBLEM not in repaired.split_evidence["problems"]
        assert current_ai_review_passed(repaired, job)
        run_embedding(db, job.id, client_factory=_FakeEmbeddingClient)
        assert run_import_job(db, job.id)
        run_route(db, job.id)
        db.expire_all()
        assert pending.status == CandidateStatus.review_required and repaired.status == CandidateStatus.approved
        assert repaired.options_json == fixed and current_ai_review_passed(repaired, job)
        # 自动批准是逐题结论；另一题仍待审，整卷尚未定稿。
        assert db.scalar(select(Question.id).where(Question.created_by_job_id == job.id)) is None
