"""新 PDF 自动审核：冻结设置、动态档位与修后内容交叉核验。仅走离线替身。"""
from copy import deepcopy
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import UUID, uuid4

import pytest

from app.schemas.process_policy import ProcessPolicyPatch, parameter_defaults, validate_parameters
from app.services.imports import ai_review as review, recognition
from app.services.imports.ai_review_config import (
    PDF_CONTENT_POLICY, PDF_THINKING_POLICY, REVIEW_PURPOSE, ai_review_enabled,
)
from app.services.imports.ai_review_contract import ReviewFailure, ReviewReason, evaluate_response
from app.services.imports.ai_review_materials import source_context
from app.services.imports.ai_review_native_schema import transcription_v7_native_schema
from app.services.imports.ai_review_safeguards import initial_thinking_level
from app.services.imports.ai_review_transcription_v7 import (
    BASE_SYSTEM_PROMPT, SYSTEM_PROMPT, TRANSCRIPTION_V7_SCHEMA, ZJW_TEXT_ACTIONS,
)
from app.services.imports.execution_config import execution_summary
from app.services.settings.process_policies import patch_policy, to_dto
from app.utils.errors import BusinessError
from tests.test_ai_review_reprints import _primary, _request as _with_figures
from tests.test_review_audit_and_baseline import _attach_valid_ai_record, _frozen_binding, _make_candidate, _make_job
from tests.test_transcription_v4_contract import _evidence, _request
from tests.test_transcription_v7_contract import wire


LEVELS = ["off", "minimal", "low", "medium", "high", "xhigh"]


def _pdf(req=None):
    req = req or _request()
    req["response_schema"] = TRANSCRIPTION_V7_SCHEMA
    req["source_context"].update(content_consistency_policy=PDF_CONTENT_POLICY,
                                 initial_thinking_policy=PDF_THINKING_POLICY)
    if "parts" not in req["bundle"]:
        req["bundle"]["parts"] = [dict(part_id="p1", role="question", image_sha256="a" * 64, page_no=1)]
        req["images"][0]["sha256"] = "a" * 64
    return req


def _binding(cap="high"):
    binding = _frozen_binding()
    binding["request_parameters"]["thinking_level"] = cap
    binding["model_capabilities"].update(thinking_levels=LEVELS, supports_reasoning=True)
    return binding


@pytest.mark.asyncio
async def test_old_policy_defaults_off_and_only_primary_pdf_control_can_enable():
    row = SimpleNamespace(purpose=REVIEW_PURPOSE, version=1, created_at=datetime.now(timezone.utc),
                          initialization_source="test", parameters=dict(pdf_thinking_level="high", zjw_thinking_level="off"))
    db = SimpleNamespace(scalar=AsyncMock(return_value=row), flush=AsyncMock())
    dto = to_dto(row)
    assert dto.parameters["pdf_dynamic_thinking"] is False and "pdf_dynamic_thinking" in dto.editable_fields
    assert "pdf_dynamic_thinking" not in row.parameters
    saved = await patch_policy(db, REVIEW_PURPOSE, ProcessPolicyPatch(version=1, parameters={"pdf_dynamic_thinking": True}), None)
    assert saved.version == 2 and saved.parameters["pdf_dynamic_thinking"] is True
    assert saved.parameters["pdf_thinking_level"] == "high" and saved.parameters["zjw_thinking_level"] == "off"
    assert saved.fixed_parameters == dto.fixed_parameters
    db.flush.assert_awaited_once()
    for level in ("inherit", "off", "minimal"):
        with pytest.raises(BusinessError):
            await patch_policy(db, REVIEW_PURPOSE, ProcessPolicyPatch(version=2, parameters={"pdf_thinking_level": level}), None)
    assert row.version == 2 and row.parameters["pdf_thinking_level"] == "high"
    db.flush.assert_awaited_once()
    with pytest.raises(BusinessError):
        validate_parameters("question_secondary_review", {"pdf_dynamic_thinking": True})
    for invalid in (0, 1, "true", "false", None):
        with pytest.raises(BusinessError):
            validate_parameters(REVIEW_PURPOSE, {"pdf_dynamic_thinking": invalid})


