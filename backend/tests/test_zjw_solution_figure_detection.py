"""组卷网解析版自动标框及复审契约，使用合成 PNG 和隔离测试库。"""

from copy import deepcopy
import hashlib
import json
import uuid

import pymupdf
import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from app.config import settings
from app.models import (
    CandidateStatus,
    File,
    ImportBatch,
    ImportJob,
    ImportJobStage,
    ImportJobStatus,
    ImportJobType,
    Paper,
    PaperQuestion,
    ProcessingArtifact,
    QuestionCandidate,
)
from app.services.imports import recognition
from app.services.imports.ai_review import current_ai_review_passed, run_ai_review
from app.services.imports.ai_review_contract import evaluate_response, review_echo_token
from app.services.imports.ai_review_materials import recheck_materials
from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA
from app.services.zjw import question_llm as pipeline
from app.services.zjw.question_cookie import ZjwCookieJar
from app.services.zjw.solution_figure_detection import (
    SOLUTION_FIGURE_FIELD,
    SOLUTION_FIGURE_REVIEW_REASON,
    ZJW_SOLUTION_CROP,
)
from app.utils.errors import BusinessError, ErrorCode
from tests.conftest import USER_ID
from tests.test_review_audit_and_baseline import _make_job
from tests.test_ai_review_zjw_flow import DETAIL, URL, _embed_and_route, _seed_embedding_binding, _seed_review_binding
from tests.test_zjw_solution_figures import RECTS, _png, _seed, _selection, _snapshot, _tokens


QUESTION = {"question_key": "q0001", "question_no": "1", "source_order": 1}
ANSWER = "42"
SOLUTION = "已有解析正文，按原图附上示意图。"


@pytest.fixture
def db(sync_session_factory, clean_business_tables, monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path / "storage")
    with sync_session_factory() as session:
        yield session


def _region(rect, part_id="answer"):
    return {"source_part_id": part_id, "rect": rect}


def _response() -> dict:
    return {
        "question_key": "q0001", "question_no": "1", "stem_markdown": "试题正文",
        "answer": ANSWER, "solution": SOLUTION, "options": [], "formulas": [], "problems": [],
        "figure_refs": [], "asset_decisions": [],
        "source_refs": {"stem_markdown": ["stem"], "answer": ["answer"], "solution": ["answer"]},
    }


def _bundle() -> dict:
    png = _png()
    return pipeline._bundle(
        QUESTION, [pipeline._part("stem", "question", png), pipeline._part("answer", "answer_solution", png)],
        [], "selected", "selected",
    )


@pytest.mark.parametrize(("detection", "reason"), [
    (None, "missing_declaration"),
    ({"status": "uncertain", "regions": []}, "model_uncertain"),
    ({"status": "found", "regions": []}, "invalid_regions"),
    ({"status": "none", "regions": [_region(RECTS[0])]}, "invalid_regions"),
    ({"status": "found", "regions": [_region(RECTS[0], "stem")]}, "invalid_source_part"),
    ({"status": "found", "regions": [_region([0, 1, 1001, 2])]}, "invalid_rect"),
    ({"status": "found", "regions": [_region([0, 1, float("nan"), 2])]}, "invalid_rect"),
    ({"status": "found", "regions": [_region([0, 1, 100, True])]}, "invalid_rect"),
    ({"status": "found", "regions": [_region(RECTS[0]), _region([150, 50, 600, 120])]}, "overlapping_regions"),
])
def test_invalid_or_uncertain_detection_preserves_the_recognized_question(detection, reason):
    raw = _response()
    if detection is not None:
        raw[SOLUTION_FIGURE_FIELD] = detection
    result = pipeline._validate_parsed_response(
        _bundle(), raw, source_order=1, edition="annotated", locate_solution_figures=True,
    )
    assert result["answer"] == ANSWER and result["solution"] == SOLUTION
    assert result["stem_markdown"] == "试题正文"
    assert result["figure_refs"] == [] and "recognition_failure" not in result
    assert result[SOLUTION_FIGURE_FIELD] == {"status": "uncertain", "regions": [], "reason": reason}
    assert SOLUTION_FIGURE_REVIEW_REASON in result["problems"] and result["requires_human_review"]


