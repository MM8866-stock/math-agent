"""导入任务入库时间（published_at）与定稿完成时间同步单元测试。"""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
import uuid

from app.models.import_job import ImportJobStage, ImportJobStatus
from app.services.imports import queries
from app.services.questions.source_review import _sync_question_review_state


def _make_job(**overrides):
    base = {
        "id": uuid.uuid4(),
        "trace_id": uuid.uuid4(),
        "batch_id": None,
        "paper_id": uuid.uuid4(),
        "status": ImportJobStatus.succeeded,
        "current_stage": ImportJobStage.routing,
        "progress": 1.0,
        "error_code": None,
        "created_at": datetime(2026, 12, 15, 6, 10, tzinfo=timezone.utc),
        "started_at": datetime(2026, 12, 15, 6, 11, tzinfo=timezone.utc),
        "finished_at": datetime(2026, 12, 15, 6, 12, tzinfo=timezone.utc),
        "retry_count": 0,
        "cancel_requested": False,
        "stage_inputs": {"pipeline_version": "zjw-question-llm-v1"},
        "stage_states": {},
        "stage_outputs": {},
    }
    base.update(overrides)
    return SimpleNamespace(**base)


def _paper(paper_id: uuid.UUID):
    return SimpleNamespace(id=paper_id, paper_title="高三数学", source_provider="zjw")


def test_serialize_published_at_prefers_question_review_finished_at():
    review_done = datetime(2026, 12, 15, 6, 18, 30, tzinfo=timezone.utc)
    job = _make_job(
        stage_outputs={"question_review": {"status": "finalized", "published_count": 20}},
        stage_states={"question_review": {"status": "succeeded", "finished_at": review_done.isoformat()}},
    )
    payload = queries._serialize(job, _paper(job.paper_id))
    assert payload["published_at"] == review_done


def test_serialize_published_at_falls_back_to_job_finished_at_when_review_timestamp_missing():
    job_done = datetime(2026, 12, 15, 6, 15, tzinfo=timezone.utc)
    job = _make_job(
        finished_at=job_done,
        stage_outputs={"question_review": {"status": "finalized"}},
        stage_states={"question_review": {"status": "succeeded"}},
    )
    payload = queries._serialize(job, _paper(job.paper_id))
    assert payload["published_at"] == job_done


def test_serialize_published_at_is_none_for_unfinalized_or_evaluation_jobs():
    for overrides in (
        {"stage_outputs": {"question_review": {"status": "pending"}}, "stage_states": {"question_review": {"status": "pending"}}},
        {"stage_outputs": {"question_review": {"status": "rejected"}}, "stage_states": {"question_review": {"status": "succeeded"}}},
        {"stage_inputs": {"pipeline_version": "mineru-region-v1", "recognition_evaluation": True}},
        {"status": ImportJobStatus.failed},
    ):
        job = _make_job(**overrides)
        assert queries._serialize(job, _paper(job.paper_id))["published_at"] is None


def test_serialize_published_at_uses_finished_at_for_legacy_succeeded_job():
    finished = datetime(2026, 12, 15, 6, 20, tzinfo=timezone.utc)
    job = _make_job(
        finished_at=finished,
        stage_inputs={"pipeline_version": "legacy_markdown"},
        stage_outputs={},
        stage_states={},
    )
    assert queries._serialize(job, _paper(job.paper_id))["published_at"] == finished


def test_sync_question_review_state_updates_job_finished_at_on_finalized(monkeypatch):
    monkeypatch.setattr("app.services.imports.crop_recovery.is_recovery", lambda _job: False)
    job = _make_job(finished_at=None, stage_states={})

    _sync_question_review_state(job, {"status": "finalized", "published_count": 10, "rejected_count": 0, "partial": False})

    state_ts = job.stage_states["question_review"]["finished_at"]
    assert job.finished_at is not None
    assert job.finished_at == datetime.fromisoformat(state_ts)
