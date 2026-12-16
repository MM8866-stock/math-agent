"""transcription-v6 真实保存/批准重放、正式题标记、历史缓存兼容与并发/发布写保护围栏。

只替换外部模型 HTTP（注入 ``reviewer`` / ``post_repair_verifier``）；材料读取、候选行、
内容摘要、来源记录、``current_ai_review_passed`` 重放与发布门禁全部走生产代码。
"""

from __future__ import annotations

from copy import deepcopy
from datetime import timedelta

import pytest
from sqlalchemy import select

from app.models import (
    CandidateStatus,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    Question,
    QuestionCandidate,
)
from app.models.process_policy import ProcessPolicy
from app.models.question import QuestionType
from app.services.imports.ai_review import (
    ai_review_problem,
    current_ai_review_passed,
    run_ai_review,
)
from app.services.imports.ai_review_contract import ReviewFailure, evaluate_response
from app.services.imports.ai_review_materials import prepare_request
from app.services.imports.ai_review_transcription import TRANSCRIPTION_SCHEMA
from app.services.imports.ai_review_transcription_v4 import TRANSCRIPTION_V4_SCHEMA
from app.services.imports.ai_review_transcription_v5 import TRANSCRIPTION_V5_SCHEMA
from app.services.imports.layout_config import mineru_layout_config_v5 as mineru_layout_config
from app.services.imports.question_source_bundle import load_confirmed_bundle
from app.services.imports.region_review import confirm_regions, region_detail
from app.services.imports.stages.embed import run_embedding
from app.services.imports.stages.extract import run_extracting_questions
from app.services.imports.stages.route import run_route
from app.services.questions.content_provenance import (
    candidate_content_provenance,
    field_content_hash,
    mark_human_content_provenance,
    question_content_provenance,
    serialize_ai_review,
)
from app.services.questions.source_review import approval_blockers, content_hash_of
from app.tasks.import_pipeline.dispatcher import run_import_job
from tests import conftest
from tests.committed_support import (  # noqa: F401
    committed_case as _committed_case,
    committed_module_baseline,
)
from tests.mineru_region_fixtures import ADMIN, confirm_kwargs
from tests.test_ai_review_contract import _compact, _legacy_review_cache
from tests.test_ai_review_engine import (
    _FakeEmbeddingClient,
    _confirmed_candidates,
    _review_response,
    _seed_review_binding,
    _seed_secondary_review_binding,
    _verify_ok,
)
from tests.test_rule_assembly_review import _rule_inputs
from tests.test_transcription_v6_contract import SCHEMA, deferred
from tests.test_upstream_graphic_persistence import V5FigureGateway, _seed


@pytest.fixture
def sessions(committed_case):
    """同步会话工厂：模块基线 + 每例结束后独占清理（N+1），每会话独立连接。"""
    del committed_case
    return conftest._get_sync_session_factory()


def _evidence(request: dict, observation: str = "原图该位置印有答案") -> dict:
    return {"image_ids": [request["images"][0]["image_id"]], "observation": observation}


def _v3(request: dict, **overrides) -> dict:
    """历史 transcription-v3 响应：原图无答案、解析时字段留空不适用。"""
    payload = {
        "schema_version": TRANSCRIPTION_SCHEMA,
        "candidate_id": request["candidate_id"],
        "bundle_hash": request["bundle_hash"],
        "input_content_hash": request["input_content_hash"],
        "inspected_image_ids": [image["image_id"] for image in request["images"]],
        "content_checks": {
            "source_completeness": "complete",
            "transcription": "consistent",
            "figure_correspondence": "not_applicable",
        },
        "source_content": {"answer": "absent", "solution": "absent"},
        "field_checks": {
            "stem_text": "ok",
            "options_json": "not_applicable",
            "answer_text": "not_applicable",
            "solution_text": "not_applicable",
            "figures": "not_applicable",
        },
        "corrections": [],
        "source_conflicts": [],
        "issues": [],
    }
    payload.update(overrides)
    return payload


