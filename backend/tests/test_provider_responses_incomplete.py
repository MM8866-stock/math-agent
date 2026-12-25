"""Responses API 的 incomplete 必须保留供应商给出的具体原因，不能一律归为截断或未知。"""
import pytest

from app.services.settings.provider_protocol import _normalize_chat_payload
from app.services.zjw.question_response import normalize_finish_reason


def _payload(reason):
    message = {"type": "message", "role": "assistant", "status": "incomplete", "phase": "final_answer",
               "content": [{"type": "output_text", "text": '{"stem_markdown":"When 17-year-old'}]}
    payload = {"status": "incomplete", "output": [message], "usage": {"input_tokens": 0, "output_tokens": 0}}
    if reason is not None:
        payload["incomplete_details"] = {"reason": reason}
    return payload


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize(("reason", "expected"), [
    ("content_filter", "content_filter"),
    ("max_output_tokens", "length"),
    (None, "incomplete"),
])
def test_responses_incomplete_reason_is_preserved(strict, reason, expected):
    normalized = _normalize_chat_payload(_payload(reason), "responses", "m", strict_schema=strict)
    assert normalize_finish_reason(normalized["choices"][0]["finish_reason"]) == expected
