from types import SimpleNamespace
from unittest.mock import Mock

import httpx
import pytest

from app.models import ImportJobStage, ImportJobStatus
from app.services.imports import crop_recovery
from app.services.imports.stages.layout import _fail
from app.services.imports.stages.prepare_pdf import ImportStageError


@pytest.mark.parametrize(
    ('exc', 'code'),
    [
        (httpx.HTTPStatusError('upstream 503', request=Mock(), response=Mock()), 'REGION_LAYOUT_TRANSPORT_FAILED'),
        (ImportStageError('REGION_LABELS_INVALID', 'invalid label response'), 'REGION_LABELS_INVALID'),
    ],
)
def test_locator_failure_remains_failed_without_crop_draft(monkeypatch, exc, code):
    job = SimpleNamespace(
        status=ImportJobStatus.running,
        current_stage=ImportJobStage.locating_questions,
        cancel_requested=False,
        stage_inputs={'crop_recovery_policy': crop_recovery.POLICY},
        stage_outputs={'mineru': {'artifact_id': 'existing-artifact'}},
        stage_states={'locating_questions': {'attempt_token': 'token'}, 'mineru': {'status': 'succeeded'}},
    )
    db = Mock()
    db.get.return_value = job
    publish = Mock(side_effect=AssertionError('must not publish a manual draft'))
    monkeypatch.setattr(crop_recovery, 'publish', publish)

    _fail(db, {'job_id': 'job', 'token': 'token'}, exc)
    # The dispatcher also calls the recovery helper after stage failures.
    assert not crop_recovery.try_automatic(db, job, 'locating_questions')
    assert job.status is ImportJobStatus.failed
    assert job.current_stage is ImportJobStage.locating_questions
    assert job.error_code == code
    assert job.stage_states['locating_questions']['status'] == 'failed'
    assert job.stage_states['mineru']['status'] == 'succeeded'
    assert job.stage_outputs == {'mineru': {'artifact_id': 'existing-artifact'}}
    publish.assert_not_called()
    db.commit.assert_called_once()
