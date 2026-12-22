"""AI 图文审核通过时，相似/结构不一致候选按新题批准并保留可重放证据。

口径：只有当前 AI 结论通过、且重复判定是 `similar`（无 reason）或
`must_review/structural_conflict`（高相似但结构不一致）时，自动批准才把它当新题放行；
`duplicate`、`known_answer_conflict`、`multiple_structural_targets`、AI 未通过与其他
硬门禁仍拦下，非 AI（rules-v1）任务不放行。批准凭证冻结原判定与匹配证据，篡改即失效；
旧 `new` 凭证保持兼容；终审建题不得清空这份证据。

AI 结论本身由 `current_ai_review_passed` 判定（其真实重放已有独立契约测试），
这里用替身表示「当前 AI 通过/未通过」，聚焦本次放行分支。
"""

from __future__ import annotations

import copy
import hashlib
import json
import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.models import (
    AuditEvent,
    CandidateStatus,
    ImportBatch,
    ImportJob,
    ImportJobStatus,
    ImportJobType,
    Paper,
    QuestionCandidate,
    QuestionType,
)
from app.services.imports import ai_review as ai_review_module
from app.services.imports.ai_review_config import (
    AI_REVIEW_PROMPT_VERSION,
    AI_REVIEW_SCHEMA,
    RECOGNITION_STRATEGY,
    REVIEW_POLICY as AI_REVIEW_POLICY,
)
from app.services.imports.review_mode import RULES_POLICY
from app.services.questions import publishing
from app.services.questions.automatic_review import (
    approve_automatically,
    automatic_candidate_problem,
    recorded_ai_system_decision,
    system_approval_payload,
    valid_system_decision,
)
from app.services.questions.duplicate_matcher import (
    AUTO_DUPLICATE_THRESHOLD,
    SIMILAR_THRESHOLD,
    DuplicateDecision,
    DuplicateMatch,
    decide_duplicate,
)
from app.services.questions.source_review import (
    content_hash_of,
    publish_approved_candidate,
)
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import USER_ID


# --------------------------------------------------------------- 夹具与替身


def _binding() -> dict:
    """合法 AI 审核绑定快照（与 test_ai_review_config 的冻结字段一致）。"""

    return {
        "binding_id": str(uuid.uuid4()),
        "provider_id": str(uuid.uuid4()),
        "config_version": 1,
        "provider_version": 1,
        "process_policy_version": 1,
        "purpose": "question_review",
        "requested_purpose": "question_review",
        "supports_images": True,
        "shared_from": None,
        "model_name": "review-model",
        "model_capabilities": {"supports_images": True},
        "request_parameters": {
            "max_input_chars": 64000,
            "max_output_tokens": 4096,
            "max_attempts": 1,
            "timeout_seconds": 120,
            "response_format": "json_object",
            "prompt_version": AI_REVIEW_PROMPT_VERSION,
            "api_path": "/chat/completions",
            "temperature": 0.0,
            "top_p": 1.0,
        },
    }


def _ai_inputs() -> dict:
    """合法 AI 审核任务输入，并冻结本次审核策略（阈值可重放）。"""

    return {
        "pipeline_version": "mineru-region-v1",
        "recognition_mode": "vision_llm",
        "recognition_strategy": RECOGNITION_STRATEGY,
        "review_policy": AI_REVIEW_POLICY,
        "review_mode": "automatic",
        "ai_review": {
            "schema": AI_REVIEW_SCHEMA,
            "prompt_version": AI_REVIEW_PROMPT_VERSION,
            "binding": _binding(),
        },
        "review_policy_snapshot": {
            "version": 1,
            "similar_candidate_threshold": SIMILAR_THRESHOLD,
            "auto_duplicate_threshold": AUTO_DUPLICATE_THRESHOLD,
        },
    }


def _rules_inputs() -> dict:
    """历史 rules-v1 自动审核任务：没有 AI 审核命名空间。"""

    return {"pipeline_version": "mineru-region-v1", "review_mode": "automatic"}


def _content(stem: str = "1+1", answer: str = "2") -> dict:
    return {
        "question_type": "subjective",
        "stem_text": stem,
        "options_json": None,
        "formulas": None,
        "answer_text": answer,
    }


def _match(score: float, *, stem: str = "1+1", answer: str = "2") -> DuplicateMatch:
    return DuplicateMatch(
        question_id=uuid.uuid4(),
        score=score,
        question=SimpleNamespace(**_content(stem, answer)),
    )