@pytest.mark.asyncio
@pytest.mark.parametrize("enabled", [False, True])
async def test_pdf_creation_only_freezes_explicit_policy(monkeypatch, enabled):
    provider = SimpleNamespace(id=uuid4(), version=1, is_enabled=True, api_key_ciphertext=b"dummy", api_base_url="offline")
    db = SimpleNamespace(
        scalar=AsyncMock(return_value=SimpleNamespace(
            id=uuid4(), config_version=1, provider_id=provider.id, is_enabled=True, parameters={}, model_name="test",
        )),
        get=AsyncMock(return_value=provider),
    )
    params = {**parameter_defaults(REVIEW_PURPOSE), "pdf_dynamic_thinking": enabled, "pdf_thinking_level": "high"}
    monkeypatch.setattr(recognition, "current_policy", AsyncMock(return_value=SimpleNamespace(version=3, parameters=params)))
    monkeypatch.setattr(recognition, "current_capabilities", AsyncMock(return_value={
        "supports_images": True, "supports_reasoning": True, "thinking_levels": LEVELS, "max_output_tokens": 1024,
    }))
    original = recognition._resolve_binding

    async def resolve(db, purpose, **kwargs):
        if purpose == REVIEW_PURPOSE:
            return await original(db, purpose, **kwargs)
        if purpose == "question_secondary_review":
            return None, "secondary_review_unconfigured"
        return _frozen_binding(), None

    monkeypatch.setattr(recognition, "_resolve_binding", resolve)
    monkeypatch.setattr(recognition.settings, "MINERU_MODEL_VERSION", "vlm")
    monkeypatch.setattr(recognition.settings, "MINERU_TOKEN", "offline")
    monkeypatch.setattr(recognition.settings, "MINERU_REGION_ENABLED", True)
    snapshot = await recognition._freeze_region_selection(db, None, version="mineru-region-v1", source_edition="annotated")
    assert ai_review_enabled(snapshot)
    pdf = snapshot["ai_review"]
    assert pdf["content_consistency_policy"] == PDF_CONTENT_POLICY
    assert pdf.get("initial_thinking_policy") == (PDF_THINKING_POLICY if enabled else None)
    assert any(item["key"] == "ai_review.initial_thinking_policy" for item in execution_summary(snapshot)["values"]) is enabled
    frozen = pdf["binding"]["request_parameters"]
    assert frozen["thinking_level"] == "high" and "pdf_dynamic_thinking" not in frozen
    zjw, _ = await original(db, REVIEW_PURPOSE, images=True, review_pipeline="zjw-question-llm-v1")
    assert "pdf_dynamic_thinking" not in zjw and zjw["request_parameters"]["thinking_level"] == "off"
    params["pdf_dynamic_thinking"] = not enabled
    assert source_context(SimpleNamespace(stage_inputs=snapshot)).get("initial_thinking_policy") == pdf.get("initial_thinking_policy")
    bad = deepcopy(snapshot)
    bad["ai_review"]["initial_thinking_policy"] = "unknown"
    with pytest.raises(BusinessError):
        ai_review_enabled(bad)
    assert "initial_thinking_policy" not in source_context(_make_job())


@pytest.mark.parametrize("case, expected", [
    ("plain", "low"), ("multi_page", "medium"), ("figures", "medium"), ("reprint", "high"),
    ("blocker", "high"), ("source_mismatch", "high"), ("live_no_low", "medium"), ("live_no_cap", None),
    ("inherit", None), ("off", None), ("minimal", None), ("low", "low"), ("disabled", None),
    ("old", None), ("resume", None), ("zjw", None), ("unsupported", None),
])
def test_dynamic_initial_level_only_uses_verified_structure_and_intersection(case, expected):
    req = _pdf(_with_figures()) if case in {"multi_page", "figures", "low"} else _pdf()
    binding = _binding(case if case in {"inherit", "off", "minimal", "low"} else "high")
    model = SimpleNamespace(thinking_levels=tuple(LEVELS))
    if case == "multi_page":
        req["candidate"]["figures"] = []
        req["bundle"]["figure_assets"] = []
        req["images"] = [item for item in req["images"] if item["role"] in ("question", "solution")]
    elif case == "reprint":
        req["bundle"]["reprint_review"] = [{"kind": "text", "status": "duplicate"}]
    elif case == "source_mismatch":
        req["images"][0]["sha256"] = "d" * 64
    elif case == "live_no_low":
        model.thinking_levels = ("medium", "high")
    elif case == "live_no_cap":
        model.thinking_levels = ("low", "xhigh")
    elif case == "disabled":
        req["source_context"].pop("initial_thinking_policy")
    elif case == "old":
        req["source_context"].pop("content_consistency_policy")
    elif case == "zjw":
        req["source_context"]["pipeline_version"] = "zjw-question-llm-v1"
    elif case == "unsupported":
        binding["model_capabilities"]["supports_reasoning"] = False
    before = deepcopy(binding)
    assert initial_thinking_level(req, binding, model, blockers=["missing_figure"] if case == "blocker" else [],
                                  number=2 if case == "resume" else 1) == expected
    assert binding == before


