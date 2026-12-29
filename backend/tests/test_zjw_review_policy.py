"""组卷网新冻结策略：只用替身网络和内存状态，覆盖首审两个调度入口。"""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest

from app.services.imports import ai_review, ai_review_materials
from app.services.imports.ai_review_config import ZJW_RESOLUTION_POLICY, ZJW_REVIEW_POLICY
from app.services.imports.ai_review_contract import ReviewFailure, ReviewReason, canonical_hash, evaluate_response
from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA, zjw_observation_limits
from app.services.questions.source_review import content_hash_of
from app.services.zjw.solution_figure_detection import SOLUTION_FIGURE_FIELD
from tests.test_review_audit_and_baseline import _make_candidate, _make_job
from tests.test_transcription_v4_contract import _request
from tests.test_transcription_v7_contract import repair, wire


def _scoped(**values):
    req = _request(**values)
    req["source_context"]["pipeline_version"] = "zjw-question-llm-v1"
    req["zjw_review_policy"] = ZJW_REVIEW_POLICY
    req["messages"] = [{"role": "user", "content": "材料"}]
    req["_observation_limits"] = zjw_observation_limits(req, {"candidate": {**req["candidate"], "figures": []}})
    req["response_schema"] = TRANSCRIPTION_V7_SCHEMA
    return req


def test_frozen_hash_and_original_messages_unchanged_without_policy(monkeypatch):
    job = _make_job()
    job.stage_inputs.update(source_edition="annotated", pipeline_version="zjw-question-llm-v1",
                            solution_locator="zjw-mineru-v1", extract_prompt_version="zjw-question-vision-v6")
    job.stage_inputs["ai_review"]["response_schema"] = TRANSCRIPTION_V7_SCHEMA
    before = ai_review._configuration(job.stage_inputs)
    assert before == canonical_hash({key: job.stage_inputs.get(key) for key in (
        "ai_review", "recognition_strategy", "review_policy", "review_mode",
        "recognition_mode", "pipeline_version", "source_edition",
    )})
    candidate = _make_candidate(job)
    candidate.notes_text = None
    candidate.figures = None
    candidate.formulas = ["x"]
    bundle = dict(bundle_hash="a"*64, source_type="zjw_question", parts=[{"part_id": "p1", "role": "question"}])
    monkeypatch.setattr(ai_review_materials, "load_current_bundle", lambda *a, **kw: bundle)
    monkeypatch.setattr(ai_review_materials, "_read_images", lambda *a: [
        {"image_id": "part:p1", "role": "question", "sha256": "a"*64, "mime_type": "image/png", "data": b"png"},
    ])
    binding = job.stage_inputs["ai_review"]["binding"]
    original = ai_review_materials.prepare_request(None, job, candidate, binding=binding)
    assert "observation_limits" not in str(original["messages"])
    job.stage_inputs["zjw_review_policy"] = ZJW_REVIEW_POLICY
    assert before != ai_review._configuration(job.stage_inputs)
    req = ai_review_materials.prepare_request(None, job, candidate, binding=binding)
    descriptor = json.loads(req["messages"][1]["content"][0]["text"].split("\n", 1)[1])
    states = descriptor["observation_limits"]["scalar_state"]
    assert states["notes_text"] == states["figures"] == "absent" and states["formulas"] == "match"
    assert len(states) == 7 and req["_prompt_char_count"] > original["_prompt_char_count"]
    assert req["images"] == original["images"] and req["candidate"] == original["candidate"]
    candidate.figures = [{"artifact_id": "not-sealed"}]
    invalid = ai_review_materials.prepare_request(None, job, candidate, binding=binding)
    assert invalid["_observation_limits"]["scalar_state"]["figures"] == "problem"
    assert "not-sealed" not in str(invalid["messages"])


