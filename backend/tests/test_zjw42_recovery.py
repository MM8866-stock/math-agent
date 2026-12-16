"""组卷网局部失败、已提交回执与复用边界的离线回归，不访问真实站点或模型。"""
import asyncio
import threading
import uuid
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock

import httpx
import pytest
from sqlalchemy.orm import Session

from app.services.imports.stages.prepare_pdf import ImportStageError, ImportStageSuperseded
from app.services.zjw import question_llm as pipeline
from app.services.zjw.question_fetch import ZjwQuestionFetchError
from app.services.zjw.question_ready import QuestionInputs
from tests.test_zjw_ready_pipeline import INPUTS, _png, _questions, SHARED


@pytest.mark.parametrize("error", [
    httpx.ReadTimeout("sensitive"), httpx.WriteTimeout("sensitive"), httpx.ReadError("sensitive"),
    TimeoutError(), ValueError("incomplete_sse_stream"),
])
async def test_uncertain_paid_request_stops_without_second_submit(monkeypatch, error):
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    recovered = SimpleNamespace(chat=AsyncMock(side_effect=[error, {"ok": True}]))
    assert await pipeline._chat_with_retry(recovered, cancelled=lambda: False) == {"ok": True}
    assert recovered.chat.await_count == 2

    gateway = SimpleNamespace(chat=AsyncMock(side_effect=error))
    with pytest.raises(ImportStageError) as caught:
        await pipeline._chat_with_retry(gateway, cancelled=lambda: False)
    assert gateway.chat.await_count == 3
    assert not caught.value.retryable and caught.value.code == "ZJW_VISION_RESULT_UNKNOWN"
    assert "sensitive" not in str(caught.value)


@pytest.mark.parametrize("error", [httpx.PoolTimeout("busy"), httpx.ConnectTimeout("busy")])
async def test_connect_or_pool_failure_can_retry_once(monkeypatch, error):
    gateway = SimpleNamespace(chat=AsyncMock(side_effect=[error, {"ok": True}]))
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    assert await pipeline._chat_with_retry(gateway, cancelled=lambda: False) == {"ok": True}
    assert gateway.chat.await_count == 2


@pytest.mark.parametrize("stale", [False, True])
def test_completed_sibling_on_image_failure_is_validated_once_without_requeue(monkeypatch, stale):
    questions = _questions(2)
    q1 = questions[0]
    png = _png(50)
    started, released = threading.Event(), threading.Event()
    calls, saved = [], []
    owner = threading.get_ident()
    job_id = uuid.uuid4()
    job = SimpleNamespace(id=job_id, stage_inputs=INPUTS, stage_states={}, stage_outputs={})

    class Window:
        polls = 0

        def poll(self, limit):
            self.polls += 1
            if self.polls == 1:
                return [QuestionInputs(q1, {("answer", q1["detail_url"]): png, ("image", SHARED): png})]
            assert started.wait(2)
            raise ZjwQuestionFetchError("fetch_failed", http_status=404, request_kind="image")

        def close(self):
            released.set()

    def recognize(*_):
        started.set()
        assert released.wait(3)
        return {"question_key": q1["question_key"]}

    def save(*args):
        assert threading.get_ident() == owner
        if stale:
            raise ImportStageSuperseded("EXTRACT_SUPERSEDED", "已换代", retryable=False)
        saved.append(args[3])

    monkeypatch.setattr(pipeline, "_ready_plan", lambda *_: ([], Window()))
    monkeypatch.setattr(pipeline, "_locked", lambda *_: job)
    monkeypatch.setattr(pipeline, "_cancel_requested", lambda *_: False)
    monkeypatch.setattr(pipeline, "get_model_http_gateway", lambda: object())
    monkeypatch.setattr(pipeline, "_build_vision_request", lambda db, key, src, **kw: src["bundle"])
    monkeypatch.setattr(pipeline, "_reserve_question_call", lambda *args: calls.append(args[3]))
    monkeypatch.setattr(pipeline, "_set_substage", lambda *_: None)
    monkeypatch.setattr(pipeline, "_validate_parsed_response", lambda bundle, raw, **kw: raw)
    monkeypatch.setattr(pipeline, "_save_question", save)
    monkeypatch.setattr(pipeline, "_call_vision_once", recognize)
    monkeypatch.delenv("ZJW_QUESTION_PAUSE_ENABLED", raising=False)
    db = cast(Session, SimpleNamespace(commit=lambda: None, rollback=lambda: None, scalars=lambda _: SimpleNamespace(all=lambda: [])))
    with pytest.raises(ImportStageError) as caught:
        pipeline._run_concurrent_pipeline(
            db, job_id, "first", questions, frozen_inputs=INPUTS, edition="annotated", jar=None, fetcher=None,
            active_renderer=lambda *args, **kw: png, use_pooled_batch_render=False, policy={}, sleeper=None,
            page_host_keys=set(), image_cache={}, concurrency=2,
        )
    assert caught.value.code == ("EXTRACT_SUPERSEDED" if stale else "ZJW_ASSET_UNAVAILABLE")
    assert saved == ([] if stale else ["q0001"])
    assert calls == ["q0001"]


