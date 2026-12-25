"""方案 B + C 回归测试：导入自动二审独立开关（off）与增强终审修复（adjudicate-v1）。"""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from app.clients.split_constants import REVIEW_PURPOSE, SECONDARY_REVIEW_PURPOSE
from app.models.process_policy import ProcessPolicy
from app.services.imports import ai_review
from app.services.imports.ai_review_adjudication import (
    build_adjudication_replay_request,
    build_adjudication_request,
    evaluate_and_compose_adjudication,
)
from app.services.imports.ai_review_config import (
    SECONDARY_REVIEW_POLICY_ADJUDICATE,
    SECONDARY_REVIEW_POLICY_OFF,
    SECONDARY_REVIEW_SKIP_REASON_POLICY_OFF,
    ai_review_enabled,
)
from app.services.imports.ai_review_contract import ReviewFailure, evaluate_response, review_echo_token
from app.services.imports.ai_review_display import public_review_display
from app.services.imports.ai_review_resolution import verification_reasons
from app.services.imports.ai_review_safeguards import POST_REPAIR_VERIFY_SCHEMA
from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA
from app.services.questions.content_provenance import serialize_ai_review
from app.services.questions.visual_reparse import check_snapshot
from app.utils.errors import BusinessError
from tests.test_ai_review_config import _freeze, _patch_credentials, _seed_models
from tests.test_ai_review_native_transport import _messages
from tests.test_transcription_v4_contract import _request
from tests.test_transcription_v7_contract import repair, wire


def _make_adjudicate_request(*, policy: str = SECONDARY_REVIEW_POLICY_ADJUDICATE, **overrides):
    req = _request(stem_text="原图题干", **overrides)
    req["source_context"] = {**req["source_context"], "secondary_review_policy": policy}
    req["messages"] = _messages(req)
    req["echo_token"] = review_echo_token(req)
    return req


def _secondary_model(binding_id: str | None = None):
    return {
        "purpose": SECONDARY_REVIEW_PURPOSE,
        "binding_id": binding_id or str(uuid4()),
        "config_version": 1,
        "provider_id": str(uuid4()),
        "model_name": "gpt-6.3-astra",
    }


@pytest.mark.asyncio
async def test_freeze_respects_import_secondary_review_switch_and_decouples_reparse(
    active_embedding_binding, db_session, monkeypatch,
):
    await _seed_models(db_session, secondary=True)
    _patch_credentials(monkeypatch)
    row = await db_session.scalar(select(ProcessPolicy).where(ProcessPolicy.purpose == SECONDARY_REVIEW_PURPOSE))
    row.parameters = {"thinking_level": "low", "import_secondary_review_enabled": False}
    row.version = 5
    await db_session.flush()

    frozen = await _freeze(db_session, None, version="zjw-question-llm-v1", source_edition="annotated")
    review = frozen["ai_review"]
    assert ai_review_enabled(frozen)
    assert review["secondary_review_policy"] == SECONDARY_REVIEW_POLICY_OFF
    assert review["secondary_review"] is None
    assert review["secondary_review_skip_reason"] == SECONDARY_REVIEW_SKIP_REASON_POLICY_OFF

    # 校验非法组合直接失败。
    bad = deepcopy(frozen)
    bad["ai_review"]["secondary_review_skip_reason"] = "secondary_review_unconfigured"
    with pytest.raises(BusinessError):
        ai_review_enabled(bad)

    bad_policy = deepcopy(frozen)
    bad_policy["ai_review"]["secondary_review_policy"] = "unknown-v9"
    with pytest.raises(BusinessError):
        ai_review_enabled(bad_policy)

    # 开启后冻结 adjudicate-v1，且模型参数不含开关字段（不影响单题重解析 check_snapshot）。
    row.parameters = {"thinking_level": "low", "import_secondary_review_enabled": True}
    row.version = 6
    await db_session.flush()
    frozen_on = await _freeze(db_session, None, version="zjw-question-llm-v1", source_edition="annotated")
    review_on = frozen_on["ai_review"]
    assert ai_review_enabled(frozen_on)
    assert review_on["secondary_review_policy"] == SECONDARY_REVIEW_POLICY_ADJUDICATE
    assert review_on["secondary_review"] is not None
    assert "import_secondary_review_enabled" not in review_on["secondary_review"]["request_parameters"]
    # 单题重解析快照（max_attempts=1）通过 check_snapshot。
    reparse_snap = deepcopy(review_on["secondary_review"])
    reparse_snap["request_parameters"]["max_attempts"] = 1
    assert check_snapshot(reparse_snap) == SECONDARY_REVIEW_PURPOSE

    # 关闭时单题重解析模型仍可用（不抛禁用）。
    row.parameters = {"thinking_level": "low", "import_secondary_review_enabled": False}
    row.version = 7
    await db_session.flush()
    assert check_snapshot(reparse_snap) == SECONDARY_REVIEW_PURPOSE