def test_formula_whitelist_requires_declared_unbound_unique_matching_image():
    req = _scoped()
    bundle = req["bundle"]
    bundle["figure_assets"] = [
        {"figure_id": fid, "kind": "content_asset", "source_part_id": "p1", "sha256": "c"*64}
        for fid in ("valid", "bound", "wrong", "missing", "uncertain")
    ]
    bundle["extract_asset_decisions"] = [
        {"figure_id": row["figure_id"], "kind": "formula", "transcription": "x"}
        for row in bundle["figure_assets"] if row["figure_id"] != "uncertain"
    ]
    req["images"].extend([
        {"image_id": f"figure:{fid}", "role": "figure:p1", "sha256": ("d" if fid == "wrong" else "c")*64}
        for fid in ("valid", "bound", "wrong", "uncertain")
    ])
    desc = {"candidate": {"figures": [{"figure_id": "bound"}]}}
    assert zjw_observation_limits(req, desc)["confirmed_formula_figure_ids"] == ["valid"]
    assert zjw_observation_limits(req, {**desc, "figure_mapping_error": {}})["confirmed_formula_figure_ids"] == []


@pytest.mark.parametrize("scenario,reason", [
    ("notes", "R3"), ("figures", "R3"), ("formulas", "R3"), ("formula_id", "R8"), ("schema", "R2"),
    ("coverage", "R9"), ("echo", "R10"), ("latex", "R6"), ("evidence", "R9"), ("json", "R1"),
])
def test_conflicts_and_strongest_stop(scenario, reason):
    req = _scoped(formulas=["x"])
    response = wire(req)
    if scenario in ("notes", "coverage", "echo", "evidence"):
        response["fields"]["notes_text"] = "match"
    if scenario == "coverage":
        response["inspected_image_ids"] = []
    elif scenario == "evidence":
        response["fields"]["solution_text"] = repair("x")
        response["fields"]["solution_text"]["evidence"]["image_ids"] = ["other"]
    elif scenario == "echo":
        response["echo_token"] = "stale"
    elif scenario == "figures":
        response["fields"]["figures"] = "match"
    elif scenario == "formulas":
        response["fields"]["formulas"] = "absent"
    elif scenario == "formula_id":
        response["confirmed_formula_figure_ids"] = ["not-in-list"]
    elif scenario == "schema":
        del response["fields"]["notes_text"]
    elif scenario == "latex":
        response["fields"]["answer_text"] = repair("$x")
    elif scenario == "json":
        response = "{"
    with pytest.raises(ReviewFailure) as caught:
        evaluate_response(response, req, blockers=[])
    assert caught.value.reason == reason
    assert evaluate_response(wire(req), req, blockers=[]).status == "passed"


