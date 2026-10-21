"""v5 真保存闭环：仅外部模型替身，材料/版本/hash/发布与旧缓存走生产路径。"""
from __future__ import annotations

from copy import deepcopy
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.models import CandidateStatus, ImportJob, Question, QuestionCandidate
from app.services.imports.ai_review import current_ai_review_passed, run_ai_review
from app.services.imports.ai_review_materials import prepare_request
from app.services.imports.layout_config import mineru_layout_config_v5 as mineru_layout_config
from app.services.imports.question_source_bundle import load_confirmed_bundle
from app.services.imports.region_review import confirm_regions, region_detail
from app.services.imports.stages.embed import run_embedding
from app.services.imports.stages.extract import run_extracting_questions
from app.services.imports.stages.route import run_route
from app.services.questions.content_provenance import candidate_content_provenance, serialize_ai_review
from app.services.questions.source_review import approval_blockers, content_hash_of
from app.tasks.import_pipeline.dispatcher import run_import_job
from tests.mineru_region_fixtures import ADMIN, confirm_kwargs
from tests.test_ai_review_engine import _FakeEmbeddingClient, _confirmed_candidates, _seed_review_binding
from tests.test_transcription_v4_persistence import _v4, sessions as _sessions_fixture
from tests.test_upstream_graphic_persistence import V5FigureGateway, _seed

# 用明确别名注册复用的 pytest fixture，避免参数名被当作重复 import。
sessions = _sessions_fixture

SCHEMA = "question-ai-review-transcription-v5"


def v5(req):
    result = _v4(req)
    result.update(schema_version=SCHEMA, unresolved=[])
    return result


def correction(req, field, value):
    return {"field": field, "value": value, "source": "original", "certainty": "confirmed",
            "reason": "原图明确显示该原文内容，已纠正转录或归属", "evidence": {
                "image_ids": [image["image_id"] for image in req["images"]], "observation": "本题来源图片中的原文与配图位置"}}


def setup_text(session, tmp_path, monkeypatch):
    _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
    job = session.get(ImportJob, job_id)
    _seed_review_binding(session, job)
    return job, candidates[0]


def setup_figure(session, tmp_path, monkeypatch):
    job = _seed(session, tmp_path, monkeypatch, gateway=V5FigureGateway(), layout_config=mineru_layout_config())
    # seed_region_job 的旧任务与新任务可能同一时间戳；明确先后，避免随机 UUID 判为被新结果取代。
    for previous in session.scalars(select(ImportJob).where(ImportJob.paper_id == job.paper_id, ImportJob.id != job.id)):
        previous.created_at = job.created_at - timedelta(seconds=1)
    from tests.test_rule_assembly_review import _rule_inputs
    _seed_review_binding(session, job)
    job.stage_inputs = _rule_inputs(job)
    session.commit()
    detail = region_detail(session, job.id, ADMIN)
    assert not detail["hard_errors"]
    confirm_regions(session, job.id, detail["revision"], detail.get("warning_tokens") or [], ADMIN, **confirm_kwargs(detail))
    run_extracting_questions(session, job.id)
    session.expire_all()
    job = session.get(ImportJob, job.id)
    target = session.scalar(select(QuestionCandidate).where(QuestionCandidate.import_job_id == job.id,
                                                         QuestionCandidate.source_order == 1))
    assert target is not None and target.figures
    from app.models.question import QuestionType
    # 本例隔离题干图→解析图，不留下纯图选项 A 却把唯一选项图移走。
    target.question_type = QuestionType.subjective
    target.options_json = None
    target.figures = [{key: value for key, value in figure.items() if key != "option_label"}
                      for figure in target.figures]
    session.commit()
    return job, target


def figure_ok(req):
    result = v5(req)
    if req["candidate"].get("figures"):
        result["content_checks"]["figure_correspondence"] = "matched"
        result["field_checks"]["figures"] = "ok"
    if req["candidate"].get("options_json"):
        result["field_checks"]["options_json"] = "ok"
    return result