def _v4(request: dict, **overrides) -> dict:
    """历史 transcription-v4 响应：原图无答案/解析/备注，候选空，全字段正常通过。"""
    payload = _v3(request)
    payload["schema_version"] = TRANSCRIPTION_V4_SCHEMA
    payload["source_content"] = {"answer": "absent", "solution": "absent", "notes": "absent"}
    payload["field_checks"] = {
        "stem_text": "ok",
        "options_json": "not_applicable",
        "answer_text": "not_applicable",
        "solution_text": "not_applicable",
        "figures": "not_applicable",
        "notes_text": "not_applicable",
        "formulas": "not_applicable",
    }
    payload.update(overrides)
    return payload


def _v5(request: dict, **overrides) -> dict:
    """历史 transcription-v5 响应。"""
    payload = _v4(request)
    payload.update(schema_version=TRANSCRIPTION_V5_SCHEMA, unresolved=[])
    payload.update(overrides)
    return payload


def normal(request: dict, **overrides) -> dict:
    """现行 transcription-v6 默认正常响应。"""
    payload = _v5(request)
    payload.update(schema_version=SCHEMA, solution_regeneration=None)
    payload.update(overrides)
    return payload


def _correction(
    request: dict,
    field: str,
    value,
    *,
    certainty: str = "confirmed",
    reason: str = "原图明确显示该原文内容，已纠正转录或归属",
    observation: str = "本题来源图片中的原文与配图位置",
) -> dict:
    return {
        "field": field,
        "value": value,
        "source": "original",
        "certainty": certainty,
        "reason": reason,
        "evidence": {
            "image_ids": [image["image_id"] for image in request["images"]],
            "observation": observation,
        },
    }


def _figure_ok(request: dict) -> dict:
    payload = normal(request)
    if request["candidate"].get("figures"):
        payload["content_checks"]["figure_correspondence"] = "matched"
        payload["field_checks"]["figures"] = "ok"
    if request["candidate"].get("options_json"):
        payload["field_checks"]["options_json"] = "ok"
    return payload


def _rows(session, job_id) -> list[QuestionCandidate]:
    return list(
        session.scalars(
            select(QuestionCandidate)
            .where(QuestionCandidate.import_job_id == job_id)
            .order_by(QuestionCandidate.source_order)
        )
    )


def setup_text(session, tmp_path, monkeypatch):
    _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
    job = session.get(ImportJob, job_id)
    _seed_review_binding(session, job)
    return job, candidates[0]


def setup_figure(session, tmp_path, monkeypatch):
    job = _seed(
        session,
        tmp_path,
        monkeypatch,
        gateway=V5FigureGateway(),
        layout_config=mineru_layout_config(),
    )
    # seed_region_job 的旧任务与新任务可能同一时间戳；明确先后，避免随机 UUID 判为被新结果取代。
    for previous in session.scalars(
        select(ImportJob).where(ImportJob.paper_id == job.paper_id, ImportJob.id != job.id)
    ):
        previous.created_at = job.created_at - timedelta(seconds=1)
    _seed_review_binding(session, job)
    _seed_secondary_review_binding(session, job)
    job.stage_inputs = _rule_inputs(job)
    session.commit()
    detail = region_detail(session, job.id, ADMIN)
    assert not detail["hard_errors"]
    confirm_regions(
        session,
        job.id,
        detail["revision"],
        detail.get("warning_tokens") or [],
        ADMIN,
        **confirm_kwargs(detail),
    )
    run_extracting_questions(session, job.id)
    session.expire_all()
    job = session.get(ImportJob, job.id)
    target = session.scalar(
        select(QuestionCandidate).where(
            QuestionCandidate.import_job_id == job.id,
            QuestionCandidate.source_order == 1,
        )
    )
    assert target is not None and target.figures
    # 本例隔离题干图→解析图，不留下纯图选项 A 却把唯一选项图移走。
    target.question_type = QuestionType.subjective
    target.options_json = None
    target.figures = [
        {key: value for key, value in figure.items() if key != "option_label"}
        for figure in target.figures
    ]
    session.commit()
    return job, target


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
            req["response_schema"] = TRANSCRIPTION_V5_SCHEMA
            return req

        with monkeypatch.context() as historical:
            historical.setattr(ai_review, "prepare_request", old_prepare)
            run_ai_review(db, job.id, reviewer=_v5)
        policy = db.scalar(
            select(ProcessPolicy).where(
                ProcessPolicy.purpose == "question_review",
            )
        )
        policy.parameters = {
            **policy.parameters,
            "pdf_thinking_level": "low",
            "zjw_thinking_level": "medium",
        }
        db.commit()
        db.expire_all()
        row, job = db.get(QuestionCandidate, target.id), db.get(ImportJob, job.id)
        assert job.stage_inputs == frozen
        assert row.split_evidence["ai_review"]["response_schema"] == TRANSCRIPTION_V5_SCHEMA
        assert current_ai_review_passed(row, job)
        calls = []
        run_ai_review(db, job.id, reviewer=lambda req: calls.append(req) or normal(req))
        assert calls == []
        assert job.stage_inputs == frozen


