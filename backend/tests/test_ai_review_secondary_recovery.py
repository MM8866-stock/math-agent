"""独立二审技术故障恢复。复用离线组卷网素材、真实审核回执、向量分流和发布路径。"""

import asyncio
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID, uuid4

import httpx
import pytest
from sqlalchemy import select

from app.clients.split_constants import SECONDARY_REVIEW_PURPOSE
from app.models import (
    CandidateStatus, ImportBatch, ImportBatchExecutionStatus, ImportBatchItem, ImportBatchItemStatus,
    ImportJob, ImportJobStatus, ModelBinding, ModelBindingStatus, PaperQuestion, Question,
    QuestionQuality, QuestionType,
)
from app.services.imports import ai_review
from app.services.imports.ai_review_safeguards import POST_REPAIR_VERIFY_SCHEMA
from app.services.imports.stages.embed import run_embedding
from app.services.imports.stages.prepare_pdf import ImportStageFailurePersisted
from app.services.questions.automatic_review import valid_system_decision
from app.utils.errors import BusinessError, ErrorCode
from tests.test_ai_review_current_model_recovery import _submit as _recover_current
from tests.test_ai_review_recovery import _counts, _submit
from tests.test_ai_review_zjw_flow import _embed_and_route, _zjw_v7_response
from tests.test_zjw_reference_review import _extract, _observation, _verified as _legacy_verified, frozen as base_frozen  # noqa: F401
from tests.test_zjw_solution_batches import db as db
from tests.test_zjw_solution_mineru import _block


@pytest.fixture(name="frozen")
def _adjudicate_frozen(base_frozen):  # noqa: F811
    config = deepcopy(base_frozen)
    config["ai_review"]["secondary_review_policy"] = "adjudicate-v1"
    return config


def _verified(request):
    if request.get("adjudication_mode") == "adjudicate-v1":
        return {**_zjw_v7_response(request), "solution_figure_required": False}
    return _legacy_verified(request)


def _repair(request):
    return _zjw_v7_response(
        request,
        **_observation("stem_text", value="试题正文。", issue_type="text_incorrect", action="replace"),
    )


def _timeout(_request):
    raise httpx.ReadTimeout("private")


def _simulate_historical_unblocked_review(db, job: ImportJob) -> None:
    """历史版本二审技术故障曾放行进入下游；显式恢复端点专门覆盖该历史终态。"""
    states = deepcopy(job.stage_states or {})
    states["ai_review"] = {**dict(states.get("ai_review") or {}), "status": "succeeded", "error": None}
    job.stage_states = states
    job.status = ImportJobStatus.running
    job.finished_at = job.error_code = job.error_detail = None
    db.commit()
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr("app.services.imports.ai_review.run_ai_review", lambda *_a, **_k: None)
        _embed_and_route(db, job.id)


def _run(db, job, monkeypatch, primary, secondary, *, parallel):
    if parallel:
        def network(_run, _model, request, _logical_id, **_kwargs):
            if request.get("schema") == POST_REPAIR_VERIFY_SCHEMA:
                return secondary(request)
            return primary(request)

        monkeypatch.setenv("AI_REVIEW_MAX_CONCURRENCY", "2")
        monkeypatch.setattr(ai_review, "_network_review", network)
        ai_review.run_ai_review(db, job.id)
    else:
        ai_review.run_ai_review(db, job.id, reviewer=primary, post_repair_verifier=secondary)
    db.expire_all()


