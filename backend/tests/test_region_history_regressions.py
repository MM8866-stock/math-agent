"""旧定位退役后的历史区域审核与下游回归，不执行旧定位协议。

从 test_region_pipeline 迁移公共/历史用例。夹具直接持久化已完成的
question-regions-v1 和裁剪产物，不能通过已删除的 locator= 接口重新定位。
"""

from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import uuid

import pytest
from sqlalchemy import select

from app.models import CandidateStatus, ImportJobStage, ImportJobStatus, ModelBinding, ModelProvider, QuestionCandidate
from app.services.imports.layout_config import CROP_PROFILE, LEGACY_CROP_PROFILE
from app.services.imports.question_crops import crop_question
from app.services.imports.question_regions import parse_region_manifest
from app.services.imports.region_review import confirm_regions, region_detail, save_regions
from app.services.imports.stages import extract as extract_module
from app.services.imports.stages import layout as layout_module
from app.services.imports.stages.extract import _artifact_bytes, run_extracting_questions
from app.services.imports.stages.layout import _store_json, _store_question, run_locating_questions
from app.services.imports.stages.prepare_pdf import ImportStageSuperseded
from app.tasks.import_pipeline.dispatcher import run_import_job
from app.tasks.parse_tasks import _job_requires_dispatch
from app.utils.errors import BusinessError
from tests.mineru_region_fixtures import ensure_provider_model
from tests.test_region_pipeline import ADMIN, _colored_pdf, _seed


@pytest.fixture
def sessions(sync_session_factory):
    return sync_session_factory


def _manifest():
    return {
        "schema_version": "question-regions-v1",
        "questions": [
            {"question_key": "q0001", "source_order": 1, "question_no": "1", "confidence": 0.95,
             "parts": [{"page_no": 1, "rect": [0, 0, 1000, 400], "role": "question"}]},
            {"question_key": "q0002", "source_order": 2, "question_no": "2", "confidence": 0.5,
             "parts": [{"page_no": 1, "rect": [0, 600, 1000, 1000], "role": "question"}]},
        ],
    }


def _history(session, tmp_path, monkeypatch):
    """只在 questionbank_test 保存历史已完成定位，不调用当前或退役定位器。"""
    def unexpected(*_args, **_kwargs):
        raise AssertionError("历史读取/审核回归不能发出定位模型请求")

    monkeypatch.setattr(layout_module, "_locate_mineru", unexpected)
    job = _seed(session, tmp_path, monkeypatch)
    inputs = dict(job.stage_inputs)
    inputs["pipeline_version"] = "region-v1"
    inputs.pop("layout_config")
    job.stage_inputs = inputs
    binding = session.get(ModelBinding, uuid.UUID(inputs["extract_binding"]["binding_id"]))
    provider = session.get(ModelProvider, binding.provider_id)
    ensure_provider_model(session, provider, binding.model_name, supports_images=False)
    pdf = _colored_pdf()
    source_sha = hashlib.sha256(pdf).hexdigest()
    manifest = parse_region_manifest(_manifest(), page_count=1)
    crops = {}
    for question in manifest["questions"]:
        content, images = crop_question(pdf, question["parts"], profile=CROP_PROFILE)
        crops[question["question_key"]] = _store_question(
            session, job, question, content, images, source_sha, 1, crop_profile=CROP_PROFILE,
        )
    artifact = _store_json(session, job, manifest, 1, source_sha)
    job.stage_outputs = {
        **job.stage_outputs,
        "regions": {
            "revision": 1, "confirmed_revision": None, "source_sha256": source_sha,
            "manifest_artifact_id": str(artifact.id), "original_manifest": manifest,
            "crops": crops, "crop_profile": CROP_PROFILE, "page_count": 1,
            "layout_config": {"crop_dpi": 170}, "route": "text_labels",
            "block_evidence": [], "diagnostics": [],
        },
    }
    job.stage_states = {
        "locating_questions": {"status": "succeeded", "label_attempts": 3},
        "cropping_questions": {"status": "succeeded"},
    }
    job.status = ImportJobStatus.awaiting_region_review
    job.current_stage = ImportJobStage.awaiting_region_review
    session.commit()
    return job


def _confirmed_history(session, tmp_path, monkeypatch):
    job = _history(session, tmp_path, monkeypatch)
    confirm_regions(session, job.id, 1, ["q0002:low_confidence"], ADMIN)
    session.refresh(job)
    return job