@pytest.mark.parametrize("cancelled", [False, True])
def test_no_unexplained_running_or_overwritten_result(cancelled):
    retained = {"status": "succeeded", "bundle_hash": "h"}
    state = {"questions": {"q0001": retained, "q0002": {"status": "running", "model_calls": 1}}}
    assert pipeline._close_questions(state, cancelled=cancelled)
    assert state["questions"]["q0002"]["status"] == ("cancelled" if cancelled else "failed")
    assert state["questions"]["q0002"]["receipt_unconfirmed"]
    assert state["questions"]["q0001"] is retained


@pytest.mark.parametrize("status", [408, 500, 504])
async def test_unconfirmed_proxy_error_does_not_reissue(monkeypatch, status):
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    request = httpx.Request("POST", "https://invalid.example")
    err_resp = httpx.HTTPStatusError("private", request=request, response=httpx.Response(status, request=request))
    recovered = SimpleNamespace(chat=AsyncMock(side_effect=[err_resp, {"ok": True}]))
    assert await pipeline._chat_with_retry(recovered, cancelled=lambda: False) == {"ok": True}
    assert recovered.chat.await_count == 2

    gateway = SimpleNamespace(chat=AsyncMock(side_effect=err_resp))
    with pytest.raises(ImportStageError) as err:
        await pipeline._chat_with_retry(gateway, cancelled=lambda: False)
    assert err.value.code == "ZJW_VISION_RESULT_UNKNOWN" and not err.value.retryable
    assert gateway.chat.await_count == 3 and str(status) in err.value.safe_message


@pytest.mark.parametrize("status", [502, 503])
async def test_transient_gateway_unavailable_502_503_retries_and_recovers(monkeypatch, status):
    monkeypatch.setattr(pipeline, "_retry_delay_seconds", lambda *_a: 0.01)
    request = httpx.Request("POST", "https://invalid.example")
    err_resp = httpx.HTTPStatusError("gateway", request=request, response=httpx.Response(status, request=request))

    gateway_ok = SimpleNamespace(chat=AsyncMock(side_effect=[err_resp, {"ok": True}]))
    assert await pipeline._chat_with_retry(gateway_ok, cancelled=lambda: False) == {"ok": True}
    assert gateway_ok.chat.await_count == 2

    gateway_fail = SimpleNamespace(chat=AsyncMock(side_effect=[err_resp, err_resp]))
    with pytest.raises(ImportStageError) as err:
        await pipeline._chat_with_retry(gateway_fail, cancelled=lambda: False)
    assert err.value.code == "QUESTION_EXTRACT_FAILED" and err.value.retryable
    assert gateway_fail.chat.await_count == 2 and str(status) in err.value.safe_message