def _decision(kind: str):
    """用真实 matcher 产生各类重复判定，证据形状即生产形状。"""

    candidate = SimpleNamespace(**_content())
    matches = {
        "similar": [_match(0.95)],
        "structural_conflict": [_match(0.99, stem="完全不同的题干")],
        "known_answer_conflict": [_match(0.99, answer="3")],
        "multiple_structural_targets": [_match(0.99), _match(0.99)],
        "duplicate": [_match(0.99)],
        "new": [_match(0.5)],
    }[kind]
    decision = decide_duplicate(candidate, matches)
    assert decision.kind == ("must_review" if kind in {"structural_conflict", "known_answer_conflict", "multiple_structural_targets"} else kind)
    if kind in {"structural_conflict", "known_answer_conflict", "multiple_structural_targets"}:
        assert decision.reason == kind
    return decision


def _structural_decision(matches: list[DuplicateMatch]):
    """历史判定形状：must_review/structural_conflict 携带若干高相似匹配。"""

    return DuplicateDecision(
        kind="must_review",
        reason="structural_conflict",
        evidence={
            "high_matches": [
                {"question_id": str(match.question_id), "similarity": match.score}
                for match in matches
            ]
        },
    )


def _historical_structural_approval(job, candidate, matches: list[DuplicateMatch]) -> dict:
    """按历史凭证形状直接构造批准，验证重放门禁而不是当前构造路径。"""

    snapshot = {
        "high_matches": [
            {"question_id": str(match.question_id), "similarity": match.score}
            for match in matches
        ],
        "reason": "structural_conflict",
        "suggestion_only": True,
    }
    approval = system_approval_payload(candidate, policy_version=1, job=job)
    approval["duplicate_kind"] = "must_review"
    approval["duplicate_reason"] = "structural_conflict"
    approval["duplicate_resolution"] = "new"
    approval["duplicate_evidence"] = snapshot
    approval["duplicate_evidence_hash"] = _canonical_hash(snapshot)
    return approval


def _fake_job(*, ai: bool = True, status: ImportJobStatus = ImportJobStatus.running) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        paper_id=uuid.uuid4(),
        status=status,
        cancel_requested=False,
        stage_inputs=_ai_inputs() if ai else _rules_inputs(),
        stage_states={},
        stage_outputs={},
    )


def _split_evidence(candidate, *, ai: bool = True, **overrides) -> dict:
    evidence = {
        "pipeline_version": "mineru-region-v1",
        "question_key": "q-1",
        "bundle_hash": "b" * 64,
        "problems": [],
    }
    if ai:
        evidence["ai_review"] = {"schema": AI_REVIEW_SCHEMA, "status": "passed"}
    evidence.update(overrides)
    evidence["content_hash"] = content_hash_of(candidate)
    return evidence


def _fake_candidate(
    job: SimpleNamespace,
    *,
    ai: bool = True,
    status: CandidateStatus = CandidateStatus.review_required,
    version: int = 1,
    **evidence_overrides,
) -> SimpleNamespace:
    candidate = SimpleNamespace(
        id=uuid.uuid4(),
        import_job_id=job.id,
        source_order=1,
        question_type=QuestionType.subjective,
        stem_text="1+1",
        options_json=None,
        answer_text="2",
        solution_text=None,
        notes_text=None,
        formulas=None,
        figures=None,
        content_fingerprint="f" * 64,
        hard_gate_failed=False,
        status=status,
        version=version,
        duplicate_of_question_id=None,
        duplicate_evidence=None,
        reviewed_by=None,
        reviewed_at=None,
        split_evidence=None,
    )
    candidate.split_evidence = _split_evidence(candidate, ai=ai, **evidence_overrides)
    return candidate


def _approved_candidate(
    job: SimpleNamespace, duplicate=None, *, ai: bool = True
) -> SimpleNamespace:
    """按生产路径构造已批准候选：凭证记录批准前版本，候选处于批准后版本。"""

    candidate = _fake_candidate(job, ai=ai)
    approval = system_approval_payload(
        candidate, policy_version=1, job=job, duplicate=duplicate
    )
    candidate.version += 1
    evidence = dict(candidate.split_evidence)
    evidence["system_approval"] = approval
    candidate.split_evidence = evidence
    if approval.get("duplicate_evidence") is not None:
        candidate.duplicate_evidence = copy.deepcopy(approval["duplicate_evidence"])
    candidate.status = CandidateStatus.approved
    return candidate


