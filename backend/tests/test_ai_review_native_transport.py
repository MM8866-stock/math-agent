"""从审核网络入口到最终 HTTP 请求；模型、用量记录及运行时参数均在内存中。"""
from copy import deepcopy
import json
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import uuid4

import httpx
import pytest
from pydantic import ValidationError

from app.schemas.settings import ModelProviderModelInput
from app.services.imports import ai_review
from app.services.imports.ai_review_contract import SCHEMA, ReviewFailure, evaluate_response
from app.services.imports.ai_review_safeguards import build_verification_request
from app.services.imports.ai_review_transcription_v6 import TRANSCRIPTION_V6_SCHEMA
from app.services.imports.ai_review_transcription_v7 import SYSTEM_PROMPT, TRANSCRIPTION_V7_SCHEMA
from app.services.settings.model_capabilities import revision_capabilities
from app.services.settings.provider_gateway import ModelProviderHttpGateway
from tests.test_review_audit_and_baseline import _q23_q24_request
from tests.test_transcription_v4_contract import _request
from tests.test_transcription_v5_contract import figure_request
from tests.test_transcription_v7_contract import repair, wire


def _messages(req):
    return [{"role": "system", "content": SYSTEM_PROMPT}, {"role": "user", "content": [
        {"type": "text", "text": req["candidate_id"]},
        {"type": "image_url", "image_url": {"url": "data:image/png;base64,cG5n"}},
    ]}]


@pytest.fixture
def invoke(monkeypatch):
    def call(req, response, *, capabilities, style="chat_completions"):
        requests = []

        def handler(request):
            requests.append(request)
            return response

        model = SimpleNamespace(
            api_url="http://127.0.0.1:18080", api_key="fake-key", api_style=style,
            api_path="/chat/completions", custom_headers=None, model_name="fixture", temperature=0,
            top_p=1, max_output_tokens=512, default_thinking_level="off", timeout_seconds=7,
            provider_id=uuid4(), binding_id=uuid4(), revision_id=uuid4(),
        )
        parameters = {"response_format": "json_object", "timeout_seconds": 5}
        run = SimpleNamespace(job_id=uuid4(), binding={"request_parameters": parameters, "model_capabilities": capabilities})
        before = deepcopy((run.binding, req))
        gateway = ModelProviderHttpGateway(transport=httpx.MockTransport(handler), enable_fallback=True)
        monkeypatch.setattr(gateway, "_runtime_parameters", lambda *args: dict(max_output_tokens=512, default_thinking_level="off"))
        fallback = Mock(side_effect=AssertionError("unexpected fallback lookup"))
        monkeypatch.setattr(gateway, "_load_approved_fallback", fallback)
        monkeypatch.setattr(ai_review, "get_model_http_gateway", lambda: gateway)
        try:
            result = ai_review._network_review(run, model, req, uuid4())
        except httpx.HTTPStatusError as exc:
            result = ai_review._call_failure(exc)
        except ReviewFailure as exc:
            result = exc
        assert len(requests) == 1
        fallback.assert_not_called()
        assert before == (run.binding, req)
        return result, requests[0].url.path, json.loads(requests[0].content)
    return call


def reply(content, style="chat_completions"):
    if not isinstance(content, str):
        content = json.dumps(content)
    if style == "responses":
        envelope = {"status": "completed", "output": [{"type": "message", "role": "assistant",
                                                         "content": [{"type": "output_text", "text": content}]}]}
    elif style == "anthropic_messages":
        envelope = {"stop_reason": "end_turn", "content": [{"type": "text", "text": content}]}
    elif style == "google_generative_ai":
        envelope = {"candidates": [{"content": {"parts": [{"text": content}]}}]}
    else:
        envelope = {"choices": [{"finish_reason": "stop", "message": {"content": content}}]}
    return httpx.Response(200, json=envelope)