def test_late_dispatch_requires_explicit_retry_generation():
    from app.models import ImportJobStatus, ImportJobStage

    row = {"status": "failed", "retry_generation": 2, "receipt_unconfirmed": True, "model_calls": 1}
    events = []
    job_id = uuid.uuid4()
    job = SimpleNamespace(
        id=job_id, paper_id=10, status=ImportJobStatus.failed,
        stage_inputs={"pipeline_version": "zjw-question-llm-v1"},
        current_stage=ImportJobStage.extracting_questions, cancel_requested=False, retry_count=2,
        stage_states={"extracting_questions": {"questions": {"q0001": row}}},
    )
    db = SimpleNamespace(get=lambda *a, **kw: job, rollback=lambda: None, commit=lambda: None, add=events.append)
    assert pipeline._claim(db, 1) is None
    assert not events
    job.status = ImportJobStatus.queued
    assert pipeline._claim(db, 1) is None
    assert job.status == ImportJobStatus.failed and job.error_code == "ZJW_VISION_RESULT_UNKNOWN"
    assert len(events) == 1
    assert events[0].action == "import.zjw_extraction_failed"
    assert events[0].paper_id == 10
    assert events[0].evidence["error_code"] == "ZJW_VISION_RESULT_UNKNOWN"
    assert not events[0].evidence["retryable"]
    job.status = ImportJobStatus.queued
    job.retry_count = 3
    assert cast(dict[str, Any], pipeline._claim(db, 1))["job_id"] == 1
    assert job.status == ImportJobStatus.running
    assert len(events) == 1


def test_cache_missing_source_is_not_paid_again(monkeypatch):
    q = _questions(1)[0]
    bundle = {"question_key": q["question_key"], "parts": [{"part_id": "stem"}, {"part_id": "answer"}]}
    saved = {"bundle": bundle, "result": {"question_key": q["question_key"]}}
    job = SimpleNamespace(stage_outputs={"zjw_questions": {"questions": {q["question_key"]: saved}}}, stage_inputs=INPUTS)
    monkeypatch.setattr(pipeline, "_cached", lambda *_: saved["result"])
    def missing(*_):
        raise FileNotFoundError("do-not-expose")
    monkeypatch.setattr(pipeline, "read_zjw_part_bytes", missing)
    with pytest.raises(ImportStageError) as error:
        pipeline._check_saved_materials(None, job, [q])
    assert error.value.code == "QUESTION_BUNDLE_INVALID" and not error.value.retryable
    assert "do-not-expose" not in error.value.safe_message

@pytest.mark.parametrize("status,retry", [(404, None), (503, "120")])
async def test_html_never_repeats_missing_or_deferred_source(status, retry):
    from app.services.zjw.question_fetch import QuestionFetcher
    from tests.test_zjw_ready_pipeline import Resolver
    calls = []

    def handle(request):
        calls.append(request.url.host)
        return httpx.Response(status, headers={"retry-after": retry} if retry else {})

    fetch = QuestionFetcher(transport=httpx.MockTransport(handle), resolver=Resolver())
    with pytest.raises(ZjwQuestionFetchError) as stopped:
        await fetch._html("https://zujuan.xkw.com/11p1234567.html", None)
    assert stopped.value.http_status == status and len(calls) == 1


async def test_nonpooled_authorization_post_is_not_replayed():
    from app.services.zjw.question_fetch import _request_with_cookies
    from tests.test_zjw_ready_pipeline import Resolver
    calls = []

    def handle(request):
        calls.append(request.method)
        return httpx.Response(503)

    with pytest.raises(ZjwQuestionFetchError) as stopped:
        await _request_with_cookies(
            "https://zujuan.xkw.com/zujuan-api/check_ques_parse", method="POST", kind="json", cookie_header=None,
            transport=httpx.MockTransport(handle), resolver=Resolver(),
        )
    assert stopped.value.http_status == 503 and calls == ["POST"]


