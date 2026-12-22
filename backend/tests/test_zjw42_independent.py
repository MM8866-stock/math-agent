"""就绪窗口的离线错误契约：只用内存传输、固定解析和虚构的题目。"""

import asyncio
from contextlib import closing
import hashlib
import json
import socket

import fitz
import httpx
import pytest

from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.zjw import question_fetch, question_llm, question_ready, restrictions, source_gate
from app.services.zjw.question_cookie import ANSWER_IMAGE_HOST, PAGE_HOST, ZjwCookieJar
from app.services.zjw.question_fetch import QuestionFetcher, ZjwQuestionFetchError

_HEADER = "user_token=fixture-token; bankId=11"
_FIGURE = "https://img.xkw.com/figure.png?ref=fixture-query"
_FORMULA = "https://staticzujuan.xkw.com/quesimg/Upload/formula/sample.png"


class _Resolver:
    async def resolve(self, _host, _port):
        return ["93.184.216.34"]


def _fetcher(handler):
    fetcher = QuestionFetcher(
        transport=httpx.MockTransport(handler), resolver=_Resolver(), enable_disk_cache=False,
    )
    fetcher.answer_base = f"https://{ANSWER_IMAGE_HOST}/answer"
    return fetcher


def _question(order):
    # 题面编号刻意与来源顺序不同，防止用来源顺序冒充题号。
    return {
        "source_order": order, "question_key": f"q{order:04}", "question_no": str(order + 20),
        "detail_url": f"https://{PAGE_HOST}/11q{order}.html",
    }


def _failure(fetcher, tasks, caplog):
    with closing(question_ready.ReadySourceWindow(fetcher, _HEADER, tasks)) as window:
        with pytest.raises(ZjwQuestionFetchError) as caught:
            for _ in range(16):
                window.poll(1)
    error = question_llm._ready_failure(caught.value)
    assert error.asset_diagnostic == caught.value.asset_diagnostic
    exposed = f"{error.safe_message} {error.asset_diagnostic} {caplog.text}"
    assert "fixture-" not in exposed and "https://" not in exposed
    return error


def test_shared_stem_failure_identifies_only_dependents_including_later_questions(caplog):
    calls = []

    def handle(request):
        calls.append(request.url.host)
        return httpx.Response(410, text="fixture-body")

    fetcher = _fetcher(handle)
    tasks = [(_question(i), [_FIGURE] if i in (1, 7) else []) for i in range(1, 8)]
    for question, _ in tasks:
        fetcher._remember_answer(question["detail_url"], b"cached")
    error = _failure(fetcher, tasks, caplog)
    assert calls == ["img.xkw.com"]
    assert error.code == "ZJW_ASSET_UNAVAILABLE" and not error.retryable
    assert "21、27" in error.safe_message and "HTTP 410" in error.safe_message
    detail = error.asset_diagnostic
    assert detail["source_orders"] == [1, 7]
    assert detail["question_keys"] == ["q0001", "q0007"]
    assert detail["question_numbers"] == ["21", "27"]
    assert detail["resource_type"] == "stem_image" and detail["request_kind"] == "image"
    assert detail["hostname"] == "img.xkw.com" and detail["http_status"] == 410
    assert detail["cause_code"] == "http_error" and detail["cache_hit"] is False
    assert detail["attempt_number"] == 1 and detail["elapsed_ms"] >= 0