def test_secondary_off_skips_auto_verification_and_hot_load():
    req = _make_adjudicate_request(policy=SECONDARY_REVIEW_POLICY_OFF)
    primary_raw = wire(req)
    primary_raw["fields"]["solution_text"] = {
        **repair("这是一段足够长的新解析正文。" * 8),
        "issue_type": "text_missing",
        "action": "add",
    }
    primary = evaluate_response(primary_raw, req, blockers=[])
    assert verification_reasons(req, primary) == []

    # 即使强行调用 _prepare_secondary_review，也必须在热加载前直接短路抛 secondary_review_policy_off。
    claim = SimpleNamespace(candidate_id=UUID(req["candidate_id"]), blockers=(), original=req["candidate"])
    run = ai_review._Run(
        uuid4(), "tok", None, "fix", "cfg", "src",
        {**req["model"], "request_parameters": {"timeout_seconds": 10, "max_attempts": 1}},
        (claim.candidate_id,),
        secondary_review=None,
        secondary_review_skip_reason=SECONDARY_REVIEW_SKIP_REASON_POLICY_OFF,
    )
    db = Mock()
    with pytest.raises(ReviewFailure) as exc:
        ai_review._prepare_secondary_review(db, run, claim, req, primary, ["figure_exclusions"])
    assert exc.value.code == SECONDARY_REVIEW_SKIP_REASON_POLICY_OFF


def test_adjudicate_overturns_primary_needs_review_and_passes():
    req = _make_adjudicate_request()
    primary_raw = wire(req)
    primary_raw["fields"]["stem_text"] = {
        "problem": "ambiguous",
        "evidence": {"image_ids": ["part:p1"], "observation": "初审疑似不清"},
    }
    primary = evaluate_response(primary_raw, req, blockers=[])
    assert primary.status == "needs_review"
    reasons = verification_reasons(req, primary)
    assert reasons == ["primary_review_uncertain"]

    sec_model = _secondary_model()
    sec_req = build_adjudication_request(
        req, primary_decision=primary, reasons=reasons, max_input_chars=64000, secondary_model=sec_model,
    )
    assert sec_req["schema"] == POST_REPAIR_VERIFY_SCHEMA
    assert sec_req["adjudication_mode"] == SECONDARY_REVIEW_POLICY_ADJUDICATE
    assert sec_req["response_schema"] == TRANSCRIPTION_V7_SCHEMA

    sec_raw = wire(sec_req)  # stem_text="match"
    composed, meta = evaluate_and_compose_adjudication(
        req, primary, sec_req, sec_raw, blockers=[], reasons=reasons, thinking_level="low", live=False,
    )
    assert composed.status == "passed"
    assert composed.corrections == {}
    assert meta["verified"] is True
    assert meta["mode"] == SECONDARY_REVIEW_POLICY_ADJUDICATE
    assert meta["overturned_primary_needs_review"] is True
    assert meta["secondary_modified_fields"] == []

    # 无 IO 重放请求与实时裁决完全一致。
    replay_req = build_adjudication_replay_request(req, primary_decision=primary, secondary_model=sec_model)
    replayed, _ = evaluate_and_compose_adjudication(
        req, primary, replay_req, sec_raw, blockers=[], reasons=reasons, thinking_level="low", live=False,
    )
    assert replayed.response == composed.response
    assert replayed.result == composed.result


