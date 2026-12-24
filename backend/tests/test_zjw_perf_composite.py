"""离线回归：四开关通过真实提取入口组合，模型、来源及定位服务由本地替身隔离。"""
import hashlib
import json
from threading import Event, Lock
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.models import ImportJobStage, ImportJobStatus, QuestionCandidate
from app.pipeline.mineru_client import MinerUClient
from app.services.imports.ai_review_config import ZJW_PERFORMANCE_POLICIES
from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA
from app.services.questions.source_review import content_hash_of
from app.services.zjw import question_llm as pipeline
from app.services.zjw.solution_figure_detection import SOLUTION_FIGURE_FIELD
from tests.test_review_audit_and_baseline import _make_job
from tests.test_zjw_question_resilience import _fake_vision_model, _question_key_from_chat_kwargs, response
from tests.test_zjw_solution_batches import _record, _setup, db as db
from tests.test_zjw_solution_figure_detection import _response
from tests.test_zjw_solution_figures import _png
from tests.test_zjw_solution_mineru import _rgb_png


def _freeze(db, job, **overrides):
    auto = _make_job().stage_inputs
    auto["ai_review"]["response_schema"] = TRANSCRIPTION_V7_SCHEMA
    job.stage_inputs = {
        **auto, **job.stage_inputs, "review_mode": "automatic", **overrides,
    }
    db.commit()


@pytest.mark.parametrize("key", tuple(ZJW_PERFORMANCE_POLICIES))
def test_future_marker_does_not_reach_source_or_provider(db, monkeypatch, key):
    job, calls, run = _setup(db, monkeypatch, count=2)
    _freeze(db, job, **{key: "unknown-policy"})
    monkeypatch.setattr(pipeline, "_cookie_for", lambda *_: pytest.fail("unexpected source access"))
    run(concurrent=True)
    assert job.status is ImportJobStatus.failed
    assert job.error_code == "ZJW_MINERU_CONFIG_INVALID"
    assert job.error_detail["retryable"] is False
    assert not any(calls.values())
    assert not (job.stage_states["extracting_questions"].get("model_calls") or 0)


