"""在旧任务内重放指定候选的独立二审，不改变其余题的审批依据。"""

from copy import deepcopy

import pytest
from sqlalchemy import select

from app.models import AuditEvent, CandidateStatus, ImportJobStage, ImportJobStatus, PaperQuestion, QuestionSolutionSource
from app.services.imports import ai_review
from app.services.imports.ai_review_contract import canonical_hash
from app.services.imports.stages.route import DuplicateDecision
from app.services.questions.automatic_review import approve_automatically, automatic_candidate_problem, valid_system_decision
from app.services.questions.source_review import finalize_reviewed_import
from app.utils.errors import BusinessError
from tests.test_ai_review_engine import _verify_ok
from tests.test_ai_review_zjw_flow import _embed_and_route, _zjw_v7_response
from tests.test_zjw_reference_review import POLICY, _extract, _gate, _observation, _verified, frozen as frozen
from tests.test_zjw_solution_batches import db as db
from tests.test_zjw_solution_mineru import _block


def _mark(job, *rows):
    states = deepcopy(job.stage_states)
    for row in rows:
        states["ai_review"]["questions"][str(row.id)]["verified_replay"] = {
            "policy": POLICY, "candidate_id": str(row.id), "job_id": str(job.id),
            "base_config_fingerprint": ai_review._configuration(job.stage_inputs),
            "record_hash": canonical_hash(row.split_evidence["ai_review"]),
        }
    job.stage_states = states


@pytest.fixture
def mixed(db, frozen, monkeypatch):
    legacy = deepcopy(frozen)
    legacy["ai_review"].pop("resolution_policy")
    job, (repair, no_graph, sibling) = _extract(
        db, monkeypatch, legacy, [_block("text", 0), _block("text", 2)], 3,
    )

    def review(request):
        fields = {}
        if request["candidate_id"] == str(repair.id):
            if request["source_context"].get("resolution_policy") == POLICY:
                fields = _observation("answer_text", value="43")
            else:
                fields = _observation("answer_text", problem="ambiguous")
        return _zjw_v7_response(request, **fields)

    ai_review.run_ai_review(db, job.id, reviewer=review, post_repair_verifier=_verify_ok)
    _embed_and_route(db, job.id)
    db.expire_all()
    assert valid_system_decision(sibling, job)
    assert repair.status is no_graph.status is CandidateStatus.review_required
    assert no_graph.split_evidence["solution_figure_detection"]["reason"] == "missing_page_evidence"
    original_inputs, original_states = deepcopy(job.stage_inputs), deepcopy(job.stage_states)
    untouched = deepcopy(sibling.split_evidence)
    # 在隔离夹具中按新策略产生完整双审记录。已批准题不参与复核。
    job.stage_inputs = {**original_inputs, "ai_review": frozen["ai_review"]}
    job.status, job.current_stage = ImportJobStatus.running, ImportJobStage.embedding
    evidence = deepcopy(no_graph.split_evidence)
    assert evidence.pop("requires_human_review") is True
    no_graph.split_evidence = evidence
    db.commit()
    ai_review.run_ai_review(db, job.id, reviewer=review, post_repair_verifier=_verified)
    db.expire_all()
    assert all(ai_review.current_ai_review_passed(row, job) for row in (repair, no_graph))
    assert repair.answer_text == "43" and not no_graph.hard_gate_failed
    assert sibling.split_evidence == untouched
    job.stage_inputs, job.stage_states = original_inputs, original_states
    job.status, job.current_stage = ImportJobStatus.succeeded, ImportJobStage.routing
    assert not ai_review.current_ai_review_passed(repair, job)
    assert valid_system_decision(sibling, job)
    _mark(job, repair, no_graph)
    db.commit()
    db.expire_all()
    return job, repair, no_graph, sibling