@pytest.mark.parametrize(
    "where,status,media,cause",
    [
        ("answer_authorization", 401, "application/json", "source_restricted"),
        ("answer_authorization", 429, "text/plain", "source_restricted"),
        ("answer_authorization", 503, "text/plain", "http_error"),
        ("answer_image", 404, "text/html", "http_error"),
        ("answer_image", 403, "text/html", "source_restricted"),
        ("answer_image", 200, "text/html", "unexpected_content"),
        ("answer_image", 302, "text/html", "unsafe_redirect"),
        ("answer_image", 503, "text/plain", "http_error"),
    ],
)
def test_answer_request_keeps_real_stage_and_status(monkeypatch, caplog, where, status, media, cause):
    monkeypatch.setattr(question_fetch, "_RETRY_DELAYS", (0, 0))
    authorization = where == "answer_authorization"
    calls = []

    def handle(request):
        calls.append(request.url.host)
        if request.url.host == PAGE_HOST and not authorization:
            return httpx.Response(200, json={"key": "fixture-key"})
        return httpx.Response(status, content=b"fixture-body", headers={"content-type": media})

    error = _failure(_fetcher(handle), [(_question(2), [])], caplog)
    detail = error.asset_diagnostic
    assert detail["resource_type"] == where
    assert detail["request_kind"] == ("json" if authorization else "image")
    assert detail["hostname"] == (PAGE_HOST if authorization else ANSWER_IMAGE_HOST)
    assert detail["http_status"] == status and detail["cause_code"] == cause
    assert detail["content_type"] == media
    assert detail["question_numbers"] == ["22"] and detail["source_orders"] == [2]
    assert "22" in error.safe_message and f"HTTP {status}" in error.safe_message
    restricted = cause == "source_restricted"
    assert error.code == ("ZJW_SOURCE_RESTRICTED" if restricted else "ZJW_ASSET_UNAVAILABLE")
    assert error.retryable is (status == 503)
    if authorization:
        assert calls == [PAGE_HOST]
    else:
        attempts = 3 if status == 503 else 1
        assert calls == [PAGE_HOST] + [ANSWER_IMAGE_HOST] * attempts
        assert detail["attempt_number"] == attempts
    if status == 200:
        assert detail["response_bytes"] == len(b"fixture-body")


@pytest.mark.parametrize("cause", ["read_timeout", "dns", "response_too_large"])
def test_formula_failure_does_not_invent_missing_status(monkeypatch, caplog, cause):
    monkeypatch.setattr(question_fetch, "_RETRY_DELAYS", ())
    monkeypatch.setattr(question_fetch, "MAX_ASSET_BYTES", 4)

    def handle(_request):
        if cause == "read_timeout":
            raise httpx.ReadTimeout("fixture-timeout")
        assert cause == "response_too_large"
        return httpx.Response(200, content=b"fixture-body", headers={"content-type": "image/png"})

    async def no_dns(_host, _port):
        raise socket.gaierror("fixture-dns")

    fetcher = _fetcher(handle)
    if cause == "dns":
        monkeypatch.setattr(fetcher.resolver, "resolve", no_dns)
    question = _question(4)
    fetcher._remember_answer(question["detail_url"], b"cached")
    error = _failure(fetcher, [(question, [_FORMULA])], caplog)
    detail = error.asset_diagnostic
    assert detail["resource_type"] == "stem_formula" and detail["cause_code"] == cause
    assert detail["hostname"] == "staticzujuan.xkw.com" and detail["question_keys"] == ["q0004"]
    if cause == "response_too_large":
        assert detail["http_status"] == 200 and detail["response_bytes"] > 4
        assert not error.retryable
    else:
        assert "http_status" not in detail and "HTTP" not in error.safe_message
        assert error.retryable


def test_ready_reuses_valid_image_and_answer_in_next_window():
    with fitz.open() as doc:
        png = doc.new_page(width=16, height=16).get_pixmap().tobytes("png")
    calls = []

    def handle(request):
        calls.append(request.url.host)
        if request.url.host == PAGE_HOST:
            return httpx.Response(200, json={"key": "fixture-key"})
        return httpx.Response(200, content=png, headers={"content-type": "image/png"})

    fetcher = _fetcher(handle)
    question = _question(3)
    for _ in range(2):
        with closing(question_ready.ReadySourceWindow(fetcher, _HEADER, [(question, [_FORMULA])])) as window:
            result = []
            for _ in range(16):
                result.extend(window.poll(1))
                if result:
                    break
            assert len(result) == 1
            assert result[0].fetch_image(_FORMULA, None) == png
            assert result[0].fetch_answer(question["detail_url"], "", None) == png
    assert sorted(calls) == sorted([PAGE_HOST, ANSWER_IMAGE_HOST, "staticzujuan.xkw.com"])


