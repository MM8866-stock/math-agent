"""transcription-v4 真实保存纵切：确定修正落库、重放免重复、人工编辑不被迟到覆盖。

只替换外部模型 HTTP（注入 ``reviewer``）；材料读取、候选行、内容摘要、来源记录、
``current_ai_review_passed`` 重放、发布门禁全部走生产代码。旧 v1/v2/v3 缓存重放由
``test_ai_review_compact_contract.py`` / ``test_transcription_review.py`` 覆盖。
"""

from __future__ import annotations

import pytest
from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from app.models import (
    CandidateStatus,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    Question,
    QuestionCandidate,
)
from app.services.imports.ai_review import (
    ai_review_problem,
    current_ai_review_passed,
    run_ai_review,
)
from app.services.imports.ai_review_transcription_v4 import TRANSCRIPTION_V4_SCHEMA
from app.services.imports.stages.embed import run_embedding
from app.services.imports.stages.route import run_route
from app.services.questions.content_provenance import field_content_hash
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


def _evidence(request: dict, observation: str = "原图该位置印有答案") -> dict:
    return {"image_ids": [request["images"][0]["image_id"]], "observation": observation}


def _v4(request: dict, **overrides) -> dict:
    """默认响应：原图无答案/解析/备注，候选空，全字段正常通过。"""

    payload = {
        "schema_version": TRANSCRIPTION_V4_SCHEMA,
        "candidate_id": request["candidate_id"],
        "bundle_hash": request["bundle_hash"],
        "input_content_hash": request["input_content_hash"],
        "inspected_image_ids": [image["image_id"] for image in request["images"]],
        "content_checks": {
            "source_completeness": "complete",
            "transcription": "consistent",
            "figure_correspondence": "not_applicable",
        },
        "source_content": {"answer": "absent", "solution": "absent", "notes": "absent"},
        "field_checks": {
            "stem_text": "ok", "options_json": "not_applicable", "answer_text": "not_applicable",
            "solution_text": "not_applicable", "figures": "not_applicable",
            "notes_text": "not_applicable", "formulas": "not_applicable",
        },
        "corrections": [],
        "source_conflicts": [],
        "issues": [],
    }
    payload.update(overrides)
    return payload


def _rows(session, job_id):
    return list(session.scalars(
        select(QuestionCandidate)
        .where(QuestionCandidate.import_job_id == job_id)
        .order_by(QuestionCandidate.source_order)
    ))


def test_confirmed_correction_is_saved_replayed_and_not_applied_twice(sessions, tmp_path, monkeypatch):
    """确定修正写入候选/摘要/来源，重放成立；再次审核命中缓存，不再调用或重复应用。"""

    with sessions() as session:
        _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        target = candidates[0]
        before_hash = content_hash_of(target)
        before_fingerprint = target.content_fingerprint

        def reviewer(request):
            if request["candidate_id"] != str(target.id):
                return _v4(request)
            return _v4(
                request,
                source_content={"answer": "present", "solution": "absent", "notes": "absent"},
                field_checks={
                    "stem_text": "ok", "options_json": "not_applicable", "answer_text": "missing",
                    "solution_text": "not_applicable", "figures": "not_applicable",
                    "notes_text": "not_applicable", "formulas": "not_applicable",
                },
                corrections=[{
                    "field": "answer_text", "value": "C", "source": "original",
                    "certainty": "confirmed", "reason": "原图下方印有【答案】C，候选为空",
                    "evidence": _evidence(request),
                }],
            )

        run_ai_review(session, job_id, reviewer=reviewer)
        session.expire_all()
        job = session.get(ImportJob, job_id)
        row = session.get(QuestionCandidate, target.id)
        record = row.split_evidence["ai_review"]

        assert row.answer_text == "C"
        assert content_hash_of(row) != before_hash
        # 答案不属于同题指纹/向量内容：修正答案不得改写指纹。
        assert row.content_fingerprint == before_fingerprint
        assert row.split_evidence["content_hash"] == content_hash_of(row)
        assert record["status"] == "passed"
        assert record["response_schema"] == TRANSCRIPTION_V4_SCHEMA
        [applied] = record["result"]["applied_corrections"]
        assert (applied["field"], applied["before"], applied["after"]) == ("answer_text", None, "C")
        assert applied["source"] == "original"
        # 证据只引用本题真实送审图片，公开 model 不含凭证。
        assert set(applied["evidence"]["image_ids"]) == {
            image["image_id"] for image in record["_image_manifest"]
        }
        assert set(applied["model"]) >= {"model_name", "provider_id", "binding_id", "config_version"}
        assert "api_key" not in applied["model"] and "api_url" not in applied["model"]
        # 原文来源，不是 AI 生成；内容摘要与修后字段一致。
        provenance = row.split_evidence["content_provenance"]["answer"]
        assert provenance["source"] == "original"
        assert provenance["content_hash"] == field_content_hash("C")
        assert current_ai_review_passed(row, job) is True
        assert ai_review_problem(row, job) is None

        calls: list[str] = []

        def forbidden(request):
            calls.append(request["candidate_id"])
            raise AssertionError("已缓存题目不应再次调用审核模型")

        run_ai_review(session, job_id, reviewer=forbidden)
        session.expire_all()
        row = session.get(QuestionCandidate, target.id)
        assert calls == []
        assert row.answer_text == "C"
        assert len(row.split_evidence["ai_review"]["result"]["applied_corrections"]) == 1
        assert current_ai_review_passed(row, job) is True