@pytest.mark.parametrize("parallel", [False, True])
def test_live_dispatch_and_validation_retry_never_exceed_pdf_cap(monkeypatch, parallel):
    req = _pdf()
    raw = wire(req)
    req["messages"] = [{"role": "system", "content": "test"}]
    binding = _binding("medium")
    binding["request_parameters"].update(max_attempts=3, retry_delay_seconds=0)
    model = SimpleNamespace(thinking_levels=tuple(LEVELS), thinking_level="medium")
    claim = SimpleNamespace(candidate_id=UUID(req["candidate_id"]), blockers=(), original=req["candidate"])
    run = review._Run(uuid4(), "token", None, "test", "cfg", "source", binding, (claim.candidate_id,))
    reserve = Mock(side_effect=[(i, uuid4()) for i in (1, 2, 3)])
    save = Mock()
    levels = []

    def network(*args, thinking_level_override=None):
        levels.append(thinking_level_override)
        if len(levels) < 3:
            return "{"  # 已收到的确定错误响应，允许带修正提示重试。
        return raw

    monkeypatch.setattr(review, "_network_review", network)
    monkeypatch.setattr(review, "_claim_candidate", lambda *a: claim)
    monkeypatch.setattr(review, "_prepare", lambda *a, **kw: (req, model))
    monkeypatch.setattr(review, "_reserve", reserve)
    monkeypatch.setattr(review, "_note_attempt", Mock())
    monkeypatch.setattr(review, "_save", save)
    if parallel:
        review._run_candidates_concurrently(Mock(), run, concurrency=1)
    else:
        review._run_candidate(Mock(), run, claim, None)
    decision, attempts = save.call_args.args[-2:]
    assert decision.status == "passed"
    assert levels == ["low", "medium", "medium"] == [a["thinking_level"] for a in attempts]
    assert reserve.call_count == len(attempts) == 3


@pytest.mark.parametrize("case, expected", [
    ("missing_id", "figure_reference_invalid"), ("label", "answer_option_invalid"),
    ("needed", "solution_figure_required"), ("reuses_stem", None), ("subparts", None),
    ("zjw", None), ("manual", None), ("legacy", None), ("corrected", None),
])
def test_cross_checks_on_final_content_not_keywords_or_legacy_jobs(case, expected):
    req = _pdf(_request(
        question_type="choice", options_json={"options": [{"label": "A", "text": "1"}, {"label": "B", "text": "2"}]},
        answer_text="C" if case in {"label", "zjw", "manual", "legacy", "corrected"} else "A",
        solution_text="如图所示。" if case != "missing_id" else "见 figure:missing",
    ))
    if case == "reuses_stem":
        req = _pdf(_with_figures())
        req["candidate"]["figures"][1]["role"] = "stem"
    if case == "subparts":
        req["candidate"].update(stem_text="(1) 求值；(2) 比较；(3) 总结。", solution_text="(1) 先代入；(2) 综合作答。")
    if case == "zjw":
        req["source_context"]["pipeline_version"] = "zjw-question-llm-v1"
    if case == "manual":
        req["bundle"]["source_type"] = "pdf_manual"
    if case == "legacy":
        req["source_context"].pop("content_consistency_policy")
    raw = wire(req)
    if case == "needed":
        raw["solution_figure_required"] = True
    if case == "corrected":
        raw["fields"]["answer_text"] = {"value": "A", "evidence": {"image_ids": ["part:p1"], "observation": "原卷答案 A"}}
    decision = evaluate_response(raw, req, blockers=[])
    if expected:
        assert decision.status == "needs_review" and expected in {i["code"] for i in decision.issues}
    else:
        assert decision.status == "passed", decision.issues
    if case == "corrected":
        assert decision.corrections["answer_text"] == "A"


def test_disclosing_required_solution_diagram_prevents_hiding_the_last_one():
    req = _pdf(_with_figures())
    raw = _primary(req)
    raw["solution_figure_required"] = True
    decision = evaluate_response(raw, req, blockers=[])
    assert decision.status == "needs_review" and not decision.corrections
    assert decision.response["solution_figure_required"] is True
    raw["solution_figure_required"] = "true"
    with pytest.raises(ReviewFailure):
        evaluate_response(raw, req, blockers=[])
    assert transcription_v7_native_schema()["properties"]["solution_figure_required"] == {"type": "boolean"}
    assert "solution_figure_required" not in transcription_v7_native_schema(check_solution_figure=False)["properties"]