@pytest.mark.parametrize("parallel", [False, True])
def test_timeout_retry_reuses_primary_and_routes_repaired_and_missing_page_questions(
    db, frozen, monkeypatch, client, parallel,
):
    # 第二题缺页级定位证据，原图经二审确认无配图后才能撤销对应门禁。
    job, (repair, page) = _extract(db, monkeypatch, frozen, [_block("text", 0)], 2)
    assert page.split_evidence["solution_figure_detection"]["reason"] == "missing_page_evidence"
    original = repair.stem_text

    def primary(request):
        return _repair(request) if request["candidate_id"] == str(repair.id) else _zjw_v7_response(request)

    _run(db, job, monkeypatch, primary, _timeout, parallel=parallel)
    assert repair.stem_text == original and page.hard_gate_failed
    for row in (repair, page):
        record = row.split_evidence["ai_review"]
        assert record["status"] == "needs_review" and not record.get("result")
        meta = record["post_repair_verification"]
        assert meta["failure_kind"] == "technical" and meta["failure_code"] == "ai_review_timeout"
        assert record["model_calls"] == 3  # 冻结二审预算为两次（1 次初审 + 2 次二审瞬时补试）
        assert record["_attempts"][-1]["code"] == "ai_review_timeout"
        assert not ai_review.current_ai_review_passed(row, job)
    db.refresh(job)
    assert job.status is ImportJobStatus.failed and job.error_code == "AI_REVIEW_FAILED"
    assert job.stage_states["ai_review"]["status"] == "failed"
    assert "独立二审报错" in job.stage_states["ai_review"]["error"]["message"]
    with pytest.raises(ImportStageFailurePersisted):
        run_embedding(db, job.id)
    _simulate_historical_unblocked_review(db, db.get(ImportJob, job.id))
    db.expire_all()
    job = db.get(ImportJob, job.id)
    assert job.stage_outputs["question_review"]["pending_count"] == 2
    versions = {row.id: row.version for row in (repair, page)}
    before = deepcopy(job.stage_inputs)
    if not parallel:
        # 旧记录只在末次失败回执保留技术子码，顶层 issue 是通用失败。
        legacy = deepcopy(repair.split_evidence)
        record = legacy["ai_review"]
        meta = record["post_repair_verification"]
        record["post_repair_verification"] = {
            key: meta[key] for key in ("triggered", "verified", "reasons", "issues", "thinking_level")
        }
        record["issues"] = [{"code": "ai_review_post_repair_verify_failed", "message": "二次审核未通过"}]
        repair.split_evidence = legacy
        db.commit()
        versions[repair.id] = repair.version

    dispatched = []
    monkeypatch.setattr("app.api.imports.dispatch_import_job.delay", dispatched.append)

    async def submit():
        url = f"/api/v1/imports/{job.id}"
        detail = await client.get(url)
        assert detail.status_code == 200, detail.text
        assert detail.json()["ai_review_retryable_count"] == 2
        operation = {"operation_id": str(uuid4())}
        for _ in range(2):
            response = await client.post(url + "/ai-review/retry", json=operation)
            assert response.status_code == 202, response.text
        assert dispatched == [str(job.id)]

    asyncio.run(submit())
    calls = []

    def verify(request):
        calls.append(request["candidate_id"])
        assert request["model"]["purpose"] == SECONDARY_REVIEW_PURPOSE
        return _verified(request)

    _run(db, job, monkeypatch, lambda _: pytest.fail("不得重复初审"), verify, parallel=parallel)
    assert sorted(calls) == sorted(str(row.id) for row in (repair, page))
    assert repair.stem_text == "试题正文。" and not page.hard_gate_failed
    for row in (repair, page):
        review = row.split_evidence["ai_review"]
        assert review["candidate_version"] == versions[row.id]
        assert review["result_version"] == row.version == versions[row.id] + 1
        assert review["_history"][-1]["status"] == "needs_review"
        assert ai_review.current_ai_review_passed(row, job), review["issues"]
    _embed_and_route(db, job.id)
    db.expire_all()
    assert before == job.stage_inputs
    assert all(row.status is CandidateStatus.approved and valid_system_decision(row, job) for row in (repair, page))
    assert set(db.scalars(select(PaperQuestion.candidate_id))) == {repair.id, page.id}