def test_deferred_marker_saves_replays_and_rejects_deletion(sessions, tmp_path, monkeypatch):
    with sessions() as db:
        job, target = setup_text(db, tmp_path, monkeypatch)
        target_id, job_id = target.id, job.id
        run_ai_review(
            db,
            job_id,
            reviewer=lambda req: deferred(req) if req["candidate_id"] == str(target_id) else normal(req),
        )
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
        run_embedding(db, job_id, client_factory=_FakeEmbeddingClient)
        assert run_import_job(db, job_id)
        run_route(db, job_id)
        formal = db.scalar(
            select(Question).where(
                Question.created_by_job_id == job_id, Question.stem_text == row.stem_text
            )
        )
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


def test_confirmed_correction_is_saved_replayed_and_not_applied_twice(
    sessions, tmp_path, monkeypatch
):
    """确定修正写入候选/摘要/来源与修后检查，重放成立；再次审核命中缓存且不重复应用。"""
    with sessions() as session:
        _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        answer_target, stem_target = candidates[0], candidates[1]
        before_hash = content_hash_of(answer_target)
        before_fingerprint = answer_target.content_fingerprint
        before_stem = stem_target.stem_text
        final_stem = before_stem + "（已补回原文问句）"

        def reviewer(request):
            if request["candidate_id"] == str(answer_target.id):
                return normal(
                    request,
                    source_content={"answer": "present", "solution": "absent", "notes": "absent"},
                    field_checks={
                        "stem_text": "ok",
                        "options_json": "not_applicable",
                        "answer_text": "missing",
                        "solution_text": "not_applicable",
                        "figures": "not_applicable",
                        "notes_text": "not_applicable",
                        "formulas": "not_applicable",
                    },
                    corrections=[
                        {
                            "field": "answer_text",
                            "value": "C",
                            "source": "original",
                            "certainty": "confirmed",
                            "reason": "原图下方印有【答案】C，候选为空",
                            "evidence": _evidence(request),
                        }
                    ],
                )
            result = normal(request)
            result["field_checks"]["stem_text"] = "incorrect"
            result["content_checks"]["transcription"] = "needs_correction"
            result["corrections"] = [_correction(request, "stem_text", final_stem)]
            return result

        run_ai_review(session, job_id, reviewer=reviewer)
        session.expire_all()
        job = session.get(ImportJob, job_id)
        answer_row = session.get(QuestionCandidate, answer_target.id)
        stem_row = session.get(QuestionCandidate, stem_target.id)

        answer_record = answer_row.split_evidence["ai_review"]
        assert answer_row.answer_text == "C"
        assert content_hash_of(answer_row) != before_hash
        # 答案不属于同题指纹/向量内容：修正答案不得改写指纹。
        assert answer_row.content_fingerprint == before_fingerprint
        assert answer_row.split_evidence["content_hash"] == content_hash_of(answer_row)
        assert answer_record["status"] == "passed"
        assert answer_record["response_schema"] == SCHEMA
        [applied_answer] = answer_record["result"]["applied_corrections"]
        assert (applied_answer["field"], applied_answer["before"], applied_answer["after"]) == (
            "answer_text",
            None,
            "C",
        )
        assert applied_answer["source"] == "original"
        # 证据只引用本题真实送审图片，公开 model 不含凭证。
        assert set(applied_answer["evidence"]["image_ids"]) == {
            image["image_id"] for image in answer_record["_image_manifest"]
        }
        assert set(applied_answer["model"]) >= {
            "model_name",
            "provider_id",
            "binding_id",
            "config_version",
        }
        assert "api_key" not in applied_answer["model"] and "api_url" not in applied_answer["model"]
        provenance = answer_row.split_evidence["content_provenance"]["answer"]
        assert provenance["source"] == "original"
        assert provenance["content_hash"] == field_content_hash("C")
        assert current_ai_review_passed(answer_row, job) is True
        assert ai_review_problem(answer_row, job) is None

        stem_record = stem_row.split_evidence["ai_review"]
        assert stem_row.stem_text == final_stem and stem_row.embedding_status == "stale"
        assert stem_record["response_schema"] == SCHEMA and stem_record["status"] == "passed"
        assert stem_record["content_hash"] == content_hash_of(stem_row)
        assert stem_record["result"]["field_checks"]["stem_text"] == "ok"
        assert stem_record["result"]["content_checks"]["transcription"] == "consistent"
        assert stem_record["_validated_response"]["field_checks"]["stem_text"] == "incorrect"
        assert stem_record["result"]["applied_corrections"][0]["before"] == before_stem
        assert candidate_content_provenance(stem_row)["stem"]["source"] == "original"
        assert current_ai_review_passed(stem_row, job) is True

        calls: list[str] = []

        def forbidden(request):
            calls.append(request["candidate_id"])
            raise AssertionError("已缓存题目不应再次调用审核模型")

        run_ai_review(session, job_id, reviewer=forbidden)
        session.expire_all()
        answer_row = session.get(QuestionCandidate, answer_target.id)
        stem_row = session.get(QuestionCandidate, stem_target.id)
        assert calls == []
        assert answer_row.answer_text == "C"
        assert len(answer_row.split_evidence["ai_review"]["result"]["applied_corrections"]) == 1
        assert current_ai_review_passed(answer_row, job) is True
        assert stem_row.stem_text == final_stem
        assert len(stem_row.split_evidence["ai_review"]["result"]["applied_corrections"]) == 1
        assert current_ai_review_passed(stem_row, job) is True