@pytest.mark.parametrize("parallel", [False, True])
@pytest.mark.parametrize("mode,count", [
    ("good", 2), ("budget", 1), ("overflow", 1), ("second_error", 2), ("unknown", 3),
    ("refused", 1), ("cut", 1), ("json", 1), ("received_not_saved", 1), ("identity", 1), ("coverage", 1),
])
def test_retry_in_both_schedulers(monkeypatch, parallel, mode, count):
    req = _scoped()
    valid = wire(req)
    data = deepcopy(valid)
    data["fields"].update(notes_text="match", figures="match")
    if mode == "identity":
        data["echo_token"] = "0"*12
    if mode == "coverage":
        data["inspected_image_ids"] = ["other"]
    if mode == "overflow":
        req.update(_max_input_chars=510, _prompt_char_count=505)
    claim = SimpleNamespace(candidate_id=uuid4(), blockers=(), original=req["candidate"],
                            retry_feedback="核对字段" if mode == "received_not_saved" else None)
    binding = {"request_parameters": {"timeout_seconds": 7, "max_attempts": 1 if mode == "budget" else 5}}
    run = ai_review._Run(uuid4(), "t", None, "fixture", "config", "source", binding, (claim.candidate_id,))
    model = SimpleNamespace(api_url="https://example.invalid", api_key="fake", api_style="chat_completions",
                            api_path="/chat/completions", custom_headers=None, temperature=0, top_p=1,
                            model_name="fixture", default_thinking_level="medium", timeout_seconds=9,
                            binding_id=uuid4(), max_output_tokens=512, provider_id=uuid4(), revision_id=uuid4())
    calls = []

    async def chat(**kwargs):
        calls.append(kwargs)
        if mode == "unknown":
            raise httpx.ReadTimeout("private")
        first = len(calls) == 1
        payload = data if first else deepcopy(valid)
        if mode == "json":
            payload = '{"echo_token":'
        if mode == "second_error" and not first:
            payload["fields"].pop("formulas")
        return {"choices": [{"finish_reason": "length" if mode == "cut" and first else "stop",
                             "message": {"content": payload, "refusal": "private" if mode == "refused" else None}}]}

    save = Mock()
    monkeypatch.setattr(ai_review, "_claim_candidate", lambda *args: claim)
    monkeypatch.setattr(ai_review, "_prepare", lambda *args, **kwargs: (req, model))
    monkeypatch.setattr(ai_review, "_reserve", Mock(side_effect=[(i, uuid4()) for i in range(1, 6)]))
    monkeypatch.setattr(ai_review, "_note_attempt", Mock())
    monkeypatch.setattr(ai_review, "_save", save)
    monkeypatch.setattr(ai_review, "get_model_http_gateway", lambda: SimpleNamespace(chat=chat))
    if parallel:
        ai_review._run_candidates_concurrently(Mock(), run, concurrency=1)
    else:
        ai_review._run_candidate(Mock(), run, claim, None)
    decision, attempts = save.call_args.args[-2:]
    assert len(calls) == len(attempts) == count
    assert all(c.get("thinking_level", c["default_thinking_level"]) == "medium" for c in calls)
    assert all(not c["context"].allow_fallback for c in calls)
    assert (decision.status == "passed") == (mode == "good")
    assert attempts[0]["retry_action"] == ("correct" if count == 2 else ("backoff" if mode == "unknown" else "stop"))
    if mode == "good":
        detail = calls[-1]["messages"][-1]["content"]
        assert all(x in detail for x in ("notes_text", "figures", "完整解析", "problem"))
    if mode == "unknown":
        assert attempts[0]["reason"] == "T7"
    if mode == "refused":
        assert attempts[0]["reason"] == "T10"
    if mode == "json":
        assert attempts[0]["reason"] == "R1"
    if mode == "cut":
        assert attempts[0]["reason"] == "T9"


@pytest.mark.parametrize("history", [
    [], [{"number": 1, "status": "received"}], [{"number": 1, "retry_action": "stop"}],
    [{"number": 1, "retry_action": "correct"}, {"number": 2, "retry_action": "correct"}],
])
def test_reclaim_cannot_repeat_unsafe_or_exhausted_call(monkeypatch, history):
    run = ai_review._Run(uuid4(), "t", None, "fixture", "config", "source",
                         {"request_parameters": {"max_attempts": 5}}, (uuid4(),))
    job = SimpleNamespace(stage_inputs={"zjw_review_policy": ZJW_REVIEW_POLICY})
    entry = {"model_calls": max(1, len(history)), "_attempts": history}
    monkeypatch.setattr(ai_review, "_locked_claim", lambda *a: (job, {}, entry))
    with pytest.raises(ReviewFailure) as err:
        ai_review._reserve(Mock(), run, SimpleNamespace(candidate_id=run.candidate_ids[0]))
    assert err.value.code == "ai_review_receipt_unknown"


