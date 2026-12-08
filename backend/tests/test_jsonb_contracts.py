"""高频 JSONB 边界强类型契约（jsonb_contracts）单元测试与回归测试。"""
from __future__ import annotations

from types import SimpleNamespace
import uuid

import pytest

from app.services.imports.jsonb_contracts import (
    TranscriptionLegacyHeader,
    TranscriptionV3Header,
    TranscriptionV4Header,
    TranscriptionV5Header,
    TranscriptionV6Header,
    parse_ai_review_record,
    parse_human_approval,
)
from app.services.imports.stages.route import _has_current_human_decision
from app.services.questions.source_review import (
    _current_ai_review_resolved,
    approval_blockers,
    content_hash_of,
)


@pytest.mark.parametrize("actor", ["", "system", "None", None])
def test_parse_human_approval_rejects_non_human_actors(actor):
    evidence = {
        "human_approval": {
            "actor_user_id": actor,
            "decision": "approve",
            "bundle_hash": "a" * 64,
            "content_hash": "b" * 64,
        }
    }
    assert parse_human_approval(evidence) is None


@pytest.mark.parametrize("decision", ["approve", "reject", "duplicate"])
@pytest.mark.parametrize("actor", ["user-123", uuid.UUID("00000000-0000-0000-0000-000000000007"), 7])
def test_route_human_decision_preserves_legacy_actors_and_decisions(decision, actor):
    candidate = SimpleNamespace(
        split_evidence={
            "bundle_hash": "a" * 64,
            "content_hash": "b" * 64,
            "human_approval": {
                "actor_user_id": actor,
                "decision": decision,
                "bundle_hash": "a" * 64,
                "content_hash": "b" * 64,
                "candidate_version": "legacy",
            },
        }
    )
    assert _has_current_human_decision(candidate) is True


def test_route_human_decision_rejects_stale_content_hash():
    stale = SimpleNamespace(
        split_evidence={
            "bundle_hash": "a" * 64,
            "content_hash": "c" * 64,
            "human_approval": {
                "actor_user_id": "user-123",
                "decision": "approve",
                "bundle_hash": "a" * 64,
                "content_hash": "b" * 64,
            },
        }
    )
    assert _has_current_human_decision(stale) is False


@pytest.mark.parametrize("missing_ai_review", [None, [], "passed", {}])
def test_outer_evidence_status_never_bypasses_ai_review_gate(missing_ai_review):
    candidate = SimpleNamespace(
        question_type="subjective",
        stem_text="求值。",
        options_json=None,
        answer_text="1",
        solution_text="解：1。",
        notes_text=None,
        formulas=None,
        figures=None,
        split_evidence={},
    )
    digest = content_hash_of(candidate)
    evidence = {
        "status": "passed",
        "content_hash": digest,
        "problems": ["content_asset_formula_unconfirmed"],
    }
    if missing_ai_review != {}:
        evidence["ai_review"] = missing_ai_review
    candidate.split_evidence = evidence

    assert _current_ai_review_resolved(candidate, evidence) is False
    assert "content_asset_formula_unconfirmed" in approval_blockers(candidate)


def test_unrelated_metadata_corruption_does_not_invalidate_passed_ai_review():
    candidate = SimpleNamespace(
        question_type="subjective",
        stem_text="求值。",
        options_json=None,
        answer_text="1",
        solution_text="解：1。",
        notes_text=None,
        formulas=None,
        figures=None,
        split_evidence={},
    )
    digest = content_hash_of(candidate)
    evidence = {
        "ai_review": {
            "status": "passed",
            "content_hash": digest,
            "schema": {"corrupted": True},
            "response_schema": ["bad"],
            "bundle_hash": 12345,
        }
    }
    candidate.split_evidence = evidence
    assert _current_ai_review_resolved(candidate, evidence) is True


@pytest.mark.parametrize(
    ("schema_version", "expected_cls"),
    [
        ("question-ai-review-transcription-v1", TranscriptionLegacyHeader),
        ("question-ai-review-transcription-v3", TranscriptionV3Header),
        ("question-ai-review-transcription-v4", TranscriptionV4Header),
        ("question-ai-review-transcription-v5", TranscriptionV5Header),
        ("question-ai-review-transcription-v6", TranscriptionV6Header),
    ],
)
def test_parse_ai_review_record_supports_all_historical_result_versions(schema_version, expected_cls):
    record = {
        "status": "passed",
        "schema": "question-ai-review-v1",
        "bundle_hash": "a" * 64,
        "content_hash": "b" * 64,
        "issues": [{"code": "ai_review_structural_gate", "message": "示例"}],
        "_attempts": [{"number": 1, "status": "received"}],
        "post_repair_verification": {
            "triggered": True,
            "verified": True,
            "reasons": ["large_rewrite:solution_text"],
            "thinking_level": "low",
            "issues": [],
        },
        "result": {
            "schema_version": schema_version,
            "applied_corrections": [{"field": "solution_text"}, {"field": "formulas"}],
        },
    }
    summary = parse_ai_review_record(record)
    assert summary is not None
    assert summary.status == "passed"
    assert isinstance(summary.result_header, expected_cls)
    assert summary.applied_correction_fields() == ["solution_text", "formulas"]
    assert summary.post_repair_verification is not None
    assert summary.post_repair_verification.triggered is True
    assert summary.post_repair_verification.verified is True
    assert len(summary.attempts) == 1
    assert summary.issues[0].code == "ai_review_structural_gate"


def test_parse_ai_review_record_degrades_independently_on_partial_corruption():
    record = {
        "status": "custom_legacy_status",
        "_attempts": [
            {"number": "bad", "code": "ai_review_timeout"},
            "not-a-dict",
        ],
        "post_repair_verification": {
            "triggered": True,
            "verified": True,
            "reasons": ["large_rewrite:stem_text"],
            "issues": ["malformed_issue_entry"],
        },
        "result": {
            "schema_version": "question-ai-review-transcription-v99",
            "applied_corrections": [
                {"field": "solution_text"},
                "corrupted_entry",
                {"field": 123},
            ],
        },
    }
    summary = parse_ai_review_record(record)
    assert summary is not None
    assert summary.status == "custom_legacy_status"
    assert summary.result_header is None
    assert summary.applied_correction_fields() == ["solution_text"]
    assert len(summary.attempts) == 1
    assert summary.attempts[0].code == "ai_review_timeout"
    assert summary.post_repair_verification is not None
    assert summary.post_repair_verification.triggered is True
    assert summary.post_repair_verification.verified is True
    assert parse_ai_review_record({}) is None
    assert parse_ai_review_record(None) is None