def test_v5_repair_saves_post_checks_and_replays_without_new_calls(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job, target = setup_text(session, tmp_path, monkeypatch)
        before = target.stem_text
        final = before + "（已补回原文问句）"
        def reviewer(req):
            result = v5(req)
            if req["candidate_id"] == str(target.id):
                result["field_checks"]["stem_text"] = "incorrect"
                result["content_checks"]["transcription"] = "needs_correction"
                result["corrections"] = [correction(req, "stem_text", final)]
            return result
        run_ai_review(session, job.id, reviewer=reviewer)
        session.expire_all()
        row, job = session.get(QuestionCandidate, target.id), session.get(ImportJob, job.id)
        record = row.split_evidence["ai_review"]
        assert row.stem_text == final and row.embedding_status == "stale"
        assert record["response_schema"] == SCHEMA and record["status"] == "passed"
        assert record["content_hash"] == content_hash_of(row)
        assert record["result"]["field_checks"]["stem_text"] == "ok"
        assert record["result"]["content_checks"]["transcription"] == "consistent"
        assert record["_validated_response"]["field_checks"]["stem_text"] == "incorrect"
        assert record["result"]["applied_corrections"][0]["before"] == before
        assert candidate_content_provenance(row)["stem"]["source"] == "original"
        assert current_ai_review_passed(row, job)
        calls = []
        run_ai_review(session, job.id, reviewer=lambda req: calls.append(req) or pytest.fail("cache should not invoke model"))
        assert calls == []


def test_figure_role_repair_keeps_identity_through_save_replay_and_publication(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job, target = setup_figure(session, tmp_path, monkeypatch)
        bundle = load_confirmed_bundle(session, job, target.split_evidence["question_key"])
        old_figures = deepcopy(target.figures)
        evidence = deepcopy(target.split_evidence)
        evidence["problems"] = ["figure_binding_unresolved"]
        target.split_evidence, target.hard_gate_failed = evidence, True
        session.commit()
        def reviewer(req):
            result = figure_ok(req)
            if req["candidate_id"] == str(target.id):
                result["field_checks"]["figures"] = "misplaced"
                result["content_checks"]["figure_correspondence"] = "mismatched"
                result["corrections"] = [correction(req, "figures", [{
                    "figure_id": asset["figure_id"], "role": "solution", "option_label": None
                } for asset in req["bundle"]["figure_assets"]])]
                result["issues"] = [{"code": "figure_misplaced", "field": "figure_correspondence", "certainty": "confirmed",
                                      "message": "原图中的图属于解析，不是题干", "resolved_by": ["figures"],
                                      "evidence": correction(req, "figures", []) ["evidence"]}]
            return result
        run_ai_review(session, job.id, reviewer=reviewer)
        session.expire_all()
        row, job = session.get(QuestionCandidate, target.id), session.get(ImportJob, job.id)
        assert row.figures == [{**figure, "role": "solution", **({"option_label": None} if "option_label" in figure else {})}
                              for figure in old_figures]
        assert not row.hard_gate_failed and "figure_binding_unresolved" not in row.split_evidence["problems"]
        assert not approval_blockers(row) and current_ai_review_passed(row, job)
        record = row.split_evidence["ai_review"]
        assert record["_validated_response"]["issues"][0]["resolved_by"] == ["figures"]
        assert record["result"]["issues"] == []
        assert record["result"]["content_checks"]["figure_correspondence"] == "matched"
        public = serialize_ai_review(record)
        audit = public["result"]["applied_corrections"][0]
        assert audit["field"] == "figures" and audit["after"][0]["role"] == "solution"
        assert "artifact_id" not in str(audit) and "path" not in str(audit)
        assert load_confirmed_bundle(session, job, row.split_evidence["question_key"]) == bundle
        run_embedding(session, job.id, client_factory=_FakeEmbeddingClient)
        assert run_import_job(session, job.id)
        run_route(session, job.id)
        session.expire_all()
        row = session.get(QuestionCandidate, target.id)
        assert row.status == CandidateStatus.approved, (row.duplicate_evidence, row.split_evidence.get("problems"), row.split_evidence.get("ai_review", {}).get("status"))
        formal = session.scalar(select(Question).where(Question.created_by_job_id == job.id,
                                                      Question.stem_text == row.stem_text))
        assert formal is not None and formal.figures
        assert all(figure["role"] == "solution" for figure in formal.figures)


def test_human_edit_wins_over_late_v5_fix(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job, target = setup_text(session, tmp_path, monkeypatch)
        def reviewer(req):
            result = v5(req)
            if req["candidate_id"] == str(target.id):
                with sessions() as editor:
                    row = editor.get(QuestionCandidate, target.id)
                    row.notes_text = "人工已修改"
                    editor.commit()
                result["field_checks"]["stem_text"] = "incorrect"
                result["corrections"] = [correction(req, "stem_text", "迟到的模型修正")]
            return result
        run_ai_review(session, job.id, reviewer=reviewer)
        session.expire_all()
        row, job = session.get(QuestionCandidate, target.id), session.get(ImportJob, job.id)
        assert row.notes_text == "人工已修改" and row.stem_text != "迟到的模型修正"
        state = job.stage_states["ai_review"]["questions"][str(target.id)]
        assert state["status"] == "stale" and not current_ai_review_passed(row, job)


def test_old_v4_saved_approval_keeps_its_original_semantics_without_calls(sessions, tmp_path, monkeypatch):
    from tests.test_ai_review_compact_contract import _legacy_review_cache
    with sessions() as session:
        job, target = setup_text(session, tmp_path, monkeypatch)
        req = prepare_request(session, job, target, binding=job.stage_inputs["ai_review"]["binding"])
        req["response_schema"] = "question-ai-review-transcription-v4"
        record = _legacy_review_cache(session, job, target, payload=_v4(req))
        # Historical writer recorded its actual wire; reconstruct without running a new v4 execution.
        record["response_schema"] = "question-ai-review-transcription-v4"
        evidence = deepcopy(target.split_evidence)
        evidence["ai_review"] = record
        target.split_evidence = evidence
        session.commit()
        assert current_ai_review_passed(target, job)
        seen = []
        def reviewer(request):
            seen.append(request["candidate_id"])
            return v5(request)
        run_ai_review(session, job.id, reviewer=reviewer)
        assert str(target.id) not in seen
