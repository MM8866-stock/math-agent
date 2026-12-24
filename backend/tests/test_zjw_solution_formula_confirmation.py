"""解析改框后的当前人工批准与已有题干公式证据。"""

import asyncio
import uuid

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.config import settings
from app.models import File, ImportJob, PaperQuestion, ProcessingArtifact, QuestionCandidate
from app.services.imports.ai_review import current_ai_review_passed, run_ai_review
from app.services.imports.ai_review_contract import review_echo_token
from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA
from tests.test_ai_review_zjw_flow import _extract_zjw, _seed_review_binding
from tests.test_zjw_solution_figures import RECTS, _snapshot, _tokens


@pytest.fixture
async def verified_formula_paper(
    db_session, sync_session_factory, clean_business_tables, monkeypatch, tmp_path, no_outbound_model_calls,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())

    def seed_and_verify(db):
        job, paper, (candidate, sibling) = _extract_zjw(
            db, monkeypatch, edition="annotated", question_count=2,
            recognized_answer="42", recognized_solution="原文给出独立的示意图。", mixed_assets=True,
        )
        _seed_review_binding(db, job)
        job.stage_inputs = {
            **job.stage_inputs, "ai_review": {**job.stage_inputs["ai_review"], "response_schema": TRANSCRIPTION_V7_SCHEMA},
        }
        db.commit()

        def independently_verify(request):
            return {
                "schema_version": TRANSCRIPTION_V7_SCHEMA,
                "echo_token": review_echo_token(request),
                "inspected_image_ids": [image["image_id"] for image in request["images"]],
                "material": "complete",
                "fields": {field: "match" if request["candidate"].get(field) else "absent" for field in (
                    "stem_text", "options_json", "answer_text", "solution_text", "notes_text", "formulas", "figures",
                )},
                "confirmed_formula_figure_ids": [
                    row["figure_id"] for row in request["bundle"]["extract_asset_decisions"] if row["kind"] == "formula"
                ],
            }

        run_ai_review(db, job.id, reviewer=independently_verify)
        # 4befb1b1 起开启 ai_review 的任务需进入 routing（awaiting_human_review）才纳入待审集合。
        job.stage_states = {**dict(job.stage_states or {}), "routing": {"status": "awaiting_human_review"}}
        db.commit()
        db.refresh(candidate)
        record = candidate.split_evidence["ai_review"]
        assert record["status"] == "passed", record["issues"]
        assert len(record["result"]["confirmed_formula_figure_ids"]) == 1
        assert current_ai_review_passed(candidate, job)
        return candidate.id, sibling.id, paper.id

    def prepare():
        # 同步导入器自行管理事件循环，整个会话在同一工作线程内创建并关闭。
        with sync_session_factory() as db:
            return seed_and_verify(db)

    try:
        yield await asyncio.to_thread(prepare)
    finally:
        await db_session.rollback()


async def _save_crop(client, prefix, row, image_sha, rect):
    saved = await client.put(prefix + "/solution-figures", json={
        **_tokens(row), "image_sha256": image_sha, "source_part_id": "answer", "rects": [rect], "reason": "按原图调整解析框。",
    })
    assert saved.status_code == 200, saved.text
    return saved.json()


@pytest.mark.asyncio
async def test_crop_only_edit_keeps_formula_disposition_and_requires_fresh_human_approval(
    client, db_session, verified_formula_paper,
):
    candidate_id, sibling_id, paper_id = verified_formula_paper
    prefix = f"/api/v1/question-candidates/{candidate_id}"
    candidate = await _snapshot(client, candidate_id)
    comparison = await client.get(prefix + "/source-comparison")
    assert comparison.status_code == 200, comparison.text
    answer = next(part for part in comparison.json()["parts"] if part["role"] == "answer_solution")

    first_approval = await client.post(prefix + "/approve", json=_tokens(candidate))
    assert first_approval.status_code == 200, first_approval.text
    original = await _snapshot(client, candidate_id)
    assert original["status"] == "approved"
    saved = await _save_crop(client, prefix, original, answer["image_sha256"], RECTS[0])
    [obsolete] = [figure for figure in saved["figures"] if figure["role"] == "solution"]
    old_crop = await db_session.get(ProcessingArtifact, uuid.UUID(obsolete["artifact_id"]))
    old_file = await db_session.get(File, old_crop.file_id)
    (settings.STORAGE_ROOT / old_file.storage_key).unlink()
    saved = await _save_crop(client, prefix, saved, answer["image_sha256"], RECTS[1])
    assert saved["status"] == "review_required"
    assert saved["ai_review"]["status"] == "stale"
    assert not saved["split_evidence"].get("human_approval")
    assert not saved["split_evidence"].get("system_approval")
    assert [figure["role"] for figure in saved["figures"]] == ["stem", "solution"]
    assert (await client.post(prefix + "/approve", json=_tokens(original))).status_code == 409
    assert await db_session.scalar(select(PaperQuestion.id).where(PaperQuestion.paper_id == paper_id)) is None

    # 只用现版本人工复审和此前获确认的题干公式来源，无第二次模型调用。
    current_approval = await client.post(prefix + "/approve", json=_tokens(saved))
    assert current_approval.status_code == 200, current_approval.text
    sibling = await _snapshot(client, sibling_id)
    finished = await client.post(f"/api/v1/question-candidates/{sibling_id}/approve", json=_tokens(sibling))
    assert finished.status_code == 200, finished.text
    assert len((await db_session.scalars(select(PaperQuestion.id).where(PaperQuestion.paper_id == paper_id))).all()) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [
    {"stem_text": r"修改题干但保留公式 $\alpha$"},
    {"options_json": {"options": [{"label": "A", "text": "修改选项原文"}]}},
], ids=["stem", "option"])
async def test_revising_formula_context_revokes_carry_over(client, db_session, verified_formula_paper, changed):
    from app.services.questions.source_review import approval_blockers
    from app.services.questions.zjw_formula_confirmation import all_stem_formulas_confirmed

    candidate_id, _, _ = verified_formula_paper
    prefix = f"/api/v1/question-candidates/{candidate_id}"
    original = await _snapshot(client, candidate_id)
    comparison = await client.get(prefix + "/source-comparison")
    assert comparison.status_code == 200, comparison.text
    answer = next(part for part in comparison.json()["parts"] if part["role"] == "answer_solution")
    saved = await _save_crop(client, prefix, original, answer["image_sha256"], RECTS[0])
    updated = await client.patch(prefix, json={**_tokens(saved), **changed})
    assert updated.status_code == 200, updated.text

    # 沿用凭证必须已撤销，默认/自动审核门禁仍保持严格拦截。
    db_candidate = await db_session.get(QuestionCandidate, candidate_id, populate_existing=True)
    assert not all_stem_formulas_confirmed(db_candidate, db_candidate.split_evidence)
    assert "content_asset_formula_unconfirmed" in approval_blockers(db_candidate)

    # 人工显式点击通过并保存时，允许由人工凭证记录已确认的公式图 ID 并放行。
    approval = await client.post(prefix + "/approve", json=_tokens(updated.json()))
    assert approval.status_code == 200, approval.text
    approved = await _snapshot(client, candidate_id)
    assert approved["status"] == "approved"
    assert len(approved["split_evidence"]["human_approval"].get("confirmed_formula_figure_ids") or []) == 1