def test_versioned_capability_requires_explicit_boolean():
    def caps(**values):
        model = ModelProviderModelInput(id="fixture", **values)
        revision = SimpleNamespace(model_configs=[model.model_dump()])
        return revision_capabilities(revision, "fixture")
    assert caps(capabilities={"supports_json_schema": True})["supports_json_schema"] is True
    for attrs in ({}, {"supports_structured_output": True}, {"capabilities": {"supports_json_schema": False}}):
        assert not caps(**attrs).get("supports_json_schema")
    with pytest.raises(ValidationError):
        caps(capabilities={"supports_json_schema": "true"})


@pytest.mark.parametrize("style", ["chat_completions", "responses", "anthropic_messages", "google_generative_ai"])
@pytest.mark.parametrize("capabilities", [{}, {"supports_json_schema": False}, {"supports_json_schema": True}])
def test_review_transport_selection(invoke, style, capabilities):
    req = _request()
    response = wire(req)
    req["messages"] = _messages(req)
    result, path, body = invoke(req, reply(response, style), style=style, capabilities=capabilities)
    assert evaluate_response(result, req, blockers=[]).status == "passed"
    if style == "google_generative_ai":
        assert body["generationConfig"]["responseMimeType"] == "application/json"
    elif style == "anthropic_messages":
        assert path == "/messages" and "response_format" not in body and "text" not in body
    else:
        fmt = body["text"]["format"] if style == "responses" else body["response_format"]
        assert path == ("/responses" if style == "responses" else "/chat/completions")
        if capabilities.get("supports_json_schema"):
            assert fmt["type"] == "json_schema"
            spec = fmt if style == "responses" else fmt["json_schema"]
            assert spec["name"] == TRANSCRIPTION_V7_SCHEMA and spec["strict"] is True
            assert spec["schema"]["properties"]["schema_version"]["enum"] == [TRANSCRIPTION_V7_SCHEMA]
            assert_strict_objects(spec["schema"])
        else:
            assert fmt == {"type": "json_object"}


def assert_strict_objects(node):
    if isinstance(node, dict):
        if node.get("type") == "object":
            assert node["additionalProperties"] is False
            assert set(node["required"]) == set(node["properties"])
        for child in node.values():
            assert_strict_objects(child)
    elif isinstance(node, list):
        for child in node:
            assert_strict_objects(child)


@pytest.mark.parametrize("version", [None, SCHEMA, TRANSCRIPTION_V6_SCHEMA, "verification"])
def test_old_wire_and_independent_verification_keep_original_format(invoke, version):
    req = _request()
    wire(req)
    req["messages"] = _messages(req)
    if version == "verification":
        req = build_verification_request(req, original=req["candidate"], corrections={"notes_text": "note"}, reasons=["fixture"])
    elif version is None:
        del req["response_schema"]
    else:
        req["response_schema"] = version
    _, _, body = invoke(req, reply("{}"), capabilities={"supports_json_schema": True})
    assert body["response_format"] == {"type": "json_object"}


@pytest.mark.parametrize("scenario", ["match", "repair", "joint", "q24", "invalid_json", "echo", "coverage"])
def test_same_bytes_and_decisions_across_formats(invoke, scenario):
    req = _request()
    blockers = []
    if scenario == "joint":
        req = figure_request(options={"options": [{"label": "B", "text": ""}]})
        blockers = ["option_figure_missing", "figure_binding_unresolved"]
    if scenario == "q24":
        req = _q23_q24_request(notes_text=None, unassigned_blocks=["【标注】【知识点】条件概率"])
        blockers = ["block_role_unresolved"]
    req["schema"] = SCHEMA
    req["messages"] = _messages(req)
    data = wire(req)
    data["confirmed_formula_figure_ids"] = []
    if scenario == "repair":
        data["fields"]["notes_text"] = repair("标注原文")
    elif scenario == "joint":
        data["fields"]["options_json"] = repair({"options": [{"label": "A", "text": ""}]})
        data["fields"]["figures"] = repair([{"figure_id": "f1", "role": "stem", "option_label": "A"}])
    elif scenario == "echo":
        data["echo_token"] = "0" * 12
    elif scenario == "coverage":
        data["inspected_image_ids"] *= 2
    decisions, bodies = [], []
    for native in (False, True):
        raw, _, body = invoke(req, reply("{" if scenario == "invalid_json" else data),
                              capabilities={"supports_json_schema": native})
        assert body.pop("response_format")["type"] == ("json_schema" if native else "json_object")
        bodies.append(body)
        try:
            decisions.append(evaluate_response(raw, req, blockers=blockers))
        except ReviewFailure as exc:
            decisions.append(exc.code)
    assert bodies[0] == bodies[1] and decisions[0] == decisions[1]
    if scenario in ("echo", "coverage", "invalid_json"):
        assert decisions[0] == {"echo": "ai_review_identity_mismatch", "coverage": "ai_review_image_coverage",
                                "invalid_json": "ai_review_invalid_response"}[scenario]
    elif scenario == "q24":
        assert decisions[0].status == "needs_review" and decisions[0].issues
    else:
        assert decisions[0].status == "passed"
        assert set(decisions[0].corrections) == {"match": set(), "repair": {"notes_text"},
                                                 "joint": {"figures", "options_json"}}[scenario]