def test_adjudicate_directly_repairs_primary_needs_review_and_serializes():
    req = _make_adjudicate_request()
    primary_raw = wire(req)
    primary_raw["fields"]["stem_text"] = {
        "problem": "ambiguous",
        "evidence": {"image_ids": ["part:p1"], "observation": "初审疑似漏条件"},
    }
    primary = evaluate_response(primary_raw, req, blockers=[])
    reasons = verification_reasons(req, primary)

    sec_model = _secondary_model()
    sec_req = build_adjudication_request(
        req, primary_decision=primary, reasons=reasons, max_input_chars=64000, secondary_model=sec_model,
    )
    sec_raw = wire(sec_req)
    sec_raw["fields"]["stem_text"] = {
        **repair("原图题干（补充条件 x > 0）"),
        "issue_type": "text_incorrect",
        "action": "replace",
    }
    composed, meta = evaluate_and_compose_adjudication(
        req, primary, sec_req, sec_raw, blockers=[], reasons=reasons, thinking_level="low", live=False,
    )
    assert composed.status == "passed"
    assert composed.corrections == {"stem_text": "原图题干（补充条件 x > 0）"}
    assert meta["overturned_primary_needs_review"] is True
    assert meta["secondary_modified_fields"] == ["stem_text"]
    assert composed.result["applied_corrections"][0]["before"] == "原图题干"
    assert composed.result["applied_corrections"][0]["after"] == "原图题干（补充条件 x > 0）"

    record = {
        "schema": "question-ai-review-v1",
        "response_schema": TRANSCRIPTION_V7_SCHEMA,
        "status": "passed",
        "issues": [],
        "checks": composed.checks,
        "result": composed.result,
        "post_repair_verification": {**meta, "model_name": "gpt-6.3-astra"},
        "_validated_response": composed.response,
        "_original_content": req["candidate"],
    }
    public = serialize_ai_review(record)
    assert public is not None
    pv = public["post_repair_verification"]
    assert pv["mode"] == SECONDARY_REVIEW_POLICY_ADJUDICATE
    assert pv["overturned_primary_needs_review"] is True
    assert pv["secondary_modified_fields"] == ["stem_text"]
    assert "model" not in pv  # 私有 model 字典不得泄露。
    disp = public_review_display(record, public)
    assert disp["status"] == "corrected"
    assert any(item["outcome"] == "applied" and item["field"] == "stem_text" for item in disp["items"])
    assert any(item["outcome"] == "verified" for item in disp["items"])


def test_adjudicate_merges_primary_and_secondary_corrections():
    req = _make_adjudicate_request()
    primary_raw = wire(req)
    long_solution = "初审生成的完整解析第一句。" * 8
    primary_raw["fields"]["solution_text"] = {
        **repair(long_solution),
        "issue_type": "text_missing",
        "action": "add",
    }
    primary = evaluate_response(primary_raw, req, blockers=[])
    assert primary.status == "passed"
    reasons = verification_reasons(req, primary)

    sec_model = _secondary_model()
    sec_req = build_adjudication_request(
        req, primary_decision=primary, reasons=reasons, max_input_chars=64000, secondary_model=sec_model,
    )
    assert sec_req["candidate"]["solution_text"] == long_solution
    sec_raw = wire(sec_req)
    # 二审保留初审的 solution_text，同时直接修正 stem_text。
    sec_raw["fields"]["stem_text"] = {
        **repair("二审直修题干"),
        "issue_type": "text_incorrect",
        "action": "replace",
    }
    composed, meta = evaluate_and_compose_adjudication(
        req, primary, sec_req, sec_raw, blockers=[], reasons=reasons, thinking_level="low", live=False,
    )
    assert composed.status == "passed"
    assert composed.corrections == {
        "solution_text": long_solution,
        "stem_text": "二审直修题干",
    }
    assert meta["overturned_primary_needs_review"] is False
    assert meta["secondary_modified_fields"] == ["stem_text"]
    applied_by_field = {row["field"]: row for row in composed.result["applied_corrections"]}
    assert set(applied_by_field) == {"solution_text", "stem_text"}
    assert applied_by_field["solution_text"]["before"] is None
    assert applied_by_field["stem_text"]["before"] == "原图题干"

    record = {
        "schema": "question-ai-review-v1",
        "response_schema": TRANSCRIPTION_V7_SCHEMA,
        "status": "passed",
        "issues": [],
        "checks": composed.checks,
        "result": composed.result,
        "post_repair_verification": {**meta, "model_name": "gpt-6.3-astra"},
        "_validated_response": composed.response,
        "_original_content": req["candidate"],
    }
    public = serialize_ai_review(record)
    disp = public_review_display(record, public)
    assert disp["status"] == "corrected"