def _ai_passed(monkeypatch, passed: bool = True) -> None:
    monkeypatch.setattr(
        ai_review_module, "current_ai_review_passed", lambda candidate, job: passed
    )


def _canonical_hash(value: dict) -> str:
    """与凭证中的 duplicate_evidence_hash 同一冻结算法，用于隔离单项篡改。"""

    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _seed_job_candidate(
    db,
    *,
    ai: bool = True,
    include_ai_record: bool = True,
    **evidence_overrides,
):
    """真实库里建一个待审任务与候选；返回 (job, candidate)。"""

    batch = ImportBatch(created_by=USER_ID, source="local_upload", input_payload={})
    paper = Paper(paper_title="AI 相似放行", source_provider="local_upload")
    db.add_all([batch, paper])
    db.flush()
    job = ImportJob(
        batch_id=batch.id,
        paper_id=paper.id,
        job_type=ImportJobType.initial_import,
        status=ImportJobStatus.running,
        stage_inputs=_ai_inputs() if ai else _rules_inputs(),
        stage_states={},
        stage_outputs={},
    )
    db.add(job)
    db.flush()
    candidate = QuestionCandidate(
        import_job_id=job.id,
        source_order=1,
        question_no="1",
        question_type=QuestionType.subjective,
        stem_text="1+1",
        answer_text="2",
        content_fingerprint="f" * 64,
        status=CandidateStatus.review_required,
        hard_gate_failed=bool(evidence_overrides.pop("hard_gate_failed", False)),
    )
    if not include_ai_record:
        evidence_overrides.setdefault("ai_review", None)
    candidate.split_evidence = _split_evidence(candidate, ai=ai, **evidence_overrides)
    db.add(candidate)
    db.flush()
    return job, candidate


# ------------------------------------------------- 自动批准：放行与审计（真实库）


@pytest.mark.parametrize(
    "kind,reason,score",
    [
        ("similar", None, 0.95),
        ("structural_conflict", "structural_conflict", 0.99),
    ],
)
def test_ai_passed_suspected_duplicate_is_approved_as_new(
    sync_session_factory, clean_business_tables, monkeypatch, kind, reason, score
):
    """AI 当前通过时，普通 similar 与结构不一致的高相似都按新题批准并留审计。"""

    _ai_passed(monkeypatch)
    duplicate = _decision(kind)
    with sync_session_factory() as db:
        job, candidate = _seed_job_candidate(db)
        approve_automatically(
            db,
            job,
            candidate,
            embedding_version=None,
            policy_version=1,
            duplicate=duplicate,
        )
        db.commit()
        db.refresh(candidate)

        assert candidate.status is CandidateStatus.approved
        assert candidate.duplicate_of_question_id is None, "相似建议不能绑定重复目标"
        approval = candidate.split_evidence["system_approval"]
        assert approval["duplicate_kind"] == duplicate.kind
        assert approval["duplicate_reason"] == reason
        assert approval["duplicate_resolution"] == "new"
        assert approval["duplicate_evidence"]["suggestion_only"] is True
        assert approval["duplicate_evidence"]["reason"] == (reason or "similar")
        match_key = "similar_matches" if duplicate.kind == "similar" else "high_matches"
        assert approval["duplicate_evidence"][match_key] == duplicate.evidence[match_key]
        assert approval["duplicate_evidence_hash"] == _canonical_hash(
            approval["duplicate_evidence"]
        )
        assert candidate.duplicate_evidence == approval["duplicate_evidence"]
        assert approval["result_version"] == candidate.version

        # 批准后仍通过终审门禁（整卷定稿前不要求正式题）。
        assert recorded_ai_system_decision(candidate, job) is True
        assert valid_system_decision(candidate, job) is True

        audits = db.scalars(
            select(AuditEvent).where(AuditEvent.action == "review.auto_approved")
        ).all()
        assert len(audits) == 1
        audit = audits[0]
        assert audit.actor_role == "system"
        assert audit.rule_version == AI_REVIEW_POLICY
        assert audit.candidate_id == candidate.id
        assert audit.import_job_id == job.id
        assert audit.paper_id == job.paper_id
        assert audit.review_policy_version == 1
        assert audit.evidence == approval, "审计必须冻结与候选相同的批准凭证"


