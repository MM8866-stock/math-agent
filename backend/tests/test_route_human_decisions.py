"""新版分流保留人工结论；数据库和向量检索使用替身，发布逻辑保持真实。"""

from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
import uuid

import pytest

from app.models import (
    AuditEvent,
    CandidateStatus,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    QuestionCandidate,
    QuestionEmbedding,
    QuestionType,
)
from app.services.imports.recognition import PIPELINE_MINERU_REGION
from app.services.imports.stages import route
from app.services.questions.duplicate_matcher import DuplicateMatch
from app.services.questions.quality_router import ReviewPolicySnapshot
from app.services.questions.source_review import content_hash_of, remember_human_decision


class Rows(list):
    """列表子类替身，为查询结果补上 SQLAlchemy 的 all() 接口。"""
    def all(self):
        """返回当前行的浅拷贝列表，模拟查询结果集的 all()。"""
        return list(self)


class RoutingSession:
    """分流阶段的内存会话替身：固定返回任务与候选，记录新增审计事件与提交次数。"""
    def __init__(self, job, candidates):
        self.job = job
        self.candidates = candidates
        self.added = []
        self.commits = 0
        self.after_claim = None
        self.pending_refresh = None

    def get(self, model, ident, **_kwargs):
        """断言只按主键查询导入任务并返回该任务，其他查询视为非法。"""
        assert model is ImportJob
        assert ident == self.job.id
        return self.job

    def scalar(self, statement):
        """允许分流成功后尝试清理同卷历史纯失败任务，无试卷行时直接跳过。"""
        assert statement.column_descriptions[0]["entity"] is Paper
        return None

    def scalars(self, statement):
        """按查询实体返回候选或嵌入替身，命中刷新查询时先应用待刷新的审核结论。"""
        model = statement.column_descriptions[0]["entity"]
        if model is QuestionCandidate:
            # 模拟 expire_on_commit=False 的候选缓存；刷新查询才读到锁外已提交的审核。
            if self.pending_refresh and statement.get_execution_options().get("populate_existing"):
                self.pending_refresh()
                self.pending_refresh = None
            return Rows(self.candidates)
        assert model is QuestionEmbedding
        return Rows(SimpleNamespace(candidate_id=row.id, embedding=[1.0]) for row in self.candidates)

    def add(self, row):
        """断言分流只新增审计事件，不创建正式题或试卷关联。"""
        assert isinstance(row, AuditEvent), "分流不能自动创建正式题或试卷关联"
        self.added.append(row)

    def commit(self):
        """累计提交次数，首次提交后触发预设的锁外审核回调。"""
        self.commits += 1
        if self.commits == 1 and self.after_claim:
            self.after_claim()

    def rollback(self):
        """空实现的回滚，用于对齐会话协议。"""
        pass


@pytest.fixture
def routing(monkeypatch):
    """构造分流用例上下文：审核策略快照、一个运行中的导入任务与两条未审核候选。"""
    policy = ReviewPolicySnapshot(
        version=7,
        auto_approve_enabled=True,
        auto_approve_min_confidence=Decimal("0.9"),
        provisional_min_confidence=Decimal("0.6"),
        random_sample_rate=Decimal("0"),
    )
    job = ImportJob(
        id=uuid.uuid4(),
        paper_id=uuid.uuid4(),
        job_type=ImportJobType.initial_import,
        current_stage=ImportJobStage.routing,
        status=ImportJobStatus.running,
        cancel_requested=False,
        progress=Decimal("0.72"),
        stage_inputs={
            "pipeline_version": PIPELINE_MINERU_REGION,
            "embedding_binding_snapshot": {"embedding_version": "test-embedding"},
            "review_policy_snapshot": policy.to_state(),
        },
        stage_states={"embedding": {"status": "succeeded"}},
        stage_outputs={},
    )
    candidates = []
    for order in (1, 2):
        candidate = QuestionCandidate(
            id=uuid.uuid4(),
            import_job_id=job.id,
            source_order=order,
            question_type=QuestionType.subjective,
            stem_text="求 1 + 1 的值。",
            answer_text="2",
            confidence=Decimal("0.99"),
            hard_gate_failed=False,
            status=CandidateStatus.processing,
            version=3,
            split_evidence={
                "pipeline_version": PIPELINE_MINERU_REGION,
                "question_key": f"q{order}",
                "bundle_hash": "a" * 64,
            },
        )
        candidate.split_evidence["content_hash"] = content_hash_of(candidate)
        candidates.append(candidate)
    monkeypatch.setattr(route, "assert_embedding_namespace_readable", lambda *_args: None)
    monkeypatch.setattr(route, "_matches", lambda *_args, **_kwargs: [])
    return RoutingSession(job, candidates)


