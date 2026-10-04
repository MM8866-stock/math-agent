"""正式识别复核不得被自动审核或直接发布绕过。"""
from types import SimpleNamespace
from unittest.mock import Mock
import uuid

import pytest

from app.models import CandidateStatus
from app.services.imports.review_mode import automatic_review_enabled
from app.services.questions.automatic_review import approve_automatically, valid_system_decision
from app.services.questions import publishing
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
    db = Mock()
    candidate = SimpleNamespace(split_evidence={}, version=1)
    with pytest.raises(publishing.PublishingError):
        publishing.publish_candidate(db, candidate=candidate, paper_id=uuid.uuid4(), job_id=uuid.uuid4(),
            kind=kind, system_approval=system, embedding_version=None)
    assert not db.mock_calls
