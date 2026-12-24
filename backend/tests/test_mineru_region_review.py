"""第二次人工闸门：摘要、批量批准和正式关系替换。"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import fitz
import pytest
from pydantic import ValidationError

from app.api.reviews import batch_repairs_unchecked_content
from app.models import (
    AuditEvent,
    CandidateStatus,
    ImportJob,
    ImportJobStatus,
    Paper,
    PaperQuestion,
    QuestionCandidate,
)
from app.schemas.candidates import FigureSupplement, ReviewAction, ReviewBatchItem
from app.services.imports.mineru_reuse_content import (
    ReuseUnavailable,
    extract_content,
    prepare_layout,
)
from app.services.imports.recognition import PIPELINE_MINERU_REGION, REUSE_POLICY
from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION, REUSE_VERSION
from app.services.questions import regeneration
from app.services.questions.source_review import (
    approval_blockers,
    assert_review_tokens,
    content_hash_of,
    finalize_reviewed_import,
    revoke_content_approval,
)
from app.utils.errors import BusinessError, ErrorCode


HASH = "ab" * 32
OTHER = "cd" * 32


class Memory:
    """内存假会话：按模型分组返回预置行，并记录加锁、新增与删除。"""
    def __init__(self, groups, *, pending_counts):
        self.groups = groups
        self.new, self.dirty = [], []
        self.pending_counts = pending_counts
        self.added = []
        self.deleted = []

    def get(self, model, ident, with_for_update=False, populate_existing=False, **_kwargs):
        """按模型与主键取行，并记录 populate_existing 调用。"""
        del with_for_update
        self.locked = getattr(self, "locked", [])
        self.locked.append(populate_existing)
        values = self.groups.get(model, {})
        if isinstance(values, dict):
            return values.get(ident)
        return None

    def execute(self, statement):
        # 终审先查 (明确待审数, 需验证系统凭证数)；只接受这条只读聚合，不能吞掉写操作。
        assert statement.is_select and len(statement.column_descriptions) == 2
        assert statement.get_final_froms() == [QuestionCandidate.__table__]
        return SimpleNamespace(one=lambda: self.pending_counts)

    def scalars(self, statement):
        """按语句主体返回预置的行集合。"""
        entity = statement.column_descriptions[0]["entity"]
        values = self.groups.get(entity, [])
        rows = list(values.values()) if isinstance(values, dict) else list(values)

        return SimpleNamespace(all=lambda: rows)

    def add(self, obj):
        """记录新增对象。"""
        self.added.append(obj)

    def delete(self, obj):
        """记录待删除对象。"""
        self.deleted.append(obj)

    def flush(self):
        """空实现，模拟 flush 无副作用。"""
        return None


def _candidate(**overrides):
    evidence = {
        "pipeline_version": PIPELINE_MINERU_REGION,
        "bundle_hash": HASH,
        "content_hash": OTHER,
        "question_key": "q1",
        "problems": [],
        "figure_refs": [],
    }
    evidence.update(overrides.pop("evidence", {}))
    candidate = SimpleNamespace(
        id=uuid.uuid4(),
        import_job_id=uuid.uuid4(),
        source_order=1,
        status=CandidateStatus.review_required,
        reviewed_by=None,
        reviewed_at=None,
        question_type="subjective",
        stem_text="题干",
        options_json=None,
        answer_text="",
        solution_text="",
        formulas=None,
        figures=None,
        split_evidence=evidence,
        duplicate_of_question_id=None,
        duplicate_similarity=None,
        duplicate_evidence=None,
        embedding_status="ready",
        hard_gate_failed=False,
        version=2,
    )
    for key, value in overrides.items():
        setattr(candidate, key, value)
    candidate.split_evidence["content_hash"] = content_hash_of(candidate)
    return candidate


def test_history_can_omit_hashes_but_new_pipeline_must_match():
    """确认历史候选可缺哈希，新流水线候选必须匹配修订与哈希。"""
    legacy = SimpleNamespace(split_evidence={"rule": "numbered_heading"})
    assert_review_tokens(legacy, None, None)
    current = _candidate()
    assert_review_tokens(current, HASH, current.split_evidence["content_hash"])
    with pytest.raises(BusinessError) as mismatch:
        assert_review_tokens(current, OTHER, current.split_evidence["content_hash"])
    assert mismatch.value.code is ErrorCode.VERSION_CONFLICT
    ReviewAction(version=1)
    ReviewBatchItem(id=uuid.uuid4(), version=1, bundle_hash=HASH, content_hash=OTHER)
    with pytest.raises(ValidationError):
        ReviewAction(version=1, bundle_hash="short")
    FigureSupplement(
        version=1,
        source_part_id="p1",
        rect=[0, 0, 1, 1],
        reason="补图",
        bundle_hash=HASH,
    )


def test_batch_does_not_silently_repair_unchecked_mineru_content():
    """确认批量修复不会静默改写未经校验的 MinerU 内容。"""
    mineru = _candidate()
    legacy = SimpleNamespace(split_evidence={"content_markdown": "原文"})
    assert batch_repairs_unchecked_content(mineru) is False
    assert batch_repairs_unchecked_content(legacy) is True


def test_structural_edit_revokes_approval_but_keeps_the_edit():
    """确认结构性编辑撤销人工批准但保留编辑内容并更新内容哈希。"""
    candidate = _candidate(
        status=CandidateStatus.approved,
        reviewed_by=uuid.uuid4(),
        reviewed_at=datetime.now(timezone.utc),
        duplicate_of_question_id=uuid.uuid4(),
        duplicate_evidence={"suggestion_only": True},
        evidence={
            "human_approval": {"decision": "approve"},
            "published_question_id": str(uuid.uuid4()),
        },
    )
    candidate.stem_text = "人工改过的题干"
    revoke_content_approval(candidate)
    assert candidate.stem_text == "人工改过的题干"
    assert candidate.status is CandidateStatus.review_required
    assert candidate.reviewed_by is None
    assert candidate.duplicate_of_question_id is None
    assert "human_approval" not in candidate.split_evidence
    assert candidate.split_evidence["content_hash"] == content_hash_of(candidate)


def test_missing_figure_blocks_approval_even_with_a_stem():
    """确认配图缺失即使题干完整也会阻断批准。"""
    candidate = _candidate(
        evidence={"problems": ["figure_asset_missing"], "figure_refs": [{"figure_id": "f"}]}
    )
    assert approval_blockers(candidate) == ["figure_asset_missing"]


def _job(paper):
    return SimpleNamespace(
        id=uuid.uuid4(),
        paper_id=paper.id,
        stage_inputs={"pipeline_version": PIPELINE_MINERU_REGION},
        stage_outputs={"question_review": {"status": "awaiting"}},
        stage_states={},
        status=ImportJobStatus.succeeded,
        finished_at=None,
        progress=1,
    )


def test_finalize_does_not_replace_relations_before_every_decision():
    """确认存在未决候选时不替换试卷关系，保持等待状态。"""
    paper = SimpleNamespace(id=uuid.uuid4(), current_result_job_id=uuid.uuid4())
    job = _job(paper)
    pending = _candidate(import_job_id=job.id)
    done = _candidate(
        import_job_id=job.id,
        source_order=2,
        status=CandidateStatus.rejected,
        reviewed_by=uuid.uuid4(),
    )
    relation = SimpleNamespace(id=uuid.uuid4())
    db = Memory(
        {
            ImportJob: {job.id: job},
            Paper: {paper.id: paper},
            QuestionCandidate: [pending, done],
            PaperQuestion: [relation],
        },
        pending_counts=(1, 0),
    )
    result = finalize_reviewed_import(db, job.id)
    assert result == {"status": "awaiting", "pending": 1}
    assert db.deleted == []
    assert paper.current_result_job_id != job.id


def test_all_rejections_stay_partial_and_keep_the_official_result(monkeypatch):
    """确认全部拒绝时任务保持部分完成并保留原正式结果，重复调用幂等。"""
    locked = []
    monkeypatch.setattr(
        "app.services.questions.source_review.lock_import_identity",
        lambda db, candidates: locked.extend(row.id for row in candidates),
    )
    official = uuid.uuid4()
    paper = SimpleNamespace(id=uuid.uuid4(), current_result_job_id=official)
    job = _job(paper)
    actor = uuid.uuid4()
    rejected = _candidate(
        import_job_id=job.id,
        status=CandidateStatus.rejected,
        reviewed_by=actor,
    )
    relation = SimpleNamespace(id=uuid.uuid4())
    db = Memory(
        {
            ImportJob: {job.id: job},
            Paper: {paper.id: paper},
            QuestionCandidate: [rejected],
            PaperQuestion: [relation],
        },
        pending_counts=(0, 0),
    )
    result = finalize_reviewed_import(db, job.id)
    assert locked == [rejected.id]
    assert result == {
        "status": "rejected",
        "partial": True,
        "published_count": 0,
        "rejected_count": 1,
    }
    assert paper.current_result_job_id == official
    assert db.deleted == []
    assert job.stage_outputs["question_review"]["current_result_replaced"] is False
    assert any(
        isinstance(item, AuditEvent) and item.action == "import.question_review_rejected"
        for item in db.added
    )
    assert db.locked
    assert all(db.locked)
    again = finalize_reviewed_import(db, job.id)
    assert again["status"] == "rejected"
    assert sum(isinstance(item, AuditEvent) for item in db.added) == 1
    assert job.stage_states["question_review"]["status"] == "succeeded"


def test_reviewable_clause_keeps_pending_and_awaiting_results():
    """确认可审核查询条件只覆盖待处理与等待状态，并正确映射审核状态。"""
    from sqlalchemy.dialects import postgresql

    from app.services.imports.stages.route import pending_question_review_status
    from app.services.questions.source_review import reviewable_job_clause

    sql = str(
        reviewable_job_clause().compile(
            dialect=postgresql.dialect(),
            compile_kwargs={"literal_binds": True},
        )
    )
    assert "pending" in sql
    assert "awaiting" in sql
    assert "succeeded" in sql
    assert "ai_review" in sql
    assert "finalized" not in sql
    assert pending_question_review_status({"status": "finalized"}) == "finalized"
    assert pending_question_review_status({"status": "rejected"}) == "rejected"
    assert pending_question_review_status({"status": "awaiting"}) == "pending"
    assert pending_question_review_status(None) == "pending"


def test_two_actors_cannot_cross_read_or_change_unpublished_jobs():
    """确认两个用户不能交叉读取或修改对方未发布的审核任务，管理员可代为处理。"""
    from app.api.dependencies import Identity, UserRole
    from app.models import ImportJobType

    from app.services.questions.source_review import assert_mineru_actor

    owner = Identity(user_id=uuid.uuid4(), role=UserRole.user)
    other = Identity(user_id=uuid.uuid4(), role=UserRole.user)
    admin = Identity(user_id=uuid.uuid4(), role=UserRole.admin)

    class Batches:
        def __init__(self, created_by):
            self.batch = SimpleNamespace(created_by=created_by)

        def get(self, model, _ident, **_kwargs):
            if getattr(model, "__name__", "") == "ImportBatch":
                return self.batch
            return None

    def job_for(kind):
        return SimpleNamespace(
            job_type=kind,
            batch_id=uuid.uuid4(),
            stage_inputs={"pipeline_version": PIPELINE_MINERU_REGION},
        )

    own = job_for(ImportJobType.initial_import)
    theirs = job_for(ImportJobType.initial_import)
    assert_mineru_actor(Batches(owner.user_id), own, owner)
    assert_mineru_actor(Batches(other.user_id), theirs, other)
    assert_mineru_actor(Batches(owner.user_id), own, admin)
    with pytest.raises(BusinessError) as denied_read:
        assert_mineru_actor(Batches(owner.user_id), own, other)
    with pytest.raises(BusinessError) as denied_write:
        assert_mineru_actor(Batches(other.user_id), theirs, owner)
    assert denied_read.value.code is ErrorCode.PERMISSION_DENIED
    assert denied_write.value.code is ErrorCode.PERMISSION_DENIED
    reprocess = job_for(ImportJobType.reparse)
    with pytest.raises(BusinessError):
        assert_mineru_actor(Batches(owner.user_id), reprocess, owner)
    assert_mineru_actor(Batches(owner.user_id), reprocess, admin)


def test_unlocated_formula_survives_row_split_as_unavailable_source():
    with fitz.open() as doc:
        doc.new_page(width=100, height=100)
        pdf = doc.tobytes()
    block = {
        "type": "text",
        "bbox": [10, 10, 60, 60],
        "lines": [
            {
                "spans": [
                    {"type": "text", "bbox": [10, 10, 40, 20], "content": "1. 已知"},
                    {"type": "inline_equation", "content": "x^2+1=0"},
                    {"type": "text", "bbox": [10, 50, 40, 60], "content": "求根"},
                ]
            }
        ],
    }
    raw = {
        "_version_name": "3.4.4",
        "_backend": "hybrid",
        "pdf_info": [
            {
                "page_idx": 0,
                "page_size": [100, 100],
                "para_blocks": [block],
                "preproc_blocks": [block],
                "discarded_blocks": [],
            }
        ],
    }
    prepared = prepare_layout(raw, pdf)
    assert len(prepared["by_id"]) == 2
    bundle = {
        "question_key": "q1",
        "parts": [
            {
                "part_id": "p1",
                "page_no": 1,
                "rect": [90, 90, 610, 610],
                "role": "question",
                "block_ids": list(prepared["by_id"]),
            }
        ],
        "figure_assets": [],
    }
    with pytest.raises(ReuseUnavailable) as error:
        extract_content(bundle, prepared)
    assert not error.value.recrop
    assert error.value.code == "REUSE_CONTENT_UNMAPPED"


def _reuse_candidate():
    return SimpleNamespace(
        id=uuid.uuid4(),
        import_job_id=uuid.uuid4(),
        status=CandidateStatus.rejected,
        source_order=1,
        stem_text="原题",
        answer_text="",
        solution_text="",
        version=4,
        reviewed_by=uuid.uuid4(),
        split_evidence={
            "bundle_hash": "bundle-hash",
            "content_hash": "content-hash",
            "reuse": {"status": "needs_recrop"},
        },
    )


def _reuse_job(version):
    return SimpleNamespace(
        status=ImportJobStatus.succeeded,
        stage_states={"routing": {"status": "awaiting_human_review"}},
        stage_inputs={
            "pipeline_version": "mineru-region-v1",
            "reuse_policy": REUSE_POLICY,
            "reuse_extraction_version": version,
        },
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("operation", [None, uuid.UUID(int=1)])
async def test_all_regeneration_entrypoints_reject_known_incomplete_crop(monkeypatch, operation):
    candidate = _reuse_candidate()
    db = SimpleNamespace(get=AsyncMock(return_value=_reuse_job(BLOCK_FIELDS_VERSION)))
    monkeypatch.setattr(regeneration, "is_active_candidate", lambda row: True)

    def later_validation(*args):
        pytest.fail("known incomplete crop passed the source guard")

    monkeypatch.setattr(regeneration, "assert_review_tokens", later_validation)
    with pytest.raises(BusinessError, match="须先退回裁剪"):
        await regeneration.queue_regeneration(
            db, candidate, SimpleNamespace(), reparse_operation=operation
        )
    assert "regeneration" not in candidate.split_evidence


def test_already_queued_repair_cannot_parse_incomplete_crop():
    candidate = _reuse_candidate()
    with pytest.raises(BusinessError, match="须先退回裁剪"):
        regeneration.recognize_repair(
            SimpleNamespace(), _reuse_job(BLOCK_FIELDS_VERSION), {}, 1, "补全题干", candidate
        )


def test_retired_spans_reuse_job_cannot_run_repair():
    """confirmed-spans-v1 已退役：已排队的旧修复操作在任何 MinerU 或模型调用前被拒绝。"""
    candidate = _reuse_candidate()
    with pytest.raises(BusinessError, match="confirmed-spans-v1"):
        regeneration.recognize_repair(
            SimpleNamespace(), _reuse_job(REUSE_VERSION), {}, 1, "补全题干", candidate
        )


def test_historical_mineru_reparse_operation_cannot_switch_to_block_assembly():
    """历史 mineru_reparse 操作来自旧单题 MinerU 兜底；v2 组装必须显式拒绝执行它。"""
    candidate = _reuse_candidate()
    candidate.split_evidence = {
        "reuse": {"status": "whole_reused"},
        "regeneration": {"kind": "mineru_reparse", "id": str(uuid.uuid4())},
    }
    with pytest.raises(BusinessError, match="历史 MinerU 重解析操作不能切换为程序组装"):
        regeneration.recognize_repair(
            SimpleNamespace(), _reuse_job(BLOCK_FIELDS_VERSION), {}, 1, "补全题干", candidate
        )


@pytest.mark.parametrize("invalid", [None, "version", "actor", "content"])
def test_reuse_rejection_advice_carries_only_a_still_valid_review(invalid):
    candidate = _reuse_candidate()
    digest = content_hash_of(candidate)
    candidate.split_evidence = {
        "reuse_policy": REUSE_POLICY,
        "bundle_hash": "bundle",
        "content_hash": digest,
        "human_approval": {
            "decision": "reject",
            "actor_user_id": str(candidate.reviewed_by),
            "result_version": candidate.version,
            "bundle_hash": "bundle",
            "content_hash": digest,
        },
    }
    approval = candidate.split_evidence["human_approval"]
    if invalid == "version":
        approval["result_version"] -= 1
    elif invalid == "actor":
        approval["actor_user_id"] = str(uuid.uuid4())
    elif invalid == "content":
        candidate.stem_text = "正文已变"
    before = approval["result_version"]
    regeneration.store_rejection_advice(candidate, "重新措辞的审核建议")
    assert candidate.split_evidence["human_approval"]["result_version"] == (
        candidate.version + 1 if invalid is None else before
    )
    assert candidate.split_evidence["rejection_reason"] == "重新措辞的审核建议"