def _record_decision(candidate, decision):
    candidate.reviewed_by = uuid.uuid4()
    candidate.reviewed_at = datetime.now(timezone.utc)
    candidate.status = {
        "approve": CandidateStatus.approved,
        "reject": CandidateStatus.rejected,
        "duplicate": CandidateStatus.duplicate,
    }[decision]
    remember_human_decision(
        candidate,
        {
            "decision": decision,
            "actor_user_id": str(candidate.reviewed_by),
            "bundle_hash": candidate.split_evidence["bundle_hash"],
            "content_hash": candidate.split_evidence["content_hash"],
            # 审核提交会递增行版本，不能据此否定未变内容的既有结论。
            "candidate_version": candidate.version - 1,
        },
        published_question_id=uuid.uuid4() if decision == "approve" else None,
    )
    if decision == "duplicate":
        candidate.duplicate_of_question_id = uuid.uuid4()
        candidate.duplicate_similarity = Decimal("1")
    candidate.duplicate_evidence = {"review_link": decision == "duplicate", "suggestion_only": False}


def _review_state(candidate):
    return deepcopy({
        name: getattr(candidate, name)
        for name in (
            "status", "version", "split_evidence", "reviewed_by", "reviewed_at",
            "duplicate_of_question_id", "duplicate_similarity", "duplicate_evidence",
        )
    })


@pytest.mark.parametrize("decision", ["approve", "reject", "duplicate"])
@pytest.mark.parametrize("job_type", [ImportJobType.initial_import, ImportJobType.reparse])
def test_route_preserves_current_human_decision_and_only_routes_unreviewed(routing, decision, job_type):
    """验证分流保留已有人工结论，只对未审核候选给建议，且重复执行结果稳定。"""
    routing.job.job_type = job_type
    reviewed, unreviewed = routing.candidates
    _record_decision(reviewed, decision)
    before = _review_state(reviewed)

    assert route.run_route(routing, routing.job.id) == routing.candidates

    assert _review_state(reviewed) == before
    assert unreviewed.status is CandidateStatus.review_required
    assert unreviewed.duplicate_evidence["suggestion_only"] is True
    assert routing.job.stage_outputs["routing"] == {
        "candidate_count": 2,
        "review_required_count": 1,
        "created_count": int(decision == "approve"),
        "duplicate_count": int(decision == "duplicate"),
        "review_policy_version": 7,
        "relations": None,
        "release": "pending_question_review",
    }
    assert routing.job.stage_states["routing"]["status"] == "succeeded"
    assert all(event.candidate_id != reviewed.id for event in routing.added)
    events = list(routing.added)
    assert route.run_route(routing, routing.job.id) == routing.candidates
    assert _review_state(reviewed) == before
    assert routing.added == events


@pytest.mark.parametrize("decision", ["approve", "reject", "duplicate"])
@pytest.mark.parametrize("invalid", ["absent", "bundle_hash", "content_hash", "missing_hashes", "no_actor", "unknown_decision"])
def test_route_requires_a_current_human_decision_not_just_terminal_status(routing, decision, invalid):
    """验证人工结论需决策、来源包与内容哈希及审核人全部匹配才算有效，否则退回待复核。"""
    candidate = routing.candidates[0]
    _record_decision(candidate, decision)
    evidence = candidate.split_evidence
    if invalid == "absent":
        evidence.pop("human_approval")
    elif invalid == "bundle_hash":
        evidence["bundle_hash"] = "b" * 64
    elif invalid == "content_hash":
        candidate.answer_text = "人工修改后的答案"
        evidence["content_hash"] = content_hash_of(candidate)
    elif invalid == "missing_hashes":
        for key in ("bundle_hash", "content_hash"):
            evidence.pop(key)
            evidence["human_approval"].pop(key)
    elif invalid == "no_actor":
        evidence["human_approval"].pop("actor_user_id")
    else:
        evidence["human_approval"]["decision"] = "auto_approve"

    route.run_route(routing, routing.job.id)

    assert all(row.status is CandidateStatus.review_required for row in routing.candidates)
    assert routing.job.stage_outputs["routing"]["review_required_count"] == 2
    assert routing.job.stage_outputs["routing"]["relations"] is None