@pytest.mark.parametrize("parallel", [False, True])
def test_secondary_backoff_stays_in_verify_and_replays_the_successful_receipt(db, frozen, monkeypatch, parallel):
    frozen["ai_review"]["secondary_review"]["request_parameters"].update(max_attempts=2, retry_delay_seconds=7)
    job, rows = _extract(db, monkeypatch, frozen, [_block("text", i) for i in range(2)], 2)
    primary_calls = []
    times = {str(row.id): [] for row in rows}
    start, elapsed = datetime.now(UTC), 0.0

    def advance(seconds):
        nonlocal elapsed
        elapsed += seconds

    def primary(request):
        primary_calls.append(request["candidate_id"])
        return _repair(request)

    def verify(request):
        calls = times[request["candidate_id"]]
        calls.append(elapsed)
        if len(calls) == 1:
            raise httpx.ConnectTimeout("未建立连接")
        return _verified(request)

    monkeypatch.setattr(ai_review, "time", SimpleNamespace(monotonic=lambda: elapsed, sleep=advance))
    monkeypatch.setattr(ai_review, "_now", lambda: start + timedelta(seconds=elapsed))
    _run(db, job, monkeypatch, primary, verify, parallel=parallel)
    assert sorted(primary_calls) == sorted(times)
    for row in rows:
        first, second = times[str(row.id)]
        assert second - first >= 7
        assert row.stem_text == "试题正文。"
        assert ai_review.current_ai_review_passed(row, job)
        assert row.split_evidence["ai_review"]["model_calls"] == 3


def test_invalid_or_rejected_secondary_is_never_reissued_or_recoverable(db, frozen, monkeypatch):
    frozen["ai_review"]["secondary_review"]["request_parameters"].update(max_attempts=3, retry_delay_seconds=0)
    job, rows = _extract(db, monkeypatch, frozen, [_block("text", i) for i in range(4)], 4)
    cases = dict(zip((str(row.id) for row in rows), [
        {"fields": {
            "stem_text": {"problem": "ambiguous", "evidence": {"image_ids": ["part:stem"], "observation": "原图缺少末尾句号"}},
            "options_json": "absent", "answer_text": "match", "solution_text": "match",
            "notes_text": "absent", "formulas": "absent", "figures": "absent",
        }},
        {"echo_token": "123456789abc"},
        {"inspected_image_ids": ["part:stem"]},
        {"material": "bad"},
    ], strict=True))
    calls = []

    def verify(request):
        calls.append(request["candidate_id"])
        override = cases[request["candidate_id"]]
        base = _verified(request)
        if "fields" in override:
            return {**base, "fields": {**base["fields"], "stem_text": override["fields"]["stem_text"]}}
        return {**base, **override}

    _run(db, job, monkeypatch, _repair, verify, parallel=True)
    # 前三题各 1 次；第四题（格式错误）在 adjudicate-v1 下最多纠错重试 1 次（共 2 次，绝不扩到 3 次）。
    assert calls.count(str(rows[0].id)) == 1
    assert calls.count(str(rows[1].id)) == 1
    assert calls.count(str(rows[2].id)) == 1
    assert calls.count(str(rows[3].id)) == 2
    for index, row in enumerate(rows):
        record = row.split_evidence["ai_review"]
        assert record["status"] == "needs_review" and row.stem_text != "试题正文。"
        meta = record["post_repair_verification"]
        assert meta["failure_kind"] == ("rejected" if index == 0 else "invalid_response")
        assert not ai_review.is_ai_review_retryable(row, job)
        assert not ai_review.is_ai_review_retryable(row, job, current_model=True)