def test_human_edit_before_save_wins_over_late_confirmed_correction(
    sessions, tmp_path, monkeypatch
):
    """执行中人工修改候选：迟到确定修正不覆盖人工内容，本轮记为 stale。"""
    with sessions() as session:
        _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        target = candidates[0]

        def reviewer(request):
            if request["candidate_id"] == str(target.id):
                # 模型响应返回前，人工在同一真实库改了候选备注。
                with sessions() as editor:
                    edited = editor.get(QuestionCandidate, target.id)
                    edited.notes_text = "人工备注"
                    editor.commit()
                return normal(
                    request,
                    source_content={"answer": "present", "solution": "absent", "notes": "absent"},
                    field_checks={
                        "stem_text": "ok",
                        "options_json": "not_applicable",
                        "answer_text": "missing",
                        "solution_text": "not_applicable",
                        "figures": "not_applicable",
                        "notes_text": "not_applicable",
                        "formulas": "not_applicable",
                    },
                    corrections=[
                        {
                            "field": "answer_text",
                            "value": "C",
                            "source": "original",
                            "certainty": "confirmed",
                            "reason": "原图印有答案 C",
                            "evidence": _evidence(request),
                        }
                    ],
                )
            return normal(request)

        run_ai_review(session, job_id, reviewer=reviewer)
        session.expire_all()
        job = session.get(ImportJob, job_id)
        row = session.get(QuestionCandidate, target.id)
        progress = job.stage_states["ai_review"]["questions"][str(row.id)]

        assert row.notes_text == "人工备注"
        assert row.answer_text in (None, ""), "迟到修正不能覆盖人工编辑后的候选"
        assert progress["status"] == "stale" and progress["reason"] == "candidate_changed"
        assert current_ai_review_passed(row, job) is False