def test_429_and_permanent_failures_do_not_share_a_retry_rule():
    request = _scoped()
    run = ai_review._Run(uuid4(), "t", None, "fixture", "config", "source",
                         {"request_parameters": {"max_attempts": 5}}, (uuid4(),))
    claim = SimpleNamespace(candidate_id=run.candidate_ids[0])
    for code, delay, reason, retry in ((429, 12, ReviewReason.RATE, True), (429, 60, ReviewReason.RATE, False),
                                       (402, 0, ReviewReason.AUTH, False), (413, 0, ReviewReason.CAPACITY, False),
                                       (503, 0, ReviewReason.UNKNOWN_RECEIPT, True)):
        resp = httpx.Response(code, headers={"retry-after": str(delay)})
        error = ai_review._call_failure(httpx.HTTPStatusError("private", request=Mock(), response=resp))
        attempt = {"number": 1}
        assert ai_review._retry_plan(run, claim, request, None, error, attempt, None, None)[0] == retry
        assert attempt["reason"] == reason
        if retry:
            assert attempt["retry_delay_seconds"] >= delay


@pytest.mark.parametrize("action,reason", [("correct", "R3"), ("backoff", "T1")])
def test_claimed_retry_must_follow_an_accounted_failure(monkeypatch, action, reason):
    run = ai_review._Run(uuid4(), "t", None, "fixture", "config", "source",
                         {"request_parameters": {"max_attempts": 5, "timeout_seconds": 3}}, (uuid4(),))
    job = SimpleNamespace(stage_states={}, stage_inputs={"zjw_review_policy": ZJW_REVIEW_POLICY})
    attempt = {"number": 1, "status": "failed", "retry_action": action, "reason": reason}
    entry = {"model_calls": 1, "logical_call_id": str(uuid4()), "_attempts": [attempt]}
    monkeypatch.setattr(ai_review, "_locked_claim", lambda *a: (job, {}, entry))
    claim = SimpleNamespace(candidate_id=run.candidate_ids[0])
    assert ai_review._reserve(Mock(), run, claim)[0] == 2
    with pytest.raises(ReviewFailure, match="未重新派发"):
        ai_review._reserve(Mock(), run, claim)


def test_deadline_survives_reclaim_and_waits_without_lock(monkeypatch):
    run = ai_review._Run(uuid4(), "t", None, "fixture", "config", "source",
                         {"request_parameters": {"max_attempts": 5, "retry_delay_seconds": 2}}, (uuid4(),))
    claim = SimpleNamespace(candidate_id=run.candidate_ids[0])
    response = httpx.Response(429, headers={"retry-after": "17"})
    error = ai_review._call_failure(httpx.HTTPStatusError("private", request=Mock(), response=response))
    attempt = {"number": 1, "status": "failed", "code": error.code}
    assert ai_review._retry_plan(run, claim, _scoped(), None, error, attempt, None, None)[0]
    job = SimpleNamespace(stage_states={}, stage_inputs={"zjw_review_policy": ZJW_REVIEW_POLICY})
    entry = {"model_calls": 1, "logical_call_id": str(uuid4())}
    monkeypatch.setattr(ai_review, "_locked_claim", lambda *a: (job, {}, entry))
    now = datetime(2026, 12, 10, tzinfo=timezone.utc)
    monkeypatch.setattr(ai_review, "_now", lambda: now)
    db = Mock()
    ai_review._note_attempt(db, run, claim, attempt, retry=True)
    due = datetime.fromisoformat(entry["retry_not_before"])
    assert due >= now + timedelta(seconds=17)
    now += timedelta(seconds=5)
    waits = []
    monkeypatch.setattr(ai_review.time, "sleep", lambda seconds: waits.append((seconds, db.commit.call_count)))
    ai_review._wait_to_retry(db, run, claim)
    assert waits == [((due - now).total_seconds(), 2)]


@pytest.mark.parametrize("fault", ["state", "schema", "latex"])
def test_explicit_material_problem_cannot_be_retried_as_output_error(fault):
    req = _scoped()
    data = wire(req)
    data["material"] = {"problem": "source_unreadable", "evidence": repair("x")["evidence"]}
    if fault == "state":
        data["fields"]["notes_text"] = "match"
    elif fault == "schema":
        data["fields"].pop("notes_text")
    else:
        data["fields"]["answer_text"] = repair("$x")
        decision = evaluate_response(data, req, blockers=[])
        assert decision.status == "needs_review" and not decision.corrections
        return
    with pytest.raises(ReviewFailure) as failed:
        evaluate_response(data, req, blockers=[])
    assert failed.value.reason == ReviewReason.MATERIAL