def _extractor(question, _images, _pdf, _mode):
    return {"question_no": question.get("question_no"),
            "stem_markdown": f"题干 {question['question_key']}", "options": []}


def test_review_waits_for_confirmation_and_rejects_incomplete_warnings(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job = _history(session, tmp_path, monkeypatch)
        before_inputs = deepcopy(job.stage_inputs)
        assert run_import_job(session, job.id) is False
        session.refresh(job)
        assert job.status is ImportJobStatus.awaiting_region_review
        assert job.stage_inputs == before_inputs
        assert job.stage_states["locating_questions"]["label_attempts"] == 3
        with pytest.raises(BusinessError, match="低置信"):
            confirm_regions(session, job.id, 1, [], ADMIN)


def test_reviewed_low_confidence_question_can_be_confirmed(sessions, tmp_path, monkeypatch):
    reviewed = _manifest()
    reviewed["questions"][1]["reviewed"] = True
    with sessions() as session:
        job = _history(session, tmp_path, monkeypatch)
        detail = region_detail(session, job.id, ADMIN)
        assert detail["low_confidence"] == ["q0002:low_confidence"]
        saved = save_regions(session, job.id, detail["revision"], reviewed, ADMIN)
        assert saved["questions"][1]["reviewed"] is True
        assert saved["low_confidence"] == []
        assert confirm_regions(session, job.id, saved["revision"], [], ADMIN)["confirmed"] is True


def test_stale_region_save_does_not_overwrite_the_newer_revision(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job = _history(session, tmp_path, monkeypatch)
    with sessions() as first, sessions() as second:
        updated = _manifest()
        updated["questions"][0]["parts"][0]["rect"] = [0, 0, 1000, 350]
        save_regions(first, job.id, 1, updated, ADMIN)
        with pytest.raises(BusinessError, match="重新加载"):
            save_regions(second, job.id, 1, _manifest(), ADMIN)
        assert region_detail(second, job.id, ADMIN)["revision"] == 2


def test_confirmed_extraction_publishes_only_after_every_question_succeeds(sessions, tmp_path, monkeypatch):
    calls = []

    def extract(question, images, _pdf, mode):
        calls.append(question["question_key"])
        assert mode == "mineru_llm"
        assert images and images[0].startswith(b"\x89PNG")
        if question["question_key"] == "q0002" and calls.count("q0002") == 1:
            raise RuntimeError("第二题暂时失败")
        return {"stem_markdown": question["question_key"], "answer": "A"}

    with sessions() as session:
        job = _history(session, tmp_path, monkeypatch)
        assert confirm_regions(session, job.id, 1, ["q0002:low_confidence"], ADMIN)["dispatched"] is True
        assert confirm_regions(session, job.id, 1, ["q0002:low_confidence"], ADMIN)["dispatched"] is False
        run_extracting_questions(session, job.id, extractor=extract)
        session.refresh(job)
        assert job.status is ImportJobStatus.failed
        assert job.error_detail["question_key"] == "q0002"
        assert session.scalar(select(QuestionCandidate.id).where(QuestionCandidate.import_job_id == job.id)) is None
        run_extracting_questions(session, job.id, extractor=extract)
        rows = list(session.scalars(select(QuestionCandidate).where(QuestionCandidate.import_job_id == job.id)))
        assert sorted(row.question_no for row in rows) == ["1", "2"]
        assert calls == ["q0001", "q0002", "q0002"]


def test_confirm_reports_replaced_model_configuration(sessions, tmp_path, monkeypatch):
    """4befb1b1 热切换契约：停用当前绑定仍拒绝确认；更新启用绑定版本后热切换放行确认。"""
    from app.services.imports.recognition import extraction_purpose, load_frozen_model
    from app.utils.errors import ErrorCode

    with sessions() as session:
        job = _history(session, tmp_path, monkeypatch)
        binding = session.get(ModelBinding, uuid.UUID(job.stage_inputs["extract_binding"]["binding_id"]))
        binding.is_enabled = False
        session.commit()
        with pytest.raises(BusinessError, match="停用") as exc:
            confirm_regions(session, job.id, 1, ["q0002:low_confidence"], ADMIN)
        assert exc.value.code is ErrorCode.RECOGNITION_MODEL_UNAVAILABLE

        binding.is_enabled = True
        binding.config_version += 1
        session.commit()
        confirmed = confirm_regions(session, job.id, 1, ["q0002:low_confidence"], ADMIN)
        assert confirmed["confirmed"] is True and confirmed["dispatched"] is True
        resolved = load_frozen_model(
            session,
            job.stage_inputs["extract_binding"],
            purpose=extraction_purpose(job.stage_inputs or {}),
            images=False,
        )
        assert resolved.config_version == binding.config_version


def test_running_extraction_holds_a_lease_so_reconcile_keeps_hands_off(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job = _confirmed_history(session, tmp_path, monkeypatch)
        attempt = extract_module._claim(session, job.id)
        session.refresh(job)
        state = job.stage_states["extracting_questions"]
        assert state["status"] == "running"
        assert state["attempt_token"] == attempt["token"]
        assert state["attempt_expires_at"]
        assert _job_requires_dispatch(job, now=datetime.now(timezone.utc)) is False


def test_extraction_marks_candidates_ready_for_the_embedding_stage(sessions, tmp_path, monkeypatch):
    from app.services.imports.stages.embed import candidates_ready

    with sessions() as session:
        job = _confirmed_history(session, tmp_path, monkeypatch)
        run_extracting_questions(session, job.id, extractor=_extractor)
        session.refresh(job)
        assert job.stage_states["extracting_questions"]["status"] == "succeeded"
        assert job.stage_states["extracting_questions"]["finished_count"] == 2
        assert "splitting" not in job.stage_states
        assert candidates_ready(job) is True
        assert job.current_stage is ImportJobStage.embedding
        assert job.status is ImportJobStatus.running
        assert job.error_code is None


def test_extraction_fails_when_no_question_yields_a_stem(sessions, tmp_path, monkeypatch):
    def extractor(question, _images, _pdf, _mode):
        return {"question_no": question.get("question_no"), "stem_markdown": "", "options": []}

    with sessions() as session:
        job = _confirmed_history(session, tmp_path, monkeypatch)
        run_extracting_questions(session, job.id, extractor=extractor)
        session.refresh(job)
        assert job.status is ImportJobStatus.failed
        assert job.error_code == "QUESTION_EXTRACT_EMPTY"
        assert job.current_stage is ImportJobStage.extracting_questions
        assert list(session.scalars(select(QuestionCandidate).where(QuestionCandidate.import_job_id == job.id))) == []


def test_republishing_candidates_invalidates_downstream_stage_states(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job = _confirmed_history(session, tmp_path, monkeypatch)
        job.stage_states = {**job.stage_states, **{
            name: {"status": "succeeded"} for name in ("embedding", "deduplicating", "routing")
        }}
        session.commit()
        run_extracting_questions(session, job.id, extractor=_extractor)
        session.refresh(job)
        assert all(name not in job.stage_states for name in ("embedding", "deduplicating", "routing"))
        assert job.current_stage is ImportJobStage.embedding


def test_candidate_with_figure_references_waits_for_a_real_figure_asset(sessions, tmp_path, monkeypatch):
    def extractor(question, _images, _pdf, _mode):
        return {"question_no": question.get("question_no"), "stem_markdown": f"题干 {question['question_key']}",
                "options": [{"label": "A", "text": "1"}], "figure_refs": ["图中的三角形"]}

    with sessions() as session:
        job = _confirmed_history(session, tmp_path, monkeypatch)
        run_extracting_questions(session, job.id, extractor=extractor)
        candidates = list(session.scalars(select(QuestionCandidate).where(
            QuestionCandidate.import_job_id == job.id,
        ).order_by(QuestionCandidate.source_order)))
        assert len(candidates) == 2
        first = candidates[0]
        assert first.figures is None
        assert first.hard_gate_failed is True
        assert first.status is CandidateStatus.review_required
        assert "figure_asset_missing" in first.splitting_metrics["problems"]
        assert first.split_evidence["figure_refs"] == ["图中的三角形"]


def test_old_region_save_keeps_legacy_crop_profile(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job = _history(session, tmp_path, monkeypatch)
        assert region_detail(session, job.id, ADMIN)["crop_profile"] == CROP_PROFILE
        regions = dict(job.stage_outputs["regions"])
        old_crops = {}
        for question in _manifest()["questions"]:
            pdf, images = crop_question(_colored_pdf(), question["parts"], profile=LEGACY_CROP_PROFILE)
            old_crops[question["question_key"]] = _store_question(
                session, job, question, pdf, images, regions["source_sha256"], 1, crop_profile=LEGACY_CROP_PROFILE,
            )
        regions.update(crops=old_crops)
        regions.pop("crop_profile")
        regions.pop("layout_config")
        job.stage_outputs = {**job.stage_outputs, "regions": regions}
        session.commit()
        updated = _manifest()
        updated["questions"][0]["parts"][0]["rect"] = [0, 0, 1000, 350]
        saved = save_regions(session, job.id, 1, updated, ADMIN)
        assert saved["crop_profile"] == LEGACY_CROP_PROFILE
        assert job.stage_outputs["regions"]["crops"]["q0002"] == old_crops["q0002"]
        crop = job.stage_outputs["regions"]["crops"]["q0001"]
        assert crop["crop_profile"] == LEGACY_CROP_PROFILE
        actual = _artifact_bytes(session, crop["preview_artifact_ids"][0])
        _, expected = crop_question(_colored_pdf(), updated["questions"][0]["parts"], profile=LEGACY_CROP_PROFILE)
        assert actual == expected[0]


def test_unassigned_content_requires_revision_specific_acceptance_even_if_reviewed(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job = _history(session, tmp_path, monkeypatch)
        regions = dict(job.stage_outputs["regions"])
        regions["block_evidence"] = [{"block_id": "p1g1", "page_no": 1, "rect": [100, 450, 400, 550],
                                      "disposition": "unassigned", "question_key": None}]
        job.stage_outputs = {**job.stage_outputs, "regions": regions}
        session.commit()
        reviewed = _manifest()
        for question in reviewed["questions"]:
            question["reviewed"] = True
        first = save_regions(session, job.id, 1, reviewed, ADMIN)
        assert first["diagnostics"][0]["code"] == "unassigned_content"
        old_token = first["diagnostics"][0]["token"]
        with pytest.raises(BusinessError, match="未归属"):
            confirm_regions(session, job.id, first["revision"], [], ADMIN)
        second = save_regions(session, job.id, first["revision"], reviewed, ADMIN)
        token = second["diagnostics"][0]["token"]
        assert token != old_token
        with pytest.raises(BusinessError, match="未归属"):
            confirm_regions(session, job.id, second["revision"], [old_token], ADMIN)
        assert confirm_regions(session, job.id, second["revision"], [token], ADMIN)["confirmed"]


def test_owned_content_cut_is_invalid_until_the_saved_frame_is_fixed(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job = _history(session, tmp_path, monkeypatch)
        regions = dict(job.stage_outputs["regions"])
        regions["block_evidence"] = [{"block_id": "p1g1", "page_no": 1, "rect": [100, 350, 400, 450],
                                      "disposition": "assigned", "question_key": "q0001"}]
        job.stage_outputs = {**job.stage_outputs, "regions": regions}
        session.commit()
        reviewed = _manifest()
        for question in reviewed["questions"]:
            question["reviewed"] = True
        saved = save_regions(session, job.id, 1, reviewed, ADMIN)
        assert saved["questions"][0]["valid"] is False
        assert "content_cut" in saved["questions"][0]["errors"]
        assert "q0001" not in job.stage_outputs["regions"]["crops"]
        with pytest.raises(BusinessError, match="无效"):
            confirm_regions(session, job.id, saved["revision"], [item["token"] for item in saved["diagnostics"]], ADMIN)
        reviewed["questions"][0]["parts"][0]["rect"][3] = 500
        fixed = save_regions(session, job.id, saved["revision"], reviewed, ADMIN)
        assert fixed["questions"][0]["valid"] is True
        assert fixed["diagnostics"] == []
        assert confirm_regions(session, job.id, fixed["revision"], [], ADMIN)["confirmed"]


def test_confirmed_region_cannot_be_relocated(sessions, tmp_path, monkeypatch):
    with sessions() as session:
        job = _confirmed_history(session, tmp_path, monkeypatch)
        job.current_stage = ImportJobStage.locating_questions
        session.commit()
        before = deepcopy(job.stage_outputs["regions"])
        with pytest.raises(ImportStageSuperseded):
            run_locating_questions(session, job.id)
        assert job.stage_outputs["regions"] == before