def test_adjudicate_doubt_rolls_back_primary_high_risk_repair():
    req = _make_adjudicate_request()
    primary_raw = wire(req)
    primary_raw["fields"]["solution_text"] = {
        **repair("初审大改解析文本。" * 8),
        "issue_type": "text_missing",
        "action": "add",
    }
    primary = evaluate_response(primary_raw, req, blockers=[])
    reasons = verification_reasons(req, primary)

    sec_req = build_adjudication_request(
        req, primary_decision=primary, reasons=reasons, max_input_chars=64000, secondary_model=_secondary_model(),
    )
    sec_raw = wire(sec_req)
    sec_raw["fields"]["solution_text"] = {
        "problem": "source_unreadable",
        "evidence": {"image_ids": ["part:p1"], "observation": "原图模糊无法确认"},
    }
    downgraded, meta = evaluate_and_compose_adjudication(
        req, primary, sec_req, sec_raw, blockers=[], reasons=reasons, thinking_level="low", live=False,
    )
    assert downgraded.status == "needs_review"
    assert downgraded.corrections == {}
    assert downgraded.result is None
    assert meta["verified"] is False
    assert meta["failure_kind"] == "rejected"
    assert meta["issues"] and meta["issues"][0]["field"] == "solution_text"


@pytest.mark.parametrize("concurrent", [False, True])
def test_adjudicate_pipeline_retry_on_invalid_format_then_pass(monkeypatch, concurrent):
    req = _make_adjudicate_request()
    primary_raw = wire(req)
    primary_raw["fields"]["stem_text"] = {
        "problem": "ambiguous",
        "evidence": {"image_ids": ["part:p1"], "observation": "初审存疑"},
    }
    binding = {**req["model"], "request_parameters": {"timeout_seconds": 9, "max_attempts": 1}}
    secondary = {
        **binding,
        "binding_id": str(uuid4()),
        "purpose": SECONDARY_REVIEW_PURPOSE,
        "model_name": "gpt-6.3-astra",
        "request_parameters": {"max_input_chars": 64000, "timeout_seconds": 7, "max_attempts": 2},
    }
    claim = SimpleNamespace(candidate_id=UUID(req["candidate_id"]), blockers=(), original=req["candidate"])
    run = ai_review._Run(
        uuid4(), "token", None, "fixture", "config", "source", binding, (claim.candidate_id,),
        secondary_review=secondary, secondary_review_skip_reason=None,
    )
    model = SimpleNamespace(
        api_url="https://example.invalid", api_key="fake", api_style="chat_completions",
        api_path="/chat/completions", custom_headers=None, temperature=0, top_p=1,
        model_name=binding["model_name"], default_thinking_level="off", timeout_seconds=9,
        binding_id=UUID(binding["binding_id"]), config_version=binding["config_version"],
        max_input_chars=64000, max_output_tokens=512, provider_id=uuid4(), revision_id=uuid4(),
    )
    other = SimpleNamespace(**{**vars(model), "binding_id": UUID(secondary["binding_id"]),
                               "model_name": "gpt-6.3-astra", "timeout_seconds": 7})
    calls = []

    async def chat(**kwargs):
        calls.append(kwargs)
        if len(calls) == 1:
            content = primary_raw
        elif len(calls) == 2:
            # 第一次二审返回未闭合 LaTeX，触发 adjudicate-v1 纠错重试。
            sec_text = kwargs["messages"][0]["content"][1]["text"].split("\n", 1)[1]
            import json
            desc = json.loads(sec_text)
            content = {
                "schema_version": TRANSCRIPTION_V7_SCHEMA,
                "echo_token": desc["echo_token"],
                "inspected_image_ids": ["part:p1"],
                "material": "complete",
                "fields": {
                    **{k: "absent" for k in ("options_json", "answer_text", "solution_text", "figures", "notes_text", "formulas")},
                    "stem_text": {**repair("损坏公式 $x + 1"), "issue_type": "text_incorrect", "action": "replace"},
                },
            }
        else:
            # 第二次二审修正公式并通过。
            assert any("上一轮 JSON 返回未通过严格契约校验" in str(m.get("content")) for m in kwargs["messages"])
            sec_text = kwargs["messages"][0]["content"][1]["text"].split("\n", 1)[1]
            import json
            desc = json.loads(sec_text)
            content = {
                "schema_version": TRANSCRIPTION_V7_SCHEMA,
                "echo_token": desc["echo_token"],
                "inspected_image_ids": ["part:p1"],
                "material": "complete",
                "fields": {
                    **{k: "absent" for k in ("options_json", "answer_text", "solution_text", "figures", "notes_text", "formulas")},
                    "stem_text": {**repair("修复公式 $x + 1$"), "issue_type": "text_incorrect", "action": "replace"},
                },
            }
        return {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}

    save = Mock()
    monkeypatch.setattr(ai_review, "_claim_candidate", lambda *args: claim)
    monkeypatch.setattr(ai_review, "_prepare", lambda *args, **kwargs: (req, model))
    monkeypatch.setattr(ai_review, "_reserve", Mock(side_effect=[(1, uuid4()), (2, uuid4()), (3, uuid4())]))
    monkeypatch.setattr(ai_review, "_note_attempt", Mock())
    monkeypatch.setattr(ai_review, "_save", save)
    monkeypatch.setattr(ai_review, "load_frozen_model", lambda *args, **kwargs: other)
    monkeypatch.setattr(ai_review, "get_model_http_gateway", lambda: SimpleNamespace(chat=chat))
    db = Mock()
    if concurrent:
        ai_review._run_candidates_concurrently(db, run, concurrency=1)
    else:
        ai_review._run_candidate(db, run, claim, None)
    assert len(calls) == 3
    assert calls[0]["context"].role == REVIEW_PURPOSE
    assert calls[1]["context"].role == SECONDARY_REVIEW_PURPOSE
    assert calls[2]["context"].role == SECONDARY_REVIEW_PURPOSE
    decision = save.call_args.args[-2]
    meta = save.call_args.kwargs["post_repair_verification"]
    assert decision.status == "passed"
    assert decision.corrections == {"stem_text": "修复公式 $x + 1$"}
    assert meta["verified"] is True
    assert meta["overturned_primary_needs_review"] is True


