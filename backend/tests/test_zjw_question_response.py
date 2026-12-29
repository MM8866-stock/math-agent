"""仅合成响应：单题JSON错误分类、有界诊断、纠错边界与审核HTTP语义。"""
from datetime import datetime, timezone
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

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


@pytest.mark.parametrize("finish,reason", [("length", "truncated"), ("max_tokens", "truncated"), ("content_filter", "content_filtered"), ("safety", "content_filtered"), ("tool_calls", "unfinished_response"), ({"PRIVATE": "secret"}, "unfinished_response")])
def test_incomplete_or_filtered_response_is_not_blindly_retried(finish, reason):
    with pytest.raises(QuestionResponseError) as caught:
        parse_question_response(envelope('{"ok":true}', finish))
    assert not caught.value.retryable
    assert caught.value.diagnostics["reason"] == reason
    assert "PRIVATE" not in json.dumps(caught.value.diagnostics)


def test_content_filter_has_its_own_code_and_actionable_message():
    with pytest.raises(QuestionResponseError) as caught:
        parse_question_response(envelope('{"ok":true}', "content_filter"))
    error = caught.value
    assert error.code == "ZJW_QUESTION_CONTENT_FILTERED" and not error.retryable
    assert "内容安全过滤" in error.safe_message
    assert error.code in pipeline._RECOVERABLE_RESPONSE_CODES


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


@pytest.mark.asyncio
@pytest.mark.parametrize("configured, expected", [(120, 600), (600, 600), (900, 900)])
async def test_vision_passes_extended_budget_to_gateway(monkeypatch, configured, expected):
    """校验精识别按扩展预算调用网关，且不改写模型配置。"""
    model = SimpleNamespace(
        api_url="https://model.example", api_key="test-key", model_name="test-model",
        api_path="/chat/completions", timeout_seconds=configured,
        max_output_tokens=4096, api_style="chat_completions", custom_headers={},
    )
    job = SimpleNamespace(stage_inputs={"extract_binding": {}}, cancel_requested=False, status="running")
    db = SimpleNamespace(get=lambda *_args, **_kwargs: job)
    gateway = SimpleNamespace(chat=AsyncMock(return_value={"choices": [{"finish_reason": "stop", "message": {"content": '{"ok": true}'}}]}))
    monkeypatch.setattr(pipeline, "load_frozen_model", lambda *_args, **_kwargs: model)
    monkeypatch.setattr(pipeline, "get_model_http_gateway", lambda: gateway)
    prepared = {"bundle": {"question_key": "q0021", "parts": [], "figure_assets": []}, "images": [], "assets": []}

    assert await pipeline._vision(db, "job", prepared) == {"ok": True}
    assert gateway.chat.await_args.kwargs["timeout_seconds"] == expected
    assert model.timeout_seconds == configured


@pytest.mark.parametrize("configured", [120, 600, 900])
def test_lease_covers_network_retry_and_format_correction(configured):
    """校验租约覆盖网络重试与格式纠正所需时间。"""
    now = datetime(2026, 10, 3, tzinfo=timezone.utc)
    inputs = {"extract_binding": {"request_parameters": {"timeout_seconds": configured}}}
    expires = datetime.fromisoformat(pipeline._expiry(now, inputs=inputs))
    assert (expires - now).total_seconds() >= 4 * max(600, configured) + 60


def test_execution_budget_does_not_invalidate_successful_cache(monkeypatch):
    """校验执行预算变化不会让已成功的缓存失效。"""
    inputs = {"extract_binding": {"request_parameters": {"timeout_seconds": 120}}}
    fingerprint = pipeline._input_fingerprint({"bundle_hash": "same"}, "hash", inputs)
    monkeypatch.setattr(pipeline, "_VISION_TIMEOUT_SECONDS", 900)
    assert pipeline._input_fingerprint({"bundle_hash": "same"}, "hash", inputs) == fingerprint
    assert inputs["extract_binding"]["request_parameters"]["timeout_seconds"] == 120


