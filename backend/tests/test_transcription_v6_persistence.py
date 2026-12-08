"""v6 保存/批准重放、正式题标记和人工编辑围栏，外部审核由替身提供。"""
from copy import deepcopy

from sqlalchemy import select

from app.models import ImportJob, QuestionCandidate
from app.models.process_policy import ProcessPolicy
from app.services.imports.ai_review import current_ai_review_passed, run_ai_review
from app.services.questions.content_provenance import candidate_content_provenance
from tests.test_transcription_v5_persistence import setup_text
from tests.test_transcription_v4_persistence import sessions as _sessions
from tests.test_transcription_v6_contract import SCHEMA, deferred
from tests.test_transcription_v5_persistence import v5


def test_saved_v5_approval_remains_valid_without_new_call(sessions, tmp_path, monkeypatch):
    from app.services.imports import ai_review
    with sessions() as db:
        job, target = setup_text(db, tmp_path, monkeypatch)
        frozen = deepcopy(job.stage_inputs)
        frozen["ai_review"]["binding"]["request_parameters"]["thinking_level"] = "high"
        job.stage_inputs = deepcopy(frozen)
        db.commit()
        original_prepare = ai_review.prepare_request
        def old_prepare(*args, **kwargs):
            req = original_prepare(*args, **kwargs)
            req["response_schema"] = "question-ai-review-transcription-v5"
            return req
        with monkeypatch.context() as historical:
            historical.setattr(ai_review, "prepare_request", old_prepare)
            run_ai_review(db, job.id, reviewer=v5)
        policy = db.scalar(select(ProcessPolicy).where(
            ProcessPolicy.purpose == "question_review", ProcessPolicy.is_current.is_(True),
        ))
        policy.parameters = {**policy.parameters, "pdf_thinking_level": "low", "zjw_thinking_level": "medium"}
        db.commit()
        db.expire_all()
        row, job = db.get(QuestionCandidate, target.id), db.get(ImportJob, job.id)
        assert job.stage_inputs == frozen
        assert row.split_evidence["ai_review"]["response_schema"] == "question-ai-review-transcription-v5"
        assert current_ai_review_passed(row, job)
        calls = []
        run_ai_review(db, job.id, reviewer=lambda req: calls.append(req) or normal(req))
        assert calls == []
        assert job.stage_inputs == frozen

sessions = _sessions


def normal(req):
    data = v5(req)
    data.update(schema_version=SCHEMA, solution_regeneration=None)
    return data


def test_deferred_marker_saves_replays_and_rejects_deletion(sessions, tmp_path, monkeypatch):
    with sessions() as db:
        job, target = setup_text(db, tmp_path, monkeypatch)
        target_id, job_id = target.id, job.id
        run_ai_review(db, job_id, reviewer=lambda req: deferred(req) if req["candidate_id"] == str(target_id) else normal(req))
        db.expire_all()
        row, job = db.get(QuestionCandidate, target_id), db.get(ImportJob, job_id)
        assert row.split_evidence["ai_review"]["status"] == "passed", row.split_evidence["ai_review"]
        marker = candidate_content_provenance(row)["solution_regeneration_required"]
        assert marker["required"] and current_ai_review_passed(row, job)
        calls = []
        run_ai_review(db, job_id, reviewer=lambda req: calls.append(req) or normal(req))
        assert calls == []
        evidence = deepcopy(row.split_evidence)
        evidence["content_provenance"].pop("solution_regeneration_required")
        row.split_evidence = evidence
        db.commit()
        assert not current_ai_review_passed(row, job)
        restored = deepcopy(row.split_evidence)
        restored["content_provenance"]["solution_regeneration_required"] = marker
        row.split_evidence = restored
        db.commit()
        from sqlalchemy import select
        from app.models import Question
        from app.services.imports.stages.embed import run_embedding
        from app.services.imports.stages.route import run_route
        from app.tasks.import_pipeline.dispatcher import run_import_job
        from app.services.questions.content_provenance import question_content_provenance, mark_human_content_provenance
        from tests.test_ai_review_engine import _FakeEmbeddingClient
        run_embedding(db, job_id, client_factory=_FakeEmbeddingClient)
        assert run_import_job(db, job_id)
        run_route(db, job_id)
        formal = db.scalar(select(Question).where(Question.created_by_job_id == job_id, Question.stem_text == row.stem_text))
        assert formal is not None
        assert question_content_provenance(formal)["solution_regeneration_required"] == marker
        formal.solution_text = "人工补充解析"
        mark_human_content_provenance(formal, ["solution_text"])
        assert "solution_regeneration_required" not in question_content_provenance(formal)


def test_human_edit_wins_over_late_deferred_marker(sessions, tmp_path, monkeypatch):
    with sessions() as db:
        job, target = setup_text(db, tmp_path, monkeypatch)
        target_id, job_id = target.id, job.id
        def reviewer(req):
            if req["candidate_id"] != str(target_id):
                return normal(req)
            with sessions() as editor:
                row = editor.get(QuestionCandidate, target_id)
                row.solution_text = "人工新解析"
                editor.commit()
            return deferred(req)
        run_ai_review(db, job_id, reviewer=reviewer)
        db.expire_all()
        row, job = db.get(QuestionCandidate, target_id), db.get(ImportJob, job_id)
        assert row.solution_text == "人工新解析"
        assert "solution_regeneration_required" not in candidate_content_provenance(row)
        assert not current_ai_review_passed(row, job)