def test_corrected_notes_survive_embedding_route_and_publication(sessions, tmp_path, monkeypatch):
    """确定修正的原文备注经向量化/分流批准后完整发布到正式题。"""
    with sessions() as session:
        _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        target = candidates[0]

        def reviewer(request):
            if request["candidate_id"] != str(target.id):
                return normal(request)
            return normal(
                request,
                source_content={"answer": "absent", "solution": "absent", "notes": "present"},
                field_checks={
                    "stem_text": "ok",
                    "options_json": "not_applicable",
                    "answer_text": "not_applicable",
                    "solution_text": "not_applicable",
                    "figures": "not_applicable",
                    "notes_text": "missing",
                    "formulas": "not_applicable",
                },
                corrections=[
                    {
                        "field": "notes_text",
                        "value": "【备注】本题仅供培优班使用",
                        "source": "original",
                        "certainty": "confirmed",
                        "reason": "原图底部印有原文备注",
                        "evidence": _evidence(request, "原图底部印有原文备注"),
                    }
                ],
            )

        run_ai_review(session, job_id, reviewer=reviewer)
        session.expire_all()
        job = session.get(ImportJob, job_id)
        rows = _rows(session, job_id)
        assert all(current_ai_review_passed(row, job) for row in rows)
        assert session.get(QuestionCandidate, target.id).notes_text == "【备注】本题仅供培优班使用"

        run_embedding(session, job_id, client_factory=_FakeEmbeddingClient)
        assert run_import_job(session, job_id) is True
        run_route(session, job_id)
        session.expire_all()

        questions = list(
            session.scalars(select(Question).where(Question.created_by_job_id == job_id))
        )
        assert len(questions) == 2
        published = next(question for question in questions if question.notes_text)
        sibling = next(question for question in questions if not question.notes_text)
        assert published.notes_text == "【备注】本题仅供培优班使用"
        assert published.content_provenance["notes"]["source"] == "original"
        assert published.answer_text in (None, "") and published.solution_text in (None, "")
        assert sibling.answer_text in (None, "") and sibling.solution_text in (None, "")
        assert not sibling.content_provenance


def test_legacy_v3_saved_cache_still_replays_without_new_calls(sessions, tmp_path, monkeypatch):
    """旧 v3 已保存缓存仍是有效批准：新部署不追溯作废，也不重新调用模型。"""
    with sessions() as session:
        _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        job = session.get(ImportJob, job_id)
        target = candidates[0]

        legacy_request = prepare_request(
            session, job, target, binding=job.stage_inputs["ai_review"]["binding"]
        )
        legacy_request.pop("response_schema", None)
        _legacy_review_cache(session, job, target, payload=_v3(legacy_request))
        session.commit()
        session.expire_all()
        job = session.get(ImportJob, job_id)
        row = session.get(QuestionCandidate, target.id)
        assert row.split_evidence["ai_review"]["status"] == "passed"
        assert "response_schema" not in row.split_evidence["ai_review"]
        assert current_ai_review_passed(row, job) is True

        calls: list[str] = []

        def reviewer(request):
            calls.append(request["candidate_id"])
            return normal(request)

        run_ai_review(session, job_id, reviewer=reviewer)
        assert str(target.id) not in calls, "历史 v3 缓存不能被现行 v6 审核重跑"
        session.expire_all()
        assert session.get(QuestionCandidate, target.id).answer_text in (None, "")


def test_old_v4_saved_approval_keeps_its_original_semantics_without_calls(
    sessions, tmp_path, monkeypatch
):
    """旧 v4 已保存批准保持原语义：现行 v6 审核命中缓存，不再调用模型。"""
    with sessions() as session:
        job, target = setup_text(session, tmp_path, monkeypatch)
        req = prepare_request(
            session, job, target, binding=job.stage_inputs["ai_review"]["binding"]
        )
        req["response_schema"] = TRANSCRIPTION_V4_SCHEMA
        record = _legacy_review_cache(session, job, target, payload=_v4(req))
        # 历史写入方记录当时的 wire；直接重构历史记录而非新跑一次 v4。
        record["response_schema"] = TRANSCRIPTION_V4_SCHEMA
        evidence = deepcopy(target.split_evidence)
        evidence["ai_review"] = record
        target.split_evidence = evidence
        session.commit()
        assert current_ai_review_passed(target, job)

        seen: list[str] = []

        def reviewer(request):
            seen.append(request["candidate_id"])
            return normal(request)

        run_ai_review(session, job.id, reviewer=reviewer)
        assert str(target.id) not in seen