@pytest.mark.parametrize(
    "kind",
    ["known_answer_conflict", "multiple_structural_targets", "duplicate"],
)
def test_other_duplicate_kinds_are_not_approved(
    sync_session_factory, clean_business_tables, monkeypatch, kind
):
    """答案冲突、多完整目标与真重复即便 AI 通过也必须人工处理。"""

    _ai_passed(monkeypatch)
    duplicate = _decision(kind)
    with sync_session_factory() as db:
        job, candidate = _seed_job_candidate(db)
        candidate_id = candidate.id
        db.commit()
        assert (
            automatic_candidate_problem(candidate, duplicate, None, job=job)
            == "duplicate_requires_review"
        )
        with pytest.raises(BusinessError) as exc:
            approve_automatically(
                db,
                job,
                candidate,
                embedding_version=None,
                policy_version=1,
                duplicate=duplicate,
            )
        assert exc.value.code is ErrorCode.DRAFT_NOT_PUBLISHABLE
        db.rollback()
        reloaded = db.get(QuestionCandidate, candidate_id)
        assert reloaded.status is CandidateStatus.review_required
        assert reloaded.duplicate_evidence is None
        assert "system_approval" not in (reloaded.split_evidence or {})
        assert db.scalars(select(AuditEvent)).all() == []


def test_structural_conflict_with_multiple_high_matches_is_not_approved(
    sync_session_factory, clean_business_tables, monkeypatch
):
    """高相似目标不止一个时可能混有完整结构匹配，必须保留人工门禁。"""

    _ai_passed(monkeypatch)
    duplicate = _structural_decision([_match(0.99), _match(0.99)])
    with sync_session_factory() as db:
        job, candidate = _seed_job_candidate(db)
        candidate_id = candidate.id
        db.commit()
        assert (
            automatic_candidate_problem(candidate, duplicate, None, job=job)
            == "duplicate_requires_review"
        )
        with pytest.raises(BusinessError) as exc:
            approve_automatically(
                db,
                job,
                candidate,
                embedding_version=None,
                policy_version=1,
                duplicate=duplicate,
            )
        assert exc.value.code is ErrorCode.DRAFT_NOT_PUBLISHABLE
        db.rollback()
        reloaded = db.get(QuestionCandidate, candidate_id)
        assert reloaded.status is CandidateStatus.review_required
        assert reloaded.duplicate_evidence is None
        assert db.scalars(select(AuditEvent)).all() == []


def test_historical_structural_approval_with_multiple_targets_is_rejected(monkeypatch):
    """已落库的历史凭证若含多个高相似目标，重放时同样不得放行。"""

    _ai_passed(monkeypatch)
    job = _fake_job()
    candidate = _fake_candidate(job)
    matches = [_match(0.99), _match(0.99)]
    approval = _historical_structural_approval(job, candidate, matches)
    candidate.version += 1
    evidence = dict(candidate.split_evidence)
    evidence["system_approval"] = approval
    candidate.split_evidence = evidence
    candidate.duplicate_evidence = copy.deepcopy(approval["duplicate_evidence"])
    candidate.status = CandidateStatus.approved

    assert valid_system_decision(candidate, job) is False

    # 同一凭证形状只保留唯一高相似目标时仍然有效，排除「结构不一致一律拒绝」。
    single = _fake_candidate(job)
    single_approval = _historical_structural_approval(job, single, matches[:1])
    single.version += 1
    single_evidence = dict(single.split_evidence)
    single_evidence["system_approval"] = single_approval
    single.split_evidence = single_evidence
    single.duplicate_evidence = copy.deepcopy(single_approval["duplicate_evidence"])
    single.status = CandidateStatus.approved
    assert valid_system_decision(single, job) is True


def test_ai_not_passed_blocks_similar_approval(
    sync_session_factory, clean_business_tables, monkeypatch
):
    """AI 未通过时，相似候选不得按新题放行，且报出 AI 审核问题。"""

    _ai_passed(monkeypatch, passed=False)
    duplicate = _decision("similar")
    with sync_session_factory() as db:
        job, candidate = _seed_job_candidate(db, include_ai_record=False)
        candidate_id = candidate.id
        db.commit()
        assert (
            automatic_candidate_problem(candidate, duplicate, None, job=job)
            == "ai_review_missing"
        )
        with pytest.raises(BusinessError) as exc:
            approve_automatically(
                db,
                job,
                candidate,
                embedding_version=None,
                policy_version=1,
                duplicate=duplicate,
            )
        assert exc.value.code is ErrorCode.DRAFT_NOT_PUBLISHABLE
        db.rollback()
        reloaded = db.get(QuestionCandidate, candidate_id)
        assert reloaded.status is CandidateStatus.review_required
        assert reloaded.duplicate_evidence is None
        assert db.scalars(select(AuditEvent)).all() == []


