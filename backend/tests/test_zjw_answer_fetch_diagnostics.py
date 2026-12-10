"""验证解析抓取失败记录题位与 HTTP 状态，保护登录凭据和原始响应。"""

import httpx
import pytest

from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.zjw.question_cookie import PAGE_HOST, ZjwCookieJar
from app.services.zjw.question_fetch import QuestionFetcher
from app.services.zjw.question_llm import _prepare_question
from tests.test_zjw_question_mvp import DETAIL, Resolver, png


@pytest.mark.parametrize(
    ("scenario", "request_kind", "status"),
    [
        ("expired", "json", 401),
        ("forbidden", "json", 403),
        ("rate_limit", "json", 429),
        ("no_grant", "json", 200),
        ("image_denied", "image", 403),
        ("local_denied", "session", None),
    ],
)
def test_answer_restriction_logs_question_and_real_status(scenario, request_kind, status, caplog):
    requests = []

    def handle(request):
        requests.append(request)
        if request.url.host == PAGE_HOST:
            assert request.url.path == "/zujuan-api/check_ques_parse"
            if scenario == "image_denied":
                return httpx.Response(200, json={"key": "private-signed-key"})
            return httpx.Response(status, json={"message": "private-body"})
        assert scenario == "image_denied"
        return httpx.Response(403, json={"message": "private-body"})

    fetcher = QuestionFetcher(transport=httpx.MockTransport(handle), resolver=Resolver())
    fetcher.answer_base = "https://imzujuan.xkw.com/answer"
    jar = None if scenario == "local_denied" else ZjwCookieJar({PAGE_HOST: "user_token=private-token; bankId=11"})
    question = {
        "question_key": "q0003", "question_no": "3", "source_order": 3, "content_html": "<p>题干</p>",
        "detail_url": DETAIL,
    }
    with pytest.raises(ImportStageError) as raised:
        _prepare_question(
            question, edition="annotated", jar=jar, fetcher=fetcher,
            renderer=lambda *_args, **_kwargs: png(), cancel_requested=lambda: False,
        )

    assert raised.value.code == "ZJW_SOURCE_RESTRICTED"
    assert raised.value.retryable is False
    assert len(requests) == (0 if scenario == "local_denied" else 2 if scenario == "image_denied" else 1)
    assert f"source_order=3 question_key=q0003 request_kind={request_kind} http_status={status}" in caplog.text
    assert all(secret not in caplog.text for secret in ("private-body", "private-token", "private-signed-key"))