def test_adjudicate_zjw_reference_source_tamper_rejected():
    from app.services.imports.ai_review_resolution import check_reference_source
    from app.services.zjw.solution_figure_detection import SOLUTION_FIGURE_FIELD

    digest = "a" * 64
    detection = {"status": "none", "regions": []}
    from app.services.imports.ai_review_contract import canonical_hash

    part = {"part_id": "answer", "role": "answer_solution", "image_sha256": digest}
    bundle = {
        "source_type": "zjw_question",
        "bundle_hash": "b" * 64,
        "answer_state": "selected",
        "solution_state": "selected",
        "parts": [part],
        "figure_assets": [],
        SOLUTION_FIGURE_FIELD: detection,
    }
    evidence = {
        SOLUTION_FIGURE_FIELD: detection,
        "materials": {
            "solution_image_sha256": digest,
            "solution_detection_hash": canonical_hash(detection),
        },
    }
    request = {
        "bundle_hash": bundle["bundle_hash"],
        "bundle": bundle,
        "images": [{"image_id": "part:answer", "role": "answer_solution", "sha256": digest}],
    }
    # 合法凭证通过。
    check_reference_source(request, evidence, bundle, {"figures": []})

    # 篡改 solution_detection_hash 立即拒绝。
    bad_hash_evidence = deepcopy(evidence)
    bad_hash_evidence["materials"]["solution_detection_hash"] = "0" * 64
    with pytest.raises(ReviewFailure):
        check_reference_source(request, bad_hash_evidence, bundle, {"figures": []})

    # 篡改 solution_image_sha256 立即拒绝。
    bad_img_evidence = deepcopy(evidence)
    bad_img_evidence["materials"]["solution_image_sha256"] = "1" * 64
    with pytest.raises(ReviewFailure):
        check_reference_source(request, bad_img_evidence, bundle, {"figures": []})