@pytest.mark.parametrize("missing", [False, True])
def test_current_model_recovery_uses_active_secondary_without_reissuing_primary(db, frozen, monkeypatch, client, missing):
    old = db.get(ModelBinding, UUID(frozen["ai_review"]["secondary_review"]["binding_id"]))
    if missing:
        frozen["ai_review"].update(secondary_review=None, secondary_review_skip_reason="secondary_review_unavailable")
    job, [row] = _extract(db, monkeypatch, frozen, [_block("text", 0)])

    def service_unavailable(_request):
        raise httpx.HTTPStatusError("offline", request=httpx.Request("POST", "https://example.invalid"),
                                    response=httpx.Response(503))

    _run(db, job, monkeypatch, _repair, service_unavailable, parallel=False)
    meta = row.split_evidence["ai_review"]["post_repair_verification"]
    assert meta["failure_code"] == ("secondary_review_unavailable" if missing else "ai_review_call_failed")
    assert meta["failure_kind"] == "technical"
    assert ai_review.is_ai_review_retryable(row, job, current_model=True)
    assert ai_review.is_ai_review_retryable(row, job) == (not missing)
    db.refresh(job)
    assert job.status is ImportJobStatus.failed
    assert job.error_code == ("AI_REVIEW_FAILED" if missing else "MODEL_UPSTREAM_UNAVAILABLE")
    with pytest.raises(ImportStageFailurePersisted):
        run_embedding(db, job.id)
    _simulate_historical_unblocked_review(db, db.get(ImportJob, job.id))
    db.expire_all()
    job = db.get(ImportJob, job.id)
    before = deepcopy(job.stage_inputs)
    old.is_enabled = False
    old.status = ModelBindingStatus.retired
    db.flush()
    replacement = ModelBinding(
        purpose=old.purpose, provider_id=old.provider_id, provider_revision_id=old.provider_revision_id,
        model_name=old.model_name, parameters=old.parameters, config_version=old.config_version + 1,
        status=ModelBindingStatus.active, is_enabled=True, created_by=old.created_by, updated_by=old.updated_by,
    )
    db.add(replacement)
    db.commit()
    dispatched = []
    monkeypatch.setattr("app.api.imports.dispatch_import_job.delay", dispatched.append)
    response = asyncio.run(client.post(
        f"/api/v1/imports/{job.id}/ai-review/recover-current-model", json={"operation_id": str(uuid4())},
    ))
    assert response.status_code == 202, response.text
    assert dispatched == [str(job.id)]
    calls = []

    def network(_run, model, request, _logical_id, **_kwargs):
        calls.append((model.binding_id, request["model"]["purpose"]))
        return _verified(request)

    monkeypatch.setattr(ai_review, "_network_review", network)
    ai_review.run_ai_review(db, job.id)
    db.expire_all()
    assert calls == [(replacement.id, SECONDARY_REVIEW_PURPOSE)]
    assert job.stage_inputs == before
    assert row.stem_text == "试题正文。"
    assert ai_review.current_ai_review_passed(row, job)
    _embed_and_route(db, job.id)
    db.expire_all()
    assert valid_system_decision(row, job)
    assert db.scalar(select(PaperQuestion.candidate_id)) == row.id


def test_secondary_retry_requires_intact_primary_and_unpublished_unfinalized_candidate(db, frozen, monkeypatch):
    job, [row] = _extract(db, monkeypatch, frozen, [_block("text", 0)])
    _run(db, job, monkeypatch, _repair, lambda _: (_ for _ in ()).throw(OSError("offline")), parallel=False)
    db.refresh(job)
    assert job.status is ImportJobStatus.failed and job.error_code == "AI_REVIEW_FAILED"
    _simulate_historical_unblocked_review(db, job)
    db.expire_all()
    assert asyncio.run(_counts(job.id))[job.id] == 1
    original = deepcopy(row.split_evidence)
    for change in ("human", "missing", "stale", "input", "bundle", "version", "conflict", "rejected"):
        row.split_evidence = deepcopy(original)
        record = row.split_evidence["ai_review"]
        if change == "human":
            row.split_evidence["human_content_edited"] = True
        elif change == "missing":
            record["_attempts"].pop(0)
        elif change == "stale":
            record["_attempts"][0]["raw_result"]["echo_token"] = "123456789abc"
        elif change == "input":
            record["input_content_hash"] = "0" * 64
        elif change == "bundle":
            record["bundle_hash"] = "0" * 64
        elif change == "version":
            record["candidate_version"] += 1
        elif change == "conflict":
            record["_attempts"][-1]["code"] = "ai_review_post_repair_verify_mismatch"
        else:
            record["post_repair_verification"]["failure_kind"] = "rejected"
        for current in (True, False):
            assert not ai_review.is_ai_review_retryable(row, job, current_model=current), change
    db.rollback()
    job.stage_outputs = {**job.stage_outputs, "question_review": {"status": "finalized"}}
    db.commit()
    assert asyncio.run(_counts(job.id))[job.id] == 0
    for submit in (_submit, _recover_current):
        with pytest.raises(BusinessError) as exc:
            asyncio.run(submit(job.id, uuid4()))
        assert exc.value.code == ErrorCode.TASK_NOT_RETRYABLE
    job.stage_outputs = {**job.stage_outputs, "question_review": {"status": "pending"}}
    question = Question(question_type=QuestionType.subjective, stem_text="已发布题",
                        content_fingerprint="0" * 64, quality_status=QuestionQuality.active)
    db.add(question)
    db.flush()
    db.add(PaperQuestion(paper_id=job.paper_id, question_id=question.id, candidate_id=row.id,
                         source_order=1, question_no="1", linked_by_job_id=job.id))
    db.commit()
    assert asyncio.run(_counts(job.id))[job.id] == 0
    for submit in (_submit, _recover_current):
        with pytest.raises(BusinessError) as exc:
            asyncio.run(submit(job.id, uuid4()))
        assert exc.value.code == ErrorCode.TASK_NOT_RETRYABLE


