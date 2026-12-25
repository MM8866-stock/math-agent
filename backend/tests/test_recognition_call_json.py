"""重解析 JSON 调用：供应商拦截、未完成和非 JSON 响应必须给出真实原因，不能伪装成“没有识别出题干”。"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.imports import recognition_execution as rx
from app.services.imports.stages.prepare_pdf import ImportStageError

MODEL = SimpleNamespace(api_url="u", api_key="k", model_name="m", max_output_tokens=10, api_path="/p",
                        timeout_seconds=5, api_style="responses", custom_headers=None, thinking_level=None,
                        provider_id=None, binding_id=None, revision_id=None)


def _call(monkeypatch, payload):
    gateway = SimpleNamespace(chat=AsyncMock(return_value=payload))
    monkeypatch.setattr(rx, "get_model_http_gateway", lambda: gateway)
    monkeypatch.setattr("app.services.imports.stages.extract._model_context", lambda *a, **k: None)
    return rx.call_json(MODEL, [{"role": "user", "content": []}], purpose="question_secondary_review")


def _choice(finish, content='{"stem_markdown":"x"}'):
    return {"choices": [{"finish_reason": finish, "message": {"content": content}}]}


@pytest.mark.parametrize(("payload", "code"), [
    (_choice("content_filter"), "VISUAL_CONTENT_FILTERED"),
    (_choice("length"), "VISUAL_RESPONSE_INCOMPLETE"),
    (_choice("incomplete"), "VISUAL_RESPONSE_INCOMPLETE"),
    (_choice("stop", "not json"), "VISUAL_RESPONSE_INVALID"),
    (_choice("stop", "[]"), "VISUAL_RESPONSE_INVALID"),
    ({"choices": []}, "VISUAL_RESPONSE_INVALID"),
])
def test_unusable_responses_raise_their_real_reason(monkeypatch, payload, code):
    with pytest.raises(ImportStageError) as caught:
        _call(monkeypatch, payload)
    assert caught.value.code == code and not caught.value.retryable


def test_complete_json_object_is_returned(monkeypatch):
    assert _call(monkeypatch, _choice("stop")) == {"stem_markdown": "x"}