def test_backslash_escape_retry_feedback_pinpoints_offset_without_leaking_upstream_text(monkeypatch):
    """反斜杠漏双写转义触发第 2 次重试时，提示精确字符坐标与转义规则，且不泄露任何上游原文。"""
    calls = []

    def invoke(correction):
        calls.append(correction)
        if correction is None:
            return parse_question_response(envelope('{"stem_markdown":"PRIVATE $(i=1,2,3,\\cdots)$"}'))
        return parse_question_response(envelope('{"stem_markdown":"$(i=1,2,3,\\\\cdots)$"}'))

    monkeypatch.setattr(pipeline, "validate_visual_result", lambda bundle, raw, **kwargs: raw)
    result = pipeline._recognize_prepared({"figure_assets": []}, invoke, source_order=11, edition="student")
    assert result["stem_markdown"] == "$(i=1,2,3,\\cdots)$"
    assert len(calls) == 2 and calls[0] is None and isinstance(calls[1], str)
    assert "第 1 行第" in calls[1] and "字符偏移" in calls[1]
    assert "反斜杠" in calls[1] and "\\\\cdots" in calls[1]
    assert "PRIVATE" not in calls[1]


def test_format_retry_temporarily_enables_lightweight_thinking_when_supported(monkeypatch):
    """常规首轮保持 off 思考档位；格式纠错重试时在模型支持范围内临时升至 low 打破零温度死循环。"""
    model = SimpleNamespace(
        api_url="https://model.example", api_key="test-key", model_name="test-model",
        api_path="/chat/completions", timeout_seconds=120,
        max_output_tokens=4096, api_style="chat_completions", custom_headers={},
        thinking_level="off",
        thinking_levels=("off", "minimal", "low", "medium", "high", "max"),
    )
    job = SimpleNamespace(stage_inputs={"extract_binding": {}}, cancel_requested=False, status="running")
    db = SimpleNamespace(get=lambda *_args, **_kwargs: job)
    monkeypatch.setattr(pipeline, "load_frozen_model", lambda *_args, **_kwargs: model)
    prepared = {"bundle": {"question_key": "q0011", "parts": [], "figure_assets": []}, "images": [], "assets": []}

    first_req = pipeline._build_vision_request(db, "job", prepared, correction=None)
    retry_req = pipeline._build_vision_request(db, "job", prepared, correction="单题视觉识别响应格式无效")

    assert first_req["thinking_level"] == "off"
    assert retry_req["thinking_level"] == "low"
    assert model.thinking_level == "off"


def test_review_item_empty_stem_uses_accurate_format_fallback_copy():
    """列表摘要在题干为空时返回准确的格式异常待重新识别/补录提示，不再显示旧版“题干未能从原文恢复”。"""
    import uuid
    from app.api.reviews import _review_item
    from app.models import CandidateStatus, QuestionType

    candidate = SimpleNamespace(
        id=uuid.uuid4(),
        status=CandidateStatus.review_required,
        question_type=QuestionType.unknown,
        stem_text="",
        options_json=None,
        figures=[],
        question_no="11",
        version=3,
        split_evidence={
            "pipeline_version": "zjw-question-llm-v1",
            "source_type": "zjw_question",
            "recognition_failure": {"schema": "zjw-question-response-v1", "code": "ZJW_QUESTION_RESPONSE_INVALID"},
        },
    )
    paper = SimpleNamespace(id=uuid.uuid4(), paper_title="上海市第三女子中学高一期末数学试卷")
    item = _review_item(candidate, paper, None, None)
    assert item["stem_text"] == "识别结果格式异常，待重新识别或对照原图补录"
    assert item["manual_content_required"] is True