def test_serialize_ai_review_exposes_verification_and_translates_legacy_evidence():
    from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA
    from app.services.questions.content_provenance import serialize_ai_review

    record = {
        "schema": "question-ai-review-v1",
        "response_schema": TRANSCRIPTION_V7_SCHEMA,
        "status": "needs_review",
        "issues": [{"code": "ai_review_post_repair_verify_failed", "message": "二次审核未通过，已转人工核对：AI 审核调用超时"}],
        "checks": {
            "transcription": {
                "status": "passed",
                "evidence": "服务端 transcription-v7 修后图文枚举投影（不含数学审核）：consistent, ok, not_applicable, ok, ok, not_applicable, ok, ok",
                "image_ids": [],
            },
            "solution_presence": {"status": "deferred", "evidence": "正常说明"},
        },
        "post_repair_verification": {
            "triggered": True,
            "verified": False,
            "reasons": ["transcription_modified", "solution_figure_found"],
            "thinking_level": "medium",
            "issues": [],
            "model_name": "gpt-6.2-sol",
        },
        "_validated_response": {
            "fields": {
                "stem_text": {"value": "修复后题干", "evidence": {"observation": "x", "image_ids": ["part:stem"]}},
                "answer_text": "match",
                "solution_text": {"problem": "ambiguous", "evidence": {"observation": "y", "image_ids": ["part:answer"]}},
            }
        },
        "_attempts": [
            {"number": 1, "status": "received", "raw_result": {"secret": "hidden"}},
            {"number": 2, "status": "failed", "phase": "verify", "code": "ai_review_timeout"},
        ],
    }
    public = serialize_ai_review(record)
    assert public is not None
    assert "服务端" not in public["checks"]["transcription"]["evidence"]
    assert "图文转写一致" in public["checks"]["transcription"]["evidence"]
    assert public["checks"]["solution_presence"]["status"] == "deferred"
    assert public["primary_proposed_fields"] == ["stem_text"]
    assert "题干" in public["pending_verification_summary"] and "超时" in public["pending_verification_summary"]
    verify = public["post_repair_verification"]
    assert verify == {
        "triggered": True,
        "verified": False,
        "reasons": ["transcription_modified", "solution_figure_found"],
        "issues": [],
        "failure_code": "ai_review_timeout",
        "failure_kind": "technical",
        "model_name": "gpt-6.2-sol",
    }
    assert "_attempts" not in public and "secret" not in str(public) and "thinking_level" not in verify


