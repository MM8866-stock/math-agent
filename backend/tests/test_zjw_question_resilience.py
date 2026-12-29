"""合成来源与真实测试库：单题失败保全、请求预占、来源材料及待补录分流。"""
import asyncio
import copy
import json
from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import cast
from unittest.mock import AsyncMock

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.config import settings
from app.models import AiConcurrencyConfig, ImportJobStage, ImportJobStatus, PaperQuestion, QuestionCandidate
from app.services.imports import ai_review
from app.services.imports.stages import embed
from app.services.questions.source_review import (
    approval_blockers, load_current_bundle, manual_content_missing,
    read_source_material,
)
from app.services.zjw import question_llm as pipeline
from app.services.zjw.question_response import parse_question_response
from tests.test_ai_review_zjw_flow import _seed_review_binding
from tests.test_zjw_question_mvp import DETAIL, URL, db as db, make_job, png
from tests.test_zjw_question_response import PROTOCOL_CASES


def response(content, finish="stop"):
    return {"choices": [{"finish_reason": finish, "message": {"content": content}}]}


def valid(bundle):
    return {"question_key": bundle["question_key"], "stem_markdown": "原题正文", "answer": "", "solution": "",
            "figure_refs": [{"figure_id": asset["figure_id"], "source_part_id": "stem", "role": "stem"} for asset in bundle["figure_assets"]],
            "asset_decisions": [{"figure_id": asset["figure_id"], "kind": "figure"} for asset in bundle["figure_assets"]],
            "source_refs": {"stem_markdown": ["stem"], "answer": [], "solution": []}}


class Fetcher:
    def fetch_html(self, url, header):
        assert url == URL
        return "<html><div class='tk-quest-item'>synthetic paper</div></html>"

    def fetch_image(self, _url, _header):
        return png()

    def fetch_answer(self, *_):
        pytest.fail("student source must not request answers")


def source(monkeypatch, count=1, *, english=False, hints=None):
    questions = [{"question_key": f"q{i:04}", "question_no": str(i), "source_order": i,
                  "content_html": f'<p>{i}. source</p><img src="https://staticzujuan.xkw.com/figure.png">',
                  "content_hash": str(i), "detail_url": DETAIL} for i in range(1, count + 1)]
    if hints:
        for row, hint in zip(questions, hints, strict=True):
            row["source_hints"] = hint
    if english:
        def english_questions(_html, _url, *, include_source_hints):
            assert include_source_hints is True
            return questions

        monkeypatch.setattr(pipeline, "_questions", english_questions)
    else:
        monkeypatch.setattr(pipeline, "_questions", lambda *_: questions)
    return dict(fetcher=Fetcher(), renderer=lambda *_args, **_kw: png(), sleeper=lambda _: None)


@pytest.fixture(autouse=True)
def no_real_gateways(monkeypatch):
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    gateway = SimpleNamespace(chat=AsyncMock(side_effect=AssertionError("unexpected external model call")))
    monkeypatch.setattr(pipeline, "get_model_http_gateway", lambda: gateway)
    monkeypatch.setattr(ai_review, "get_model_http_gateway", lambda: gateway)


def candidates(db, job):
    return list(db.scalars(select(QuestionCandidate).where(QuestionCandidate.import_job_id == job.id).order_by(QuestionCandidate.source_order)))


def test_english_group_extraction_keeps_bank_and_skips_recognized_audio(db, monkeypatch):
    from app.services.questions.automatic_review import requires_human_review

    job, paper = make_job(db)
    paper.subject, paper.stage, paper.grade, paper.region = "english", "high_school", "高二", "上海"
    job.stage_inputs = {**job.stage_inputs, "subject": "english", "grade": "高二"}
    db.commit()
    passage = "A. change  B. act  C. plan  D. run  E. do  F. see  G. come  H. go  I. take  J. adapt  K. insist\n21. We ___ to change.\n22. We ___ on it."
    kinds = ["vocabulary_bank", "listening_group", "reading_comprehension"]
    stems = [passage, "Listen and answer questions 1 and 2.", "Read the text.\n1. Why? A. Tea B. Coffee\n2. When? A. Today B. Tomorrow"]
    calls = []

    def extractor(bundle, _images):
        index = int(bundle["question_key"][1:]) - 1
        calls.append(index)
        assert "english_question_kind" in pipeline._vision_prompt(bundle, subject="english")
        return {
            **valid(bundle), "english_question_kind": kinds[index], "options": [],
            "stem_markdown": stems[index], "problems": [],
        }

    pipeline.run_zjw_question_extract(db, job.id, extractor=extractor, **source(monkeypatch, count=3, english=True))
    db.refresh(job)
    assert job.current_stage == ImportJobStage.embedding, job.error_detail
    rows = candidates(db, job)
    assert sorted(calls) == [0, 1, 2]
    assert [row.stem_text for row in rows] == [stems[0], stems[2]]
    assert [row.source_order for row in rows] == [1, 3]
    assert [row.question_type.value for row in rows] == ["fill_blank", "subjective"]
    assert [row.split_evidence["english_question_kind"] for row in rows] == [kinds[0], kinds[2]]
    assert all(not row.options_json and not row.answer_text for row in rows)
    assert all(not requires_human_review(row) and not row.hard_gate_failed for row in rows)
    state = job.stage_states["extracting_questions"]
    assert state["finished_count"] == state["question_count"] == 2
    assert state["excluded_english_audio_count"] == 1
    job.current_stage = ImportJobStage.extracting_questions
    db.commit()
    pipeline.run_zjw_question_extract(db, job.id, extractor=extractor, **source(monkeypatch, count=3, english=True))
    assert sorted(calls) == [0, 1, 2]
    assert [row.source_order for row in candidates(db, job)] == [1, 3]


@pytest.mark.parametrize("written", [True, False])
def test_english_source_excludes_listening_and_speaking_before_model(db, monkeypatch, written):
    job, paper = make_job(db)
    paper.subject = "english"
    job.stage_inputs = {**job.stage_inputs, "subject": "english"}
    db.commit()
    hints = [{"section_title": "一、听力选择题"}, {"question_type_source": "口语测试"}]
    if written:
        hints.append({"section_title": "阅读理解", "title": "Speaking and listening"})
    calls = []

    def extractor(bundle, images):
        calls.append(bundle["question_key"])
        return {**valid(bundle), "english_question_kind": "reading_comprehension", "options": [], "problems": []}

    pipeline.run_zjw_question_extract(db, job.id, extractor=extractor,
                                      **source(monkeypatch, len(hints), english=True, hints=hints))
    db.refresh(job)
    assert calls == (["q0003"] if written else [])
    assert [row.source_order for row in candidates(db, job)] == ([3] if written else [])
    assert job.stage_states["extracting_questions"]["excluded_english_audio_count"] == 2
    if not written:
        assert job.error_code == "QUESTION_EXTRACT_EMPTY"
        assert job.error_detail["retryable"] is False


