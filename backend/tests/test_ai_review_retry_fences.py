"""失败间隔中的取消/CAS 防护及显式重审断点预算；只替换模型与时钟。"""
from __future__ import annotations

import asyncio
from copy import deepcopy
import uuid

import pytest

from app.models import ImportJob, QuestionCandidate
from app.services.imports import ai_review as review
from app.services.imports.stages.prepare_pdf import ImportStageSuperseded
from tests.test_ai_review_current_model_recovery import _v6_pass
from tests.test_ai_review_engine import (
    _confirmed_candidates, _review_response, _seed_review_binding, sessions as _sessions,
)
from tests.test_ai_review_recovery import _build_recoverable, _submit
from tests.test_ai_review_retry import _RecordingClock, _set_review_parameters
from tests.test_transcription_v6_contract import token_response

sessions = _sessions


@pytest.mark.parametrize("change", ["cancel", "attempt_token"])
def test_retry_wait_revalidates_job_before_another_paid_call(sessions, tmp_path, monkeypatch, change):
    """另一真实连接在等待时取消/换 token，第二次模型调用不得发生。"""
    with sessions() as db:
        _, job_id, candidates, _ = _confirmed_candidates(db, tmp_path, monkeypatch)
        _seed_review_binding(db, db.get(ImportJob, job_id))
        _set_review_parameters(db, db.get(ImportJob, job_id), max_attempts=5, retry_delay_seconds=10)
        calls = []

        def change_job(_seconds):
            assert not db.in_transaction()
            with sessions() as other:
                job = other.get(ImportJob, job_id, with_for_update=True)
                if change == "cancel":
                    job.cancel_requested = True
                else:
                    states = deepcopy(job.stage_states)
                    states["ai_review"]["attempt_token"] = str(uuid.uuid4())
                    job.stage_states = states
                other.commit()

        monkeypatch.setattr(review, "time", _RecordingClock(probe=change_job))

        def timeout(request):
            calls.append(request["candidate_id"])
            raise TimeoutError("failure before concurrent change")

        with pytest.raises(ImportStageSuperseded):
            review.run_ai_review(db, job_id, reviewer=timeout)
        assert len(calls) == 1
        db.expire_all()
        for row in candidates:
            current = db.get(QuestionCandidate, row.id)
            assert not current.answer_text
            assert not current.solution_text
        assert db.get(ImportJob, job_id).stage_states["ai_review"]["questions"][calls[0]]["model_calls"] == 1


def test_retry_wait_preserves_concurrent_human_edit(sessions, tmp_path, monkeypatch):
    """等待中人工改正文升版，旧 claim 不再付费或覆盖新正文；其他题继续。"""
    with sessions() as db:
        _, job_id, candidates, _ = _confirmed_candidates(db, tmp_path, monkeypatch)
        _seed_review_binding(db, db.get(ImportJob, job_id))
        _set_review_parameters(db, db.get(ImportJob, job_id), max_attempts=5, retry_delay_seconds=10)
        target = str(candidates[0].id)
        calls = []

        def edit(_seconds):
            assert not db.in_transaction()
            with sessions() as other:
                row = other.get(QuestionCandidate, uuid.UUID(target), with_for_update=True)
                row.stem_text = "人工修订后的题干，不允许旧审核覆盖"
                other.commit()

        monkeypatch.setattr(review, "time", _RecordingClock(probe=edit))

        def reviewer(request):
            calls.append(request["candidate_id"])
            if request["candidate_id"] == target:
                raise TimeoutError("failure before human edit")
            return token_response(_v6_pass(request), request)

        review.run_ai_review(db, job_id, reviewer=reviewer)
        db.expire_all()
        row = db.get(QuestionCandidate, uuid.UUID(target))
        assert row.stem_text == "人工修订后的题干，不允许旧审核覆盖"
        assert not row.answer_text and not row.solution_text
        assert calls.count(target) == 1
        assert len(calls) == len(candidates)
        job = db.get(ImportJob, job_id)
        assert job.stage_states["ai_review"]["questions"][target]["status"] == "stale"
        assert all(review.current_ai_review_passed(candidate, job) for candidate in candidates if str(candidate.id) != target)


class _WorkerInterrupted(BaseException):
    """模拟 run 异常退出，不由单题 Exception 分类吞掉。"""


def test_same_operation_resume_keeps_spent_budget_logical_id_and_deadline(sessions, tmp_path, monkeypatch):
    """失败后的等待中断，重提同 op 不刷新预算，恢复仍共五次而非重新五次。"""
    with sessions() as db:
        job_id, candidates, _ = _build_recoverable(db, tmp_path, monkeypatch)
        operation = uuid.uuid4()
        _, dispatch = asyncio.run(_submit(job_id, operation))
        assert dispatch is True
        db.expire_all()
        target = str(candidates[0].id)
        frozen_inputs = deepcopy(db.get(ImportJob, job_id).stage_inputs)
        db.commit()
        calls = []
        interrupted = {}

        def interrupt(_seconds):
            assert not db.in_transaction()
            with sessions() as other:
                state = other.get(ImportJob, job_id).stage_states["ai_review"]
                interrupted.update(deepcopy(state["questions"][target]))
            raise _WorkerInterrupted()

        monkeypatch.setattr(review, "time", _RecordingClock(probe=interrupt))

        def reviewer(request):
            calls.append(request["candidate_id"])
            if request["candidate_id"] == target:
                raise TimeoutError("recoverable transport timeout")
            return _review_response(request, generated_answer="42", generated_solution="计算得到42")

        with pytest.raises(_WorkerInterrupted):
            review.run_ai_review(db, job_id, reviewer=reviewer)
        assert calls == [target]
        assert interrupted["model_calls"] == 1
        assert interrupted["retry_not_before"]
        _, replay_dispatch = asyncio.run(_submit(job_id, operation))
        assert replay_dispatch is False
        db.expire_all()
        pending = db.get(ImportJob, job_id).stage_states["ai_review"]
        assert pending["status"] == "pending"
        assert pending["questions"][target]["retry_not_before"] == interrupted["retry_not_before"]
        db.commit()
        resumed_entries = []

        def inspect_resume(_seconds):
            assert not db.in_transaction()
            with sessions() as other:
                entry = other.get(ImportJob, job_id).stage_states["ai_review"]["questions"][target]
                resumed_entries.append(deepcopy(entry))

        clock = _RecordingClock(probe=inspect_resume)
        monkeypatch.setattr(review, "time", clock)
        review.run_ai_review(db, job_id, reviewer=reviewer)
        db.expire_all()
        first_resume = resumed_entries[0]
        assert first_resume["retry_not_before"] == interrupted["retry_not_before"]
        assert first_resume["logical_call_id"] == interrupted["logical_call_id"]
        assert first_resume["model_calls"] == 1
        assert calls.count(target) == 5
        record = db.get(QuestionCandidate, uuid.UUID(target)).split_evidence["ai_review"]
        assert record["status"] == "failed" and record["model_calls"] == 5
        assert record["logical_call_id"] == interrupted["logical_call_id"]
        assert len(record["_attempts"]) == 5
        assert len(clock.waits) == 4
        assert db.get(ImportJob, job_id).stage_inputs == frozen_inputs