def test_cached_broken_shared_asset_reports_affected_questions_and_never_fetches():
    from contextlib import closing
    from app.services.zjw.question_ready import ReadySourceWindow
    from tests.test_zjw_ready_pipeline import HEADER, Traffic

    traffic = Traffic()
    fetch = traffic.fetcher()
    questions = _questions(2)
    fetch._remember_image(SHARED, b"non-image")
    for q in questions:
        fetch._remember_answer(q["detail_url"], _png(41))
    inputs = []
    with closing(ReadySourceWindow(fetch, HEADER, [(q, [SHARED]) for q in questions])) as ready:
        while ready.waiting:
            inputs.extend(ready.poll(2))
    with pytest.raises(ImportStageError) as caught:
        pipeline._prepare_question_material(questions[0], edition="annotated", jar=None, fetcher=inputs[0],
                                            cancel_requested=lambda: False)
    diagnostic = getattr(caught.value, "asset_diagnostic")
    assert diagnostic["cause_code"] == "invalid_image" and diagnostic["cache_hit"]
    assert diagnostic["source_orders"] == [1, 2] and not traffic.calls
    assert "http_status" not in diagnostic


def _setup_extract_harness(monkeypatch, *, num_questions: int, concurrency: int, chat_fn):
    from collections import Counter
    from app.models import ImportJobStage, ImportJobStatus, ImportJobType

    inputs = {
        "pipeline_version": "zjw-question-llm-v1",
        "extract_prompt_version": "zjw-question-vision-v6",
        "source_edition": "student",
        "source_url": "https://zujuan.xkw.com/11p1.html",
        "solution_locator": "none",
    }
    questions = _questions(num_questions)
    events = []
    calls = Counter()
    job_id = uuid.uuid4()
    job = SimpleNamespace(
        id=job_id,
        paper_id=10,
        batch_id=None,
        trace_id="trace-1",
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.queued,
        current_stage=ImportJobStage.extracting_questions,
        cancel_requested=False,
        retry_count=0,
        stage_inputs=inputs,
        stage_states={"extracting_questions": {}},
        stage_outputs={},
        error_code=None,
        error_detail=None,
        finished_at=None,
    )
    db = cast(
        Session,
        SimpleNamespace(
            get=lambda *a, **kw: job,
            commit=lambda: None,
            rollback=lambda: None,
            flush=lambda: None,
            add=events.append,
            scalars=lambda *a, **kw: SimpleNamespace(all=lambda: []),
        ),
    )

    class Gateway:
        async def chat(self, **kwargs):
            key = kwargs["question_key"]
            calls[key] += 1
            return await chat_fn(key, calls[key])

    prepared_map = {
        q["question_key"]: {
            "bundle": {"question_key": q["question_key"], "bundle_hash": f"bh-{q['question_key']}", "parts": [], "figure_assets": []},
            "content_hash": q["content_hash"],
            "images": [],
            "assets": [],
        }
        for q in questions
    }
    monkeypatch.setenv("ZJW_QUESTION_EXTRACT_CONCURRENCY", str(concurrency))
    monkeypatch.delenv("ZJW_QUESTION_PAUSE_ENABLED", raising=False)
    monkeypatch.setattr(pipeline, "require_zjw_solution_locator", lambda *_: False)
    monkeypatch.setattr(pipeline, "_load_cached_paper_html", lambda *_: "<html></html>")
    monkeypatch.setattr(pipeline, "_questions", lambda *_: questions)
    monkeypatch.setattr(pipeline, "_sync_paper_title_from_html", lambda *_: None)
    monkeypatch.setattr(pipeline, "_check_saved_materials", lambda *_: None)
    monkeypatch.setattr(pipeline, "_prepare_question", lambda q, **kw: prepared_map[q["question_key"]])
    monkeypatch.setattr(pipeline, "_prepare_question_material", lambda q, **kw: {"document": "<p>x</p>", **prepared_map[q["question_key"]]})
    monkeypatch.setattr(pipeline, "_finalize_prepared", lambda q, mat, _img: prepared_map[q["question_key"]])
    monkeypatch.setattr(pipeline, "_build_vision_request", lambda _db, _jid, src, **kw: {"question_key": src["bundle"]["question_key"]})
    monkeypatch.setattr(pipeline, "parse_question_response", lambda raw: raw)
    monkeypatch.setattr(pipeline, "_validate_parsed_response", lambda _bundle, raw, **kw: raw)
    monkeypatch.setattr(pipeline, "get_model_http_gateway", lambda: Gateway())
    monkeypatch.setattr(pipeline, "_should_pause_between_questions", lambda *_: False)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    return db, job, calls, events