def test_english_source_province_conflict_cannot_overwrite_the_batch(db):
    from app.services.imports.stages.prepare_pdf import ImportStageError
    from app.services.imports.submission import apply_zjw_source_title

    _, paper = make_job(db)
    paper.subject, paper.stage, paper.grade, paper.region = "english", "high_school", "高二", "上海"
    db.commit()
    with pytest.raises(ImportStageError) as error:
        apply_zjw_source_title(db, paper, "高二英语期末试卷", province="北京", raw_grade="高二")
    assert error.value.code == "ZJW_SOURCE_REGION_CONFLICT"
    assert not error.value.retryable
    assert paper.region == "上海" and paper.paper_title == "mock paper"


def test_one_invalid_question_keeps_siblings_materials_and_retry_cache(db, monkeypatch):
    job, paper = make_job(db)
    kwargs = source(monkeypatch, count=3)
    calls = []
    def extractor(bundle, images):
        calls.append(bundle["question_key"])
        assert images and all(image.startswith(b"\x89PNG") for image in images)
        if bundle["question_key"] == "q0002":
            return parse_question_response(response('bad PRIVATE_RESPONSE'))
        return valid(bundle)
    pipeline.run_zjw_question_extract(db, job.id, extractor=extractor, **kwargs)
    db.refresh(job)
    assert job.current_stage == ImportJobStage.embedding, job.error_detail
    rows = candidates(db, job)
    assert len(rows) == 3 and paper.current_result_job_id is None
    assert calls == ["q0001", "q0002", "q0002", "q0003"]
    assert rows[0].stem_text == rows[2].stem_text == "原题正文"
    manual = rows[1]
    assert manual.stem_text == "" and manual.question_type == "unknown"
    assert manual_content_missing(manual)
    assert {"missing_stem", "unknown_question_type", "figure_role_unresolved"} <= set(approval_blockers(manual))
    assert manual.figures and all(figure["role"] is None for figure in manual.figures)
    bundle = load_current_bundle(db, job, manual, expected_hash=manual.split_evidence["bundle_hash"])
    assert bundle["source_type"] == "zjw_question"
    assert read_source_material(db, job, manual, kind="part", part_id="stem")[0] == png()
    assert read_source_material(db, job, manual, kind="figure", part_id="q0002-f0001")[0] == png()
    state = job.stage_states["extracting_questions"]
    assert state["model_calls"] == 4 and state["manual_content_count"] == 1
    assert "PRIVATE_RESPONSE" not in json.dumps(state, ensure_ascii=False)
    assert "PRIVATE_RESPONSE" not in json.dumps(manual.split_evidence, ensure_ascii=False)
    # 完整终态缓存（包括待补录）可继续复用，不能再花钱重新请求成功题。
    job.current_stage = ImportJobStage.extracting_questions
    db.commit()
    pipeline.run_zjw_question_extract(db, job.id, extractor=extractor, **kwargs)
    assert len(calls) == 4 and len(candidates(db, job)) == 3


def test_bad_json_is_corrected_once_then_accepted(db, monkeypatch):
    job, _ = make_job(db)
    kwargs = source(monkeypatch)
    calls = []
    def extractor(bundle, _images):
        calls.append(bundle["question_key"])
        return parse_question_response(response("bad")) if len(calls) == 1 else valid(bundle)
    pipeline.run_zjw_question_extract(db, job.id, extractor=extractor, **kwargs)
    db.refresh(job)
    assert calls == ["q0001", "q0001"]
    assert candidates(db, job)[0].stem_text == "原题正文"
    assert job.stage_states["extracting_questions"]["model_calls"] == 2
    assert job.stage_states["extracting_questions"]["questions"]["q0001"]["response_diagnostics"][0]["reason"] == "invalid_json"


def test_truncation_preserves_source_without_blind_correction(db, monkeypatch):
    job, _ = make_job(db)
    calls = []
    def extractor(bundle, _images):
        calls.append(bundle["question_key"])
        return parse_question_response(response("PRIVATE truncated", "length"))
    pipeline.run_zjw_question_extract(db, job.id, extractor=extractor, **source(monkeypatch))
    db.refresh(job)
    assert calls == ["q0001"]
    assert manual_content_missing(candidates(db, job)[0])
    assert job.stage_states["extracting_questions"]["model_calls"] == 1


def test_network_and_format_retry_share_the_original_four_request_cap(db, monkeypatch):
    job, _ = make_job(db)
    kwargs = source(monkeypatch)
    model = SimpleNamespace(api_url="https://fake.invalid", api_key="never-used", model_name="fake", max_output_tokens=1000,
                            api_path="/chat/completions", timeout_seconds=600, api_style="chat_completions", custom_headers={})
    monkeypatch.setattr(pipeline, "load_frozen_model", lambda *_args, **_kwargs: model)
    request = httpx.Request("POST", "https://fake.invalid")
    error = httpx.HTTPStatusError("PRIVATE", request=request, response=httpx.Response(429, request=request))
    gateway = SimpleNamespace(chat=AsyncMock(side_effect=[error, response("bad"), error, response("bad")]))
    monkeypatch.setattr(pipeline, "get_model_http_gateway", lambda: gateway)
    monkeypatch.setattr(asyncio, "sleep", AsyncMock())
    pipeline.run_zjw_question_extract(db, job.id, **kwargs)
    db.refresh(job)
    assert gateway.chat.await_count == 4, (job.error_code, job.error_detail)
    assert job.stage_states["extracting_questions"]["model_calls"] == 4
    assert job.stage_states["extracting_questions"]["questions"]["q0001"]["model_calls"] == 4
    assert manual_content_missing(candidates(db, job)[0])


def test_unknown_reserved_calls_are_not_refunded_on_lease_recovery(db, monkeypatch):
    job, _ = make_job(db)
    kwargs = source(monkeypatch)
    calls = []
    def broken(bundle, _images):
        calls.append(bundle["question_key"])
        raise ValueError("synthetic interruption")
    pipeline.run_zjw_question_extract(db, job.id, extractor=broken, **kwargs)
    db.refresh(job)
    states = copy.deepcopy(job.stage_states)
    state = states["extracting_questions"]
    state.update(status="running", model_calls=4, attempt_expires_at=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat())
    state["questions"]["q0001"]["model_calls"] = 4
    job.status = ImportJobStatus.running
    job.stage_states = states
    db.commit()
    pipeline.run_zjw_question_extract(db, job.id, extractor=broken, **kwargs)
    db.refresh(job)
    assert calls == ["q0001"]
    assert job.current_stage == ImportJobStage.embedding
    assert job.stage_states["extracting_questions"]["model_calls"] == 4
    assert manual_content_missing(candidates(db, job)[0])


