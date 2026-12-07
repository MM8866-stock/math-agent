"""仅合成响应：单题JSON错误分类、有界诊断、纠错边界与审核HTTP语义。"""
import json

import httpx
import pytest

from app.services.imports.ai_review import _call_failure
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.zjw import question_llm as pipeline
from app.services.zjw.question_response import QuestionResponseError, parse_question_response


def envelope(content, finish="stop"):
    return {"choices": [{"finish_reason": finish, "message": {"content": content}}]}


PROTOCOL_CASES = [
    {},
    {"error": {"code": "PRIVATE_AUTH"}},
    {"choices": [{}]},
    {"choices": [{"message": {}}]},
    {"choices": [{"message": {"role": "user", "content": "{}"}}]},
    {**envelope("{}"), "error": {"code": "PRIVATE_AUTH"}},
    {**envelope("{}"), "status": "failed"},
]


@pytest.mark.parametrize("payload", PROTOCOL_CASES)
def test_gateway_protocol_is_not_a_recoverable_model_content_error(payload):
    with pytest.raises(QuestionResponseError) as caught:
        parse_question_response(payload)
    assert caught.value.code == "ZJW_QUESTION_PROTOCOL_INVALID"
    assert not caught.value.retryable
    assert caught.value.diagnostics["reason"] == "invalid_envelope"
    assert "PRIVATE" not in json.dumps(caught.value.diagnostics)


@pytest.mark.parametrize("content", ['{"stem_markdown":"原文"}', '```json\n{"stem_markdown":"原文"}\n```', '结果：{"stem_markdown":"原文"}', {"stem_markdown": "原文"}])
def test_single_object_is_read_without_rewriting(content):
    assert parse_question_response(envelope(content)) == {"stem_markdown": "原文"}


@pytest.mark.parametrize("content,reason", [
    ("", "empty_content"), ([], "invalid_content_type"),
    ('{"x":1,"x":2}', "duplicate_json_key"), ('[]', "json_not_object"),
    ('{"x": NaN}', "invalid_json"), ('{"x": "PRIVATE\\invalid"}', "invalid_json"),
    ('{"x":1}{"y":2}', "invalid_json"), ('{"x":1e999}', "invalid_json"),
    (json.dumps({"x": "\ud800"}), "invalid_json"),
])
def test_invalid_json_has_only_safe_metadata(content, reason):
    with pytest.raises(QuestionResponseError) as caught:
        parse_question_response(envelope(content))
    error = caught.value
    assert error.code == "ZJW_QUESTION_RESPONSE_INVALID" and error.retryable
    assert error.diagnostics["reason"] == reason
    assert "PRIVATE" not in json.dumps(error.diagnostics)
    assert "content" not in error.diagnostics
    if isinstance(content, str):
        assert error.diagnostics["content_length"] == len(content)


@pytest.mark.parametrize("finish,reason", [("length", "truncated"), ("max_tokens", "truncated"), ("content_filter", "unfinished_response"), ("tool_calls", "unfinished_response"), ({"PRIVATE": "secret"}, "unfinished_response")])
def test_incomplete_or_filtered_response_is_not_blindly_retried(finish, reason):
    with pytest.raises(QuestionResponseError) as caught:
        parse_question_response(envelope('{"ok":true}', finish))
    assert not caught.value.retryable
    assert caught.value.diagnostics["reason"] == reason
    assert "PRIVATE" not in json.dumps(caught.value.diagnostics)


@pytest.mark.parametrize("finish", ["stop", "STOP", "end_turn", "stop_sequence", "completed", " STOP "])
def test_equivalent_normal_stop_finish_reasons_are_accepted(finish):
    assert parse_question_response(envelope('{"stem_markdown":"原文"}', finish)) == {"stem_markdown": "原文"}


def test_ai_review_hash_typo_diagnostic_echoes_exact_expected_hash():
    from app.services.imports.ai_review_contract import ReviewFailure, evaluate_response
    from tests.test_transcription_v6_contract import request as v6_request, response as v6_response

    req = v6_request()
    data = v6_response(req)
    data["input_content_hash"] = req["input_content_hash"][:-1]  # 少抄 1 位十六进制
    with pytest.raises(ReviewFailure) as caught:
        evaluate_response(data, req, blockers=[])
    assert caught.value.code == "ai_review_invalid_response"
    assert caught.value.diagnostic is not None
    assert req["input_content_hash"] in caught.value.diagnostic


def test_invalid_json_enters_existing_one_correction_boundary(monkeypatch):
    calls, failures = [], []
    def invoke(correction):
        calls.append(correction)
        return parse_question_response(envelope('bad PRIVATE' if correction is None else '{"stem_markdown":"原文"}'))
    monkeypatch.setattr(pipeline, "validate_visual_result", lambda bundle, raw, **kwargs: raw)
    result = pipeline._recognize_prepared({"figure_assets": []}, invoke, source_order=1, edition="student", on_error=lambda error, number: failures.append((error.code, number)))
    assert result["stem_markdown"] == "原文"
    assert len(calls) == 2 and calls[0] is None and calls[1]
    assert "PRIVATE" not in calls[1]
    assert failures == [("ZJW_QUESTION_RESPONSE_INVALID", 1)]


@pytest.mark.parametrize("code", ["ZJW_SOURCE_RESTRICTED", "QUESTION_EXTRACT_FAILED", "ZJW_QUESTION_DIAGNOSTIC_FAILED"])
def test_non_response_errors_do_not_become_format_retries(code):
    calls = []
    def invoke(correction):
        calls.append(correction)
        raise ImportStageError(code, "fixed safe message", retryable=True)
    with pytest.raises(ImportStageError) as caught:
        pipeline._recognize_prepared({"figure_assets": []}, invoke, source_order=1, edition="student")
    assert caught.value.code == code and calls == [None]


@pytest.mark.parametrize("status,code", [(502, "ai_review_call_failed"), (503, "ai_review_call_failed"), (401, "ai_review_model_unavailable")])
def test_http_status_is_visible_but_private_request_is_not(status, code):
    response = httpx.Response(status, request=httpx.Request("POST", "https://private.invalid/secret?key=PRIVATE"))
    failure = _call_failure(httpx.HTTPStatusError("PRIVATE response body", request=response.request, response=response))
    assert failure.code == code and str(status) in failure.message
    assert "PRIVATE" not in failure.message and "private.invalid" not in failure.message