def test_published_candidate_is_write_protected_from_late_corrections(
    sessions, tmp_path, monkeypatch
):
    """已批准/已发布的候选不被迟到修正覆盖：审核直接跳过受保护行。"""
    with sessions() as session:
        _seeded, job_id, _candidates, _gateway = _confirmed_candidates(
            session, tmp_path, monkeypatch
        )
        _seed_review_binding(session, session.get(ImportJob, job_id))
        run_ai_review(session, job_id, reviewer=normal)
        session.expire_all()
        run_embedding(session, job_id, client_factory=_FakeEmbeddingClient)
        assert run_import_job(session, job_id) is True
        run_route(session, job_id)
        session.expire_all()
        published = _rows(session, job_id)
        assert [row.status for row in published] == [
            CandidateStatus.approved,
            CandidateStatus.approved,
        ]
        before = [(row.id, row.answer_text, row.notes_text, row.version) for row in published]

        # 模拟发布后的一次重跑：任务回到可审核停点，但候选已是已批准/已发布状态。
        job = session.get(ImportJob, job_id)
        job.status = ImportJobStatus.running
        job.current_stage = ImportJobStage.embedding
        job.stage_states = {
            **job.stage_states,
            "extracting_questions": {
                **job.stage_states["extracting_questions"],
                "status": "succeeded",
            },
        }
        session.commit()

        calls: list[str] = []

        def late(request):
            calls.append(request["candidate_id"])
            return normal(
                request,
                source_content={"answer": "present", "solution": "absent", "notes": "absent"},
                field_checks={
                    "stem_text": "ok",
                    "options_json": "not_applicable",
                    "answer_text": "missing",
                    "solution_text": "not_applicable",
                    "figures": "not_applicable",
                    "notes_text": "not_applicable",
                    "formulas": "not_applicable",
                },
                corrections=[
                    {
                        "field": "answer_text",
                        "value": "迟到的答案",
                        "source": "original",
                        "certainty": "confirmed",
                        "reason": "迟到的确定修正",
                        "evidence": _evidence(request),
                    }
                ],
            )

        run_ai_review(session, job_id, reviewer=late)
        session.expire_all()
        after = [
            (row.id, row.answer_text, row.notes_text, row.version)
            for row in _rows(session, job_id)
        ]
        assert calls == [], "已发布/已批准候选不能再进入审核模型"
        assert after == before, "迟到修正不得改写已批准/已发布内容或版本"


def test_figure_role_repair_keeps_identity_through_save_replay_and_publication(
    sessions, tmp_path, monkeypatch
):
    """配图角色修复保持资产身份、清理解析门禁，并经二审复核与发布写入正式题。"""
    with sessions() as session:
        job, target = setup_figure(session, tmp_path, monkeypatch)
        bundle = load_confirmed_bundle(session, job, target.split_evidence["question_key"])
        old_figures = deepcopy(target.figures)
        evidence = deepcopy(target.split_evidence)
        evidence["problems"] = ["figure_binding_unresolved"]
        target.split_evidence, target.hard_gate_failed = evidence, True
        session.commit()

        def reviewer(req):
            result = _figure_ok(req)
            if req["candidate_id"] == str(target.id):
                result["field_checks"]["figures"] = "misplaced"
                result["content_checks"]["figure_correspondence"] = "mismatched"
                figure_correction = _correction(
                    req,
                    "figures",
                    [
                        {
                            "figure_id": asset["figure_id"],
                            "role": "solution",
                            "option_label": None,
                        }
                        for asset in req["bundle"]["figure_assets"]
                    ],
                )
                result["corrections"] = [figure_correction]
                result["issues"] = [
                    {
                        "code": "figure_misplaced",
                        "field": "figure_correspondence",
                        "certainty": "confirmed",
                        "message": "原图中的图属于解析，不是题干",
                        "resolved_by": ["figures"],
                        "affected_fields": ["figures"],
                        "evidence": figure_correction["evidence"],
                    }
                ]
            return result

        run_ai_review(
            session,
            job.id,
            reviewer=reviewer,
            post_repair_verifier=_verify_ok,
        )
        session.expire_all()
        row, job = session.get(QuestionCandidate, target.id), session.get(ImportJob, job.id)
        assert row.figures == [
            {
                **figure,
                "role": "solution",
                **({"option_label": None} if "option_label" in figure else {}),
            }
            for figure in old_figures
        ]
        assert not row.hard_gate_failed
        assert "figure_binding_unresolved" not in row.split_evidence["problems"]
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
        assert row.status == CandidateStatus.approved, (
            row.duplicate_evidence,
            row.split_evidence.get("problems"),
            row.split_evidence.get("ai_review", {}).get("status"),
        )
        formal = session.scalar(
            select(Question).where(
                Question.created_by_job_id == job.id, Question.stem_text == row.stem_text
            )
        )
        assert formal is not None and formal.figures
        assert all(figure["role"] == "solution" for figure in formal.figures)