def test_diagnostic_commit_failure_blocks_retry_and_publication(db, monkeypatch):
    job, _ = make_job(db)
    kwargs = source(monkeypatch)
    real_commit, calls = db.commit, []
    def failing_commit():
        state = (job.stage_states or {}).get("extracting_questions") or {}
        if (state.get("questions", {}).get("q0001") or {}).get("response_diagnostics"):
            raise SQLAlchemyError("PRIVATE SQL diagnostic")
        real_commit()
    monkeypatch.setattr(db, "commit", failing_commit)
    def extractor(bundle, _images):
        calls.append(bundle["question_key"])
        return parse_question_response(response("PRIVATE broken JSON"))
    pipeline.run_zjw_question_extract(db, job.id, extractor=extractor, **kwargs)
    db.refresh(job)
    assert job.status == ImportJobStatus.failed and job.error_code == "ZJW_QUESTION_DIAGNOSTIC_FAILED"
    assert calls == ["q0001"] and not candidates(db, job)
    assert job.error_detail is not None
    assert "PRIVATE" not in job.error_detail


def test_cancelled_response_cannot_publish_a_manual_draft(db, monkeypatch):
    job, _ = make_job(db)
    def extractor(bundle, _images):
        job.cancel_requested = True
        db.commit()
        return parse_question_response(response("bad"))
    pipeline.run_zjw_question_extract(db, job.id, extractor=extractor, **source(monkeypatch))
    db.refresh(job)
    assert job.status == ImportJobStatus.cancelled and not candidates(db, job)


def test_manual_content_skips_review_and_vector_calls_but_remains_editable(db, monkeypatch):
    from app.tasks.import_pipeline.dispatcher import run_import_job
    job, paper = make_job(db)
    pipeline.run_zjw_question_extract(db, job.id, extractor=lambda *_: parse_question_response(response("bad")), **source(monkeypatch))
    _seed_review_binding(db, job)
    job.stage_inputs = {**job.stage_inputs, "review_policy_snapshot": {
        "version": 1, "auto_approve_enabled": True, "auto_approve_min_confidence": "0.1",
        "provisional_min_confidence": "0.1", "random_sample_rate": "0",
    }}
    db.commit()
    frozen = copy.deepcopy(job.stage_inputs)
    ai_review.run_ai_review(db, job.id, reviewer=lambda *_args, **_kw: pytest.fail("empty manual question must not call AI"))
    db.refresh(job)
    row = candidates(db, job)[0]
    review = row.split_evidence["ai_review"]
    assert review["status"] == "needs_review" and review["_attempts"] == []
    assert embed.run_embedding(db, job.id, client_factory=lambda *_args: pytest.fail("empty manual question must not call embedding")) == []
    assert run_import_job(db, job.id) is True
    assert run_import_job(db, job.id) is False
    db.refresh(job)
    assert job.stage_states["question_review"]["status"] == "pending"
    assert job.stage_inputs == frozen and paper.current_result_job_id is None
    assert not list(db.scalars(select(PaperQuestion).where(PaperQuestion.paper_id == paper.id)))
    old_failure = copy.deepcopy(row.split_evidence["recognition_failure"])
    candidate_id = row.id
    db.rollback()

    # 真正走服务的授权/材料/哈希/编辑/批准，而不是直接改 ORM 冒充可补录。
    from celery.app.task import Task

    from app.api.dependencies import Identity, UserRole
    from app.utils.errors import BusinessError
    from app.models import CandidateStatus, Question
    from app.services.questions.review import approve_candidate, candidate_for_mutation, update_candidate
    from tests.conftest import TestSessionLocal
    from tests.test_zjw_question_mvp import USER_ID

    monkeypatch.setattr(Task, "apply_async", lambda *_args, **_kwargs: SimpleNamespace(id="blocked-test-queue"))
    identity = Identity(user_id=USER_ID, role=UserRole.admin)

    async def edit_and_approve():
        async with TestSessionLocal() as session:
            current = await candidate_for_mutation(session, candidate_id, identity)
            evidence = cast(dict, current.split_evidence or {})
            with pytest.raises(BusinessError):
                await approve_candidate(session, candidate=current, identity=identity,
                    bundle_hash=evidence["bundle_hash"], content_hash=evidence["content_hash"])
            await session.rollback()
            current = await candidate_for_mutation(session, candidate_id, identity)
            evidence = cast(dict, current.split_evidence or {})
            figures = cast(list[dict], current.figures or [])
            await update_candidate(session, candidate=current, identity=identity,
                values={"stem_text": "人工补录原题", "question_type": "fill_blank",
                        "figures": [{**figure, "role": "stem"} for figure in figures]},
                bundle_hash=evidence["bundle_hash"], content_hash=evidence["content_hash"])
            await session.commit()
            assert not await session.scalar(select(Question.id).limit(1))
            current = await candidate_for_mutation(session, candidate_id, identity)
            assert not manual_content_missing(current)
            assert "figure_role_unresolved" not in approval_blockers(current)
            assert current.split_evidence is not None
            assert current.split_evidence["recognition_failure"] == old_failure
            assert current.status == CandidateStatus.review_required
            evidence = cast(dict, current.split_evidence)
            question, _pending = await approve_candidate(session, candidate=current, identity=identity,
                bundle_hash=evidence["bundle_hash"], content_hash=evidence["content_hash"])
            await session.commit()
            assert question is not None
            return question.id

    question_id = asyncio.run(edit_and_approve())
    db.expire_all()
    db.refresh(job)
    db.refresh(paper)
    assert job.stage_states["question_review"]["status"] == "succeeded"
    assert job.stage_outputs["question_review"]["status"] == "finalized"
    assert paper.current_result_job_id == job.id
    assert list(db.scalars(select(PaperQuestion.question_id).where(PaperQuestion.paper_id == paper.id))) == [question_id]


def test_independent_review_http_5xx_keeps_its_frozen_attempt_count(db, monkeypatch):
    job, _ = make_job(db)
    pipeline.run_zjw_question_extract(db, job.id, extractor=lambda bundle, _images: valid(bundle), **source(monkeypatch))
    _seed_review_binding(db, job)
    inputs = copy.deepcopy(job.stage_inputs)
    inputs["ai_review"]["binding"]["request_parameters"]["max_attempts"] = 5
    job.stage_inputs = inputs
    db.commit()
    frozen, calls = copy.deepcopy(job.stage_inputs), []
    request = httpx.Request("POST", "https://fake.invalid/PRIVATE")
    def failing_reviewer(*_args, **_kwargs):
        calls.append(1)
        raise httpx.HTTPStatusError("PRIVATE", request=request, response=httpx.Response(502, request=request))
    ai_review.run_ai_review(db, job.id, reviewer=failing_reviewer)
    db.refresh(job)
    review = candidates(db, job)[0].split_evidence["ai_review"]
    assert len(calls) == 5 and len(review["_attempts"]) == 5
    assert review["status"] == "failed" and "HTTP 502" in json.dumps(review)
    assert "PRIVATE" not in json.dumps(review) and job.stage_inputs == frozen