def test_missing_eligible_formula_confirmation_uses_typed_scope_not_error_text():
    req = _scoped()
    req["_observation_limits"]["confirmed_formula_figure_ids"] = ["f1"]
    with pytest.raises(ReviewFailure) as failed:
        evaluate_response(wire(req), req, blockers=[])
    assert failed.value.reason == ReviewReason.FORMULA


def test_zjw_claim_reclaims_interrupted_reservation_boundedly(monkeypatch):
    from app.models import ImportJobStage, ImportJobStatus

    cid = uuid4()
    binding = {"request_parameters": {"max_attempts": 5, "timeout_seconds": 3, "retry_delay_seconds": 0}}
    job = SimpleNamespace(
        id=uuid4(), status=ImportJobStatus.running, current_stage=ImportJobStage.embedding,
        cancel_requested=False, version=1,
        stage_inputs={"zjw_review_policy": ZJW_REVIEW_POLICY, "ai_review": {"binding": binding}},
        stage_outputs={}, stage_states={},
    )
    candidate = SimpleNamespace(
        id=cid, import_job_id=job.id, version=1, status="pending",
        stem_text="s", options=[], answer_text="a", solution_text="sol", notes_text=None,
        split_evidence={"question_key": "q1", "bundle_hash": "b"},
    )
    state_questions = {}

    class _FakeDb:
        def get(self, model, key, **_kw):
            return job if key == job.id else (candidate if key == cid else None)

        def scalar(self, *_a):
            return None

        def commit(self):
            pass

    monkeypatch.setattr(ai_review, "_configuration", lambda _i: "cfg")
    monkeypatch.setattr(ai_review, "_job_source", lambda _j: "src")
    monkeypatch.setattr(ai_review, "content_hash_of", lambda _c: "ch")
    monkeypatch.setattr(ai_review, "_material_pointer", lambda *_a: "ptr")
    monkeypatch.setattr(ai_review, "canonical_hash", lambda _x: "fp")
    monkeypatch.setattr(ai_review, "content_snapshot", lambda _c: {})
    monkeypatch.setattr(ai_review, "_blockers", lambda *_a: ())
    monkeypatch.setattr(ai_review, "_write_protected", lambda _c: False)
    monkeypatch.setattr(ai_review, "_cached", lambda *_a: False)

    def _run_for(tok: str, exec_id: str) -> ai_review._Run:
        st = job.stage_states.get("ai_review") or {"questions": state_questions}
        job.stage_states = {
            "extracting_questions": {"status": "succeeded"},
            "ai_review": {**st, "status": "running", "attempt_token": tok, "attempt_owner": None, "attempt_executor": exec_id},
        }
        return ai_review._Run(job.id, tok, None, exec_id, "cfg", "src", binding, (cid,))

    # First reserve allocates call 1 and dies mid-flight without _note_attempt.
    run1 = _run_for("tok-1", "exec-1")
    claim1 = ai_review._claim_candidate(_FakeDb(), run1, cid)
    assert claim1 is not None
    assert ai_review._reserve(_FakeDb(), run1, claim1)[0] == 1

    # Worker restart #1: claim closes orphaned attempt #1 as reclaimed backoff and reserves #2.
    run2 = _run_for("tok-2", "exec-2")
    claim2 = ai_review._claim_candidate(_FakeDb(), run2, cid)
    assert claim2 is not None
    assert job.stage_states["ai_review"]["questions"][str(cid)]["_attempts"][-1]["reclaimed"] is True
    assert ai_review._reserve(_FakeDb(), run2, claim2)[0] == 2

    # Worker restart #2: second reclaim closes attempt #2 and reserves #3.
    run3 = _run_for("tok-3", "exec-3")
    claim3 = ai_review._claim_candidate(_FakeDb(), run3, cid)
    assert claim3 is not None
    assert ai_review._reserve(_FakeDb(), run3, claim3)[0] == 3

    # Worker restart #3: bounded reclaim limit (2) exhausted -> fails closed with ai_review_receipt_unknown.
    run4 = _run_for("tok-4", "exec-4")
    claim4 = ai_review._claim_candidate(_FakeDb(), run4, cid)
    assert claim4 is not None
    with pytest.raises(ReviewFailure) as err:
        ai_review._reserve(_FakeDb(), run4, claim4)
    assert err.value.code == "ai_review_receipt_unknown"


