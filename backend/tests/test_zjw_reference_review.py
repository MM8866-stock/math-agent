"""组卷网解析参考策略。离线替换原站和模型，保留实际提取、审核、重放和入库路径。"""

from copy import deepcopy
from types import SimpleNamespace

from cryptography.fernet import Fernet
import pytest
import pytest_asyncio
from sqlalchemy import select

from app.config import settings
from app.models import CandidateStatus, ImportJobStage, QuestionCandidate, QuestionSolutionSource
from app.services.imports import ai_review
from app.services.imports.ai_review_config import ai_review_enabled
from app.services.imports.ai_review_safeguards import POST_REPAIR_VERIFY_SCHEMA
from app.services.imports.recognition import PIPELINE_ZJW_QUESTION
from app.services.questions.automatic_review import automatic_candidate_problem
from app.services.questions.source_review import content_hash_of
from app.services.questions.zjw_formula_confirmation import all_stem_formulas_confirmed
from app.services.zjw import question_llm
from app.utils.errors import BusinessError
from tests import test_zjw_solution_batches as batches
from tests.test_ai_review_config import _freeze, _patch_credentials, _seed_models
from tests.test_ai_review_zjw_flow import _embed_and_route, _seed_embedding_binding, _zjw_v7_response
from tests.test_zjw_solution_batches import _setup, db as db
from tests.test_zjw_solution_figure_detection import SOLUTION, _response
from tests.test_zjw_solution_figures import RECTS, _snapshot, _tokens
from tests.test_zjw_solution_formula_confirmation import _save_crop
from tests.test_zjw_solution_mineru import _block


POLICY = "zjw-reference-v1"
CHECKED = ["stem_text", "options_json", "answer_text", "solution_text", "figures", "notes_text", "formulas"]


@pytest_asyncio.fixture
async def frozen(db, db_session, monkeypatch):
    from app.services.imports.ai_review_config import ZJW_PERFORMANCE_POLICIES

    for _, flag in ZJW_PERFORMANCE_POLICIES.values():
        monkeypatch.setattr(settings, flag, False)
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    _seed_embedding_binding(db)
    db.commit()
    await _seed_models(db_session, secondary=True)
    _patch_credentials(monkeypatch)
    config = await _freeze(db_session, None, version=PIPELINE_ZJW_QUESTION, source_edition="annotated")
    # 本文件专门验证历史只读 zjw-reference-v1 契约与篡改重放兼容性。
    config["ai_review"].pop("secondary_review_policy", None)
    await db_session.commit()
    return config


def _extract(db, monkeypatch, frozen, blocks, count=1):
    job, _, run = _setup(db, monkeypatch, count=count, flat_blocks=blocks)
    job.stage_inputs = {**job.stage_inputs, **frozen}
    db.commit()
    run()
    assert job.current_stage is ImportJobStage.embedding, job.error_detail
    return job, db.scalars(select(QuestionCandidate).order_by(QuestionCandidate.source_order)).all()


def _verified(request):
    ids = request.get("expected_solution_figure_ids", [])
    return {
        "schema_version": request["schema"], "echo_token": request["echo_token"],
        "verified": True, "issues": [], "checked_fields": CHECKED,
        "inspected_image_ids": [item["image_id"] for item in request["images"]],
        "solution_figure_ids": ids, "solution_figures": "complete" if ids else "none",
        "reference_equivalences": [
            {"field": field, "image_id": "part:answer", "observation": "原图逐行分段，转写合并行，公式和文字一致"}
            for field in request.get("reference_fields", [])
        ],
    }


@pytest.mark.asyncio
async def test_only_new_annotated_jobs_freeze_reference_policy(frozen, db_session):
    assert frozen["ai_review"]["resolution_policy"] == POLICY
    student = await _freeze(db_session, None, version=PIPELINE_ZJW_QUESTION, source_edition="student")
    assert "resolution_policy" not in student["ai_review"]
    for config, policy in [(student, POLICY), (frozen, "unknown")]:
        with pytest.raises(BusinessError):
            ai_review_enabled({**config, "ai_review": {**config["ai_review"], "resolution_policy": policy}})