@pytest.mark.parametrize(
    ("ready", "overlap", "notes", "lose_receipt"),
    [
        pytest.param(False, False, False, False, id="legacy-v6"),
        pytest.param(False, False, True, False, id="notes-audit-only"),
        pytest.param(True, False, False, False, id="ready-only"),
        pytest.param(False, True, False, False, id="overlap-only"),
        pytest.param(True, True, True, False, id="four-opts"),
        pytest.param(True, True, True, True, id="unknown-submit"),
    ],
)
def test_performance_through_real_extract_entry(db, monkeypatch, ready, overlap, notes, lose_receipt):
    job, calls, _ = _setup(db, monkeypatch, count=4)
    keys = [
        name for name, enabled in (
            ("zjw_ready_policy", ready), ("zjw_locator_overlap_policy", overlap),
            ("zjw_notes_policy", notes), ("zjw_review_policy", notes),
        ) if enabled
    ]
    _freeze(db, job, **{k: ZJW_PERFORMANCE_POLICIES[k][0] for k in keys})
    monkeypatch.setenv("ZJW_EXTRACT_MAX_CONCURRENCY", "2")
    monkeypatch.delenv("ZJW_QUESTION_PAUSE_ENABLED", raising=False)
    monkeypatch.setattr(pipeline, "load_frozen_model", lambda *_args, **_kwargs: _fake_vision_model())
    first, second, submitted = Event(), Event(), Event()
    lock = Lock()
    chats = []
    returned = []
    answer_order = []
    images = {i: _rgb_png(i) for i in range(1, 5)}
    stem = _png()
    submit = MinerUClient.submit_file
    counts_at_submit = []

    async def observed_submit(self, path, **kw):
        with lock:
            counts_at_submit.append(len(returned))
        submitted.set()
        result = await submit(self, path, **kw)
        if lose_receipt:
            raise TimeoutError("private transient")
        return result

    monkeypatch.setattr(MinerUClient, "submit_file", observed_submit)

    class Source:
        def fetch_html(self, *_):
            return '<html><div class="zjw-question">1. 测试题</div></html>'

        def prefetch_answers(self, urls, *_args, **_kwargs):
            if ready:
                assert len(urls) < 4, "early-ready path must not require a full source barrier"

        def fetch_answer(self, url, *_):
            n = int(url.split("11q")[1].split(".")[0])
            if ready and n == 2:
                assert first.wait(5), "first vision dispatch must precede Q2 source completion"
            answer_order.append(n)
            return images[n]

    async def chat(**kwargs):
        key = _question_key_from_chat_kwargs(kwargs)
        n = int(key[1:])
        with lock:
            chats.append(n)
            ordinal = len(chats)
        if ordinal == 1:
            first.set()
            assert second.wait(8), "the first wave must permit out-of-order completion"
        if ordinal >= 3 and overlap:
            assert submitted.wait(10), "MinerU submit must precede the last model result"
        raw = {**_response(), "question_key": key, "question_no": str(n),
               "stem_markdown": f"独立题干 {n}", "answer": str(n), "solution": f"解析 {n}"}
        raw["source_refs"].update(options=[], formulas=[])
        if notes:
            raw.update(notes_text=f"原卷备注 {n}" if n % 2 else "", notes_source_refs=["answer"] if n % 2 else [])
        with lock:
            returned.append(n)
        if ordinal == 2:
            second.set()
        return response(json.dumps(raw, ensure_ascii=False))

    monkeypatch.setattr(pipeline, "get_model_http_gateway", lambda: SimpleNamespace(chat=chat))

    def run():
        pipeline.run_zjw_question_extract(
            db, job.id, fetcher=Source(), renderer=lambda *_a, **_kw: stem, sleeper=lambda _: None,
        )
        db.refresh(job)

    run()
    assert sorted(chats) == [1, 2, 3, 4], (job.error_code, job.error_detail, chats)
    assert calls["submit"] == [4], (job.error_code, job.error_detail, counts_at_submit)
    assert (counts_at_submit[0] < 4) == overlap
    if lose_receipt:
        for _ in range(2):
            assert job.error_code == "ZJW_MINERU_SUBMIT_UNKNOWN", job.error_detail
            assert job.error_detail["retryable"] is False
            assert _record(job)["status"] == "reserved"
            assert db.scalar(select(QuestionCandidate.id)) is None
            run()
        assert job.error_code == "ZJW_MINERU_SUBMIT_UNKNOWN"
        assert calls["submit"] == [4] and not calls["poll"] and len(chats) == 4
        assert "private transient" not in json.dumps(job.error_detail)
        return
    assert job.current_stage is ImportJobStage.embedding, job.error_detail
    assert calls["poll"] == ["offline-mineru-fixture"]
    assert _record(job)["status"] == "succeeded"
    assert job.stage_states["extracting_questions"]["model_calls"] == 4
    rows = db.scalars(select(QuestionCandidate).order_by(QuestionCandidate.source_order)).all()
    assert [row.source_order for row in rows] == [1, 2, 3, 4]
    store = job.stage_outputs["zjw_questions"]["questions"]
    for n, row in enumerate(rows, 1):
        key = f"q{n:04}"
        evidence = row.split_evidence
        bundle = store[key]["bundle"]
        assert row.stem_text == f"独立题干 {n}" and row.answer_text == str(n)
        assert row.solution_text == f"解析 {n}"
        assert evidence["question_key"] == key and evidence["bundle_hash"] == bundle["bundle_hash"]
        assert evidence["content_hash"] == content_hash_of(row)
        assert pipeline.read_zjw_part_bytes(db, job, bundle, "answer") == images[n]
        assert evidence[SOLUTION_FIGURE_FIELD]["status"] == ("found" if n % 2 else "none")
        if n % 2:
            assert evidence["requires_human_review"] is True
        if notes:
            assert row.notes_text == (f"原卷备注 {n}" if n % 2 else None)
            assert evidence["zjw_notes_policy"] == job.stage_inputs["zjw_notes_policy"]
            assert evidence["notes_source_refs"] == (["answer"] if n % 2 else [])
            if n % 2:
                assert evidence["content_provenance"]["notes"]["content_hash"] == hashlib.sha256(row.notes_text.encode()).hexdigest()
            old = {k: v for k, v in job.stage_inputs.items() if k != "zjw_notes_policy"}
            assert pipeline._input_fingerprint(bundle, str(n), old) != pipeline._input_fingerprint(bundle, str(n), job.stage_inputs)
    # 完整检查点重入不得产生额外调用、重抓来源或重复候选。
    ids = [row.id for row in rows]
    job.current_stage = ImportJobStage.extracting_questions
    db.commit()
    run()
    assert job.current_stage is ImportJobStage.embedding, job.error_detail
    assert calls["submit"] == [4] and calls["poll"] == ["offline-mineru-fixture"]
    assert len(chats) == len(answer_order) == 4
    assert db.scalars(select(QuestionCandidate.id).order_by(QuestionCandidate.source_order)).all() == ids