def _setup_prior_field_materials(monkeypatch, *, resolution_policy=ZJW_RESOLUTION_POLICY):
    binding = {
        "provider_id": "prov-1",
        "provider_kind": "openai_compatible",
        "model_key": "gpt-test",
        "model_name": "gpt-test",
        "request_parameters": {"max_input_chars": 120000},
    }
    ai_review_cfg = {
        "response_schema": TRANSCRIPTION_V7_SCHEMA,
        "binding": binding,
    }
    if resolution_policy is not None:
        ai_review_cfg["resolution_policy"] = resolution_policy

    job = SimpleNamespace(
        id=uuid4(),
        stage_inputs={
            "pipeline_version": "zjw-question-llm-v1",
            "source_edition": "annotated",
            "solution_locator": "zjw-mineru-v1",
            "extract_prompt_version": "zjw-question-vision-v6",
            "ai_review": ai_review_cfg,
        },
    )
    candidate = SimpleNamespace(
        id=uuid4(),
        job_id=job.id,
        question_type="single_choice",
        stem_text="已知 x = 1，求 x + 1。",
        options_json=[{"label": "A", "text": "1"}, {"label": "B", "text": "2"}],
        answer_text="B",
        solution_text="1 + 1 = 2。",
        analysis_text=None,
        key_point_text=None,
        notes_text="原备注",
        formulas=[],
        figures=[],
        split_evidence={
            "question_key": "q0001",
            "bundle_hash": "a" * 64,
            SOLUTION_FIGURE_FIELD: {"status": "none", "regions": []},
        },
    )
    bundle = {
        "bundle_hash": "a" * 64,
        "source_type": "zjw_question",
        "parts": [{"part_id": "p1", "role": "question", "image_sha256": "b" * 64}],
    }
    images = [
        {
            "image_id": "part:p1",
            "role": "question",
            "sha256": "b" * 64,
            "mime_type": "image/png",
            "data": b"\x89PNG\r\n\x1a\n" + b"0" * 16,
        }
    ]
    monkeypatch.setattr(ai_review_materials, "load_current_bundle", lambda *a, **kw: deepcopy(bundle))
    monkeypatch.setattr(ai_review_materials, "_read_images", lambda *a: deepcopy(images))
    return job, candidate, bundle, images, binding


def _prior_descriptor_and_prompt(request: dict) -> tuple[dict, str]:
    system_prompt = request["messages"][0]["content"]
    user_text = request["messages"][1]["content"][0]["text"]
    descriptor = json.loads(user_text.split("\n", 1)[1])
    return descriptor, system_prompt


def _base_previous_ai_review(job, candidate, bundle, images):
    manifest = [{k: v for k, v in img.items() if k != "data"} for img in images]
    return {
        "status": "needs_review",
        "job_id": str(job.id),
        "candidate_id": str(candidate.id),
        "content_hash": content_hash_of(candidate),
        "bundle_hash": bundle["bundle_hash"],
        "_image_manifest": manifest,
        "post_repair_verification": {
            "verified": False,
            "issues": [
                {"field": "notes_text", "reason": "FREE_TEXT_SECRET_1"},
                {"field": "answer_text", "message": "FREE_TEXT_SECRET_2"},
                {"field": "unknown_injected_field", "reason": "FREE_TEXT_SECRET_3"},
            ],
        },
    }


