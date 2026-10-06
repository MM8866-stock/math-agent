"""双路执行与一次领取的离线边界测试；不连接共享数据库。"""
from copy import deepcopy
from threading import Barrier
from types import SimpleNamespace
import uuid

import pytest

from app.models import ImportJobStage
from app.services.imports.recognition_review import (
    SCHEMA, ReviewIdentity, ReviewSuperseded, claim_recheck, comparison_result,
    independent_sides, recover_claim, run_recheck_once, save_evidence,
)


def test_sides_start_concurrently_and_inputs_are_independent():
    barrier = Barrier(2, timeout=2)
    seen = []
    def a(value):
        barrier.wait()
        seen.append(value)
        value["images"].append("mutated")
        return {"a": True}
    def b(value):
        barrier.wait()
        seen.append(value)
        assert "a" not in value
        return {"b": True}
    a_input, b_input = {"images": ["original"]}, {"pdf": "image-only"}
    result = independent_sides(a_call=a, a_input=a_input, b_call=b, b_input=b_input)
    assert result["a"]["status"] == result["b"]["status"] == "succeeded"
    assert a_input == {"images": ["original"]}
    assert b_input == {"pdf": "image-only"}


def test_successful_side_reused_and_failure_isolated():
    def forbidden(_):
        pytest.fail("successful side must not rerun")
    def failed(_):
        raise RuntimeError("secret provider credential")
    saved = {"a": {"status": "succeeded", "result": {"stem_markdown": "kept"}}}
    result = independent_sides(a_call=forbidden, a_input={}, b_call=failed, b_input={}, saved=saved)
    assert result["a"] == saved["a"]
    assert result["b"]["status"] == "failed"
    assert "secret" not in str(result)
    assert comparison_result(result["a"], result["b"], forbidden)["status"] == "incomplete"


class MemorySession:
    """仅验证事务顺序，不冒充 PostgreSQL 的跨会话锁验证。"""
    def __init__(self):
        self.job = SimpleNamespace(
            stage_inputs={"recognition_review": {"schema": SCHEMA}},
            stage_outputs={}, stage_states={"extracting_questions": {"attempt_token": "attempt-1"}},
            cancel_requested=False, current_stage=ImportJobStage.extracting_questions,
        )
        self.commits = 0
    def get(self, *args, **kwargs):
        assert kwargs == {"with_for_update": True, "populate_existing": True}
        return self.job
    def commit(self):
        self.commits += 1
    def rollback(self):
        pass


def setup_claim():
    db = MemorySession()
    identity = ReviewIdentity(uuid.uuid4(), "attempt-1", "q1", "1", "digest")
    comparison = {"status": "conflicted", "conflicts": [{"id": "c1"}]}
    save_evidence(db, identity, evidence={"comparison": comparison})
    return db, identity, comparison


def test_claim_is_committed_before_invoke_and_never_repeated():
    db, identity, comparison = setup_claim()
    calls = []
    def invoke(request):
        assert db.commits == 2
        state = db.job.stage_outputs["recognition_review"]["questions"]["q1"]["recheck"]
        assert state["call_count"] == 1 and state["status"] == "claimed"
        calls.append(request)
        raise TimeoutError("remote response unknown")
    result = run_recheck_once(db, identity, invoke=invoke, request={"comparison": comparison}, student=False)
    assert result["status"] == "outcome_unknown"
    assert run_recheck_once(db, identity, invoke=invoke, request={}, student=False) is None
    assert len(calls) == 1


def test_crash_after_claim_does_not_get_second_call_on_recovery():
    db, identity, _ = setup_claim()
    assert claim_recheck(db, identity)
    db.job.stage_states["extracting_questions"]["attempt_token"] = "attempt-2"
    next_identity = ReviewIdentity(identity.job_id, "attempt-2", "q1", "1", "digest")
    recovered = recover_claim(db, next_identity)
    assert recovered["status"] == "outcome_unknown" and recovered["call_count"] == 1
    assert claim_recheck(db, next_identity) is None
    with pytest.raises(ReviewSuperseded):
        claim_recheck(db, identity)


def test_evidence_merge_preserves_other_questions_and_claims():
    db, identity, _ = setup_claim()
    token = claim_recheck(db, identity)
    other = ReviewIdentity(identity.job_id, identity.attempt_token, "q2", "1", "digest2")
    save_evidence(db, other, evidence={"b": {"status": "failed"}})
    save_evidence(db, identity, evidence={"a": {"status": "succeeded"}})
    entries = db.job.stage_outputs["recognition_review"]["questions"]
    assert entries["q1"]["recheck"]["claim_token"] == token
    assert entries["q2"]["b"]["status"] == "failed"
    with pytest.raises(ValueError):
        save_evidence(db, identity, evidence={"recheck": {"call_count": 0}})


def test_cancel_and_revision_change_reject_late_write():
    db, identity, _ = setup_claim()
    original = deepcopy(db.job.stage_outputs)
    wrong = ReviewIdentity(identity.job_id, identity.attempt_token, "q1", "2", "other")
    with pytest.raises(ReviewSuperseded):
        save_evidence(db, wrong, evidence={"a": {}})
    db.job.cancel_requested = True
    with pytest.raises(ReviewSuperseded):
        save_evidence(db, identity, evidence={"a": {}})
    assert db.job.stage_outputs == original
