"""正式识别复核不得被自动审核或直接发布绕过。"""
from types import SimpleNamespace
from unittest.mock import Mock
import uuid

import pytest

from app.clients.split_constants import LAYOUT_PURPOSE, REVIEW_PURPOSE, VISION_PURPOSE
from app.models import CandidateStatus, QuestionType
from app.services.imports import recognition_execution
from app.services.imports.recognition import frozen_model_role, retired_recognition_error
from app.services.imports.review_mode import automatic_review_enabled
from app.services.questions.automatic_review import approve_automatically, valid_system_decision
from app.services.questions import publishing
from app.services.questions.source_review import (
    approval_blockers, content_hash_of, human_approval_payload, revoke_content_approval,
)
from app.utils.errors import BusinessError


@pytest.mark.parametrize("marker", [None, {}, {"schema": "recognition-review-v1"}, {"schema": "future"}])
def test_presence_of_review_namespace_fails_closed(marker):
    job = SimpleNamespace(stage_inputs={"pipeline_version": "mineru-region-v1", "review_mode": "automatic", "recognition_review": marker})
    assert not automatic_review_enabled(job)
    candidate = SimpleNamespace(status=CandidateStatus.approved, split_evidence={"system_approval": {"actor_role": "system"}})
    assert not valid_system_decision(candidate, job)
    db = Mock()
    with pytest.raises(BusinessError):
        approve_automatically(db, job, candidate, embedding_version="test", policy_version=1)
    assert not db.mock_calls


def test_old_automatic_route_unchanged():
    job = SimpleNamespace(stage_inputs={"pipeline_version": "mineru-region-v1", "review_mode": "automatic"})
    assert automatic_review_enabled(job)


@pytest.mark.parametrize("kind,system", [("active", {"actor_role": "system"}), ("provisional", None), ("duplicate", None), ("active", None)])
def test_direct_publisher_cannot_bypass_human_decision(monkeypatch, kind, system):
    job = SimpleNamespace(stage_inputs={"pipeline_version": "region-v1", "recognition_review": {"schema": "recognition-review-v1"}})
    monkeypatch.setattr(publishing, "_publish_job", lambda *_: job)
    from app.models import Paper

    db = Mock()
    db.get.return_value = SimpleNamespace(subject="math")
    paper_id = uuid.uuid4()
    candidate = SimpleNamespace(split_evidence={}, version=1)
    with pytest.raises(publishing.PublishingError):
        publishing.publish_candidate(db, candidate=candidate, paper_id=paper_id, job_id=uuid.uuid4(),
            kind=kind, system_approval=system, embedding_version=None)
    db.get.assert_called_once_with(Paper, paper_id, with_for_update=True, populate_existing=True)
    assert len(db.mock_calls) == 1


HASH = "ab" * 32


def _recognition_candidate(*, figures):
    """构造已冻结来源的实际候选：引用指向必需来源配图，figures 由调用方决定是否保留。"""
    artifact = str(uuid.uuid4())
    candidate = SimpleNamespace(
        id=uuid.uuid4(), import_job_id=uuid.uuid4(), question_type=QuestionType.subjective,
        stem_text="题干", options_json=None, answer_text=None, solution_text=None, formulas=None,
        figures=figures, version=2, status=CandidateStatus.review_required, hard_gate_failed=False,
        reviewed_by=None, reviewed_at=None, duplicate_of_question_id=None, duplicate_similarity=None,
        duplicate_evidence=None, embedding_status="pending",
        split_evidence={"recognition_review": {}, "review_policy": "two-human-gates-v1", "question_key": "q1",
                        "bundle_hash": HASH, "materials": {"image_sha256": [HASH]},
                        "figure_refs": [{"figure_id": "f1", "source_part_id": "p1", "artifact_id": artifact,
                                         "sha256": HASH, "kind": "figure", "role": "stem",
                                         "path": "/api/v1/imports/job/q1/f1"}],
                        "problems": []},
    )
    candidate.split_evidence["content_hash"] = content_hash_of(candidate)
    return candidate, artifact


def _source_material(artifact):
    return {"bundle_hash": HASH, "origin": "zjw",
            "parts": [{"part_id": "p1", "role": "figure", "asset": {"artifact_id": str(uuid.uuid4()), "sha256": HASH}}],
            "figure_assets": [{"figure_id": "f1", "source_part_id": "p1", "artifact_id": artifact,
                               "sha256": HASH, "kind": "figure", "path": "/api/v1/imports/job/q1/f1"}]}