def test_previous_verification_fields_only_emits_known_field_names_without_free_text(monkeypatch):
    job, candidate, bundle, images, binding = _setup_prior_field_materials(monkeypatch)
    candidate.split_evidence["ai_review"] = _base_previous_ai_review(job, candidate, bundle, images)

    req = ai_review_materials.prepare_request(None, job, candidate, binding=binding)
    descriptor, prompt = _prior_descriptor_and_prompt(req)

    assert descriptor["previous_verification_fields"] == ["answer_text", "notes_text"]
    assert "previous_verification_fields" in prompt
    serialized = json.dumps(req["messages"], ensure_ascii=False)
    assert "FREE_TEXT_SECRET_1" not in serialized
    assert "FREE_TEXT_SECRET_2" not in serialized
    assert "FREE_TEXT_SECRET_3" not in serialized
    assert "unknown_injected_field" not in serialized


@pytest.mark.parametrize(
    "mismatch_kind",
    [
        "candidate_id",
        "job_id",
        "content_hash",
        "candidate_content_changed",
        "bundle_hash",
        "image_manifest",
        "verified_true",
        "status_not_needs_review",
        "non_zjw_resolution_policy",
    ],
)
def test_previous_verification_fields_ignored_on_mismatch_or_non_failure(monkeypatch, mismatch_kind):
    policy = None if mismatch_kind == "non_zjw_resolution_policy" else ZJW_RESOLUTION_POLICY
    job, candidate, bundle, images, binding = _setup_prior_field_materials(monkeypatch, resolution_policy=policy)
    previous = _base_previous_ai_review(job, candidate, bundle, images)

    if mismatch_kind == "candidate_id":
        previous["candidate_id"] = str(uuid4())
    elif mismatch_kind == "job_id":
        previous["job_id"] = str(uuid4())
    elif mismatch_kind == "content_hash":
        previous["content_hash"] = "f" * 64
    elif mismatch_kind == "candidate_content_changed":
        candidate.answer_text = "C"
    elif mismatch_kind == "bundle_hash":
        previous["bundle_hash"] = "e" * 64
    elif mismatch_kind == "image_manifest":
        previous["_image_manifest"][0]["sha256"] = "d" * 64
    elif mismatch_kind == "verified_true":
        previous["post_repair_verification"]["verified"] = True
    elif mismatch_kind == "status_not_needs_review":
        previous["status"] = "passed"

    candidate.split_evidence["ai_review"] = previous

    req = ai_review_materials.prepare_request(None, job, candidate, binding=binding)
    descriptor, prompt = _prior_descriptor_and_prompt(req)

    assert "previous_verification_fields" not in descriptor
    assert "previous_verification_fields" not in prompt


@pytest.mark.parametrize("field,value,expected", [
    ("issues", [], "issues"),
    ("stem_text", "mismatch", "match 或 absent"),
    ("formulas", "absent", "不得填 absent"),
    ("formulas", repair(None), "不得填 absent 或清空"),
])
def test_scoped_retry_hint_names_the_fix(field, value, expected):
    req = _scoped(formulas=["x"])
    response = wire(req)
    if field == "issues":
        response[field] = value
    else:
        response["fields"][field] = value
    with pytest.raises(ReviewFailure) as caught:
        evaluate_response(response, req, blockers=[])
    run = ai_review._Run(uuid4(), "t", None, "fixture", "config", "source",
                         {"request_parameters": {"max_attempts": 5}}, (uuid4(),))
    claim = SimpleNamespace(candidate_id=run.candidate_ids[0])
    retry, hint, _ = ai_review._retry_plan(run, claim, req, None, caught.value, {"number": 1}, None, None)
    assert retry and expected in hint
