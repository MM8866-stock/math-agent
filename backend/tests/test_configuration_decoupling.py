"""配置职责、历史兼容与只读契约回归；不调用真实供应商。"""

from datetime import datetime, timezone
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock
import uuid
import pytest

from app.schemas.settings import ModelBindingResponse, QuestionSplitParameters
from app.services.imports import execution_config, recognition
from app.services.settings.model_capabilities import model_request_parameters
from app.services.questions.duplicate_matcher import decide_duplicate
from app.services.questions.quality_router import ReviewPolicySnapshot
from app.utils.errors import BusinessError


def test_sparse_response_is_selected_by_purpose_not_timeout():
    for timeout in (120, 301):
        response = ModelBindingResponse(
            id=uuid.uuid4(),
            purpose="question_extract_vision",
            provider_id=uuid.uuid4(),
            model_name="test",
            parameters={"timeout_seconds": timeout},
            config_version=1,
            status="active",
            namespace_state="trusted",
            enabled=True,
            created_at=datetime.now(timezone.utc),
            updated_at=datetime.now(timezone.utc),
        )
        assert isinstance(response.parameters, QuestionSplitParameters)
        assert response.parameters.api_path == "/chat/completions"


def test_reasoning_does_not_enlarge_explicit_output_budget():
    assert (
        model_request_parameters({}, {"max_output_tokens": 4096, "supports_reasoning": True})["max_output_tokens"] == 4096
    )


def test_formal_dedup_uses_frozen_policy_thresholds():
    candidate = SimpleNamespace(
        stem_text="2+2", question_type="fill_blank", options_json={}, answer_text="4"
    )
    target = SimpleNamespace(id=uuid.uuid4(), **candidate.__dict__)
    policy = ReviewPolicySnapshot.from_state(
        {
            "version": 2,
            "auto_approve_enabled": True,
            "auto_approve_min_confidence": ".95",
            "provisional_min_confidence": ".8",
            "random_sample_rate": "0",
            "similar_candidate_threshold": ".80",
            "auto_duplicate_threshold": ".85",
        }
    )
    result = decide_duplicate(
        candidate,
        [{"question": target, "question_id": target.id, "score": 0.90}],
        policy=policy,
    )
    assert result.kind == "duplicate"
    assert policy.to_state()["auto_duplicate_threshold"] == "0.85"


def test_legacy_thresholds_are_historical_not_current():
    policy = ReviewPolicySnapshot.from_state(
        {
            "version": 1,
            "auto_approve_enabled": True,
            "auto_approve_min_confidence": ".95",
            "provisional_min_confidence": ".8",
            "random_sample_rate": "0",
        }
    )
    assert policy.duplicate_detection_enabled is True
    assert policy.similar_candidate_threshold == Decimal(".92")
    assert policy.auto_duplicate_threshold == Decimal(".98")


def test_disabled_duplicate_detection_treats_matches_as_new_without_clearing_thresholds():
    candidate = SimpleNamespace(
        stem_text="2+2", question_type="fill_blank", options_json={}, answer_text="4"
    )
    target = SimpleNamespace(id=uuid.uuid4(), **candidate.__dict__)
    conflict_target = SimpleNamespace(
        id=uuid.uuid4(), **{**candidate.__dict__, "answer_text": "5"}
    )
    policy = ReviewPolicySnapshot.from_state(
        {
            "version": 3,
            "auto_approve_enabled": True,
            "auto_approve_min_confidence": ".95",
            "provisional_min_confidence": ".8",
            "random_sample_rate": "0",
            "duplicate_detection_enabled": False,
            "similar_candidate_threshold": ".97",
            "auto_duplicate_threshold": ".98",
        }
    )
    for matches in (
        [{"question": target, "question_id": target.id, "score": 1.0}],
        [{"question": conflict_target, "question_id": conflict_target.id, "score": 1.0}],
    ):
        result = decide_duplicate(candidate, matches, policy=policy)
        assert result.kind == "new"
        assert result.question_id is None
        assert result.evidence is None
    assert policy.similar_candidate_threshold == Decimal(".97")
    assert policy.auto_duplicate_threshold == Decimal(".98")
    assert policy.to_state()["duplicate_detection_enabled"] is False


def test_provisional_is_refused_at_both_automatic_gates(monkeypatch):
    from app.services.questions import automatic_review, publishing

    candidate = SimpleNamespace(
        split_evidence={"content_hash": "same"}, hard_gate_failed=False
    )
    duplicate, quality = (
        SimpleNamespace(kind="new"),
        SimpleNamespace(kind="provisional"),
    )
    monkeypatch.setattr(automatic_review, "approval_blockers", lambda _: [])
    monkeypatch.setattr(automatic_review, "content_hash_of", lambda _: "same")
    assert (
        automatic_review.automatic_candidate_problem(candidate, duplicate, quality)
        == "quality_requires_review"
    )
    monkeypatch.setattr(publishing, "automatic_review_enabled", lambda _: True)
    monkeypatch.setattr(publishing, "approval_blockers", lambda _: [])
    monkeypatch.setattr(publishing, "route_quality", lambda *_: quality)
    job = SimpleNamespace(
        stage_inputs={
            "review_policy_snapshot": {
                "version": 1,
                "auto_approve_enabled": True,
                "auto_approve_min_confidence": ".95",
                "provisional_min_confidence": ".8",
                "random_sample_rate": "0",
            }
        }
    )
    approval = {
        "actor_role": "system",
        "policy": publishing.RULES_POLICY,
        "decision": "approve",
        "review_policy_version": 1,
    }
    with pytest.raises(publishing.PublishingError, match="manual quality review"):
        publishing._require_system_approval(job, candidate, "active", approval)


def test_page_configuration_can_only_tighten_the_hard_limit():
    from app.config import Settings
    from pydantic import ValidationError

    with pytest.raises(ValidationError, match="MAX_PAGES"):
        Settings(MAX_PAGES=41)
    assert Settings(MAX_PAGES=20).MAX_PAGES == 20


@pytest.mark.asyncio
@pytest.mark.parametrize("pipeline", ["mineru-region-v1", "zjw-question-llm-v1"])
async def test_current_without_explicit_new_pdf_selection_preserves_parent_route(
    pipeline, monkeypatch
):
    freeze = AsyncMock(return_value={"pipeline_version": pipeline})
    monkeypatch.setattr(recognition, "freeze_region_selection", freeze)
    monkeypatch.setattr(execution_config, "inherit_config", AsyncMock())
    with pytest.raises(BusinessError, match="显式选择"):
        await execution_config.current_config(
            None, {"recognition_mode": recognition.MODE_VISION, "source_edition": "annotated"}, pipeline
        )
    freeze.assert_not_called()