def test_review_list_names_content_filter_instead_of_format_error():
    import uuid
    from app.api.reviews import _review_item
    from app.models import CandidateStatus, QuestionType

    candidate = SimpleNamespace(
        id=uuid.uuid4(), status=CandidateStatus.review_required, question_type=QuestionType.unknown,
        stem_text="", options_json=None, figures=[], question_no=None, version=3,
        split_evidence={
            "pipeline_version": "zjw-question-llm-v1", "source_type": "zjw_question",
            "recognition_failure": {"schema": "zjw-question-response-v1", "code": "ZJW_QUESTION_CONTENT_FILTERED"},
        },
    )
    item = _review_item(candidate, SimpleNamespace(id=uuid.uuid4(), paper_title="2018年上海高考英语真题"), None, None)
    assert "内容安全过滤" in item["stem_text"]


def test_ai_review_manual_message_names_content_filter():
    from app.services.imports.ai_review import _manual_content_message

    filtered = SimpleNamespace(split_evidence={"recognition_failure": {"code": "ZJW_QUESTION_CONTENT_FILTERED"}})
    other = SimpleNamespace(split_evidence={"recognition_failure": {"code": "ZJW_QUESTION_RESPONSE_INVALID"}})
    assert "内容安全过滤" in _manual_content_message(filtered)
    assert "内容安全过滤" not in _manual_content_message(other)


@pytest.mark.parametrize("raw", [
    {"stem_markdown": "如图，$\x00O$ 的半径为 1"},
    {"stem_markdown": "如图，$\x00odot O$ 的半径为 1"},
    {"stem_markdown": "原文", "options": [{"label": "A", "text": "\ud800"}]},
    {"stem_markdown": "原文", "asset_decisions": [{"figure_id": "f", "kind": "formula", "transcription": "\udfff"}]},
    {"stem_markdown": "原文", "bad\x00key": 1},
])
@pytest.mark.parametrize("validate", [
    lambda raw: pipeline.validate_visual_result({}, raw, source_order=1),
    lambda raw: pipeline._validate_parsed_response({"figure_assets": []}, raw, source_order=1, edition="student"),
])
def test_unsafe_model_chars_are_rejected_before_persistence(raw, validate):
    with pytest.raises(ImportStageError) as caught:
        validate(raw)
    assert caught.value.code == "QUESTION_EXTRACT_INVALID" and caught.value.retryable
    assert "NUL" in caught.value.safe_message and "\\odot" in caught.value.safe_message
    assert "\x00" not in caught.value.safe_message


def test_unsafe_model_chars_use_the_single_format_correction(monkeypatch):
    calls = []

    def invoke(correction):
        calls.append(correction)
        return {"stem_markdown": "$\x00odot O$" if correction is None else r"$\odot O$"}

    monkeypatch.setattr(pipeline, "validate_visual_result", lambda bundle, raw, **kwargs: raw)
    result = pipeline._recognize_prepared({"figure_assets": []}, invoke, source_order=1, edition="student")
    assert result["stem_markdown"] == r"$\odot O$"
    assert len(calls) == 2 and r"\odot" in calls[1] and "双写" in calls[1] and r"\u0000" in calls[1]


def test_question_error_diagnostics_are_safe_for_jsonb(monkeypatch):
    job = SimpleNamespace(stage_inputs={}, stage_states={"extracting_questions": {"questions": {
        "q0001": {"input_fingerprint": "fp", "status": "running"},
    }}})
    db = SimpleNamespace(rollback=lambda: None, commit=lambda: None)
    monkeypatch.setattr(pipeline, "_locked", lambda *_: job)
    error = ImportStageError("QUESTION_EXTRACT_INVALID", "固定文案")
    error.diagnostics = {"reason": "bad\x00value", "nested": ["\ud800"]}

    pipeline._record_question_error(db, "job", "token", "q0001", "fp", {}, error, 1)

    [diagnostic] = job.stage_states["extracting_questions"]["questions"]["q0001"]["response_diagnostics"]
    assert diagnostic["reason"] == r"bad\u0000value" and diagnostic["nested"] == [r"\ud800"]