def _make_error(kind: str):
    req = httpx.Request("POST", "https://invalid.example/v1/chat")
    if kind == "429":
        return httpx.HTTPStatusError("rate", request=req, response=httpx.Response(429, headers={"retry-after": "5"}, request=req))
    if kind == "400":
        return httpx.HTTPStatusError("bad_req", request=req, response=httpx.Response(400, request=req))
    if kind == "ConnectTimeout":
        return httpx.ConnectTimeout("connect-timeout", request=req)
    if kind == "PoolTimeout":
        return httpx.PoolTimeout("pool-timeout", request=req)
    if kind == "ReadTimeout":
        return httpx.ReadTimeout("read-timeout", request=req)
    if kind == "502":
        return httpx.HTTPStatusError("bad_gw", request=req, response=httpx.Response(502, request=req))
    if kind == "503":
        return httpx.HTTPStatusError("svc_unavail", request=req, response=httpx.Response(503, request=req))
    if kind == "504":
        return httpx.HTTPStatusError("gw_timeout", request=req, response=httpx.Response(504, request=req))
    raise AssertionError(kind)


_SETTLEMENT_CASES = [
    ("429", "rejected", True, False, 2, "QUESTION_EXTRACT_FAILED"),
    ("ConnectTimeout", "not_sent", True, False, 2, "QUESTION_EXTRACT_FAILED"),
    ("PoolTimeout", "not_sent", True, False, 2, "QUESTION_EXTRACT_FAILED"),
    ("ReadTimeout", "interrupted", False, True, 3, "ZJW_VISION_RESULT_UNKNOWN"),
    ("502", "rejected", True, False, 2, "QUESTION_EXTRACT_FAILED"),
    ("503", "rejected", True, False, 2, "QUESTION_EXTRACT_FAILED"),
    ("504", "interrupted", False, True, 3, "ZJW_VISION_RESULT_UNKNOWN"),
]


@pytest.mark.parametrize("kind,substage,retryable,unconfirmed,expected_calls,expected_code", _SETTLEMENT_CASES)
def test_serial_extract_settlement_and_no_reissue_progress(
    monkeypatch, kind, substage, retryable, unconfirmed, expected_calls, expected_code,
):
    from app.models import ImportJobStatus

    async def chat_fn(_key, _attempt):
        raise _make_error(kind)

    db, job, calls, events = _setup_extract_harness(monkeypatch, num_questions=1, concurrency=1, chat_fn=chat_fn)
    pipeline.run_zjw_question_extract(db, cast(uuid.UUID, job.id), fetcher=object(), renderer=lambda *_a, **_kw: _png(16), sleeper=lambda *_: None)

    progress = job.stage_states["extracting_questions"]["questions"]["q0001"]
    assert calls["q0001"] == expected_calls
    assert job.status == ImportJobStatus.failed
    assert job.error_code == expected_code
    assert job.error_detail["retryable"] is retryable
    assert progress["status"] == "failed"
    assert progress["substage"] == substage
    assert bool(progress.get("receipt_unconfirmed")) is unconfirmed
    assert progress["model_calls"] == expected_calls
    assert len(events) == 1 and events[0].action == "import.zjw_extraction_failed"