def test_unknown_structural_problem_is_never_cleared_and_blocks_approval(
    sessions, tmp_path, monkeypatch
):
    """未知结构门禁不被真图 absent 消解；仅空字段门禁在真图 absent 时消解。"""
    with sessions() as session:
        _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        job = session.get(ImportJob, job_id)
        _seed_review_binding(session, job)
        _seed_secondary_review_binding(session, job)
        blocked_target, clearable_target = candidates[0], candidates[1]

        blocked_evidence = dict(blocked_target.split_evidence)
        blocked_evidence["problems"] = ["answer_expected_missing", "solution_source_ref_missing"]
        blocked_evidence["content_hash"] = content_hash_of(blocked_target)
        blocked_target.split_evidence = blocked_evidence
        blocked_target.hard_gate_failed = True

        clearable_evidence = dict(clearable_target.split_evidence)
        clearable_evidence["problems"] = ["answer_expected_missing", "solution_expected_missing"]
        clearable_evidence["content_hash"] = content_hash_of(clearable_target)
        clearable_target.split_evidence = clearable_evidence
        clearable_target.hard_gate_failed = True
        session.commit()

        run_ai_review(session, job_id, reviewer=normal, post_repair_verifier=_verify_ok)
        session.expire_all()
        job = session.get(ImportJob, job_id)
        blocked_row = session.get(QuestionCandidate, blocked_target.id)
        clearable_row = session.get(QuestionCandidate, clearable_target.id)

        problems = blocked_row.split_evidence.get("problems") or []
        assert problems == ["solution_source_ref_missing"]
        assert "answer_expected_missing" not in problems
        assert blocked_row.hard_gate_failed is True
        assert blocked_row.split_evidence["ai_review"]["status"] == "needs_review"
        assert current_ai_review_passed(blocked_row, job) is False

        assert clearable_row.answer_text in (None, "") and clearable_row.solution_text in (None, "")
        assert clearable_row.split_evidence.get("problems") == []
        assert clearable_row.hard_gate_failed is False
        assert clearable_row.split_evidence["ai_review"]["status"] == "passed"
        assert current_ai_review_passed(clearable_row, job) is True


def test_honest_missing_with_uncertain_correction_stays_needs_review(
    sessions, tmp_path, monkeypatch
):
    """原图有答案但候选空且不确定：uncertain correction 落 needs_review，绝不自动应用。"""
    with sessions() as session:
        _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        job = session.get(ImportJob, job_id)
        _seed_review_binding(session, job)
        _seed_secondary_review_binding(session, job)
        target = candidates[0]

        def reviewer(request):
            if request["candidate_id"] != str(target.id):
                return normal(request)
            evidence = _evidence(request, "原图下方印有模糊【答案】C，无法完全确认")
            return normal(
                request,
                source_content={"answer": "present", "solution": "absent", "notes": "absent"},
                field_checks={
                    "stem_text": "ok",
                    "options_json": "not_applicable",
                    "answer_text": "missing",
                    "solution_text": "not_applicable",
                    "figures": "not_applicable",
                    "notes_text": "not_applicable",
                    "formulas": "not_applicable",
                },
                corrections=[
                    {
                        "field": "answer_text",
                        "value": "C",
                        "source": "original",
                        "certainty": "uncertain",
                        "reason": "原图下方印有【答案】C，但字迹不清",
                        "evidence": evidence,
                    }
                ],
                issues=[
                    {
                        "code": "answer_missing",
                        "field": "answer_text",
                        "certainty": "uncertain",
                        "message": "原图有答案而候选为空且无法确认",
                        "evidence": evidence,
                        "affected_fields": ["answer_text"],
                    }
                ],
                unresolved=[
                    {
                        "field": "answer_text",
                        "code": "ambiguous",
                        "message": "原图答案字迹模糊，需人工确认",
                        "evidence": evidence,
                        "affected_fields": ["answer_text"],
                    }
                ],
            )

        run_ai_review(session, job_id, reviewer=reviewer, post_repair_verifier=_verify_ok)
        session.expire_all()
        job = session.get(ImportJob, job_id)
        row = session.get(QuestionCandidate, target.id)
        record = row.split_evidence["ai_review"]
        assert record["status"] == "needs_review"
        assert row.answer_text in (None, ""), "uncertain correction 只是建议，不能自动写入"
        assert record["result"]["corrections"][0]["value"] == "C"
        assert record["result"]["applied_corrections"] == []
        assert {item["code"] for item in record["issues"]} >= {"ai_review_repair_unresolved"}
        assert row.status is CandidateStatus.review_required
        assert current_ai_review_passed(row, job) is False


