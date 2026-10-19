"""transcription-v4 真实引擎纵切：无答案/解析图 + 候选空 → 保存 → 自动批准。

`prepare_request` 现在固定送出 v4 wire；这里只替换外部 HTTP（reviewer），材料读取、
候选持久化、`current_ai_review_passed` 重放与发布门禁全部走生产代码。旧 v1/v2/v3 缓存
重放由既有 `test_ai_review_compact_contract.py` 与本文件的 `_v3` 历史缓存构造覆盖。
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.models import CandidateStatus, ImportJob, Question, QuestionCandidate
from app.services.imports.ai_review import ai_review_problem, current_ai_review_passed, run_ai_review
from app.services.imports.ai_review_transcription import TRANSCRIPTION_SCHEMA
from app.services.imports.ai_review_transcription_v4 import TRANSCRIPTION_V4_SCHEMA
from app.services.imports.stages.embed import run_embedding
from app.services.imports.stages.route import run_route
from app.services.questions.content_provenance import serialize_ai_review
from app.services.questions.source_review import content_hash_of
from app.tasks.import_pipeline.dispatcher import run_import_job
from tests.conftest import TEST_DB_SYNC_URL
from tests.test_ai_review_engine import (
    _FakeEmbeddingClient,
    _confirmed_candidates,
    _seed_review_binding,
)


@pytest.fixture
def sessions(clean_business_tables):
    engine = create_engine(TEST_DB_SYNC_URL, poolclass=NullPool)
    try:
        yield sessionmaker(engine, expire_on_commit=False)
    finally:
        engine.dispose()


def _v3(request: dict, **overrides) -> dict:
    """按真实请求生成一份全部正常的 v3 响应；原图无答案、解析时字段留空不适用。"""

    image_ids = [image["image_id"] for image in request["images"]]
    payload = {
        "schema_version": TRANSCRIPTION_SCHEMA,
        "candidate_id": request["candidate_id"],
        "bundle_hash": request["bundle_hash"],
        "input_content_hash": request["input_content_hash"],
        "inspected_image_ids": image_ids,
        "content_checks": {
            "source_completeness": "complete",
            "transcription": "consistent",
            "figure_correspondence": "not_applicable",
        },
        "source_content": {"answer": "absent", "solution": "absent"},
        "field_checks": {
            "stem_text": "ok", "options_json": "not_applicable",
            "answer_text": "not_applicable", "solution_text": "not_applicable",
            "figures": "not_applicable",
        },
        "corrections": [],
        "source_conflicts": [],
        "issues": [],
    }
    payload.update(overrides)
    return payload


def _v4(request: dict, **overrides) -> dict:
    """按真实 v4 请求生成全部正常的响应；原图无答案解析备注时字段留空不适用。"""

    payload = _v3(request)
    payload["schema_version"] = TRANSCRIPTION_V4_SCHEMA
    payload["source_content"] = {"answer": "absent", "solution": "absent", "notes": "absent"}
    payload["field_checks"] = {
        "stem_text": "ok", "options_json": "not_applicable",
        "answer_text": "not_applicable", "solution_text": "not_applicable",
        "figures": "not_applicable", "notes_text": "not_applicable",
        "formulas": "not_applicable",
    }
    payload.update(overrides)
    return payload


def _evidence(request: dict) -> dict:
    return {"image_ids": [request["images"][0]["image_id"]], "observation": "原图该位置没有答案"}


def test_absent_answer_and_solution_save_passed_without_generation_and_replay(sessions, tmp_path, monkeypatch):
    """核心纵切：图无答案/解析、候选空 → v4 passed 保存，不生成，重放成立。"""

    seen: list[dict] = []

    with sessions() as session:
        _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))

        run_ai_review(session, job_id, reviewer=lambda request: seen.append(request) or _v4(request))
        session.expire_all()
        job = session.get(ImportJob, job_id)
        rows = list(session.scalars(
            select(QuestionCandidate)
            .where(QuestionCandidate.import_job_id == job_id)
            .order_by(QuestionCandidate.source_order)
        ))
        assert len(seen) == len(rows) == 2
        for request in seen:
            # 新 prepare 必送 v4 wire；旧 v1/v2/v3 形状不会被当作 v4。
            assert request["response_schema"] == TRANSCRIPTION_V4_SCHEMA
            assert request["messages"][0]["content"].startswith("仅审核候选与全部送审图片的图文一致性")
        for row in rows:
            record = row.split_evidence["ai_review"]
            assert record["status"] == "passed"
            assert record["response_schema"] == TRANSCRIPTION_V4_SCHEMA
            assert record["result"]["schema_version"] == TRANSCRIPTION_V4_SCHEMA
            assert set(record["result"]) == {
                "schema_version", "content_checks", "source_content", "field_checks",
                "corrections", "source_conflicts", "issues", "applied_corrections",
            }
            assert record["result"]["applied_corrections"] == []
            # 不写答案解析、不生成、不冻结快照；additions 恒为空。
            assert row.answer_text in (None, "") and row.solution_text in (None, "")
            assert "generated_content" not in record["result"]
            assert "generated_answer" not in json.dumps(record, ensure_ascii=False)
            assert current_ai_review_passed(row, job) is True
            assert ai_review_problem(row, job) is None
            public = serialize_ai_review(record)
            assert public["response_schema"] == TRANSCRIPTION_V4_SCHEMA
            assert set(public["result"]) == set(record["result"])
            assert set(public["checks"]) == {
                "source_completeness", "question_completeness", "figure_correspondence",
                "transcription", "options_and_formulas", "answer_presence", "solution_presence",
                "notes_presence",
            }
            assert "answer_correctness" not in public["checks"]
            assert "ai_generated" not in json.dumps(public, ensure_ascii=False)


def test_real_rule_free_v4_pass_reaches_automatic_publication(sessions, tmp_path, monkeypatch):
    """真实保存后继续向量化/分流：图文一致且原图无答案解析的题自动发布正式题。"""

    with sessions() as session:
        _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        run_ai_review(session, job_id, reviewer=_v4)
        session.expire_all()
        job = session.get(ImportJob, job_id)
        rows = list(session.scalars(
            select(QuestionCandidate)
            .where(QuestionCandidate.import_job_id == job_id)
            .order_by(QuestionCandidate.source_order)
        ))
        assert all(current_ai_review_passed(row, job) for row in rows)

        run_embedding(session, job_id, client_factory=_FakeEmbeddingClient)
        assert run_import_job(session, job_id) is True
        run_route(session, job_id)
        session.expire_all()
        rows = list(session.scalars(
            select(QuestionCandidate)
            .where(QuestionCandidate.import_job_id == job_id)
            .order_by(QuestionCandidate.source_order)
        ))
        assert [row.status for row in rows] == [CandidateStatus.approved, CandidateStatus.approved]
        questions = list(session.scalars(select(Question).where(Question.created_by_job_id == job_id)))
        assert len(questions) == 2
        for question in questions:
            # 自动批准不生成答案或解析，也不把 AI 标成来源。
            assert question.answer_text in (None, "") and question.solution_text in (None, "")
            assert not question.content_provenance


def test_clearable_missing_codes_are_removed_only_for_real_v4_pass(sessions, tmp_path, monkeypatch):
    """旧空字段门禁仅由真图 absent 解释时移除，不清除真实结构问题。"""

    with sessions() as session:
        _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        target = candidates[0]
        evidence = dict(target.split_evidence)
        evidence["problems"] = ["answer_expected_missing", "solution_expected_missing"]
        evidence["content_hash"] = content_hash_of(target)
        target.split_evidence = evidence
        target.hard_gate_failed = True
        session.commit()

        run_ai_review(session, job_id, reviewer=_v4)
        session.expire_all()
        job = session.get(ImportJob, job_id)
        row = session.get(QuestionCandidate, target.id)
        assert row.answer_text in (None, "") and row.solution_text in (None, "")
        assert row.split_evidence.get("problems") == []
        assert row.hard_gate_failed is False
        assert row.split_evidence["ai_review"]["status"] == "passed"
        assert current_ai_review_passed(row, job) is True


def test_unknown_structural_problem_is_never_cleared_and_blocks_approval(sessions, tmp_path, monkeypatch):
    """未知结构门禁不被真图 absent 消解；结论落 needs_review 且继续阻断批准。

    v4 只在有真图证据时消解「空字段」门禁（``answer_expected_missing`` 等，见
    ``test_clearable_missing_codes_are_removed_only_for_real_v4_pass``）；未知来源
    门禁 ``solution_source_ref_missing`` 必须原样保留。
    """

    with sessions() as session:
        _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        target = candidates[0]
        evidence = dict(target.split_evidence)
        evidence["problems"] = ["answer_expected_missing", "solution_source_ref_missing"]
        evidence["content_hash"] = content_hash_of(target)
        target.split_evidence = evidence
        target.hard_gate_failed = True
        session.commit()

        run_ai_review(session, job_id, reviewer=_v4)
        session.expire_all()
        job = session.get(ImportJob, job_id)
        row = session.get(QuestionCandidate, target.id)
        problems = row.split_evidence.get("problems") or []
        assert problems == ["solution_source_ref_missing"]
        assert "answer_expected_missing" not in problems
        assert row.hard_gate_failed is True
        assert row.split_evidence["ai_review"]["status"] == "needs_review"
        assert current_ai_review_passed(row, job) is False


def test_honest_missing_with_uncertain_correction_stays_needs_review(sessions, tmp_path, monkeypatch):
    """原图有答案但候选空且不确定：v4 missing+uncertain correction 落 needs_review，不应用。"""

    with sessions() as session:
        _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        target = candidates[0]

        def reviewer(request):
            if request["candidate_id"] != str(target.id):
                return _v4(request)
            return _v4(
                request,
                source_content={"answer": "present", "solution": "absent", "notes": "absent"},
                field_checks={
                    "stem_text": "ok", "options_json": "not_applicable",
                    "answer_text": "missing", "solution_text": "not_applicable",
                    "figures": "not_applicable", "notes_text": "not_applicable",
                    "formulas": "not_applicable",
                },
                corrections=[{
                    "field": "answer_text", "value": "C", "source": "original",
                    "certainty": "uncertain",
                    "reason": "原图下方印有【答案】C", "evidence": _evidence(request),
                }],
                issues=[{
                    "code": "answer_missing", "field": "answer_text", "certainty": "confirmed",
                    "message": "原图有答案而候选为空", "evidence": _evidence(request),
                }],
            )

        run_ai_review(session, job_id, reviewer=reviewer)
        session.expire_all()
        job = session.get(ImportJob, job_id)
        row = session.get(QuestionCandidate, target.id)
        record = row.split_evidence["ai_review"]
        assert record["status"] == "needs_review"
        assert row.answer_text in (None, ""), "uncertain correction 只是建议，不能自动写入"
        assert record["result"]["corrections"][0]["value"] == "C"
        assert record["result"]["applied_corrections"] == []
        assert {item["code"] for item in record["issues"]} >= {"ai_review_correction_pending"}
        assert row.status is CandidateStatus.review_required
        assert current_ai_review_passed(row, job) is False


def test_present_reported_ok_is_rejected_and_persists_failed(sessions, tmp_path, monkeypatch):
    """原图 present 却报 field ok（候选空）：协议拒绝落 failed，不能自动通过。"""

    with sessions() as session:
        _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        target = candidates[0]

        def bad(request):
            if request["candidate_id"] != str(target.id):
                return _v4(request)
            return _v4(
                request,
                source_content={"answer": "present", "solution": "absent", "notes": "absent"},
                field_checks={
                    "stem_text": "ok", "options_json": "not_applicable",
                    "answer_text": "ok", "solution_text": "not_applicable",
                    "figures": "not_applicable", "notes_text": "not_applicable",
                    "formulas": "not_applicable",
                },
            )

        run_ai_review(session, job_id, reviewer=bad)
        session.expire_all()
        job = session.get(ImportJob, job_id)
        row = session.get(QuestionCandidate, target.id)
        record = row.split_evidence["ai_review"]
        assert record["status"] == "failed"
        assert {item["code"] for item in record["issues"]} >= {"ai_review_invalid_response"}
        assert row.status is CandidateStatus.review_required
        assert current_ai_review_passed(row, job) is False