def test_selected_replay_publishes_with_legacy_approval(db, mixed):
    job, repair, no_graph, sibling = mixed
    frozen_inputs = deepcopy(job.stage_inputs)
    original = deepcopy(sibling.split_evidence)
    versions = {sibling.id: sibling.version}
    for row in (repair, no_graph):
        assert ai_review.current_ai_review_passed(row, job)
        assert row.split_evidence["ai_review"]["_history"][-1]["status"] == "needs_review"
        assert _gate(row, job) is None
        old_suggestion = deepcopy(row.duplicate_evidence)
        assert old_suggestion["automatic_review"]["status"] == "needs_review"
        before = row.version
        approve_automatically(
            db, job, row, embedding_version=job.stage_inputs["embedding_binding_snapshot"]["embedding_version"],
            policy_version=job.stage_inputs["review_policy_snapshot"]["version"], duplicate=DuplicateDecision(kind="new"),
        )
        assert valid_system_decision(row, job)
        assert row.duplicate_evidence is None
        assert row.version == before + 1
        versions[row.id] = row.version
        audit = db.scalars(select(AuditEvent).where(
            AuditEvent.action == "review.auto_approved", AuditEvent.candidate_id == row.id,
        )).one()
        assert audit.actor_role == "system"
        assert audit.evidence["previous_duplicate_evidence"] == old_suggestion
    assert sibling.split_evidence == original
    result = finalize_reviewed_import(db, job.id)
    assert result["status"] == "finalized" and result["automatic_count"] == result["published_count"] == 3
    db.commit()
    db.expire_all()
    assert job.stage_inputs == frozen_inputs
    assert sibling.split_evidence == original
    ids = {repair.id, no_graph.id, sibling.id}
    links = db.scalars(select(PaperQuestion).where(PaperQuestion.paper_id == job.paper_id)).all()
    assert {link.candidate_id for link in links} == ids
    assert all(link.source_evidence["review_mode"] == "system" for link in links)
    assert set(db.scalars(select(QuestionSolutionSource.candidate_id))) == ids
    for row in (repair, no_graph, sibling):
        assert row.version == versions[row.id] == row.split_evidence["system_approval"]["result_version"]
        assert valid_system_decision(row, job)
        assert row.reviewed_by is None and not row.split_evidence.get("human_approval")
    assert finalize_reviewed_import(db, job.id)["automatic_count"] == 3
    assert set(db.scalars(select(PaperQuestion.id))) == {link.id for link in links}


def test_replay_cannot_promote_a_primary_only_receipt(db, frozen, monkeypatch):
    job, [row] = _extract(db, monkeypatch, frozen, [_block("text", 0)])
    ai_review.run_ai_review(db, job.id, reviewer=_zjw_v7_response)
    db.expire_all()
    assert ai_review.current_ai_review_passed(row, job)
    assert not row.split_evidence["ai_review"].get("post_repair_verification")
    legacy = deepcopy(job.stage_inputs)
    legacy["ai_review"].pop("resolution_policy")
    job.stage_inputs = legacy
    _mark(job, row)
    assert not ai_review.current_ai_review_passed(row, job)
    assert _gate(row, job)


def test_replay_does_not_clear_duplicate_matches_or_other_routing_evidence(db, mixed):
    job, target, other, _ = mixed
    original = deepcopy(target.duplicate_evidence)
    assert _gate(target, job) is None
    for suggestion, score, decision in [
        ({**original, "high_matches": [{"question_id": str(other.id)}]}, None, DuplicateDecision(kind="new")),
        (original, 0.99, DuplicateDecision(kind="new")),
        (original, None, DuplicateDecision(kind="new", question_id=other.id)),
        (original, None, DuplicateDecision(kind="new", evidence={"matches": [str(other.id)]})),
    ]:
        target.duplicate_evidence, target.duplicate_similarity = deepcopy(suggestion), score
        assert automatic_candidate_problem(target, decision, None, job=job) == "duplicate_requires_review"
        with pytest.raises(BusinessError):
            approve_automatically(
                db, job, target, embedding_version=job.stage_inputs["embedding_binding_snapshot"]["embedding_version"],
                policy_version=job.stage_inputs["review_policy_snapshot"]["version"], duplicate=decision,
            )
        assert target.duplicate_evidence == suggestion and target.status is CandidateStatus.review_required


def test_replay_rejects_changed_authority_content_or_proof(mixed):
    job, target, other, sibling = mixed
    assert ai_review.current_ai_review_passed(target, job)
    original_states, original_inputs = job.stage_states, job.stage_inputs
    evidence, answer = target.split_evidence, target.answer_text
    for change in (
        "missing", "policy", "candidate_id", "job_id", "record_hash", "base_config_fingerprint",
        "history", "unverified", "missing_second", "no_images", "human", "changed_answer", "changed_config",
    ):
        job.stage_states, job.stage_inputs = deepcopy(original_states), deepcopy(original_inputs)
        target.split_evidence, target.answer_text = deepcopy(evidence), answer
        entry = job.stage_states["ai_review"]["questions"][str(target.id)]
        marker = entry["verified_replay"]
        record = target.split_evidence["ai_review"]
        if change in marker:
            marker[change] = str(other.id)
        elif change == "missing":
            entry.pop("verified_replay")
        elif change == "changed_answer":
            target.answer_text = "44"
        elif change == "changed_config":
            job.stage_inputs["ai_review"]["secondary_review"]["config_version"] += 1
        elif change == "history":
            record["_history"].clear()
        elif change == "human":
            target.split_evidence["human_content_edited"] = True
        else:
            # 即使摘要与篡改后的记录相符，也必须重验二审原文和送审图。
            if change == "unverified":
                record["post_repair_verification"]["verified"] = False
            elif change == "no_images":
                record["_attempts"][-1]["raw_result"]["inspected_image_ids"] = []
            else:
                record["_attempts"].pop()
            marker["record_hash"] = canonical_hash(record)
        assert not ai_review.current_ai_review_passed(target, job), change
        assert _gate(target, job), change
        if change != "changed_config":
            assert valid_system_decision(sibling, job), change
            assert ai_review.current_ai_review_passed(other, job), change