@pytest.mark.parametrize("status", [400, 422, 503])
def test_native_schema_http_failure_is_one_accounted_request(invoke, status):
    req = _request()
    wire(req)
    req["messages"] = _messages(req)
    error, _, body = invoke(req, httpx.Response(status, json={"error": "private detail"}),
                            capabilities={"supports_json_schema": True})
    assert body["model"] == "fixture" and body["response_format"]["type"] == "json_schema"
    assert isinstance(error, ReviewFailure) and str(status) in error.message
    assert "private detail" not in error.message


@pytest.mark.parametrize(("style", "payload", "reason"), [
    ("responses", {"status": "incomplete", "output_text": "{}"}, "截断"),
    ("responses", {"output_text": "{}", "output": [{"type": "message", "role": "assistant",
                                                        "content": [{"type": "refusal", "refusal": "private"}]}]}, "拒答"),
    ("chat_completions", {"choices": [{"message": {"refusal": "private", "content": "{}"}}]}, "拒答"),
    ("chat_completions", {"choices": [{"finish_reason": "length", "message": {"content": "{}"}}]}, "截断"),
])
def test_provider_refusal_or_truncation_rejects_even_complete_json(invoke, style, payload, reason):
    req = _request()
    wire(req)
    req["messages"] = _messages(req)
    error, _, _ = invoke(req, httpx.Response(200, json=payload), style=style, capabilities={"supports_json_schema": True})
    assert isinstance(error, ReviewFailure) and reason in error.message and "private" not in error.message


def test_native_schema_repair_value_shapes_and_optional_formula_ids(invoke):
    req = _request()
    wire(req)
    req["messages"] = _messages(req)
    _, _, body = invoke(req, reply("{}"), capabilities={"supports_json_schema": True})
    schema = body["response_format"]["json_schema"]["schema"]
    assert schema["properties"]["confirmed_formula_figure_ids"] == {"type": "array", "items": {"type": "string"}}
    assert "confirmed_formula_figure_ids" in schema["required"]
    fields = schema["$defs"]["Observations"]["properties"]

    def value_schema(field):
        match, fix, unresolved = fields[field]["anyOf"]
        assert match["enum"] == ["match", "absent"]
        assert unresolved == {"$ref": "#/$defs/Doubt"}
        assert fix["properties"]["evidence"] == {"$ref": "#/$defs/Evidence"}
        return fix["properties"]["value"]

    text, null = {"type": "string"}, {"type": "null"}
    assert value_schema("stem_text") == text
    for field in ("answer_text", "notes_text", "solution_text"):
        assert value_schema(field)["anyOf"] == [text, null]
    strings, wrapped, nullable = value_schema("formulas")["anyOf"]
    assert strings == {"type": "array", "items": text} and wrapped["properties"] == {"items": strings} and nullable == null
    options, wrapped, nullable = value_schema("options_json")["anyOf"]
    assert wrapped["properties"] == {"options": options} and nullable == null
    plain, labeled, legacy = options["items"]["anyOf"]
    assert plain == text and set(labeled["properties"]) == {"label", "text"}
    assert set(legacy["properties"]) == {"key", "text"}
    label = labeled["properties"]["label"]
    assert label == legacy["properties"]["key"] == {"type": "string", "enum": list("ABCDEFGH")}
    figure = value_schema("figures")["items"]["properties"]
    assert set(figure) == {"figure_id", "role", "option_label"}
    assert figure["role"]["enum"] == ["stem", "solution"] and figure["option_label"]["anyOf"] == [label, null]