def test_no_figure_adds_no_review_gate_and_legacy_fingerprint_is_unchanged():
    bundle = _bundle()
    raw = {**_response(), SOLUTION_FIGURE_FIELD: {"status": "none", "regions": []}}
    result = pipeline._validate_parsed_response(bundle, raw, source_order=1, edition="annotated", locate_solution_figures=True)
    assert result[SOLUTION_FIGURE_FIELD] == {"status": "none", "regions": []}
    assert not result.get("requires_human_review") and SOLUTION_FIGURE_REVIEW_REASON not in result["problems"]
    legacy = {"source_edition": "annotated", "extract_prompt_version": "zjw-question-vision-v3", "extract_binding": {"model": "test"}}
    prior = {
        "bundle_hash": bundle["bundle_hash"], "content_hash": "fixture",
        "prompt": "zjw-question-vision-v3", "runtime_prompt": "zjw-question-vision-v4",
        "figure_contract": bundle["figure_contract"], "binding": legacy["extract_binding"], "edition": "annotated",
    }
    canonical = json.dumps(prior, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    assert pipeline._input_fingerprint(bundle, "fixture", legacy) == hashlib.sha256(canonical.encode()).hexdigest()
    assert SOLUTION_FIGURE_FIELD not in pipeline._vision_prompt(bundle)
    modern = {**legacy, "extract_prompt_version": recognition.ZJW_SOLUTION_FIGURE_PROMPT_VERSION}
    assert pipeline._input_fingerprint(bundle, "fixture", modern) != pipeline._input_fingerprint(bundle, "fixture", legacy)
    assert SOLUTION_FIGURE_FIELD in pipeline._vision_prompt(bundle, locate_solution_figures=True)
    assert SOLUTION_FIGURE_FIELD not in pipeline._validate_parsed_response(bundle, raw, source_order=1, edition="annotated")


@pytest.mark.asyncio
async def test_zjw_performance_opt_ins_are_independent_frozen_and_scoped(monkeypatch):
    from app.services.imports.ai_review_config import ZJW_PERFORMANCE_POLICIES, ai_review_enabled
    from app.services.imports.execution_config import CONFIG_KEYS, execution_summary

    binding = _make_job().stage_inputs["ai_review"]["binding"]

    async def freeze(_db, purpose, **_kwargs):
        return {**deepcopy(binding), "purpose": purpose, "requested_purpose": purpose}

    async def optional_binding(*_args, **_kwargs):
        return None, "secondary_review_unconfigured"

    async def selection(edition, pipeline=recognition.PIPELINE_ZJW_QUESTION):
        return await recognition._freeze_region_selection(
            None, None, version=pipeline, source_edition=edition, require_mineru_token=False,
        )

    monkeypatch.setattr(recognition, "_freeze_binding", freeze)
    monkeypatch.setattr(recognition, "_resolve_binding", optional_binding)
    monkeypatch.setattr(settings, "MINERU_MODEL_VERSION", "vlm")
    for _, flag in ZJW_PERFORMANCE_POLICIES.values():
        monkeypatch.setattr(settings, flag, False)
    baseline = await selection("annotated")
    assert not (ZJW_PERFORMANCE_POLICIES.keys() & baseline.keys())
    for key, (policy, flag) in ZJW_PERFORMANCE_POLICIES.items():
        assert key in CONFIG_KEYS
        monkeypatch.setattr(settings, flag, True)
        frozen = await selection("annotated")
        assert frozen == {**baseline, key: policy}
        student = await selection("student")
        monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", True)
        pdf = await selection(None, recognition.PIPELINE_MINERU_REGION)
        assert key not in student and key not in pdf
        monkeypatch.setattr(settings, flag, False)
        assert recognition.recognition_fields(frozen)[key] == policy
        assert key not in await selection("annotated")
        assert {r["key"]: r["value"] for r in execution_summary(frozen)["values"]}[key] == policy
        unsupported = execution_summary({**frozen, key: "future_untrusted_value"})
        assert not unsupported["complete"] and "future_untrusted_value" not in json.dumps(unsupported)
        assert {r["key"]: r["value"] for r in unsupported["values"]}[key] == "unsupported"
        v6_review = {**frozen, "ai_review": {**frozen["ai_review"], "response_schema": "question-ai-review-transcription-v6"}}
        for invalid in ({**frozen, key: "future"}, {**student, key: policy}, {**pdf, key: policy}, v6_review):
            with pytest.raises(BusinessError, match="性能试验"):
                ai_review_enabled(invalid)
            with pytest.raises(BusinessError, match="性能试验"):
                recognition.require_zjw_solution_locator(invalid, require_token=False)
        with pytest.raises(BusinessError, match="流水线或审核方式"):
            recognition.require_zjw_solution_locator({**frozen, "review_mode": "manual"}, require_token=False)
        bad_binding = {**frozen, "ai_review": {**frozen["ai_review"], "binding": None}}
        with pytest.raises(BusinessError, match="缺少独立审核模型快照"):
            recognition.require_zjw_solution_locator(bad_binding, require_token=False)


@pytest.mark.asyncio
async def test_new_selection_freezes_detection_only_for_annotated_imports(monkeypatch):
    binding = _make_job().stage_inputs["ai_review"]["binding"]

    async def freeze(_db, purpose, **_kwargs):
        return {**deepcopy(binding), "purpose": purpose, "requested_purpose": purpose}

    async def optional_binding(*_args, **_kwargs):
        return None, "secondary_review_unconfigured"

    monkeypatch.setattr(recognition, "_freeze_binding", freeze)
    monkeypatch.setattr(recognition, "_resolve_binding", optional_binding)
    monkeypatch.setattr(settings, "MINERU_MODEL_VERSION", "vlm")
    monkeypatch.setattr(settings, "MINERU_TOKEN", "offline-test-token")
    annotated = await recognition._freeze_region_selection(
        None, None, version=recognition.PIPELINE_ZJW_QUESTION, source_edition="annotated",
    )
    student = await recognition._freeze_region_selection(
        None, None, version=recognition.PIPELINE_ZJW_QUESTION, source_edition="student",
    )
    assert annotated["extract_prompt_version"] == "zjw-question-vision-v6"
    assert annotated["solution_locator"] == "zjw-mineru-v1"
    assert annotated["mineru_config"]["request_parameters"]["model_version"] == "vlm"
    assert "offline-test-token" not in json.dumps(annotated)
    assert not {"layout_binding", "layout_config"} & annotated.keys()
    copied = recognition.recognition_fields(annotated)
    assert copied["solution_locator"] == annotated["solution_locator"]
    assert copied["mineru_config"] == annotated["mineru_config"]
    assert copied["mineru_config"] is not annotated["mineru_config"]
    assert copied["extract_prompt_version"] == annotated["extract_prompt_version"]
    assert student["extract_prompt_version"] == "zjw-question-vision-v3"
    assert not {"mineru_config", "solution_locator"} & student.keys()
    assert not pipeline._locate_solution_figures(annotated) and not pipeline._locate_solution_figures(student)

    for token, model in [("", "vlm"), ("offline-test-token", "pipeline")]:
        monkeypatch.setattr(settings, "MINERU_TOKEN", token)
        monkeypatch.setattr(settings, "MINERU_MODEL_VERSION", model)
        with pytest.raises(BusinessError):
            await recognition._freeze_region_selection(
                None, None, version=recognition.PIPELINE_ZJW_QUESTION, source_edition="annotated",
            )
        assert settings.MINERU_MODEL_VERSION == model
        assert await recognition._freeze_region_selection(
            None, None, version=recognition.PIPELINE_ZJW_QUESTION, source_edition="student",
        ) == student


@pytest.mark.asyncio
async def test_reviewer_can_confirm_removing_last_false_crop(
    client, db_session, monkeypatch, tmp_path, clean_business_tables, no_outbound_model_calls,
):
    _, (candidate, _) = await _seed(db_session, monkeypatch, tmp_path)
    candidate_id = candidate.id
    route = f"/api/v1/question-candidates/{candidate_id}"
    before = await _snapshot(client, candidate_id)
    no_boxes = {**_selection(before, []), "confirm_fewer": True}
    rejected = await client.put(route + "/solution-figures", json=no_boxes)
    assert rejected.status_code in (400, 422), rejected.text

    saved = await client.put(route + "/solution-figures", json=_selection(before, [RECTS[0]]))
    assert saved.status_code == 200, saved.text
    reviewed = await client.post(route + "/approve", json=_tokens(saved.json()))
    assert reviewed.status_code == 200 and reviewed.json()["formal_question"] is None, reviewed.text
    approved = await _snapshot(client, candidate_id)
    assert approved["status"] == "approved"

    discard = _selection(approved, [])
    unconfirmed = await client.put(route + "/solution-figures", json=discard)
    assert unconfirmed.status_code in (400, 422), unconfirmed.text
    cleared = await client.put(route + "/solution-figures", json={**discard, "confirm_fewer": True})
    assert cleared.status_code == 200, cleared.text
    row = cleared.json()
    assert row["figures"] in (None, [])
    assert row["split_evidence"]["figure_refs"] == []
    assert row["split_evidence"][SOLUTION_FIGURE_FIELD]["status"] == "reviewer_selected"
    assert row["status"] == "review_required" and not row["split_evidence"].get("human_approval")
    assert (await client.post(route + "/approve", json=_tokens(approved))).status_code == 409


@pytest.mark.parametrize("remaining_budget", [None, 1], ids=["full", "only-one-byte-after-source"])
def test_annotated_import_crops_within_review_budget_and_keeps_human_gate(
    db, monkeypatch, no_outbound_model_calls, remaining_budget,
):
    monkeypatch.setattr(settings, "MODEL_SECRET_ENCRYPTION_KEY", Fernet.generate_key().decode())
    batch = ImportBatch(created_by=USER_ID, source="zjw", input_payload={})
    paper = Paper(paper_title="解析标框样卷", subject="math", source_provider="zjw", source_url=URL)
    db.add_all([batch, paper])
    db.flush()
    job = ImportJob(
        batch_id=batch.id, paper_id=paper.id, job_type=ImportJobType.initial_import,
        current_stage=ImportJobStage.extracting_questions, status=ImportJobStatus.queued,
        stage_inputs={
            "pipeline_version": recognition.PIPELINE_ZJW_QUESTION, "recognition_mode": "vision_llm",
            "source_edition": "annotated", "source_url": URL,
            "extract_prompt_version": recognition.ZJW_SOLUTION_FIGURE_PROMPT_VERSION,
            "extract_binding": {
                "purpose": "question_extract_vision", "requested_purpose": "question_extract_vision",
                "provider_version": 1, "process_policy_version": 1, "request_parameters": {},
            },
        },
        stage_states={}, stage_outputs={},
    )
    db.add(job)
    _seed_embedding_binding(db)
    _seed_review_binding(db, job)
    job.stage_inputs = {
        **job.stage_inputs, "ai_review": {**job.stage_inputs["ai_review"], "response_schema": TRANSCRIPTION_V7_SCHEMA},
    }
    db.commit()
    job_id, paper_id = job.id, paper.id
    monkeypatch.setattr(pipeline, "_questions", lambda *_: [
        {**QUESTION, "content_html": "<p>试题正文</p>", "content_hash": "fixture", "detail_url": DETAIL},
    ])
    monkeypatch.setattr(pipeline, "_cookie_for", lambda *_: ZjwCookieJar({"zujuan.xkw.com": "user_token=fake"}))
    png = _png()
    if remaining_budget is not None:
        source_bytes = len(png) + len(pipeline.normalize_png(png))
        monkeypatch.setattr(pipeline, "MAX_QUESTION_IMAGE_BYTES", source_bytes + remaining_budget)
    order = [RECTS[-1], *RECTS[:-1]]

    class Fetcher:
        def fetch_html(self, *_):
            return '<html><div class="zjw-question">1. 测试题</div></html>'

        def fetch_answer(self, *_):
            return png

    def extractor(_bundle, _images):
        return {**_response(), SOLUTION_FIGURE_FIELD: {"status": "found", "regions": [_region(rect) for rect in order]}}

    pipeline.run_zjw_question_extract(
        db, job_id, extractor=extractor, fetcher=Fetcher(), renderer=lambda *_a, **_kw: png, sleeper=lambda _: None,
    )
    db.refresh(job)
    assert job.current_stage is ImportJobStage.embedding, job.error_detail
    candidate = db.scalars(select(QuestionCandidate).where(QuestionCandidate.import_job_id == job_id)).one()
    if remaining_budget is not None:
        assert candidate.answer_text == ANSWER and candidate.solution_text == SOLUTION
        evidence = candidate.split_evidence
        assert evidence[SOLUTION_FIGURE_FIELD] == {"status": "uncertain", "regions": [], "reason": "crop_unavailable"}
        assert evidence["requires_human_review"] and SOLUTION_FIGURE_REVIEW_REASON in evidence["problems"]
        assert not candidate.figures and not evidence["figure_refs"]
        assert db.scalar(select(ProcessingArtifact.id).where(
            ProcessingArtifact.import_job_id == job_id, ProcessingArtifact.artifact_type == "question_figure",
        )) is None
        return
    candidate_id = candidate.id
    sources = job.stage_outputs["zjw_questions"]["questions"]["q0001"]["bundle"]
    assert sources["figure_assets"] == []
    solution_source = next(part for part in sources["parts"] if part["role"] == "answer_solution")
    refs = candidate.split_evidence["figure_refs"]
    assert [item["rect"] for item in refs] == order
    assert all(ref["role"] == "solution" and ref["source_sha256"] == solution_source["image_sha256"] for ref in refs)
    assert [figure["artifact_id"] for figure in candidate.figures] == [ref["artifact_id"] for ref in refs]

    audit_requests = []

    def reviewer(request):
        audit_requests.append(deepcopy(request))
        crops = [image for image in request["images"] if image["image_id"].startswith("figure:solution-crop-")]
        assert [image["image_id"] for image in crops] == [f"figure:solution-crop-{index:03d}" for index in range(1, 6)]
        assert next(image for image in request["images"] if image["image_id"] == "part:answer")["sha256"] == solution_source["image_sha256"]
        assert [asset["rect"] for asset in request["bundle"]["figure_assets"] if asset["kind"] == ZJW_SOLUTION_CROP] == order
        images = [pymupdf.Pixmap(image["data"]) for image in crops]
        assert all((image.width, image.height) == (40, 10) for image in images)
        red = [image.pixel(20, 5)[0] for image in images]
        assert red[0] > red[-1] and red[1:] == sorted(set(red[1:]))
        response = {
            "schema_version": TRANSCRIPTION_V7_SCHEMA,
            "echo_token": review_echo_token(request),
            "inspected_image_ids": [image["image_id"] for image in request["images"]],
            "material": "complete",
            "fields": {field: "match" if request["candidate"].get(field) else "absent" for field in (
                "stem_text", "options_json", "answer_text", "solution_text", "notes_text", "formulas", "figures",
            )},
        }
        wrong_role = deepcopy(response)
        wrong_role["fields"]["figures"] = {
            "value": [
                {"figure_id": f"solution-crop-{index:03d}", "role": "stem" if index == 1 else "solution", "option_label": None}
                for index in range(1, 6)
            ],
            "evidence": {"image_ids": ["part:answer", crops[0]["image_id"]], "observation": "试图把第一幅解析配图改为题干图"},
        }
        decision = evaluate_response(wrong_role, request, blockers=[])
        assert decision.status == "needs_review" and "figures" not in decision.corrections
        return response

    run_ai_review(db, job_id, reviewer=reviewer)
    db.refresh(candidate)
    assert candidate.split_evidence["ai_review"]["status"] == "passed", candidate.split_evidence["ai_review"]
    assert current_ai_review_passed(candidate, job)
    [request] = audit_requests
    recheck_materials(db, job, candidate, request)
    _embed_and_route(db, job_id)
    candidate = db.get(QuestionCandidate, candidate_id)
    assert candidate.status is CandidateStatus.review_required and candidate.split_evidence["requires_human_review"]
    assert not candidate.split_evidence.get("system_approval")
    assert db.scalar(select(PaperQuestion.id).where(PaperQuestion.paper_id == paper_id)) is None

    artifact = db.get(ProcessingArtifact, uuid.UUID(refs[0]["artifact_id"]))
    file = db.get(File, artifact.file_id)
    path = settings.STORAGE_ROOT / file.storage_key
    path.write_bytes(path.read_bytes() + b"damaged")
    with pytest.raises(BusinessError) as error:
        recheck_materials(db, job, candidate, request)
    assert error.value.code == ErrorCode.VERSION_CONFLICT