def test_human_edit_before_save_wins_over_late_confirmed_correction(sessions, tmp_path, monkeypatch):
    """执行中人工修改候选：迟到修正不覆盖人工内容，本轮记为 stale。"""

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
                return _v4(
                    request,
                    source_content={"answer": "present", "solution": "absent", "notes": "present"},
                    field_checks={
                        "stem_text": "ok", "options_json": "not_applicable", "answer_text": "missing",
                        "solution_text": "not_applicable", "figures": "not_applicable",
                        "notes_text": "ok", "formulas": "not_applicable",
                    },
                    corrections=[{
                        "field": "answer_text", "value": "C", "source": "original",
                        "certainty": "confirmed", "reason": "原图印有答案 C", "evidence": _evidence(request),
                    }],
                )
            return _v4(request)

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
                return _v4(request)
            return _v4(
                request,
                source_content={"answer": "absent", "solution": "absent", "notes": "present"},
                field_checks={
                    "stem_text": "ok", "options_json": "not_applicable", "answer_text": "not_applicable",
                    "solution_text": "not_applicable", "figures": "not_applicable",
                    "notes_text": "missing", "formulas": "not_applicable",
                },
                corrections=[{
                    "field": "notes_text", "value": "【备注】本题仅供培优班使用", "source": "original",
                    "certainty": "confirmed", "reason": "原图底部印有原文备注", "evidence": _evidence(request),
                }],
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

        questions = list(session.scalars(select(Question).where(Question.created_by_job_id == job_id)))
        assert len(questions) == 2
        published = next(question for question in questions if question.notes_text)
        assert published.notes_text == "【备注】本题仅供培优班使用"
        assert published.content_provenance["notes"]["source"] == "original"
        assert published.answer_text in (None, "") and published.solution_text in (None, "")


def test_legacy_v3_saved_cache_still_replays_without_new_calls(sessions, tmp_path, monkeypatch):
    """旧 v3 已保存缓存仍是有效批准：新部署不追溯作废，也不重新调用模型。"""

    from tests.test_ai_review_compact_contract import _legacy_review_cache
    from tests.test_transcription_review import _v3

    with sessions() as session:
        _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        job = session.get(ImportJob, job_id)
        target = candidates[0]

        from app.services.imports.ai_review_materials import prepare_request

        legacy_request = prepare_request(
            session, job, target, binding=job.stage_inputs["ai_review"]["binding"],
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
            return _v4(request)

        run_ai_review(session, job_id, reviewer=reviewer)
        assert str(target.id) not in calls, "历史 v3 缓存不能被新 v4 审核重跑"
        session.expire_all()
        assert session.get(QuestionCandidate, target.id).answer_text in (None, "")


def test_published_candidate_is_write_protected_from_late_corrections(sessions, tmp_path, monkeypatch):
    """已批准/已发布的候选不被迟到修正覆盖：审核直接跳过受保护行。"""

    with sessions() as session:
        _seeded, job_id, candidates, _gateway = _confirmed_candidates(session, tmp_path, monkeypatch)
        _seed_review_binding(session, session.get(ImportJob, job_id))
        run_ai_review(session, job_id, reviewer=_v4)
        session.expire_all()
        run_embedding(session, job_id, client_factory=_FakeEmbeddingClient)
        assert run_import_job(session, job_id) is True
        run_route(session, job_id)
        session.expire_all()
        published = _rows(session, job_id)
        assert [row.status for row in published] == [CandidateStatus.approved, CandidateStatus.approved]
        before = [(row.id, row.answer_text, row.notes_text, row.version) for row in published]
        # 模拟发布后的一次重跑：任务回到可审核停点，但候选已是已批准/已发布状态。
        job = session.get(ImportJob, job_id)
        job.status = ImportJobStatus.running
        job.current_stage = ImportJobStage.embedding
        job.stage_states = {
            **job.stage_states,
            "extracting_questions": {**job.stage_states["extracting_questions"], "status": "succeeded"},
        }
        session.commit()

        calls: list[str] = []

        def late(request):
            calls.append(request["candidate_id"])
            return _v4(
                request,
                source_content={"answer": "present", "solution": "absent", "notes": "absent"},
                field_checks={
                    "stem_text": "ok", "options_json": "not_applicable", "answer_text": "missing",
                    "solution_text": "not_applicable", "figures": "not_applicable",
                    "notes_text": "not_applicable", "formulas": "not_applicable",
                },
                corrections=[{
                    "field": "answer_text", "value": "迟到的答案", "source": "original",
                    "certainty": "confirmed", "reason": "迟到的确定修正", "evidence": _evidence(request),
                }],
            )

        run_ai_review(session, job_id, reviewer=late)
        session.expire_all()
        after = [(row.id, row.answer_text, row.notes_text, row.version) for row in _rows(session, job_id)]
        assert calls == [], "已发布/已批准候选不能再进入审核模型"
        assert after == before, "迟到修正不得改写已批准/已发布内容或版本"


@pytest.mark.asyncio
async def test_candidate_patch_saves_and_clears_notes_without_touching_vector(
    client, db_session, monkeypatch
):
    """候选 PATCH 保存/清空原文备注，且不改指纹、不删向量（备注不是向量内容）。"""

    from app.models import QuestionEmbedding
    from tests.test_review_api import _make_candidate

    _paper, _job, candidate = await _make_candidate(db_session)
    fingerprint = candidate.content_fingerprint
    monkeypatch.setattr(
        "app.api.reviews.dispatch_candidate_embedding_refresh.delay",
        lambda *args, **kwargs: pytest.fail("备注不是向量内容，不应投递向量刷新"),
    )

    saved = await client.patch(
        f"/api/v1/question-candidates/{candidate.id}",
        json={"version": 1, "notes_text": "【备注】仅供培优班"},
    )
    assert saved.status_code == 200
    assert saved.json()["notes_text"] == "【备注】仅供培优班"
    assert saved.json()["content_fingerprint"] == fingerprint
    assert saved.json()["version"] == 2
    assert await db_session.scalar(
        select(QuestionEmbedding).where(QuestionEmbedding.candidate_id == candidate.id)
    ) is not None

    cleared = await client.patch(
        f"/api/v1/question-candidates/{candidate.id}",
        json={"version": 2, "notes_text": None},
    )
    assert cleared.status_code == 200
    assert cleared.json()["notes_text"] is None
    assert cleared.json()["version"] == 3