def test_closed_budget_uses_source_order_not_untrusted_question_labels(monkeypatch, caplog):
    monkeypatch.setattr(question_ready, "_MAX_BYTES", 0)
    question = dict(_question(6), question_no="fixture-label", question_key="fixture-key")
    fetcher = _fetcher(lambda _: pytest.fail("no request allowed when window is full"))
    error = _failure(fetcher, [(question, [])], caplog)
    detail = error.asset_diagnostic
    assert detail["resource_type"] == "window" and detail["cause_code"] == "window_budget"
    assert "question_keys" not in detail and "question_numbers" not in detail
    assert "http_status" not in detail and not error.retryable
    assert detail["source_orders"] == [6] and "来源第6题" in error.safe_message


def test_invalid_local_answer_has_no_invented_http_result():
    question = dict(_question(5), content_html="<p>测试</p>")
    inputs = question_ready.QuestionInputs(question, {("answer", question["detail_url"]): b""})
    with pytest.raises(ImportStageError) as caught:
        question_llm._prepare_question_material(
            question, edition="annotated", jar=None, fetcher=inputs, cancel_requested=lambda: False,
        )
    detail = caught.value.asset_diagnostic
    assert detail["resource_type"] == "answer_image" and detail["cause_code"] == "invalid_image"
    assert detail["question_keys"] == ["q0005"] and "http_status" not in detail
    assert not caught.value.retryable


def test_authorization_timeout_is_not_an_image_timeout(caplog):
    calls = []

    def handle(request):
        calls.append(request.url.host)
        raise httpx.ReadTimeout("fixture-timeout")

    error = _failure(_fetcher(handle), [(_question(3), [])], caplog)
    detail = error.asset_diagnostic
    assert calls == [PAGE_HOST]
    assert detail["resource_type"] == "answer_authorization" and detail["request_kind"] == "json"
    assert detail["cause_code"] == "read_timeout" and "http_status" not in detail


def test_answer_endpoint_unexpected_media_retains_known_response(caplog):
    def handle(request):
        assert request.url.path == "/zujuan-api/base"
        return httpx.Response(200, content=b"fixture-body", headers={"content-type": "application/json"})

    fetcher = _fetcher(handle)
    fetcher.answer_base = None
    error = _failure(fetcher, [(_question(5), [])], caplog)
    detail = error.asset_diagnostic
    assert detail["resource_type"] == "answer_endpoint" and detail["hostname"] == PAGE_HOST
    assert detail["cause_code"] == "unexpected_content"
    assert detail["http_status"] == 200 and detail["content_type"] == "application/json"
    assert detail["response_bytes"] == len(b"fixture-body")


def test_http200_rate_limit_answer_image_stops_without_retry(monkeypatch, caplog):
    with fitz.open() as doc:
        rate_limit_png = doc.new_page(width=24, height=24).get_pixmap().tobytes("png")
    monkeypatch.setattr(
        restrictions,
        "KNOWN_RATE_LIMIT_ANSWER_IMAGE_SHA256",
        frozenset({hashlib.sha256(rate_limit_png).hexdigest()}),
    )
    monkeypatch.setattr(question_fetch, "_RETRY_DELAYS", (0, 0))
    calls = []

    def handle(request):
        calls.append(request.url.host)
        if request.url.host == PAGE_HOST:
            return httpx.Response(200, json={"key": "fixture-key"})
        return httpx.Response(200, content=rate_limit_png, headers={"content-type": "image/png"})

    error = _failure(_fetcher(handle), [(_question(2), [])], caplog)
    assert calls == [PAGE_HOST, ANSWER_IMAGE_HOST]
    assert error.code == "ZJW_RATE_LIMITED" and not error.retryable
    assert "22" in error.safe_message and "触发频率限制" in error.safe_message and "HTTP 200" in error.safe_message
    detail = error.asset_diagnostic
    assert detail["resource_type"] == "answer_image" and detail["request_kind"] == "image"
    assert detail["hostname"] == ANSWER_IMAGE_HOST and detail["http_status"] == 200
    assert detail["cause_code"] == "rate_limited" and detail["error_code"] == "rate_limited"
    assert detail["content_type"] == "image/png" and detail["response_bytes"] == len(rate_limit_png)
    assert detail["attempt_number"] == 1 and detail["question_numbers"] == ["22"] and detail["source_orders"] == [2]