def test_native_chat_rejects_sse_refusal(invoke):
    req = _request()
    wire(req)
    req["messages"] = _messages(req)
    chunk = json.dumps({"choices": [{"delta": {"refusal": "private", "content": "{}"}, "finish_reason": "stop"}]})
    error, _, _ = invoke(req, httpx.Response(200, headers={"content-type": "text/event-stream"},
                                             text=f"data: {chunk}\n\ndata: [DONE]\n\n"),
                         capabilities={"supports_json_schema": True})
    assert isinstance(error, ReviewFailure) and "拒答" in error.message and "private" not in error.message


@pytest.mark.parametrize("concurrent", [False, True])
def test_retry_budget_matches_http_count_and_saved_transport(monkeypatch, concurrent):
    req = _request()
    data = wire(req)
    req["messages"] = _messages(req)
    claim = SimpleNamespace(candidate_id=uuid4(), blockers=(), original=req["candidate"])
    params = {"response_format": "json_object", "max_attempts": 2, "timeout_seconds": 3}
    run = ai_review._Run(uuid4(), "token", None, "fixture", "config", "source",
                         {"request_parameters": params, "model_capabilities": {"supports_json_schema": True}},
                         (claim.candidate_id,))
    model = SimpleNamespace(api_url="http://127.0.0.1:18080", api_key="fixture", model_name="test", api_style="responses",
                            api_path="/chat/completions", custom_headers=None, temperature=0, top_p=1, max_output_tokens=100,
                            default_thinking_level=None, provider_id=uuid4(), binding_id=uuid4(), revision_id=uuid4())
    bodies = []

    def handle(request):
        bodies.append(json.loads(request.content))
        if len(bodies) == 1:
            return httpx.Response(200, json={"status": "incomplete", "output_text": "{}"})
        return reply(data, "responses")

    gateway = ModelProviderHttpGateway(transport=httpx.MockTransport(handle))
    monkeypatch.setattr(gateway, "_runtime_parameters", lambda *args: dict(max_output_tokens=100, default_thinking_level=None))
    monkeypatch.setattr(ai_review, "get_model_http_gateway", lambda: gateway)
    logical_id = uuid4()
    reserve = Mock(side_effect=[(1, logical_id), (2, logical_id)])
    save = Mock()
    monkeypatch.setattr(ai_review, "_claim_candidate", lambda *args: claim)
    monkeypatch.setattr(ai_review, "_prepare", lambda *args, **kwargs: (req, model))
    monkeypatch.setattr(ai_review, "_reserve", reserve)
    monkeypatch.setattr(ai_review, "_note_attempt", Mock())
    monkeypatch.setattr(ai_review, "_save", save)
    if concurrent:
        ai_review._run_candidates_concurrently(Mock(), run, concurrency=1)
    else:
        ai_review._run_candidate(Mock(), run, claim, None)
    decision, attempts = save.call_args.args[-2:]
    assert decision.status == "passed"
    assert reserve.call_count == len(bodies) == len(attempts) == 2
    assert [body["text"]["format"]["type"] for body in bodies] == [a["response_format"] for a in attempts] == ["json_schema"] * 2
    assert [a["status"] for a in attempts] == ["failed", "received"]
    assert attempts[0]["code"] == "ai_review_invalid_response" and "截断" in attempts[0]["failure_message"]