def test_verified_crops_can_publish_with_original_source(db, frozen, monkeypatch):
    job, [candidate] = _extract(db, monkeypatch, frozen, [
        _block("image", 0, [20, 20, 700, 410]), _block("image", 0, [20, 450, 700, 960]),
    ])
    original = deepcopy(candidate.figures)
    assert len(original) == 2
    checks = []

    def verify(request):
        checks.append(request)
        return _verified(request)

    ai_review.run_ai_review(db, job.id, reviewer=_zjw_v7_response, post_repair_verifier=verify)
    db.expire_all()
    assert checks, candidate.split_evidence["ai_review"].get("issues")
    assert checks[0]["expected_solution_figure_ids"] == ["solution-crop-001", "solution-crop-002"]
    assert set(checks[0]["checked_fields"]) == set(CHECKED)
    assert ai_review.current_ai_review_passed(candidate, job), candidate.split_evidence["ai_review"].get("issues")
    assert candidate.figures == original
    pristine = candidate.split_evidence
    for change in ("omit", "reverse", "crop", "source", "primary", "missing", "solution_detection_hash", "solution_image_sha256"):
        tampered = deepcopy(pristine)
        review = tampered["ai_review"]
        attempts = review["_attempts"]
        if change == "omit":
            attempts[-1]["raw_result"]["checked_fields"].remove("answer_text")
        elif change == "reverse":
            attempts[-1]["raw_result"]["solution_figure_ids"].reverse()
        elif change == "crop":
            tampered["solution_figure_detection"]["regions"][0]["rect"][0] += 1
        elif change == "source":
            review["_bundle"]["parts"][-1]["image_sha256"] = "0" * 64
        elif change == "primary":
            attempts[0]["raw_result"]["fields"]["answer_text"] = "absent"
        elif change == "missing":
            attempts.pop()
        else:
            tampered["materials"][change] = "0" * 64
        candidate.split_evidence = tampered
        assert not ai_review.current_ai_review_passed(candidate, job), change
    candidate.split_evidence = pristine
    assert ai_review.current_ai_review_passed(candidate, job)
    _embed_and_route(db, job.id)
    db.expire_all()
    assert candidate.status is CandidateStatus.approved
    source = db.scalar(select(QuestionSolutionSource).where(QuestionSolutionSource.candidate_id == candidate.id))
    assert source and source.bundle_hash == candidate.split_evidence["bundle_hash"]
    assert source.image_sha256 == pristine["ai_review"]["_bundle"]["parts"][-1]["image_sha256"]


@pytest.fixture
def verified_formula_and_crop(db, frozen, monkeypatch):
    job, _, run = _setup(db, monkeypatch, flat_blocks=[_block("image", 0, [10, 50, 800, 920])])
    job.stage_inputs = {**job.stage_inputs, **frozen}
    db.commit()
    questions = question_llm._questions()
    questions[0]["content_html"] += '<img src="https://staticzujuan.xkw.com/editor.png">'
    monkeypatch.setattr(question_llm, "_fetch_image", lambda *_: batches._rgb_png(3))
    formula_id = "q0001-f0001"
    monkeypatch.setattr(batches, "_response", lambda: {
        **_response(), "stem_markdown": r"题干 $\alpha$",
        "asset_decisions": [{"figure_id": formula_id, "kind": "formula", "transcription": r"\alpha"}],
    })
    run()
    assert job.current_stage is ImportJobStage.embedding, job.error_detail
    candidate = db.scalars(select(QuestionCandidate)).one()

    def reviewer(request):
        return {**_zjw_v7_response(request), "confirmed_formula_figure_ids": [formula_id]}

    ai_review.run_ai_review(db, job.id, reviewer=reviewer, post_repair_verifier=_verified)
    # 4befb1b1 起开启 ai_review 的任务需进入 routing（awaiting_human_review）才纳入待审集合。
    job.stage_states = {**dict(job.stage_states or {}), "routing": {"status": "awaiting_human_review"}}
    db.commit()
    db.refresh(candidate)
    review = candidate.split_evidence["ai_review"]
    assert ai_review.current_ai_review_passed(candidate, job), review["issues"]
    assert review["post_repair_verification"]["verified"] is True
    return job, candidate


@pytest.mark.asyncio
async def test_crop_edit_carries_only_stem_formula_and_requires_fresh_human_approval(
    db, client, verified_formula_and_crop,
):
    job, candidate = verified_formula_and_crop
    prefix = f"/api/v1/question-candidates/{candidate.id}"
    original = await _snapshot(client, candidate.id)
    image_sha = candidate.split_evidence["materials"]["solution_image_sha256"]
    saved = await _save_crop(client, prefix, original, image_sha, RECTS[1])
    db.refresh(candidate)
    assert all_stem_formulas_confirmed(candidate, candidate.split_evidence)
    assert not ai_review.current_ai_review_passed(candidate, job)
    assert saved["status"] == "review_required" and saved["ai_review"]["status"] == "stale"
    assert (await client.post(prefix + "/approve", json=_tokens(original))).status_code == 409
    approved = await client.post(prefix + "/approve", json=_tokens(saved))
    assert approved.status_code == 200, approved.text
    db.refresh(candidate)
    assert candidate.status is CandidateStatus.approved
    assert candidate.split_evidence["human_approval"] and not candidate.split_evidence.get("system_approval")


