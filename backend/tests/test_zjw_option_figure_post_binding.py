"""组卷网纯图片选项在素材落库并绑定后判定缺图。"""

import hashlib
from uuid import UUID

import pytest
from sqlalchemy import select

from app.config import settings
from app.models import CandidateStatus, ImportJobStage, ProcessingArtifact, QuestionCandidate
from app.services.questions.automatic_review import automatic_candidate_problem
from app.services.questions.duplicate_matcher import DuplicateDecision
from app.services.questions.quality_router import QualityDecision
from app.services.questions.source_review import approval_blockers
from app.services.zjw import question_llm as pipeline
from app.services.zjw.solution_figure_detection import SOLUTION_FIGURE_FIELD
from tests.test_zjw_question_mvp import make_job
from tests.test_zjw_solution_figures import RECTS, _png


MISSING = "option_figure_missing"


def _prepared_response(question_no: int, image_labels: str, solution_crops: int) -> tuple[dict, dict]:
    question_key = f"q{question_no:04d}"
    question = {"question_key": question_key, "question_no": str(question_no)}
    png = _png()
    assets = [
        {
            "figure_id": f"{question_key}-f{index:04d}",
            "source_part_id": "stem",
            "sha256": hashlib.sha256(png).hexdigest(),
            "kind": "content_asset",
            "image": png,
        }
        for index, _ in enumerate(image_labels, start=1)
    ]
    bundle = pipeline._bundle(
        question,
        [pipeline._part("stem", "question", png), pipeline._part("answer", "answer_solution", png)],
        assets,
        "selected",
        "selected",
    )
    raw = {
        **question,
        "stem_markdown": "选择满足条件的图形。",
        "options": [{"label": label, "text": ""} for label in "ABCD"],
        "answer": "A",
        "solution": "根据坐标关系判断。",
        "formulas": [],
        "problems": [],
        "source_refs": {"stem_markdown": ["stem"], "options": ["stem"], "answer": ["answer"], "solution": ["answer"]},
        "figure_refs": [
            {"figure_id": asset["figure_id"], "source_part_id": "stem", "role": "stem", "option_label": label}
            for label, asset in zip(image_labels, assets, strict=True)
        ],
        "asset_decisions": [{"figure_id": asset["figure_id"], "kind": "figure"} for asset in assets],
        SOLUTION_FIGURE_FIELD: {
            "status": "found" if solution_crops else "none",
            "regions": [{"source_part_id": "answer", "rect": rect} for rect in RECTS[:solution_crops]],
        },
    }
    return {"bundle": bundle, "assets": assets, "images": [png, png], "content_hash": "fixture"}, raw


@pytest.mark.parametrize("image_labels", ["ABCD", "ABC"])
def test_zjw_does_not_mark_option_images_missing_during_recognition(image_labels):
    prepared, raw = _prepared_response(18, image_labels, solution_crops=0)
    result = pipeline._validate_parsed_response(
        prepared["bundle"], raw, source_order=18, edition="annotated", locate_solution_figures=True,
    )
    assert [ref["option_label"] for ref in result["figure_refs"]] == list(image_labels)
    assert all(ref["artifact_id"] is None for ref in result["figure_refs"])
    assert MISSING not in result["problems"]


@pytest.mark.parametrize(
    ("question_no", "image_labels", "solution_crops", "stale_missing", "review_reason"),
    [
        pytest.param(13, "ABCD", 4, True, "regeneration_requires_human_review", id="2735276-q13"),
        pytest.param(18, "ABCD", 0, True, None, id="1441935-q18"),
        pytest.param(18, "ABC", 0, False, "recognition_requires_review", id="missing-option-d"),
    ],
)
def test_zjw_checks_missing_options_at_candidate_publication(
    sync_session_factory, clean_business_tables, monkeypatch, tmp_path, no_outbound_model_calls,
    question_no, image_labels, solution_crops, stale_missing, review_reason,
):
    monkeypatch.setattr(settings, "STORAGE_ROOT", tmp_path)
    prepared, raw = _prepared_response(question_no, image_labels, solution_crops)
    key = raw["question_key"]
    with sync_session_factory() as db:
        job, _ = make_job(db)
        job.stage_inputs = {**job.stage_inputs, "source_edition": "annotated"}
        db.commit()
        token = pipeline._claim(db, job.id)["token"]
        inputs = dict(job.stage_inputs)
        result = pipeline._validate_parsed_response(
            prepared["bundle"], raw, source_order=question_no, edition="annotated", locate_solution_figures=True,
        )
        if stale_missing and MISSING not in result["problems"]:
            result["problems"].append(MISSING)  # 复现图片保存前形成的旧标记。
        result = pipeline._with_fingerprint(result, prepared, inputs)
        pipeline._save_question(db, job.id, token, key, prepared, result, inputs)
        db.refresh(job)
        cached = job.stage_outputs["zjw_questions"]["questions"][key]["result"]
        artifacts = [db.get(ProcessingArtifact, UUID(ref["artifact_id"])) for ref in cached["figure_refs"]]
        assert all(asset is not None and asset.import_job_id == job.id for asset in artifacts)
        pipeline._publish(db, job.id, token, [cached], 1, inputs)
        db.refresh(job)
        candidate = db.scalars(select(QuestionCandidate).where(QuestionCandidate.import_job_id == job.id)).one()
        assert job.current_stage is ImportJobStage.embedding
        assert candidate.status is CandidateStatus.review_required
        assert [figure["option_label"] for figure in candidate.figures if figure["role"] == "stem"] == list(image_labels)
        assert sum(figure["role"] == "solution" for figure in candidate.figures) == solution_crops
        missing = image_labels != "ABCD"
        assert (MISSING in candidate.split_evidence["problems"]) is missing
        assert candidate.splitting_metrics["problems"] == candidate.split_evidence["problems"]
        assert candidate.hard_gate_failed is missing
        assert (MISSING in approval_blockers(candidate)) is missing
        assert automatic_candidate_problem(
            candidate, DuplicateDecision(kind="new"), QualityDecision("active", "auto_approved", 1), job=job,
        ) == review_reason