@pytest.mark.parametrize("suggestion", ["active", "provisional", "review_required", "duplicate", "must_review"])
def test_route_suggestions_without_human_decisions_never_create_relations(routing, monkeypatch, suggestion):
    """验证只有相似度建议、没有人工结论时一律待复核且不建立题目关联。"""
    if suggestion in {"duplicate", "must_review"}:
        candidate = routing.candidates[0]
        target = SimpleNamespace(
            question_type=candidate.question_type,
            stem_text=candidate.stem_text,
            options_json=candidate.options_json,
            formulas=candidate.formulas,
            answer_text="3" if suggestion == "must_review" else candidate.answer_text,
        )
        match = DuplicateMatch(uuid.uuid4(), 1.0, target)
        monkeypatch.setattr(route, "_matches", lambda *_args, **_kwargs: [match])
    else:
        for candidate in routing.candidates:
            candidate.confidence = {"active": Decimal("0.99"), "provisional": Decimal("0.7"), "review_required": Decimal("0.4")}[suggestion]

    route.run_route(routing, routing.job.id)

    for candidate in routing.candidates:
        assert candidate.status is CandidateStatus.review_required
        assert candidate.duplicate_evidence["suggestion_only"] is True
        assert candidate.duplicate_of_question_id is None
        assert "human_approval" not in candidate.split_evidence
    assert routing.job.stage_outputs["routing"]["relations"] is None


def test_route_refreshes_human_decision_committed_after_claim(routing):
    """验证分流在抢占任务后刷新锁外提交的人工结论，并按该结论计入创建数。"""
    reviewed, unreviewed = routing.candidates

    def commit_review():
        routing.pending_refresh = lambda: _record_decision(reviewed, "approve")

    routing.after_claim = commit_review

    route.run_route(routing, routing.job.id)

    assert reviewed.status is CandidateStatus.approved
    assert reviewed.split_evidence["human_approval"]["decision"] == "approve"
    assert reviewed.reviewed_by is not None
    assert unreviewed.status is CandidateStatus.review_required
    assert routing.job.stage_outputs["routing"]["created_count"] == 1
    assert routing.job.stage_outputs["routing"]["relations"] is None


def test_route_skips_duplicate_matching_when_duplicate_detection_disabled(routing, monkeypatch):
    """验证关闭重复判定时分流跳过相似检索并按新题放行，不产出重复建议。"""
    routing.job.stage_inputs = {
        **routing.job.stage_inputs,
        "review_policy_snapshot": {
            **routing.job.stage_inputs["review_policy_snapshot"],
            "duplicate_detection_enabled": False,
        },
    }
    monkeypatch.setattr(
        route,
        "assert_embedding_namespace_readable",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("should not check namespace")),
    )
    monkeypatch.setattr(
        route,
        "_matches",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("should not run ANN matches")),
    )

    route.run_route(routing, routing.job.id)

    for candidate in routing.candidates:
        assert candidate.status is CandidateStatus.review_required
        assert candidate.duplicate_of_question_id is None
        assert candidate.duplicate_evidence["reason"] == "auto_approved"
        assert "similar_matches" not in candidate.duplicate_evidence
        assert "suggested_question_id" not in candidate.duplicate_evidence


def test_route_preserves_quarantined_namespace_error(monkeypatch):
    """校验路由保留隔离命名空间错误并标记为不可重试。"""
    from app.services.imports.stages.prepare_pdf import ImportStageError
    from app.services.questions.embeddings import (
        EMBEDDING_NAMESPACE_QUARANTINED,
        EmbeddingRepositoryError,
    )

    attempt = SimpleNamespace(job_id="job-id")
    failed = []
    monkeypatch.setattr(route, "_claim", lambda _db, _job_id: attempt)
    monkeypatch.setattr(
        route,
        "_publish",
        lambda _db, _attempt: (_ for _ in ()).throw(
            EmbeddingRepositoryError(
                "embedding namespace is quarantined; reprocess after repair completes",
                code=EMBEDDING_NAMESPACE_QUARANTINED,
                retryable=False,
            )
        ),
    )
    monkeypatch.setattr(
        route,
        "_fail_current",
        lambda _db, _attempt, error: failed.append(error),
    )

    with pytest.raises(ImportStageError) as raised:
        route.run_route(object(), "job-id")

    assert raised.value.code == EMBEDDING_NAMESPACE_QUARANTINED
    assert raised.value.retryable is False
    assert failed == [raised.value]