@pytest.mark.parametrize("kind,substage,retryable,unconfirmed,expected_calls,expected_code", _SETTLEMENT_CASES)
def test_concurrent_extract_settlement_and_no_reissue_progress(
    monkeypatch, kind, substage, retryable, unconfirmed, expected_calls, expected_code,
):
    from app.models import ImportJobStatus

    monkeypatch.setattr(pipeline, "_retry_delay_seconds", lambda *_a: 0.01)

    async def chat_fn(key, _attempt):
        if key == "q0001":
            return {"question_key": "q0001", "figure_refs": [], "problems": []}
        raise _make_error(kind)

    db, job, calls, events = _setup_extract_harness(monkeypatch, num_questions=2, concurrency=2, chat_fn=chat_fn)
    pipeline.run_zjw_question_extract(db, cast(uuid.UUID, job.id), fetcher=object(), renderer=lambda *_a, **_kw: _png(16), sleeper=lambda *_: None)

    q_map = job.stage_states["extracting_questions"]["questions"]
    assert q_map["q0001"]["status"] == "succeeded" and calls["q0001"] == 1
    assert calls["q0002"] == expected_calls
    assert job.status == ImportJobStatus.failed
    assert job.error_code == expected_code
    assert job.error_detail["retryable"] is retryable
    assert q_map["q0002"]["status"] == "failed"
    assert q_map["q0002"]["substage"] == substage
    assert bool(q_map["q0002"].get("receipt_unconfirmed")) is unconfirmed
    assert q_map["q0002"]["model_calls"] == expected_calls
    assert len(events) == 1 and events[0].action == "import.zjw_extraction_failed"


@pytest.mark.parametrize("backoff_kind", ["429", "502", "ConnectTimeout", "PoolTimeout"])
@pytest.mark.parametrize("other_kind", ["400", "ReadTimeout"])
def test_concurrent_other_question_failure_during_backoff_does_not_reissue_and_preserves_progress(
    monkeypatch, backoff_kind, other_kind,
):
    from app.models import ImportJobStatus

    q1_settled = threading.Event()
    orig_settle = pipeline._settle_question_call

    def spy_settle(db_arg, job_id, token, key, *args, **kwargs):
        orig_settle(db_arg, job_id, token, key, *args, **kwargs)
        if key == "q0001":
            q1_settled.set()

    async def chat_fn(key, _attempt):
        if key == "q0001":
            raise _make_error(backoff_kind)
        assert q1_settled.wait(timeout=3)
        raise _make_error(other_kind)

    db, job, calls, events = _setup_extract_harness(monkeypatch, num_questions=2, concurrency=2, chat_fn=chat_fn)
    monkeypatch.setattr(
        pipeline,
        "_retry_delay_seconds",
        lambda exc, _attempt: 0.001 if isinstance(exc, httpx.ReadTimeout) else 10.0,
    )
    monkeypatch.setattr(pipeline, "_settle_question_call", spy_settle)
    pipeline.run_zjw_question_extract(db, cast(uuid.UUID, job.id), fetcher=object(), renderer=lambda *_a, **_kw: _png(16), sleeper=lambda *_: None)

    q_map = job.stage_states["extracting_questions"]["questions"]
    expected_q2_calls = 3 if other_kind == "ReadTimeout" else 1
    assert calls["q0001"] == 1 and calls["q0002"] == expected_q2_calls
    assert q_map["q0001"]["status"] == "failed"
    assert q_map["q0001"]["substage"] == ("rejected" if backoff_kind in {"429", "502"} else "not_sent")
    assert q_map["q0001"].get("receipt_unconfirmed") is False
    assert q_map["q0001"]["model_calls"] == 1
    assert q_map["q0002"]["status"] == "failed"
    assert q_map["q0002"]["substage"] == ("interrupted" if other_kind == "ReadTimeout" else "rejected")
    assert bool(q_map["q0002"].get("receipt_unconfirmed")) is (other_kind == "ReadTimeout")
    assert q_map["q0002"]["model_calls"] == expected_q2_calls
    assert job.status == ImportJobStatus.failed
    assert job.error_code == ("ZJW_VISION_RESULT_UNKNOWN" if other_kind == "ReadTimeout" else "QUESTION_EXTRACT_FAILED")
    assert job.error_detail["retryable"] is False
    assert len(events) == 1 and events[0].action == "import.zjw_extraction_failed"