@pytest.mark.parametrize(
    "overrides",
    [
        {"hard_gate_failed": True},
        {"problems": ["source_crop_incomplete"]},
    ],
)
def test_other_hard_gates_still_block_similar_approval(
    sync_session_factory, clean_business_tables, monkeypatch, overrides
):
    """AI 通过不是万能钥匙：硬门禁与切题问题仍要求人工审核。"""

    _ai_passed(monkeypatch)
    duplicate = _decision("similar")
    with sync_session_factory() as db:
        job, candidate = _seed_job_candidate(db, **overrides)
        assert (
            automatic_candidate_problem(candidate, duplicate, None, job=job)
            == "recognition_requires_review"
        )
        with pytest.raises(BusinessError) as exc:
            approve_automatically(
                db,
                job,
                candidate,
                embedding_version=None,
                policy_version=1,
                duplicate=duplicate,
            )
        assert exc.value.code is ErrorCode.DRAFT_NOT_PUBLISHABLE


def test_non_ai_rules_job_does_not_allow_suspected_duplicates(
    sync_session_factory, clean_business_tables, monkeypatch
):
    """非 AI（rules-v1）任务即使规则自动审核也不把相似候选当新题。"""

    _ai_passed(monkeypatch)
    with sync_session_factory() as db:
        job, candidate = _seed_job_candidate(db, ai=False)
        for kind in ("similar", "structural_conflict"):
            duplicate = _decision(kind)
            assert (
                automatic_candidate_problem(candidate, duplicate, None, job=job)
                == "duplicate_requires_review"
            )
            payload = system_approval_payload(
                candidate, policy_version=1, job=job, duplicate=duplicate
            )
            assert payload["policy"] == RULES_POLICY
            assert "duplicate_resolution" not in payload
            assert "duplicate_evidence" not in payload


# ------------------------------------------- 凭证重放：篡改拒绝与旧凭证兼容（纯值）


def test_legacy_new_credential_stays_valid_and_rejects_smuggled_fields(monkeypatch):
    """旧 `duplicate_kind=new` 凭证不带相似字段仍有效；塞入放行字段即失效。"""

    _ai_passed(monkeypatch)
    job = _fake_job()
    candidate = _approved_candidate(job, duplicate=None)
    approval = candidate.split_evidence["system_approval"]
    assert approval["duplicate_kind"] == "new"
    assert not {
        "duplicate_reason",
        "duplicate_resolution",
        "duplicate_evidence",
        "duplicate_evidence_hash",
    } & set(approval)
    assert valid_system_decision(candidate, job) is True

    approval["duplicate_resolution"] = "new"
    assert valid_system_decision(candidate, job) is False


def _sync_snapshot(candidate, approval) -> None:
    """模拟攻击者把证据与候选字段一起改写，让被篡改项成为唯一失败原因。"""

    approval["duplicate_evidence_hash"] = _canonical_hash(approval["duplicate_evidence"])
    candidate.duplicate_evidence = copy.deepcopy(approval["duplicate_evidence"])


def _tamper_score(candidate, approval):
    approval["duplicate_evidence"]["similar_matches"][0]["similarity"] = 0.5
    _sync_snapshot(candidate, approval)


def _tamper_question_id(candidate, approval):
    approval["duplicate_evidence"]["similar_matches"][0]["question_id"] = "not-a-uuid"
    _sync_snapshot(candidate, approval)


def _tamper_kind(candidate, approval):
    approval["duplicate_kind"] = "must_review"


def _tamper_reason(candidate, approval):
    approval["duplicate_reason"] = "structural_conflict"


def _tamper_resolution(candidate, approval):
    approval["duplicate_resolution"] = "duplicate"


def _tamper_hash(candidate, approval):
    approval["duplicate_evidence_hash"] = "0" * 64


def _tamper_suggestion_only(candidate, approval):
    approval["duplicate_evidence"]["suggestion_only"] = False
    approval["duplicate_evidence_hash"] = _canonical_hash(approval["duplicate_evidence"])


