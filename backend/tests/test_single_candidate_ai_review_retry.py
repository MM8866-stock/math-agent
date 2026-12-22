"""独立二审默认自动补试 1 次及单题显式重新 AI 审核回归测试。"""

import asyncio
from copy import deepcopy
from uuid import uuid4

import httpx
import pytest

from app.models import CandidateStatus
from app.services.imports import ai_review
from tests.test_ai_review_zjw_flow import _embed_and_route, _zjw_v7_response
from tests.test_zjw_reference_review import _extract, _observation, _verified, frozen as frozen
from tests.test_zjw_solution_batches import db as db
from tests.test_zjw_solution_mineru import _block


def _repair(request):
    return _zjw_v7_response(
        request,
        **_observation("stem_text", value="试题正文。", issue_type="text_incorrect", action="replace"),
    )


def test_secondary_review_auto_retries_once_on_transient_timeout_by_default(db, frozen, monkeypatch):
    assert frozen["ai_review"]["secondary_review"]["request_parameters"]["max_attempts"] == 2
    job, [candidate] = _extract(db, monkeypatch, frozen, [_block("text", 0)], 1)
    verify_calls = []

    def flaky_verify(request):
        verify_calls.append(request["candidate_id"])
        if len(verify_calls) == 1:
            raise httpx.ReadTimeout("transient gateway timeout")
        return _verified(request)

    ai_review.run_ai_review(db, job.id, reviewer=_repair, post_repair_verifier=flaky_verify)
    db.expire_all()
    assert len(verify_calls) == 2
    assert candidate.stem_text == "试题正文。"
    assert ai_review.current_ai_review_passed(candidate, job)
    assert candidate.split_evidence["ai_review"]["model_calls"] == 3


def test_single_candidate_ai_review_retry_endpoint_only_reruns_selected_candidate(db, frozen, monkeypatch, client):
    # 构造已进入待人工审核队列的整卷（含两道二审技术超时题），验证单题重审仅重跑被点击题目。
    frozen_single = deepcopy(frozen)
    frozen_single["ai_review"]["secondary_review"]["request_parameters"]["max_attempts"] = 1
    job, (first, second) = _extract(db, monkeypatch, frozen_single, [_block("text", 0)], 2)

    def always_timeout(_request):
        raise httpx.ReadTimeout("gateway timeout")

    # 模拟存量已进入人工待审队列的试卷快照（单轮写入两题未触碰二审技术超时记录），随后恢复全部真实约束核验单题重审。
    real_blocking = getattr(ai_review, "_candidate_blocking_error", None)
    real_run_ai_review = ai_review.run_ai_review
    if real_blocking is not None:
        monkeypatch.setattr(ai_review, "_candidate_blocking_error", lambda *_a, **_kw: None)
    try:
        ai_review.run_ai_review(db, job.id, reviewer=_repair, post_repair_verifier=always_timeout)
        db.expire_all()
        monkeypatch.setattr(ai_review, "run_ai_review", lambda *_a, **_kw: None)
        _embed_and_route(db, job.id)
    finally:
        monkeypatch.setattr(ai_review, "run_ai_review", real_run_ai_review)
        if real_blocking is not None:
            monkeypatch.setattr(ai_review, "_candidate_blocking_error", real_blocking)
    db.expire_all()

    dispatched = []
    monkeypatch.setattr("app.api.imports.dispatch_import_job.delay", dispatched.append)

    async def check_and_submit():
        ctx1 = await client.get(f"/api/v1/question-candidates/{first.id}/review-context")
        ctx2 = await client.get(f"/api/v1/question-candidates/{second.id}/review-context")
        assert ctx1.status_code == 200 and ctx1.json()["candidate"]["can_retry_ai_review"] is True
        assert ctx2.status_code == 200 and ctx2.json()["candidate"]["can_retry_ai_review"] is True

        op_id = str(uuid4())
        res1 = await client.post(
            f"/api/v1/question-candidates/{first.id}/ai-review/retry",
            json={"operation_id": op_id},
        )
        assert res1.status_code == 202, res1.text
        assert res1.json()["queued"] is True

        res_dup = await client.post(
            f"/api/v1/question-candidates/{first.id}/ai-review/retry",
            json={"operation_id": op_id},
        )
        assert res_dup.status_code == 202 and res_dup.json()["queued"] is False

        res_conflict = await client.post(
            f"/api/v1/question-candidates/{second.id}/ai-review/retry",
            json={"operation_id": op_id},
        )
        assert res_conflict.status_code == 409
        assert dispatched == [str(job.id)]

    asyncio.run(check_and_submit())
    calls = []

    def verify(request):
        calls.append(request["candidate_id"])
        return _verified(request)

    ai_review.run_ai_review(
        db, job.id,
        reviewer=lambda _: pytest.fail("单题二审恢复不得重发初审"),
        post_repair_verifier=verify,
    )
    assert calls == [str(first.id)]
    _embed_and_route(db, job.id)
    db.expire_all()
    assert first.stem_text == "试题正文。" and first.status is CandidateStatus.approved
    assert second.status is CandidateStatus.review_required
    assert ai_review.is_ai_review_retryable(second, job) is True

    async def check_after():
        ctx2 = await client.get(f"/api/v1/question-candidates/{second.id}/review-context")
        assert ctx2.status_code == 200 and ctx2.json()["candidate"]["can_retry_ai_review"] is True

    asyncio.run(check_after())