@pytest.mark.parametrize("version", [TRANSCRIPTION_V6_SCHEMA, TRANSCRIPTION_V7_SCHEMA])
def test_attempt_format_is_private_and_replay_needs_no_gateway(monkeypatch, version):
    from app.models import CandidateStatus
    from app.services.questions.content_provenance import serialize_ai_review
    from tests.test_review_audit_and_baseline import _attach_valid_ai_record, _make_candidate, _make_job

    gateway = Mock(side_effect=AssertionError("unexpected replay call"))
    monkeypatch.setattr(ai_review, "get_model_http_gateway", gateway)
    job = _make_job(question_keys=["q1"], ai_enabled=True)
    candidate = _make_candidate(job, question_key="q1", status=CandidateStatus.approved, version=2)
    record = _attach_valid_ai_record(candidate, job, response_schema=version)
    public = serialize_ai_review(record)
    assert "response_format" not in record["_attempts"][0]
    assert ai_review.current_ai_review_passed(candidate, job)
    if version == TRANSCRIPTION_V7_SCHEMA:
        record["_attempts"][0]["response_format"] = "json_schema"
        assert serialize_ai_review(record) == public and ai_review.current_ai_review_passed(candidate, job)
    record["_image_manifest"][0]["image_id"] = "different"
    assert not ai_review.current_ai_review_passed(candidate, job)
    gateway.assert_not_called()


@pytest.mark.parametrize(("case", "expected"), [
    ("error", "ai_review_call_failed"),
    ("incomplete_message", "ai_review_invalid_response"),
    ("reasoning_only", "ai_review_invalid_response"),
    ("multiple_choices", "ai_review_invalid_response"),
    ("nonzero_choice", "ai_review_invalid_response"),
])
def test_native_envelope_cannot_turn_nonfinal_content_into_approval(invoke, case, expected):
    req = _request()
    content = json.dumps(wire(req))
    req["messages"] = _messages(req)
    style = "responses"
    message = {"type": "message", "role": "assistant", "status": "completed",
               "content": [{"type": "output_text", "text": content}]}
    envelope = {"status": "completed", "output": [message]}
    if case == "error":
        envelope["error"] = {"message": "private"}
    elif case == "incomplete_message":
        message["status"] = "incomplete"
        envelope["output_text"] = content
    elif case == "reasoning_only":
        envelope["output"] = [{"type": "reasoning", "content": [{"type": "reasoning_text", "text": content}]}]
    if case in ("multiple_choices", "nonzero_choice"):
        style = "chat_completions"
        choices = [{"index": 0, "delta": {"content": content}, "finish_reason": "stop"}]
        if case == "multiple_choices":
            choices.append({"index": 1, "delta": {"refusal": "private"}, "finish_reason": "content_filter"})
        else:
            choices[0]["index"] = 1
        response = httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  text="data: " + json.dumps({"choices": choices}) + "\n\ndata: [DONE]\n\n")
    else:
        response = httpx.Response(200, json=envelope)
    result, _, _ = invoke(req, response, style=style, capabilities={"supports_json_schema": True})
    if not isinstance(result, ReviewFailure):
        pytest.fail(f"unexpected business decision: {evaluate_response(result, req, blockers=[]).status}")
    assert result.code == expected and "private" not in result.message


@pytest.mark.parametrize("style", ["responses", "chat_completions"])
def test_native_final_answer_with_auxiliary_frames(invoke, style):
    req = _request()
    final = json.dumps(wire(req))
    req["messages"] = _messages(req)
    if style == "responses":
        response = httpx.Response(200, json={"status": "completed", "output": [
            {"type": "reasoning", "content": [{"type": "reasoning_text", "text": "draft"}]},
            {"type": "message", "role": "assistant", "phase": "commentary",
             "content": [{"type": "output_text", "text": "progress"}]},
            {"type": "message", "role": "assistant", "phase": "final_answer", "status": "completed",
             "content": [{"type": "output_text", "text": final}]},
        ]})
    else:
        chunks = [
            {"choices": [{"index": 0, "delta": {"content": final}}]},
            {"choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            {"choices": [], "usage": {"completion_tokens": 12}},
        ]
        stream = "".join("data: " + json.dumps(chunk) + "\n\n" for chunk in chunks)
        response = httpx.Response(200, headers={"content-type": "text/event-stream"}, text=stream + "data: [DONE]\n\n")
    raw, _, _ = invoke(req, response, style=style, capabilities={"supports_json_schema": True})
    assert raw == final and evaluate_response(raw, req, blockers=[]).status == "passed"
