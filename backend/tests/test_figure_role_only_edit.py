"""Role-only review edits revoke approval without refreshing unchanged text vectors."""

from __future__ import annotations

import asyncio
import uuid
from types import SimpleNamespace

from app.models import CandidateStatus, QuestionType
from app.services.questions import review
from app.services.questions.source_review import content_hash_of


class FakeDB:
    def __init__(self):
        self.statements = []

    async def execute(self, statement):
        self.statements.append(statement)

    async def flush(self):
        pass


def candidate():
    figure = {"artifact_id": str(uuid.uuid4()), "path": "/figure", "role": None}
    row = SimpleNamespace(
        id=uuid.uuid4(), import_job_id=uuid.uuid4(), status=CandidateStatus.approved,
        question_type=QuestionType.subjective, stem_text="题干", options_json=None,
        answer_text="答案", solution_text="解析", formulas=None,
        figures=[figure], content_fingerprint="original-fingerprint", embedding_status="succeeded",
        split_evidence={"pipeline_version": "mineru-region-v1", "bundle_hash": "a" * 64,
                        "human_approval": {"decision": "approve"}, "published_question_id": str(uuid.uuid4()),
                        "figure_refs": []},
        reviewed_by=uuid.uuid4(), reviewed_at="previous", duplicate_of_question_id=None,
        duplicate_similarity=None, duplicate_evidence=None, hard_gate_failed=False,
    )
    row.split_evidence["content_hash"] = content_hash_of(row)
    return row


def test_role_only_edit_preserves_vector_but_revokes_approval(monkeypatch):
    row = candidate()
    db = FakeDB()

    async def authorize(*args):
        pass

    async def validate(*args, **kwargs):
        return args[1]

    async def audit(*args, **kwargs):
        pass

    monkeypatch.setattr(review, "authorize_review_candidate", authorize)
    monkeypatch.setattr(review, "validate_question_figures", validate)
    monkeypatch.setattr(review, "append_review_audit", audit)
    changed = [{**row.figures[0], "role": "solution"}]
    _, vector_changed = asyncio.run(review.update_candidate(
        db, candidate=row, values={"figures": changed}, identity=SimpleNamespace()
    ))
    assert vector_changed is False
    assert db.statements == []
    assert row.embedding_status == "succeeded"
    assert row.content_fingerprint == "original-fingerprint"
    assert row.status is CandidateStatus.review_required
    assert "human_approval" not in row.split_evidence
    assert row.split_evidence["content_hash"] == content_hash_of(row)


def test_stem_edit_still_invalidates_vector(monkeypatch):
    row = candidate()
    db = FakeDB()

    async def authorize(*args):
        pass

    async def audit(*args, **kwargs):
        pass

    monkeypatch.setattr(review, "authorize_review_candidate", authorize)
    monkeypatch.setattr(review, "append_review_audit", audit)
    _, vector_changed = asyncio.run(review.update_candidate(
        db, candidate=row, values={"stem_text": "新题干"}, identity=SimpleNamespace()
    ))
    assert vector_changed is True
    assert len(db.statements) == 1
    assert row.embedding_status == "stale"
    assert row.content_fingerprint != "original-fingerprint"
    assert row.status is CandidateStatus.review_required