def test_secondary_error_blocks_pipeline_pauses_batch_and_stage_retry_reuses_primary(
    db, frozen, monkeypatch, client,
):
    """独立二审报错直接阻断导入管线并暂停批次；点击「重试失败阶段」复用已通过题与初审回执继续完成入库。"""
    from app.services.imports.batch_execution import advance_batch, sync_item_from_job
    from app.services.imports.embedding_snapshot import freeze_embedding_binding_snapshot_sync
    from app.services.imports.submission import build_zjw_stage_inputs
    from tests.test_import_batch_execution import skip_preflight

    job, (passed_q, repair_q) = _extract(db, monkeypatch, frozen, [_block("text", 0), _block("text", 1)], 2)
    url = job.source_url or job.stage_inputs["source_url"]
    job.source_url = url
    batch = db.get(ImportBatch, job.batch_id)
    batch.source = "zjw"
    batch.execution_status = ImportBatchExecutionStatus.running
    emb_snapshot = freeze_embedding_binding_snapshot_sync(db)
    payload = {**deepcopy(job.stage_inputs), "embedding_binding_snapshot": emb_snapshot}
    batch.input_payload = payload
    item = ImportBatchItem(
        batch_id=batch.id,
        paper_id=job.paper_id,
        job_id=job.id,
        source_order=1,
        source_url=url,
        canonical_url=url,
        source_external_id="901",
        paper_title="独立二审阻断与重试测试卷",
        status=ImportBatchItemStatus.running,
    )
    db.add(item)
    job.stage_inputs = build_zjw_stage_inputs(
        payload,
        paper=item,
        snapshot=emb_snapshot,
        source_request_policy=payload.get("source_request_policy"),
    )
    db.commit()

    primary_calls: list[str] = []

    def primary(request):
        primary_calls.append(request["candidate_id"])
        return _repair(request) if request["candidate_id"] == str(repair_q.id) else _zjw_v7_response(request)

    def verify_503(_request):
        req = httpx.Request("POST", "https://example.invalid")
        raise httpx.HTTPStatusError("503", request=req, response=httpx.Response(503, request=req))

    # 两题坏一题按现行规则会隔离并继续；本用例验证整任务阻断后的阶段重试，关闭隔离。
    monkeypatch.setattr("app.services.imports.ai_review.ISOLATED_FAILURE_MAX_RATIO", 0)
    _run(db, job, monkeypatch, primary, verify_503, parallel=False)
    job = db.get(ImportJob, job.id)
    assert sorted(primary_calls) == sorted([str(passed_q.id), str(repair_q.id)])
    assert job.status is ImportJobStatus.failed
    assert job.error_code == "MODEL_UPSTREAM_UNAVAILABLE"
    ai_state = job.stage_states["ai_review"]
    assert ai_state["status"] == "failed"
    assert ai_state["finished_count"] == 1
    assert ai_state["passed_count"] == 1
    assert ai_state["failed_count"] == 1
    assert ai_state["error"]["phase"] == "secondary_review"
    assert "独立二审报错（第 2 题）" in ai_state["error"]["message"]
    assert "HTTP 503" in ai_state["error"]["message"]

    with pytest.raises(ImportStageFailurePersisted):
        run_embedding(db, job.id)

    sync_item_from_job(db, db.get(ImportJob, job.id))
    db.commit()
    db.expire_all()
    item = db.get(ImportBatchItem, item.id)
    batch = db.get(ImportBatch, batch.id)
    assert item.status is ImportBatchItemStatus.failed
    assert item.error_code == "MODEL_UPSTREAM_UNAVAILABLE"
    # 上游 503 换一份试卷也会失败，批次暂停。
    assert batch.execution_status is ImportBatchExecutionStatus.paused
    assert "独立二审报错" in batch.execution_error["message"]

    dispatched: list[str] = []
    monkeypatch.setattr("app.api.imports.try_advance_batch", lambda bid: dispatched.append(str(bid)))
    skip_preflight(monkeypatch)
    res = asyncio.run(
        client.post(
            f"/api/v1/imports/batch-items/{item.id}/retry",
            params={"expected_job_id": str(job.id)},
        )
    )
    assert res.status_code == 202, res.text
    db.expire_all()
    resumed_job_id = advance_batch(db, batch.id)
    assert resumed_job_id == job.id

    verify_calls: list[str] = []
    _run(
        db,
        db.get(ImportJob, job.id),
        monkeypatch,
        lambda _: pytest.fail("重试失败阶段不得重复调用已完成初审或已通过题"),
        lambda req: verify_calls.append(req["candidate_id"]) or _verified(req),
        parallel=False,
    )
    assert verify_calls == [str(repair_q.id)]
    _embed_and_route(db, job.id)
    db.expire_all()
    job = db.get(ImportJob, job.id)
    repair_q = db.get(type(repair_q), repair_q.id)
    passed_q = db.get(type(passed_q), passed_q.id)
    assert job.stage_states["ai_review"]["status"] == "succeeded"
    assert repair_q.stem_text == "试题正文。"
    assert all(row.status is CandidateStatus.approved for row in (passed_q, repair_q))
    assert set(db.scalars(select(PaperQuestion.candidate_id).where(PaperQuestion.paper_id == job.paper_id))) == {
        passed_q.id,
        repair_q.id,
    }