def test_shared_dependency_reports_source_question_numbers_and_fallback_orders(caplog):
    def handle(_request):
        return httpx.Response(410, text="fixture-body")

    fetcher = _fetcher(handle)
    many_tasks = [(_question(i), [_FIGURE]) for i in range(1, 7)]
    for question, _ in many_tasks:
        fetcher._remember_answer(question["detail_url"], b"cached")
    many_error = _failure(fetcher, many_tasks, caplog)
    assert many_error.asset_diagnostic["source_orders"] == [1, 2, 3, 4, 5, 6]
    assert many_error.asset_diagnostic["question_numbers"] == ["21", "22", "23", "24", "25", "26"]
    assert "第21、22、23、24、25等题" in many_error.safe_message

    fetcher2 = _fetcher(handle)
    mixed_q1 = _question(1)
    mixed_q3 = dict(_question(3), question_no="fixture-non-numeric")
    for question in (mixed_q1, mixed_q3):
        fetcher2._remember_answer(question["detail_url"], b"cached")
    mixed_error = _failure(fetcher2, [(mixed_q1, [_FIGURE]), (mixed_q3, [_FIGURE])], caplog)
    assert "question_numbers" not in mixed_error.asset_diagnostic
    assert mixed_error.asset_diagnostic["source_orders"] == [1, 3]
    assert "来源第1、3题" in mixed_error.safe_message


def test_first_restriction_propagates_without_retrying_or_starting_later_questions(monkeypatch, caplog):
    with fitz.open() as doc:
        rate_limit_png = doc.new_page(width=20, height=20).get_pixmap().tobytes("png")
    monkeypatch.setattr(
        restrictions,
        "KNOWN_RATE_LIMIT_ANSWER_IMAGE_SHA256",
        frozenset({hashlib.sha256(rate_limit_png).hexdigest()}),
    )
    monkeypatch.setattr(question_fetch, "_RETRY_DELAYS", (0, 0))
    answer_calls = []
    q1_started = asyncio.Event()
    q1_cancelled = asyncio.Event()
    q1_gate = asyncio.Event()

    async def handle(request):
        if request.url.host == PAGE_HOST:
            return httpx.Response(200, json={"key": "fixture-key"})
        question_id = request.url.path.split("/")[2]
        answer_calls.append(question_id)
        if question_id == "1":
            q1_started.set()
            try:
                await q1_gate.wait()
            except asyncio.CancelledError:
                q1_cancelled.set()
                raise
            return httpx.Response(403, content=b"fixture-body", headers={"content-type": "text/html"})
        if question_id == "2":
            await q1_started.wait()
            return httpx.Response(200, content=rate_limit_png, headers={"content-type": "image/png"})
        pytest.fail(f"later question {question_id} must not start after first restriction")

    tasks = [(_question(1), []), (_question(2), []), (_question(3), [])]
    with closing(question_ready.ReadySourceWindow(_fetcher(handle), _HEADER, tasks)) as window:
        with pytest.raises(ZjwQuestionFetchError) as caught:
            for _ in range(16):
                window.poll(1)
        assert window.restricted.is_set()
        assert window.first_restriction is not None
        assert window.first_restriction.asset_diagnostic["source_orders"] == [2]
        assert caught.value is window.first_restriction
    assert q1_cancelled.is_set()
    assert answer_calls == ["1", "2"]
    error = question_llm._ready_failure(caught.value)
    assert error.code == "ZJW_RATE_LIMITED" and not error.retryable
    assert error.asset_diagnostic["question_numbers"] == ["22"]
    assert error.asset_diagnostic["cause_code"] == "rate_limited" and error.asset_diagnostic["http_status"] == 200
    assert "22" in error.safe_message and "fixture-" not in f"{error.safe_message} {caplog.text}"