def _gate(monkeypatch, artifact):
    material = _source_material(artifact)
    monkeypatch.setattr(recognition_execution, "current_material", lambda *_: material)
    monkeypatch.setattr(recognition_execution, "read_asset", lambda *args: b"source")
    return SimpleNamespace(stage_inputs={"recognition_review": {"schema": "recognition-review-v1"}})


@pytest.mark.parametrize("refs,figures", [
    (None, None),          # PATCH figures=[]：来源配图被清空
    ([], None),            # 冻结引用被整体删除
    (None, "replaced"),    # 换成同任务的其它图片
])
def test_recognition_source_gate_rejects_dropped_required_figure(monkeypatch, refs, figures):
    candidate, artifact = _recognition_candidate(figures=None)
    job = _gate(monkeypatch, artifact)
    candidate.split_evidence["figure_refs"] = candidate.split_evidence["figure_refs"] if refs is None else refs
    if figures == "replaced":
        candidate.figures = [{"artifact_id": str(uuid.uuid4()), "role": "stem",
                              "path": "/api/v1/question-candidates/x/figures/other"}]
    candidate.split_evidence["content_hash"] = content_hash_of(candidate)
    with pytest.raises(publishing.PublishingError):
        publishing._require_mineru_source(Mock(), job, candidate)


def test_recognition_source_gate_keeps_human_role_edits_and_dropped_marker(monkeypatch):
    """人工改配图角色仍可发布；figure_asset_missing 标记不能掩盖仍存在的引用。"""
    candidate, artifact = _recognition_candidate(figures=None)
    candidate.figures = [{"artifact_id": artifact, "role": "solution",
                          "path": f"/api/v1/question-candidates/x/figures/{artifact}"}]
    candidate.split_evidence["content_hash"] = content_hash_of(candidate)
    job = _gate(monkeypatch, artifact)
    publishing._require_mineru_source(Mock(), job, candidate)


def test_clearing_figures_marks_the_candidate_missing_but_keeps_the_figure_otherwise():
    cleared, artifact = _recognition_candidate(figures=None)
    revoke_content_approval(cleared)
    assert "figure_asset_missing" in cleared.split_evidence["problems"]
    assert approval_blockers(cleared) == ["figure_asset_missing"]
    assert cleared.hard_gate_failed
    kept, kept_artifact = _recognition_candidate(figures=None)
    kept.figures = [{"artifact_id": kept_artifact, "role": "solution",
                     "path": f"/api/v1/question-candidates/x/figures/{kept_artifact}"}]
    revoke_content_approval(kept)
    assert "figure_asset_missing" not in kept.split_evidence["problems"]
    assert not kept.hard_gate_failed


def test_direct_publish_cannot_ship_a_candidate_whose_source_figure_was_cleared(monkeypatch):
    """直接调用发布入口也必须拦住被清空的来源配图，而不是只靠编辑期标记。"""
    candidate, artifact = _recognition_candidate(figures=None)
    job = _gate(monkeypatch, artifact)
    monkeypatch.setattr(publishing, "_publish_job", lambda *_: job)
    approval = human_approval_payload(candidate, actor_user_id=uuid.uuid4(), decision="approve",
                                      bundle_hash=HASH, content_hash=candidate.split_evidence["content_hash"])
    with pytest.raises(publishing.PublishingError):
        publishing.publish_candidate(Mock(), candidate=candidate, paper_id=uuid.uuid4(), job_id=uuid.uuid4(),
                                     kind="active", embedding_version=None, human_approval=approval)


def test_layout_and_review_use_their_own_roles():
    """冻结的业务动作必须使用其角色，不得跨角色混用。"""
    snapshot = {
        "purpose": VISION_PURPOSE,
        "requested_purpose": LAYOUT_PURPOSE,
        "process_policy_version": 2,
        "provider_version": 5,
        "request_parameters": {},
    }
    assert frozen_model_role(snapshot, LAYOUT_PURPOSE) == VISION_PURPOSE
    with pytest.raises(BusinessError):
        frozen_model_role(snapshot, REVIEW_PURPOSE)


@pytest.mark.parametrize(
    "inputs",
    [
        {"recognition_review": {}},
        {"recognition_evaluation": True},
        {"layout_binding": {"purpose": LAYOUT_PURPOSE}},
    ],
)
def test_retired_pipeline_cannot_resume(inputs):
    """退役的识别快照不得再恢复执行。"""
    assert retired_recognition_error(inputs)
