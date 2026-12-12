"""合成来源与真实测试库：单题失败保全、请求预占、来源材料及待补录分流。"""
import asyncio
import copy
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from app.config import settings
from app.models import ImportJobStage, ImportJobStatus, PaperQuestion, QuestionCandidate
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
        return "<html>synthetic paper</html>"

    def fetch_image(self, *_):
        return png()

    def fetch_answer(self, *_):
        pytest.fail("student source must not request answers")


def source(monkeypatch, count=1):
    questions = [{"question_key": f"q{i:04}", "question_no": str(i), "source_order": i,
                  "content_html": f'<p>{i}. source</p><img src="https://staticzujuan.xkw.com/figure.png">',
                  "content_hash": str(i), "detail_url": DETAIL} for i in range(1, count + 1)]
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
    error = httpx.HTTPStatusError("PRIVATE", request=request, response=httpx.Response(502, request=request))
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
            evidence = current.split_evidence
            with pytest.raises(BusinessError):
                await approve_candidate(session, candidate=current, identity=identity,
                    bundle_hash=evidence["bundle_hash"], content_hash=evidence["content_hash"])
            await session.rollback()
            current = await candidate_for_mutation(session, candidate_id, identity)
            evidence = current.split_evidence
            await update_candidate(session, candidate=current, identity=identity,
                values={"stem_text": "人工补录原题", "question_type": "fill_blank",
                        "figures": [{**figure, "role": "stem"} for figure in current.figures]},
                bundle_hash=evidence["bundle_hash"], content_hash=evidence["content_hash"])
            await session.commit()
            assert not await session.scalar(select(Question.id).limit(1))
            current = await candidate_for_mutation(session, candidate_id, identity)
            assert not manual_content_missing(current)
            assert "figure_role_unresolved" not in approval_blockers(current)
            assert current.split_evidence["recognition_failure"] == old_failure
            assert current.status == CandidateStatus.review_required
            evidence = current.split_evidence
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
    original_questions = pipeline._questions(None, None)
    monkeypatch.setattr(pipeline, "_questions", lambda *_: [{**original_questions[0], "content_hash": "changed-source"}])
    if explicit_retry:
        # 既有显式重试服务的预算代际；普通租约恢复没有这一步。
        job.retry_count += 1
        db.commit()
    pipeline.run_zjw_question_extract(db, job.id, extractor=extractor, **kwargs)
    db.refresh(job)
    if explicit_retry:
        assert calls == ["q0001", "q0001"] and job.current_stage == ImportJobStage.embedding
    else:
        assert calls == ["q0001"] and job.error_code == "ZJW_SOURCE_CHANGED"
        assert not candidates(db, job)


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
    assert gateway.chat.await_count == 1
    assert job.status == ImportJobStatus.failed and job.error_code == "ZJW_QUESTION_PROTOCOL_INVALID"
    assert job.stage_states["extracting_questions"]["model_calls"] == 1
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