def _tamper_other_match_key(candidate, approval):
    approval["duplicate_evidence"]["high_matches"] = [
        {"question_id": str(uuid.uuid4()), "similarity": 0.99}
    ]
    approval["duplicate_evidence_hash"] = _canonical_hash(approval["duplicate_evidence"])


def _tamper_candidate_evidence(candidate, approval):
    candidate.duplicate_evidence["reason"] = "duplicate"


@pytest.mark.parametrize(
    "tamper",
    [
        _tamper_score,
        _tamper_question_id,
        _tamper_kind,
        _tamper_reason,
        _tamper_resolution,
        _tamper_hash,
        _tamper_suggestion_only,
        _tamper_other_match_key,
        _tamper_candidate_evidence,
    ],
    ids=[
        "score-out-of-band",
        "question-id-not-uuid",
        "kind-mismatch",
        "reason-mismatch",
        "resolution-not-new",
        "evidence-hash-mismatch",
        "suggestion-only-cleared",
        "cross-kind-match-key",
        "candidate-evidence-changed",
    ],
)
def test_tampered_duplicate_approval_is_rejected(monkeypatch, tamper):
    """批准凭证与候选证据任一被改动都不能再重放为系统结论。"""

    _ai_passed(monkeypatch)
    job = _fake_job()
    candidate = _approved_candidate(job, _decision("similar"))
    approval = candidate.split_evidence["system_approval"]
    assert valid_system_decision(candidate, job) is True

    tamper(candidate, approval)
    assert recorded_ai_system_decision(candidate, job) is False
    assert valid_system_decision(candidate, job) is False


# ------------------------------------------------ 终审建题：证据保留（真实调用）


class _PublishDb:
    """只实现 publish_approved_candidate 用到的两个读方法。"""

    def __init__(self, question):
        self.question = question

    def scalar(self, statement):
        return None

    def get(self, model, identifier, **kwargs):
        return self.question


def _fake_publish(monkeypatch, calls: dict):
    def publish_candidate(db, **kwargs):
        calls.update(kwargs)
        return publishing.Publication(question_id=uuid.uuid4(), paper_question=None, created_question=True)

    monkeypatch.setattr(publishing, "publish_candidate", publish_candidate)


def test_final_publish_keeps_duplicate_evidence(monkeypatch):
    """终审建题把批准证据继续传给发布，不用默认 None 清空候选证据。"""

    _ai_passed(monkeypatch)
    job = _fake_job()
    candidate = _approved_candidate(job, _decision("structural_conflict"))
    snapshot = candidate.split_evidence["system_approval"]["duplicate_evidence"]
    calls: dict = {}
    _fake_publish(monkeypatch, calls)
    question = SimpleNamespace(
        reviewed_by=None, created_by=None, embedding_trace_id=None, reviewed_at=None
    )

    returned = publish_approved_candidate(_PublishDb(question), job, candidate)

    assert returned is question
    assert calls["kind"] == "active"
    assert calls["link_relation"] is False
    assert calls["duplicate_evidence"] == snapshot
    assert calls["system_approval"] == candidate.split_evidence["system_approval"]
    assert calls["human_approval"] is None
    assert candidate.duplicate_evidence == snapshot, "建题后批准证据仍需保留"
    assert candidate.duplicate_of_question_id is None
    assert valid_system_decision(candidate, job) is True


def test_human_approval_never_publishes_duplicate_evidence(monkeypatch):
    """人工凭证路径不转发相似证据，避免非 AI 通道绕过放行口径。"""

    job = _fake_job()
    candidate = _fake_candidate(job, status=CandidateStatus.approved, version=2)
    evidence = dict(candidate.split_evidence)
    evidence["human_approval"] = {
        "actor_user_id": str(USER_ID),
        "decision": "approve",
        "bundle_hash": evidence["bundle_hash"],
        "content_hash": evidence["content_hash"],
        "candidate_version": 1,
    }
    candidate.split_evidence = evidence
    candidate.duplicate_evidence = {
        "similar_matches": [{"question_id": str(uuid.uuid4()), "similarity": 0.95}],
        "reason": "similar",
        "suggestion_only": True,
    }
    calls: dict = {}
    _fake_publish(monkeypatch, calls)
    question = SimpleNamespace(
        reviewed_by=None, created_by=None, embedding_trace_id=None, reviewed_at=None
    )

    publish_approved_candidate(_PublishDb(question), job, candidate)

    assert calls["duplicate_evidence"] is None
    assert calls["human_approval"]["decision"] == "approve"
    assert calls["system_approval"] is None