class _EmptyScalars:
    def all(self):
        return []


class _DisabledBackfillSession:
    def __init__(self):
        self.cfg = None
        self.committed = False

    def scalar(self, _stmt):
        return self.cfg

    def scalars(self, _stmt):
        return _EmptyScalars()

    def begin_nested(self):
        return closing(type("_Tx", (), {"close": lambda _self: None})())

    def add(self, obj):
        self.cfg = obj

    def flush(self):
        pass

    def commit(self):
        self.committed = True


def test_run_backfill_tick_disabled_by_default_skips_without_network_or_error(monkeypatch):
    from app.services.zjw import solution_backfill

    calls = []

    def handle(request):
        calls.append(str(request.url))
        raise AssertionError("disabled backfill must not issue HTTP requests")

    def forbid_http(*_args, **_kwargs):
        raise AssertionError("disabled backfill must not open external HTTP calls")

    monkeypatch.setattr(httpx.Client, "request", forbid_http)
    monkeypatch.setattr(httpx.AsyncClient, "request", forbid_http)

    db = _DisabledBackfillSession()
    result = solution_backfill.run_backfill_tick(db, fetcher=_fetcher(handle))

    assert result == {"executed": False, "status": "skipped", "reason": "disabled"}
    assert db.committed is True
    assert db.cfg is not None and db.cfg.enabled is False
    assert calls == []


@pytest.fixture(autouse=True)
def _isolate_zjw_source_gate(monkeypatch, tmp_path):
    """确保 --noconftest 运行时同样隔离 zjw source_gate，不污染工作树存储目录。"""
    monkeypatch.setattr(source_gate, "_root", lambda: tmp_path / "zjw_source_gate")


def _sample_png() -> bytes:
    with fitz.open() as doc:
        return doc.new_page(width=40, height=40).get_pixmap().tobytes("png")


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

    fetcher = QuestionFetcher(transport=httpx.MockTransport(handle), resolver=_Resolver())
    fetcher.answer_base = f"https://{ANSWER_IMAGE_HOST}/answer"
    jar = None if scenario == "local_denied" else ZjwCookieJar({PAGE_HOST: "user_token=private-token; bankId=11"})
    question = {
        "question_key": "q0003", "question_no": "3", "source_order": 3, "content_html": "<p>题干</p>",
        "detail_url": f"https://{PAGE_HOST}/11q456.html",
    }
    with pytest.raises(ImportStageError) as raised:
        question_llm._prepare_question(
            question, edition="annotated", jar=jar, fetcher=fetcher,
            renderer=lambda *_args, **_kwargs: _sample_png(), cancel_requested=lambda: False,
        )

    assert raised.value.code == "ZJW_SOURCE_RESTRICTED"
    assert raised.value.retryable is False
    assert len(requests) == (0 if scenario == "local_denied" else 2 if scenario == "image_denied" else 1)
    diagnostic = getattr(raised.value, "asset_diagnostic")
    assert diagnostic["source_orders"] == [3]
    assert diagnostic["question_keys"] == ["q0003"]
    assert diagnostic["request_kind"] == request_kind
    if status is None:
        assert "http_status" not in diagnostic
    else:
        assert diagnostic["http_status"] == status
        assert f"HTTP {status}" in raised.value.safe_message
    serialized = json.dumps(diagnostic, ensure_ascii=False)
    for secret in ("private-body", "private-token", "private-signed-key"):
        assert secret not in serialized
        assert secret not in raised.value.safe_message
        assert secret not in caplog.text