@pytest.mark.parametrize("explicit_retry", [False, True])
def test_source_changes_do_not_silently_refresh_the_request_budget(db, monkeypatch, explicit_retry):
    job, _ = make_job(db)
    kwargs = source(monkeypatch)
    calls = []
    def extractor(bundle, _images):
        calls.append(bundle["question_key"])
        if len(calls) == 1:
            raise ValueError("interrupted before accepting result")
        return valid(bundle)
    pipeline.run_zjw_question_extract(db, job.id, extractor=extractor, **kwargs)
    db.refresh(job)
    original_error = job.error_code
    original_states = copy.deepcopy(job.stage_states)
    assert job.status == ImportJobStatus.failed and original_error == "QUESTION_EXTRACT_INVALID"
    assert original_states["extracting_questions"]["questions"]["q0001"]["receipt_unconfirmed"] is True
    original_questions = pipeline._questions("", "")
    monkeypatch.setattr(pipeline, "_questions", lambda *_: [{**original_questions[0], "content_hash": "changed-source"}])
    if explicit_retry:
        # 业务服务在同一事务中换代且排队；只有增加计数不构成有效重新领取。
        job.retry_count += 1
        job.status = ImportJobStatus.queued
        db.commit()
    pipeline.run_zjw_question_extract(db, job.id, extractor=extractor, **kwargs)
    db.refresh(job)
    if explicit_retry:
        assert calls == ["q0001", "q0001"] and job.current_stage == ImportJobStage.embedding
    else:
        # 迟到派发必须在采集/计算新指纹前停下，不能以来源变化掩盖原来的回执状态。
        assert calls == ["q0001"] and job.error_code == original_error
        assert job.stage_states == original_states and not candidates(db, job)
        # 即使已有活动租约，同代也不得以新指纹取得付费预算。
        job.status = ImportJobStatus.running
        job.stage_states = {**original_states, "extracting_questions": {
            **original_states["extracting_questions"], "status": "running",
            "attempt_token": "in-flight", "attempt_expires_at": (datetime.now(timezone.utc) + timedelta(seconds=60)).isoformat(),
        }}
        db.commit()
        with pytest.raises(pipeline.ImportStageError) as denied:
            pipeline._reserve_question_call(db, job.id, "in-flight", "q0001", "changed-fingerprint", job.stage_inputs)
        assert denied.value.code == "ZJW_SOURCE_CHANGED" and not denied.value.retryable
        db.rollback()


@pytest.mark.parametrize("valid_response", [False, True])
@pytest.mark.parametrize("changed_field", ["extract_binding", "source_url"])
def test_changed_snapshot_rejects_late_result_and_diagnostic(db, monkeypatch, valid_response, changed_field):
    job, _ = make_job(db)
    calls = []
    def extractor(bundle, _images):
        calls.append(1)
        changed = {"id": "changed-by-another-operation"} if changed_field == "extract_binding" else "https://zujuan.xkw.com/gzsx/shijuan/902p1.html"
        job.stage_inputs = {**job.stage_inputs, changed_field: changed}
        db.commit()
        return valid(bundle) if valid_response else parse_question_response(response("bad"))
    pipeline.run_zjw_question_extract(db, job.id, extractor=extractor, **source(monkeypatch))
    db.refresh(job)
    assert calls == [1] and not candidates(db, job)
    assert not job.stage_outputs.get("zjw_questions")
    assert not job.stage_states["extracting_questions"]["questions"]["q0001"].get("response_diagnostics")
    expected = {"id": "changed-by-another-operation"} if changed_field == "extract_binding" else "https://zujuan.xkw.com/gzsx/shijuan/902p1.html"
    assert job.stage_inputs[changed_field] == expected