def _observation(field, **value):
    image = "part:answer" if field in ("solution_text", "answer_text", "notes_text") else "part:stem"
    if "value" in value:
        value = {"issue_type": "text_incorrect", "action": "replace", **value}
    return {field: {**value, "evidence": {"image_ids": [image], "observation": "原图末行与转写内容有差异"}}}


def _gate(candidate, job):
    return automatic_candidate_problem(candidate, SimpleNamespace(kind="new"), None, job=job)


def test_reference_equivalence_replays_after_source_conflict_is_resolved(db, frozen, monkeypatch):
    job, rows = _extract(db, monkeypatch, frozen, [_block("text", i) for i in range(2)], 2)
    for row, extra in zip(rows, ([], ["unresolved_source_damage"]), strict=True):
        row.split_evidence = {**row.split_evidence, "problems": ["source_structure_conflict", *extra]}
        row.hard_gate_failed = True
    db.commit()

    def reviewer(request):
        return _zjw_v7_response(request, **_observation("solution_text", problem="ambiguous"))

    ai_review.run_ai_review(db, job.id, reviewer=reviewer, post_repair_verifier=_verified)
    db.expire_all()
    resolved, blocked = rows
    assert not resolved.split_evidence["problems"] and not resolved.hard_gate_failed
    assert ai_review.current_ai_review_passed(resolved, job)
    assert _gate(resolved, job) is None
    assert "unresolved_source_damage" in blocked.split_evidence["problems"]
    assert not ai_review.current_ai_review_passed(blocked, job)
    assert _gate(blocked, job)


@pytest.mark.parametrize("parallel", [False, True])
def test_small_repairs_reference_doubt_and_page_evidence(db, frozen, monkeypatch, parallel):
    # 解析末尾标点、解析分段、题干小改、缺少页级证据、完全一致的无图题。
    repaired = SOLUTION[:-1] + "！"
    cases = [
        _observation("solution_text", value=repaired),
        _observation("solution_text", problem="ambiguous"),
        _observation("stem_text", value="试题正文。"),
        {},
        {},
    ]
    job, rows = _extract(db, monkeypatch, frozen, [_block("text", i) for i in (0, 1, 2, 4)], len(cases))
    observations = {str(c.id): obs for c, obs in zip(rows, cases, strict=True)}
    assert rows[3].split_evidence["solution_figure_detection"]["reason"] == "missing_page_evidence"

    def reviewer(request):
        return _zjw_v7_response(request, **observations[request["candidate_id"]])

    if parallel:
        def network(_run, _model, request, _id, **_kwargs):
            return _verified(request) if request.get("schema") == POST_REPAIR_VERIFY_SCHEMA else reviewer(request)

        monkeypatch.setenv("AI_REVIEW_MAX_CONCURRENCY", "2")
        monkeypatch.setattr(ai_review, "_network_review", network)
        ai_review.run_ai_review(db, job.id)
    else:
        ai_review.run_ai_review(db, job.id, reviewer=reviewer, post_repair_verifier=_verified)
    db.expire_all()
    for row in rows:
        review = row.split_evidence["ai_review"]
        assert ai_review.current_ai_review_passed(row, job), (row.source_order, review["status"], review["issues"])
        assert _gate(row, job) is None, row.source_order
        if row is rows[-1]:
            assert not review.get("post_repair_verification")
        else:
            assert review["post_repair_verification"]["verified"] is True
    assert rows[0].solution_text == repaired and rows[2].stem_text == "试题正文。"
    assert rows[1].solution_text == SOLUTION
    assert not rows[3].split_evidence.get("problems") and not rows[3].hard_gate_failed
    raw = rows[1].split_evidence["ai_review"]["_attempts"][-1]["raw_result"]
    assert [item["field"] for item in raw["reference_equivalences"]] == ["solution_text"]
    raw["reference_equivalences"].clear()
    assert not ai_review.current_ai_review_passed(rows[1], job)