@pytest.mark.asyncio
async def test_human_approve_and_finalize_without_ai_review_when_only_formula_unconfirmed(
    client, db_session, verified_formula_paper,
):
    """单题重解析后 ai_review 为空且仅剩 content_asset_formula_unconfirmed 时，人工通过并整卷定稿可正常入库。"""
    from app.services.questions.source_review import approval_blockers

    candidate_id, sibling_id, paper_id = verified_formula_paper
    prefix = f"/api/v1/question-candidates/{candidate_id}"

    # 模拟单题重解析后的典型状态：ai_review 为 None，仅剩 content_asset_formula_unconfirmed。
    candidate = await db_session.get(QuestionCandidate, candidate_id, populate_existing=True)
    evidence = dict(candidate.split_evidence or {})
    evidence.pop("ai_review", None)
    evidence.pop("human_approval", None)
    evidence.pop("system_approval", None)
    evidence["problems"] = ["content_asset_formula_unconfirmed"]
    candidate.split_evidence = evidence
    candidate.hard_gate_failed = True
    await db_session.commit()

    assert approval_blockers(candidate) == ["content_asset_formula_unconfirmed"]

    snap = await _snapshot(client, candidate_id)
    res = await client.post(prefix + "/approve", json=_tokens(snap))
    assert res.status_code == 200, res.text
    approved = await _snapshot(client, candidate_id)
    assert approved["status"] == "approved"
    assert len(approved["split_evidence"]["human_approval"].get("confirmed_formula_figure_ids") or []) == 1

    sibling = await _snapshot(client, sibling_id)
    finished = await client.post(f"/api/v1/question-candidates/{sibling_id}/approve", json=_tokens(sibling))
    assert finished.status_code == 200, finished.text
    assert len((await db_session.scalars(select(PaperQuestion.id).where(PaperQuestion.paper_id == paper_id))).all()) == 2


@pytest.mark.asyncio
async def test_formula_carry_over_cannot_approve_changed_source_bytes(client, db_session, verified_formula_paper):
    candidate_id, _, paper_id = verified_formula_paper
    prefix = f"/api/v1/question-candidates/{candidate_id}"
    original = await _snapshot(client, candidate_id)
    comparison = await client.get(prefix + "/source-comparison")
    assert comparison.status_code == 200, comparison.text
    answer = next(part for part in comparison.json()["parts"] if part["role"] == "answer_solution")
    saved = await _save_crop(client, prefix, original, answer["image_sha256"], RECTS[0])
    candidate = await db_session.get(QuestionCandidate, candidate_id)
    job = await db_session.get(ImportJob, candidate.import_job_id)
    bundle = job.stage_outputs["zjw_questions"]["questions"][candidate.split_evidence["question_key"]]["bundle"]
    [formula_id] = candidate.split_evidence["ai_review"]["result"]["confirmed_formula_figure_ids"]
    asset = next(item for item in bundle["figure_assets"] if item["figure_id"] == formula_id)
    artifact = await db_session.get(ProcessingArtifact, uuid.UUID(asset["artifact_id"]))
    file = await db_session.get(File, artifact.file_id)
    image = settings.STORAGE_ROOT / file.storage_key
    png = image.read_bytes()
    image.write_bytes(bytes([png[0] ^ 0xFF]) + png[1:])

    approval = await client.post(prefix + "/approve", json=_tokens(saved))
    assert approval.status_code == 409, approval.text
    assert "题干公式的原始图片无法核验" in approval.text
    assert (await _snapshot(client, candidate_id))["status"] == "review_required"
    assert await db_session.scalar(select(PaperQuestion.id).where(PaperQuestion.paper_id == paper_id)) is None