def test_real_option_binding_cannot_reference_a_missing_label():
    req = _pdf(_with_figures())
    req["candidate"].update(question_type="choice", options_json={"options": [{"label": "A", "text": "1"},
                                                                            {"label": "B", "text": "2"}]})
    req["candidate"]["figures"][0]["option_label"] = "D"
    decision = evaluate_response(wire(req), req, blockers=[])
    assert decision.status == "needs_review" and "option_figure_invalid" in {i["code"] for i in decision.issues}


def test_replay_requires_the_original_auxiliary_diagram_signal():
    job = _make_job()
    job.stage_inputs["ai_review"].update(content_consistency_policy=PDF_CONTENT_POLICY)
    candidate = _make_candidate(job)
    record = _attach_valid_ai_record(candidate, job, response_schema=TRANSCRIPTION_V7_SCHEMA)
    raw = deepcopy(record["_validated_response"])
    record["_attempts"][0]["raw_result"] = raw
    assert review.current_ai_review_passed(candidate, job)
    raw["solution_figure_required"] = True
    assert not review.current_ai_review_passed(candidate, job)


@pytest.mark.parametrize("level", ["off", "low", "medium", "high"])
def test_fixed_pdf_does_not_escalate_even_after_feedback(level):
    request = _pdf()
    request["messages"] = [{"role": "user", "content": "原题"}]
    request["source_context"].pop("initial_thinking_policy")
    claim = SimpleNamespace(candidate_id=uuid4())
    run = review._Run(uuid4(), "t", None, "x", "cfg", "src", _binding(level), (claim.candidate_id,), pdf_guarded=True)
    err = ReviewFailure("ai_review_invalid_response", "格式无效", diagnostic="请给出完整 JSON")
    retry, _, override = review._retry_plan(run, claim, request, SimpleNamespace(thinking_level=level), err,
                                            {"number": 1, "raw_result": "{"}, None, None)
    assert retry and override is None


@pytest.mark.parametrize("kind,allowed", [("read", False), ("write", False), ("unknown", False),
                                           ("connect", True), ("pool", True), ("rate", True)])
def test_pdf_primary_and_secondary_do_not_rebill_unknown_receipts(kind, allowed):
    import httpx
    request = _pdf()
    claim = SimpleNamespace(candidate_id=uuid4())
    binding = _binding()
    run = review._Run(uuid4(), "t", None, "x", "cfg", "src", binding, (claim.candidate_id,),
                      secondary_review=binding, pdf_guarded=True)
    exc = {"read": httpx.ReadTimeout("read"), "write": httpx.WriteError("write"),
           "unknown": ReviewFailure("ai_review_call_failed", "?"), "connect": httpx.ConnectTimeout("connect"),
           "pool": httpx.PoolTimeout("pool"),
           "rate": httpx.HTTPStatusError("rate", request=httpx.Request("POST", "https://example.org"),
                                         response=httpx.Response(429))}[kind]
    err = exc if isinstance(exc, ReviewFailure) else review._call_failure(exc)
    assert review._retry_plan(run, claim, request, None, err, {"number": 1}, None, None)[0] is allowed
    assert review._verify_retry_plan(run, claim, err, {}, 1)[0] is allowed


@pytest.mark.parametrize("case", ["reserved", "received", "secondary_reserved", "unknown", "invalid"])
def test_pdf_worker_restarted_with_open_reservations_never_sends_again(monkeypatch, case):
    claim = SimpleNamespace(candidate_id=uuid4())
    run = review._Run(uuid4(), "t", None, "x", "cfg", "src", _binding(), (claim.candidate_id,), pdf_guarded=True)
    entry = {"model_calls": 1, "logical_call_id": str(uuid4()), "_attempts": []}
    if case == "received":
        entry["_attempts"] = [{"number": 1, "status": "received"}]
    elif case == "secondary_reserved":
        entry.update(model_calls=2, secondary_review_calls=1, _attempts=[{"number": 1, "status": "received"}])
    elif case == "unknown":
        entry["_attempts"] = [{"number": 1, "status": "failed", "code": "ai_review_timeout", "retry_action": "stop"}]
    elif case == "invalid":
        entry["_attempts"] = [{"number": 2, "status": "failed", "code": "ai_review_timeout", "retry_action": "backoff"}]
    monkeypatch.setattr(review, "_wait_to_retry", Mock())
    monkeypatch.setattr(review, "_locked_claim", lambda *a: (_make_job(), {}, entry))
    with pytest.raises(ReviewFailure) as caught:
        review._reserve(Mock(), run, claim)
    assert caught.value.code == "ai_review_receipt_unknown"