def test_notes_and_solution_need_individual_evidence_and_rejected_repairs_do_not_write(db, frozen, monkeypatch):
    job, rows = _extract(db, monkeypatch, frozen, [_block("text", i) for i in range(4)], 4)
    for row in rows[:2]:
        row.notes_text = "原解析备注"
        row.split_evidence = {**row.split_evidence, "content_hash": content_hash_of(row)}
    db.commit()
    index = {str(row.id): i for i, row in enumerate(rows)}

    def reviewer(request):
        if index[request["candidate_id"]] < 2:
            return _zjw_v7_response(
                request, **_observation("solution_text", problem="ambiguous"),
                **_observation("notes_text", problem="ambiguous"),
            )
        return _zjw_v7_response(request, **_observation("answer_text", value="43"))

    def verify(request):
        result = _verified(request)
        case = index[request["candidate_id"]]
        if case == 1:
            result["reference_equivalences"] = [
                item for item in result["reference_equivalences"] if item["field"] == "solution_text"
            ]
        elif case == 3:
            result.update(verified=False, issues=[{"field": "answer_text", "message": "原图末位不符"}])
        return result

    ai_review.run_ai_review(db, job.id, reviewer=reviewer, post_repair_verifier=verify)
    db.expire_all()
    assert [ai_review.current_ai_review_passed(row, job) for row in rows] == [True, False, True, False]
    assert rows[0].notes_text == "原解析备注" and rows[0].solution_text == SOLUTION
    assert rows[2].answer_text == "43" and rows[3].answer_text == "42"
    assert all(row.split_evidence["ai_review"]["post_repair_verification"]["triggered"] for row in rows)


def test_core_or_unreadable_fields_cannot_be_waived_by_verified_response(db, frozen, monkeypatch):
    cases = [
        _observation(name, problem="ambiguous")
        for name in ("stem_text", "options_json", "answer_text", "formulas", "figures")
    ] + [_observation("solution_text", problem="source_unreadable")]
    job, rows = _extract(db, monkeypatch, frozen, [_block("text", i) for i in range(len(cases))], len(cases))
    observations = {str(c.id): obs for c, obs in zip(rows, cases, strict=True)}

    def reviewer(request):
        return _zjw_v7_response(request, **observations[request["candidate_id"]])

    ai_review.run_ai_review(db, job.id, reviewer=reviewer, post_repair_verifier=_verified)
    db.expire_all()
    for row in rows:
        review = row.split_evidence["ai_review"]
        assert review["status"] == "needs_review", (row.source_order, review["issues"])
        assert review["post_repair_verification"]["verified"] is True
        assert not ai_review.current_ai_review_passed(row, job)
        assert _gate(row, job)


def test_insufficient_secondary_evidence_and_other_human_gates(db, frozen, monkeypatch):
    blocks = [_block("image", i) for i in range(5)] + [_block("text", 5), _block("unknown", 6)]
    job, rows = _extract(db, monkeypatch, frozen, blocks, 8)
    rows[4].split_evidence = {**rows[4].split_evidence, "requires_human_review": True}
    db.commit()
    index = {str(row.id): i for i, row in enumerate(rows)}

    def reviewer(request):
        fields = _observation("solution_text", problem="ambiguous") if index[request["candidate_id"]] == 5 else {}
        return _zjw_v7_response(request, **fields)

    def verify(request):
        response = _verified(request)
        case = index[request["candidate_id"]]
        if case == 0:
            for key in ("checked_fields", "solution_figure_ids", "solution_figures", "reference_equivalences"):
                response.pop(key)
        elif case == 1:
            response["inspected_image_ids"].remove("part:answer")
        elif case == 2:
            response["solution_figure_ids"] = []
        elif case == 3:
            response.update(verified=False, issues=[{"field": "figures", "message": "裁图缺少标注"}])
        elif case == 5:
            response["reference_equivalences"] = []
        elif case == 7:
            response["solution_figures"] = "uncertain"
        return response

    ai_review.run_ai_review(db, job.id, reviewer=reviewer, post_repair_verifier=verify)
    db.expire_all()
    for row in rows:
        assert _gate(row, job), row.source_order
        if row is not rows[4]:
            assert not ai_review.current_ai_review_passed(row, job), row.source_order
    assert rows[4].split_evidence["requires_human_review"]
    assert all(row.split_evidence["problems"] for row in rows[6:])


@pytest.mark.parametrize("legacy", [False, True])
def test_missing_secondary_binding_and_legacy_snapshot_keep_human_gate(db, frozen, monkeypatch, legacy):
    if legacy:
        frozen["ai_review"].pop("resolution_policy")
    else:
        frozen["ai_review"].update(secondary_review=None, secondary_review_skip_reason="secondary_review_unconfigured")
    job, [candidate] = _extract(db, monkeypatch, frozen, [_block("image", 0)])
    ai_review.run_ai_review(db, job.id, reviewer=_zjw_v7_response)
    db.expire_all()
    review = candidate.split_evidence["ai_review"]
    if legacy:
        assert candidate.split_evidence["requires_human_review"]
        assert not review.get("post_repair_verification")
    else:
        assert review["post_repair_verification"]["verified"] is False
        assert not ai_review.current_ai_review_passed(candidate, job)
    assert _gate(candidate, job)