def _compact_response(request: dict) -> dict:
    """真实请求（图片由引擎读取）对应的 compact 响应：缺答案/解析时补全。"""

    return _compact(
        request,
        candidate_id=request["candidate_id"],
        bundle_hash=request["bundle_hash"],
        input_content_hash=request["input_content_hash"],
        inspected_image_ids=[image["image_id"] for image in request["images"]],
    )


def test_legacy_v2_cache_with_generation_still_replays(sessions, tmp_path, monkeypatch):
    """历史 compact-v2 缓存（含已生成答案/解析与来源）重放仍成立，无追溯撤销。"""

    with sessions() as session:
        _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        job = session.get(ImportJob, job_id)
        target = candidates[0]

        legacy_request = prepare_request(
            session, job, target, binding=job.stage_inputs["ai_review"]["binding"],
        )
        legacy_request.pop("response_schema", None)
        payload = _compact_response(legacy_request)
        _legacy_review_cache(session, job, target, payload=payload)
        session.commit()

        session.expire_all()
        job = session.get(ImportJob, job_id)
        row = session.get(QuestionCandidate, target.id)
        record = row.split_evidence["ai_review"]
        assert "response_schema" not in record, "历史缓存没有 v3 标记"
        assert record["status"] == "passed"
        assert row.answer_text == "42" and row.solution_text == "因为 6×7=42"
        assert current_ai_review_passed(row, job) is True
        assert row.split_evidence["content_provenance"]["answer"]["source"] == "ai_generated"
        public = serialize_ai_review(record)
        assert public["result"]["generated_content"]["answer_text"]["text"] == "42"
        # 新 v3 请求不能把旧 compact 响应当作降级通过。
        with pytest.raises(ReviewFailure):
            evaluate_response(
                payload, {**legacy_request, "response_schema": TRANSCRIPTION_SCHEMA}, blockers=[],
            )


def test_legacy_v1_cache_with_generation_still_replays(sessions, tmp_path, monkeypatch):
    """历史 v1 缓存（无 schema_version）重放仍成立，旧结果不被新契约作废。"""

    with sessions() as session:
        _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        job = session.get(ImportJob, job_id)
        target = candidates[0]

        legacy_request = prepare_request(
            session, job, target, binding=job.stage_inputs["ai_review"]["binding"],
        )
        legacy_request.pop("response_schema", None)
        payload = _review_response(legacy_request, generated_answer="42",
                                   generated_solution="因为 6×7=42")
        _legacy_review_cache(session, job, target, payload=payload)
        session.commit()

        session.expire_all()
        job = session.get(ImportJob, job_id)
        row = session.get(QuestionCandidate, target.id)
        record = row.split_evidence["ai_review"]
        assert record["status"] == "passed"
        assert "result" not in record
        assert row.answer_text == "42" and row.solution_text == "因为 6×7=42"
        assert current_ai_review_passed(row, job) is True
        assert "result" not in (serialize_ai_review(record) or {})