def test_pdf_v7_whole_text_actions_truncation_guard_and_retry_feedback():
    """PDF V7 同享整栏文本契约：禁止非空字段用 add 交片段，拦住 replace 正文骤减，并回流重试纠错。"""
    assert ZJW_TEXT_ACTIONS in BASE_SYSTEM_PROMPT
    assert ZJW_TEXT_ACTIONS in SYSTEM_PROMPT

    long_stem = "已知过点 $P(1,2)$ 的椭圆 $C$ 的离心率为 $\\frac{\\sqrt{3}}{3}$，过点 $M$ 作 $x$ 轴的垂线交直线于点 $Q$，求取值范围。" * 2
    repeated_step = "解：联立直线与椭圆方程得 $x^2 + 2x - 3 = 0$，解得 $x = 1$。\n"
    long_solution = repeated_step * 5
    req = _pdf(_request(stem_text=long_stem, solution_text=long_solution))
    req["messages"] = [{"role": "user", "content": "请审核"}]

    add_fragment = wire(req)
    add_fragment["fields"]["stem_text"] = {
        "issue_type": "text_missing",
        "action": "add",
        "value": "$l'$",
        "evidence": _evidence(),
    }
    with pytest.raises(ReviewFailure) as add_exc:
        evaluate_response(add_fragment, req, blockers=[], live=True)
    assert add_exc.value.code == "ai_review_invalid_response"
    assert add_exc.value.reason is ReviewReason.TEXT_ACTION
    assert add_exc.value.fields == ("stem_text",)
    assert ZJW_TEXT_ACTIONS in (add_exc.value.diagnostic or "")

    truncated_replace = wire(req)
    truncated_replace["fields"]["solution_text"] = {
        "issue_type": "text_incorrect",
        "action": "replace",
        "value": "一句话。",
        "evidence": _evidence(),
    }
    with pytest.raises(ReviewFailure) as trunc_exc:
        evaluate_response(truncated_replace, req, blockers=[], live=True)
    assert trunc_exc.value.code == "ai_review_invalid_response"
    assert trunc_exc.value.reason is ReviewReason.TEXT_ACTION
    assert trunc_exc.value.fields == ("solution_text",)
    assert "骤减" in (trunc_exc.value.diagnostic or "")
    assert ZJW_TEXT_ACTIONS in (trunc_exc.value.diagnostic or "")

    claim = SimpleNamespace(candidate_id=uuid4())
    run = review._Run(uuid4(), "t", None, "x", "cfg", "src", _binding("medium"), (claim.candidate_id,), pdf_guarded=True)
    retry, feedback, _ = review._retry_plan(
        run, claim, req, SimpleNamespace(thinking_level="medium"), trunc_exc.value,
        {"number": 1, "raw_result": "{}"}, None, None,
    )
    assert retry is True
    assert feedback == trunc_exc.value.diagnostic

    reassigned = wire(req)
    reassigned["fields"]["solution_text"] = {
        "issue_type": "content_assignment",
        "action": "reassign",
        "value": "仅移入后留存的一句话结论。",
        "evidence": _evidence(),
    }
    assert evaluate_response(reassigned, req, blockers=[], live=True).corrections["solution_text"] == "仅移入后留存的一句话结论。"

    deduped = wire(req)
    deduped["fields"]["solution_text"] = {
        "issue_type": "duplicate_transcription",
        "action": "deduplicate",
        "value": repeated_step.strip(),
        "evidence": _evidence(),
    }
    assert evaluate_response(deduped, req, blockers=[], live=True).corrections["solution_text"] == repeated_step.strip()

    legacy_req = {**req, "_legacy_text_actions": True}
    assert evaluate_response(add_fragment, legacy_req, blockers=[], live=False).corrections["stem_text"] == "$l'$"
    assert evaluate_response(truncated_replace, legacy_req, blockers=[], live=False).corrections["solution_text"] == "一句话。"
    stored_legacy = {
        "status": "passed", "candidate_id": req["candidate_id"], "bundle_hash": req["bundle_hash"],
        "input_content_hash": req["input_content_hash"], "_original_content": req["candidate"],
        "_bundle": req["bundle"], "_image_manifest": req["images"], "_source_context": req["source_context"],
        "_input_provenance": req["content_provenance"], "model": req["model"],
        "response_schema": TRANSCRIPTION_V7_SCHEMA,
    }
    assert review._stored_request(stored_legacy).get("_legacy_text_actions") is True
    assert "_legacy_text_actions" not in review._stored_request({**stored_legacy, "_whole_text_actions": True})