def test_expired_attempt_cannot_store_late_invalid_response(db, monkeypatch):
    job, _ = make_job(db)
    calls = []
    def extractor(bundle, _images):
        calls.append(1)
        state = copy.deepcopy(job.stage_states)
        state["extracting_questions"]["attempt_expires_at"] = (datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat()
        job.stage_states = state
        db.commit()
        return parse_question_response(response("bad"))
    pipeline.run_zjw_question_extract(db, job.id, extractor=extractor, **source(monkeypatch))
    db.refresh(job)
    assert calls == [1] and not candidates(db, job)
    assert not job.stage_states["extracting_questions"]["questions"]["q0001"].get("response_diagnostics")
    assert job.stage_states["extracting_questions"]["model_calls"] == 1


def test_cancelled_status_alone_cannot_restart_source_fetching(db, monkeypatch):
    job, _ = make_job(db)
    job.status = ImportJobStatus.cancelled
    job.cancel_requested = False
    db.commit()
    pipeline.run_zjw_question_extract(db, job.id,
        extractor=lambda *_: pytest.fail("cancelled task must not invoke model"),
        fetcher=SimpleNamespace(fetch_html=lambda *_: pytest.fail("cancelled task must not refetch")))
    db.refresh(job)
    assert job.status == ImportJobStatus.cancelled and job.stage_states == {}


@pytest.mark.parametrize("bad_field", ["source_refs", "asset_decisions"])
@pytest.mark.parametrize("corrected", [False, True])
def test_nested_model_types_are_question_local_and_bounded(db, monkeypatch, bad_field, corrected):
    job, _ = make_job(db)
    calls = []
    def extractor(bundle, _images):
        calls.append(bundle["question_key"])
        raw = valid(bundle)
        if bundle["question_key"] == "q0001" and (not corrected or len(calls) == 1):
            if bad_field == "source_refs":
                raw["source_refs"]["stem_markdown"] = [{"part_id": "stem"}]
            else:
                raw["asset_decisions"] = [{"figure_id": [], "kind": "figure"}]
        return raw
    pipeline.run_zjw_question_extract(db, job.id, extractor=extractor, **source(monkeypatch, count=2))
    db.refresh(job)
    rows = candidates(db, job)
    assert calls == ["q0001", "q0001", "q0002"]
    assert len(rows) == 2 and job.current_stage == ImportJobStage.embedding
    assert rows[1].stem_text == "原题正文"
    assert manual_content_missing(rows[0]) is (not corrected)
    assert read_source_material(db, job, rows[0], kind="part", part_id="stem")[0] == png()
    assert job.stage_states["extracting_questions"]["model_calls"] == 3


@pytest.mark.parametrize("payload", PROTOCOL_CASES)
def test_untrusted_gateway_envelope_is_not_retried_or_cached_as_manual(db, monkeypatch, payload):
    job, _ = make_job(db)
    model = SimpleNamespace(api_url="https://fake.invalid", api_key="never-used", model_name="fake", max_output_tokens=1000,
                            api_path="/chat/completions", timeout_seconds=600, api_style="chat_completions", custom_headers={})
    monkeypatch.setattr(pipeline, "load_frozen_model", lambda *_args, **_kwargs: model)
    gateway = SimpleNamespace(chat=AsyncMock(return_value=payload))
    monkeypatch.setattr(pipeline, "get_model_http_gateway", lambda: gateway)
    pipeline.run_zjw_question_extract(db, job.id, **source(monkeypatch, count=2))
    db.refresh(job)
    assert 1 <= gateway.chat.await_count <= 2
    assert job.status == ImportJobStatus.failed and job.error_code == "ZJW_QUESTION_PROTOCOL_INVALID"
    assert gateway.chat.await_count <= job.stage_states["extracting_questions"]["model_calls"] <= 2
    assert not candidates(db, job) and not job.stage_outputs.get("zjw_questions")
    assert "PRIVATE" not in json.dumps(job.stage_states, ensure_ascii=False)


def test_snapshot_change_between_questions_cannot_adopt_old_roster(db, monkeypatch):
    job, _ = make_job(db)
    kwargs = source(monkeypatch, count=2)
    renders, calls = [], []
    def renderer(*args, **kwargs):
        renders.append(1)
        if len(renders) == 2:  # 第二题的题干渲染，第一题已经保存。
            job.stage_inputs = {**job.stage_inputs, "source_url": "https://zujuan.xkw.com/gzsx/shijuan/902p1.html"}
            db.commit()
        return png()
    def extractor(bundle, _images):
        calls.append(bundle["question_key"])
        return valid(bundle)
    kwargs["renderer"] = renderer
    pipeline.run_zjw_question_extract(db, job.id, extractor=extractor, **kwargs)
    db.refresh(job)
    assert calls == ["q0001"] and not candidates(db, job)
    assert set(job.stage_outputs["zjw_questions"]["questions"]) == {"q0001"}
    assert job.stage_states["extracting_questions"]["model_calls"] == 1


def test_snapshot_change_after_cached_read_cannot_republish_candidates(db, monkeypatch):
    job, _ = make_job(db)
    kwargs = source(monkeypatch)
    calls = []
    def extractor(bundle, _images):
        calls.append(1)
        return valid(bundle)
    pipeline.run_zjw_question_extract(db, job.id, extractor=extractor, **kwargs)
    db.refresh(job)
    original_ids = [row.id for row in candidates(db, job)]
    job.current_stage = ImportJobStage.extracting_questions
    db.commit()
    original_cached = pipeline._cached
    def cached_then_changed(current, question):
        cached = original_cached(current, question)
        assert cached is not None
        current.stage_inputs = {**current.stage_inputs, "source_url": "https://zujuan.xkw.com/gzsx/shijuan/902p1.html"}
        db.commit()
        return cached
    monkeypatch.setattr(pipeline, "_cached", cached_then_changed)
    pipeline.run_zjw_question_extract(db, job.id, extractor=extractor, **kwargs)
    db.refresh(job)
    assert calls == [1]
    assert [row.id for row in candidates(db, job)] == original_ids
    assert job.current_stage == ImportJobStage.extracting_questions


def _fake_vision_model():
    return SimpleNamespace(
        api_url="https://fake.invalid",
        api_key="never-used",
        model_name="fake",
        max_output_tokens=1000,
        api_path="/chat/completions",
        timeout_seconds=600,
        api_style="chat_completions",
        custom_headers={},
    )


def _question_key_from_chat_kwargs(kwargs) -> str:
    content = kwargs["messages"][0]["content"]
    prompt_text = content[0]["text"] if isinstance(content, list) else str(content)
    for line in prompt_text.splitlines():
        if line.startswith("question_key: "):
            return line.split("question_key: ", 1)[1].strip()
    raise AssertionError("missing question_key in prompt")


def test_concurrent_vision_pipeline_runs_in_flight_preserves_order_and_trace(db, monkeypatch):
    """验证生产路径（extractor=None）并发执行 gateway.chat、透传 trace_context 且按 source_order 发布。"""
    import threading
    from app.utils.tracing import get_trace_id, new_trace_id, trace_context

    job, _ = make_job(db)
    kwargs = source(monkeypatch, count=3)
    monkeypatch.setenv("ZJW_EXTRACT_MAX_CONCURRENCY", "3")
    monkeypatch.setattr(pipeline, "load_frozen_model", lambda *_args, **_kwargs: _fake_vision_model())

    lock = threading.Lock()
    both_entered = threading.Event()
    q2_finished = threading.Event()
    active = 0
    peak_active = 0
    seen_traces: list[str | None] = []

    async def fake_chat(**chat_kwargs):
        nonlocal active, peak_active
        qkey = _question_key_from_chat_kwargs(chat_kwargs)
        with lock:
            seen_traces.append(get_trace_id())
            active += 1
            peak_active = max(peak_active, active)
            if active >= 2:
                both_entered.set()
        try:
            assert both_entered.wait(timeout=5), "expected concurrent gateway.chat calls"
            if qkey == "q0001":
                assert q2_finished.wait(timeout=5)
            order = int(qkey[1:])
            payload_obj = {
                "question_key": qkey,
                "stem_markdown": f"第{order}题正文",
                "answer": "",
                "solution": "",
                "figure_refs": [{"figure_id": f"{qkey}-f0001", "source_part_id": "stem", "role": "stem"}],
                "asset_decisions": [{"figure_id": f"{qkey}-f0001", "kind": "figure"}],
                "source_refs": {"stem_markdown": ["stem"], "answer": [], "solution": []},
            }
            return response(json.dumps(payload_obj, ensure_ascii=False))
        finally:
            with lock:
                active -= 1
            if qkey == "q0002":
                q2_finished.set()

    monkeypatch.setattr(pipeline, "get_model_http_gateway", lambda: SimpleNamespace(chat=fake_chat))
    expected_trace = new_trace_id()
    with trace_context(expected_trace):
        pipeline.run_zjw_question_extract(db, job.id, **kwargs)

    db.refresh(job)
    assert job.current_stage == ImportJobStage.embedding, job.error_detail
    assert peak_active >= 2
    assert seen_traces == [expected_trace] * 3
    rows = candidates(db, job)
    assert [row.source_order for row in rows] == [1, 2, 3]
    assert [row.stem_text for row in rows] == ["第1题正文", "第2题正文", "第3题正文"]


def test_default_production_path_prefetches_answers_batch_renders_and_fills_six_vision_slots(db, monkeypatch):
    """默认无节流路径先预取答案、整批切图，并从首批即填满 6 路 Vision，最终按来源序发布。"""
    import threading

    job, _ = make_job(db)
    job.stage_inputs = {**job.stage_inputs, "source_edition": "annotated"}
    db.commit()
    questions = [
        {
            "question_key": f"q{i:04}",
            "question_no": str(i),
            "source_order": i,
            "content_html": f"<p>{i}. source</p>",
            "content_hash": str(i),
            "detail_url": f"https://zujuan.xkw.com/11q{i}.html",
        }
        for i in range(1, 9)
    ]
    monkeypatch.setattr(pipeline, "_questions", lambda *_: questions)
    monkeypatch.setenv("ZJW_EXTRACT_MAX_CONCURRENCY", "6")
    monkeypatch.delenv("ZJW_QUESTION_PAUSE_ENABLED", raising=False)
    monkeypatch.setattr(pipeline, "load_frozen_model", lambda *_args, **_kwargs: _fake_vision_model())
    monkeypatch.setattr(pipeline, "_cookie_for", lambda *_: SimpleNamespace(header_for=lambda _host: "user_token=x"))

    main_thread = threading.get_ident()
    prefetched: list[str] = []

    class ProductionFetcher(Fetcher):
        def prefetch_answers(self, urls, _header, *, cancel_requested):
            assert threading.get_ident() == main_thread
            assert cancel_requested() is False
            prefetched.extend(urls)

        def fetch_answer(self, *_args):
            assert threading.get_ident() == main_thread
            return png()

    render_batches: list[list[str]] = []
    all_entered = threading.Event()
    release_first_batch = threading.Event()

    class BatchRenderer:
        def render(self, *_args, **_kwargs):
            pytest.fail("production concurrent path must use render_batch")

        def render_batch(self, items, *, concurrency=None, cancel_requested):
            assert threading.get_ident() == main_thread
            assert concurrency is None and cancel_requested() is False
            render_batches.append([key for key, _ in items])
            if len(render_batches) == 2:
                assert all_entered.wait(timeout=5), "second render batch must overlap the first Vision batch"
                release_first_batch.set()
            return {key: png() for key, _ in items}

    monkeypatch.setattr(pipeline, "acquire_render_session", lambda: nullcontext(BatchRenderer()))
    entered = 0
    peak = 0
    lock = threading.Lock()

    async def fake_chat(**chat_kwargs):
        nonlocal entered, peak
        assert threading.get_ident() != main_thread
        qkey = _question_key_from_chat_kwargs(chat_kwargs)
        with lock:
            entered += 1
            peak = max(peak, entered)
            if entered == 6:
                all_entered.set()
        assert all_entered.wait(timeout=5), "expected all six Vision calls in the first batch"
        if int(qkey[1:]) <= 6:
            assert release_first_batch.wait(timeout=5), "expected second render batch during first Vision batch"
        order = int(qkey[1:])
        try:
            return response(json.dumps({
                "question_key": qkey,
                "stem_markdown": f"第{order}题正文",
                "answer": str(order),
                "solution": f"第{order}题解析",
                "figure_refs": [],
                "asset_decisions": [],
                "source_refs": {
                    "stem_markdown": ["stem"], "answer": ["answer"], "solution": ["answer"],
                },
            }, ensure_ascii=False))
        finally:
            with lock:
                entered -= 1

    monkeypatch.setattr(pipeline, "get_model_http_gateway", lambda: SimpleNamespace(chat=fake_chat))
    sleeps: list[int] = []
    pipeline.run_zjw_question_extract(
        db, job.id, fetcher=ProductionFetcher(), sleeper=sleeps.append,
    )

    db.refresh(job)
    assert job.current_stage == ImportJobStage.embedding, job.error_detail
    assert prefetched == [question["detail_url"] for question in questions]
    assert render_batches == [
        [question["question_key"] for question in questions[:6]],
        [question["question_key"] for question in questions[6:]],
    ]
    assert peak == 6
    assert sleeps == []
    assert [row.source_order for row in candidates(db, job)] == list(range(1, 9))


def test_concurrent_pipeline_enforces_four_call_cap_and_protocol_fail_fast(db, monkeypatch):
    """验证并发路径下 429 + 无效 JSON 严守 4 次调用上限，以及协议异常快速失败。"""
    import threading

    monkeypatch.setenv("ZJW_EXTRACT_MAX_CONCURRENCY", "2")
    monkeypatch.setattr(pipeline, "load_frozen_model", lambda *_args, **_kwargs: _fake_vision_model())
    monkeypatch.setattr(pipeline, "_retry_delay_seconds", lambda *_args, **_kwargs: 0.0)

    job1, _ = make_job(db)
    kwargs1 = source(monkeypatch, count=2)
    req = httpx.Request("POST", "https://fake.invalid")
    err429 = httpx.HTTPStatusError("PRIVATE", request=req, response=httpx.Response(429, request=req))
    q1_outcomes = [err429, response("bad"), err429, response("bad")]
    lock = threading.Lock()
    call_counts = {"q0001": 0, "q0002": 0}

    async def mixed_chat(**chat_kwargs):
        qkey = _question_key_from_chat_kwargs(chat_kwargs)
        with lock:
            idx = call_counts[qkey]
            call_counts[qkey] += 1
        if qkey == "q0001":
            outcome = q1_outcomes[idx]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        payload_obj = {
            "question_key": "q0002",
            "stem_markdown": "第二题正文",
            "answer": "",
            "solution": "",
            "figure_refs": [{"figure_id": "q0002-f0001", "source_part_id": "stem", "role": "stem"}],
            "asset_decisions": [{"figure_id": "q0002-f0001", "kind": "figure"}],
            "source_refs": {"stem_markdown": ["stem"], "answer": [], "solution": []},
        }
        return response(json.dumps(payload_obj, ensure_ascii=False))

    monkeypatch.setattr(pipeline, "get_model_http_gateway", lambda: SimpleNamespace(chat=mixed_chat))
    pipeline.run_zjw_question_extract(db, job1.id, **kwargs1)
    db.refresh(job1)
    assert job1.current_stage == ImportJobStage.embedding, job1.error_detail
    assert call_counts == {"q0001": 4, "q0002": 1}
    state1 = job1.stage_states["extracting_questions"]
    assert state1["model_calls"] == 5
    assert state1["questions"]["q0001"]["model_calls"] == 4
    assert len(state1["questions"]["q0001"]["response_diagnostics"]) == 2
    rows1 = candidates(db, job1)
    assert manual_content_missing(rows1[0]) and rows1[1].stem_text == "第二题正文"

    job2, _ = make_job(db)
    kwargs2 = source(monkeypatch, count=4)
    bad_gateway = SimpleNamespace(chat=AsyncMock(return_value=PROTOCOL_CASES[0]))
    monkeypatch.setattr(pipeline, "get_model_http_gateway", lambda: bad_gateway)
    pipeline.run_zjw_question_extract(db, job2.id, **kwargs2)
    db.refresh(job2)
    assert job2.status == ImportJobStatus.failed and job2.error_code == "ZJW_QUESTION_PROTOCOL_INVALID"
    assert 1 <= bad_gateway.chat.await_count <= 2
    assert not candidates(db, job2)


def test_concurrent_pause_harvests_completed_vision_without_concurrent_fetch(db, monkeypatch):
    """验证题目间节流等待期间可回收并落库已完成的 LLM 题目，且抓图/渲染严格保持单线程串行。"""
    import threading
    import time as time_mod

    job, _ = make_job(db)
    job.stage_inputs = {**job.stage_inputs, "source_request_policy": {"min_seconds": 1, "max_seconds": 1}}
    db.commit()
    monkeypatch.setenv("ZJW_QUESTION_PAUSE_ENABLED", "1")
    monkeypatch.setenv("ZJW_EXTRACT_MAX_CONCURRENCY", "3")
    monkeypatch.setattr(pipeline, "load_frozen_model", lambda *_args, **_kwargs: _fake_vision_model())

    questions = [
        {
            "question_key": f"q{i:04}",
            "question_no": str(i),
            "source_order": i,
            "content_html": f'<p>{i}. source</p><img src="https://zujuan.xkw.com/figure-{i}.png">',
            "content_hash": str(i),
            "detail_url": DETAIL,
        }
        for i in range(1, 3)
    ]
    monkeypatch.setattr(pipeline, "_questions", lambda *_: questions)

    lock = threading.Lock()
    fetch_active = 0
    max_fetch_active = 0
    render_active = 0
    max_render_active = 0
    timeline: list[str] = []

    class SerialCheckFetcher(Fetcher):
        def fetch_image(self, url, header):
            nonlocal fetch_active, max_fetch_active
            with lock:
                fetch_active += 1
                max_fetch_active = max(max_fetch_active, fetch_active)
            try:
                time_mod.sleep(0.02)
                return png()
            finally:
                with lock:
                    fetch_active -= 1

    def serial_renderer(*_args, **_kw):
        nonlocal render_active, max_render_active
        with lock:
            render_active += 1
            max_render_active = max(max_render_active, render_active)
        try:
            time_mod.sleep(0.02)
            return png()
        finally:
            with lock:
                render_active -= 1

    orig_prepare = pipeline._prepare_question
    orig_save = pipeline._save_question

    def tracked_prepare(question, **kw):
        timeline.append(f"prepare:{question['question_key']}")
        return orig_prepare(question, **kw)

    def tracked_save(session, jid, tok, key, prepared, result, frozen):
        timeline.append(f"save:{key}")
        return orig_save(session, jid, tok, key, prepared, result, frozen)

    monkeypatch.setattr(pipeline, "_prepare_question", tracked_prepare)
    monkeypatch.setattr(pipeline, "_save_question", tracked_save)

    async def fast_chat(**chat_kwargs):
        qkey = _question_key_from_chat_kwargs(chat_kwargs)
        await asyncio.sleep(0.05)
        payload_obj = {
            "question_key": qkey,
            "stem_markdown": f"{qkey}正文",
            "answer": "",
            "solution": "",
            "figure_refs": [{"figure_id": f"{qkey}-f0001", "source_part_id": "stem", "role": "stem"}],
            "asset_decisions": [{"figure_id": f"{qkey}-f0001", "kind": "figure"}],
            "source_refs": {"stem_markdown": ["stem"], "answer": [], "solution": []},
        }
        return response(json.dumps(payload_obj, ensure_ascii=False))

    monkeypatch.setattr(pipeline, "get_model_http_gateway", lambda: SimpleNamespace(chat=fast_chat))
    pipeline.run_zjw_question_extract(db, job.id, fetcher=SerialCheckFetcher(), renderer=serial_renderer)

    db.refresh(job)
    assert job.current_stage == ImportJobStage.embedding, job.error_detail
    assert max_fetch_active == 1
    assert max_render_active == 1
    assert timeline.index("save:q0001") < timeline.index("prepare:q0002"), timeline


def test_worker_restart_claim_auto_recovers_running_receipts_boundedly():
    import uuid

    from app.models import ImportJobStage, ImportJobStatus

    job_id = uuid.uuid4()
    events = []
    questions_progress = {"q0001": {"status": "running", "retry_generation": 0, "model_calls": 1}}
    job = SimpleNamespace(
        id=job_id, paper_id=10, status=ImportJobStatus.queued,
        stage_inputs={"pipeline_version": "zjw-question-llm-v1"},
        current_stage=ImportJobStage.extracting_questions, cancel_requested=False, retry_count=0,
        stage_states={"extracting_questions": {"status": "pending", "questions": questions_progress}},
    )
    db = SimpleNamespace(get=lambda *a, **kw: job, rollback=lambda: None, commit=lambda: None, add=events.append)

    # First restart resumes automatically and closes the interrupted running call honestly.
    claimed1 = pipeline._claim(db, job_id)
    assert claimed1 is not None and job.status == ImportJobStatus.running
    st1 = job.stage_states["extracting_questions"]
    assert st1["auto_receipt_recoveries"] == 1
    assert st1["questions"]["q0001"]["status"] == "failed"
    assert st1["questions"]["q0001"]["receipt_unconfirmed"] is True

    # Simulate second worker death while q0001 ran call #2 -> resumes up to max 2 recoveries.
    st1["status"] = "pending"
    st1["questions"]["q0001"].update(status="running", model_calls=2)
    job.status = ImportJobStatus.queued
    claimed2 = pipeline._claim(db, job_id)
    assert claimed2 is not None and job.stage_states["extracting_questions"]["auto_receipt_recoveries"] == 2

    # Third worker death exceeds bounded recovery cap -> fails closed cleanly.
    st2 = job.stage_states["extracting_questions"]
    st2["status"] = "pending"
    st2["questions"]["q0001"].update(status="running", model_calls=3)
    job.status = ImportJobStatus.queued
    assert pipeline._claim(db, job_id) is None
    assert job.status == ImportJobStatus.failed and job.error_code == "ZJW_VISION_RESULT_UNKNOWN"
    assert len(events) == 1


def test_concurrent_pipeline_retries_uncertain_errors_boundedly_and_recovers(db, monkeypatch):
    monkeypatch.setenv("ZJW_EXTRACT_MAX_CONCURRENCY", "2")
    monkeypatch.setattr(pipeline, "load_frozen_model", lambda *_a, **_kw: _fake_vision_model())
    monkeypatch.setattr(pipeline, "_retry_delay_seconds", lambda *_a, **_kw: 0.0)

    req = httpx.Request("POST", "https://fake.invalid")
    job_ok, _ = make_job(db)
    kwargs_ok = source(monkeypatch, count=1)
    chat_ok = AsyncMock(side_effect=[
        httpx.ReadTimeout("timeout", request=req),
        ValueError("incomplete_sse_stream"),
        response(json.dumps({
            "question_key": "q0001", "stem_markdown": "恢复成功正文", "answer": "", "solution": "",
            "figure_refs": [{"figure_id": "q0001-f0001", "source_part_id": "stem", "role": "stem"}],
            "asset_decisions": [{"figure_id": "q0001-f0001", "kind": "figure"}],
            "source_refs": {"stem_markdown": ["stem"], "answer": [], "solution": []},
        }, ensure_ascii=False)),
    ])
    monkeypatch.setattr(pipeline, "get_model_http_gateway", lambda: SimpleNamespace(chat=chat_ok))
    pipeline.run_zjw_question_extract(db, job_ok.id, **kwargs_ok)
    db.refresh(job_ok)
    assert job_ok.current_stage == ImportJobStage.embedding, job_ok.error_detail
    assert chat_ok.await_count == 3
    assert candidates(db, job_ok)[0].stem_text == "恢复成功正文"

    job_fail, _ = make_job(db)
    kwargs_fail = source(monkeypatch, count=1)
    chat_fail = AsyncMock(side_effect=httpx.ReadTimeout("still-broken", request=req))
    monkeypatch.setattr(pipeline, "get_model_http_gateway", lambda: SimpleNamespace(chat=chat_fail))
    pipeline.run_zjw_question_extract(db, job_fail.id, **kwargs_fail)
    db.refresh(job_fail)
    assert job_fail.status == ImportJobStatus.failed
    assert job_fail.error_code == "ZJW_VISION_RESULT_UNKNOWN"
    assert chat_fail.await_count == 3
    q_state = job_fail.stage_states["extracting_questions"]["questions"]["q0001"]
    assert q_state["substage"] == "interrupted" and q_state["receipt_unconfirmed"] is True


@pytest.mark.parametrize(
    ("environment", "stored", "expected_peak", "expected_calls"),
    [("1", 2, 2, None), ("3", 1, 1, ["q0001", "q0002", "q0003"])],
)
def test_vision_concurrency_reads_persisted_setting_over_environment(
    db, monkeypatch, environment, stored, expected_peak, expected_calls,
):
    """主识别并发读库内设置而非部署环境；环境只在未配置时兜底。"""
    import threading

    job, _ = make_job(db)
    kwargs = source(monkeypatch, count=3)
    db.add(AiConcurrencyConfig(id=1, recognition_concurrency=stored))
    db.commit()
    monkeypatch.setenv("ZJW_EXTRACT_MAX_CONCURRENCY", environment)
    monkeypatch.setattr(pipeline, "load_frozen_model", lambda *_args, **_kwargs: _fake_vision_model())

    lock = threading.Lock()
    both_entered = threading.Event()
    active = 0
    peak = 0
    call_order: list[str] = []

    async def fake_chat(**chat_kwargs):
        nonlocal active, peak
        qkey = _question_key_from_chat_kwargs(chat_kwargs)
        with lock:
            call_order.append(qkey)
            active += 1
            peak = max(peak, active)
            if active >= 2:
                both_entered.set()
        try:
            if expected_peak >= 2:
                assert both_entered.wait(timeout=5), "expected concurrent gateway.chat calls"
            order = int(qkey[1:])
            payload_obj = {
                "question_key": qkey,
                "stem_markdown": f"第{order}题正文",
                "answer": "",
                "solution": "",
                "figure_refs": [{"figure_id": f"{qkey}-f0001", "source_part_id": "stem", "role": "stem"}],
                "asset_decisions": [{"figure_id": f"{qkey}-f0001", "kind": "figure"}],
                "source_refs": {"stem_markdown": ["stem"], "answer": [], "solution": []},
            }
            return response(json.dumps(payload_obj, ensure_ascii=False))
        finally:
            with lock:
                active -= 1

    monkeypatch.setattr(pipeline, "get_model_http_gateway", lambda: SimpleNamespace(chat=fake_chat))
    pipeline.run_zjw_question_extract(db, job.id, **kwargs)
    db.refresh(job)
    assert job.current_stage == ImportJobStage.embedding, job.error_detail
    assert peak == expected_peak
    if expected_calls is not None:
        assert call_order == expected_calls
    rows = candidates(db, job)
    assert [row.source_order for row in rows] == [1, 2, 3]


@pytest.mark.parametrize("recovers", [True, False])
def test_concurrent_nul_reply_is_corrected_without_breaking_sibling_questions(db, monkeypatch, recovers):
    """NUL 回复在写 JSONB 前被拦截：单题纠偏一次，仍失败则留空草稿，同卷其他题照常完成。"""
    job, _ = make_job(db)
    kwargs = source(monkeypatch, count=2)
    monkeypatch.setenv("ZJW_EXTRACT_MAX_CONCURRENCY", "2")
    monkeypatch.setattr(pipeline, "load_frozen_model", lambda *_args, **_kwargs: _fake_vision_model())
    prompts: dict[str, list[str]] = {"q0001": [], "q0002": []}

    async def chat(**chat_kwargs):
        qkey = _question_key_from_chat_kwargs(chat_kwargs)
        prompts[qkey].append(chat_kwargs["messages"][0]["content"][0]["text"])
        bad = qkey == "q0001" and (len(prompts[qkey]) == 1 or not recovers)
        return response(json.dumps({
            "question_key": qkey,
            "stem_markdown": "如图 $\x00odot O$" if bad else r"如图 $\odot O$",
            "answer": "",
            "solution": "",
            "figure_refs": [{"figure_id": f"{qkey}-f0001", "source_part_id": "stem", "role": "stem"}],
            "asset_decisions": [{"figure_id": f"{qkey}-f0001", "kind": "figure"}],
            "source_refs": {"stem_markdown": ["stem"], "answer": [], "solution": []},
        }, ensure_ascii=False))

    monkeypatch.setattr(pipeline, "get_model_http_gateway", lambda: SimpleNamespace(chat=chat))
    pipeline.run_zjw_question_extract(db, job.id, **kwargs)

    db.refresh(job)
    assert job.current_stage == ImportJobStage.embedding, job.error_detail
    assert len(prompts["q0001"]) == 2 and len(prompts["q0002"]) == 1
    assert "非法空字符" in prompts["q0001"][1]
    entry = job.stage_states["extracting_questions"]["questions"]["q0001"]
    assert not entry.get("receipt_unconfirmed")
    assert [row["code"] for row in entry["response_diagnostics"]] == ["QUESTION_EXTRACT_INVALID"] * (1 if recovers else 2)
    rows = candidates(db, job)
    assert rows[1].stem_text == r"如图 $\odot O$"
    if recovers:
        assert rows[0].stem_text == r"如图 $\odot O$"
    else:
        assert manual_content_missing(rows[0])
