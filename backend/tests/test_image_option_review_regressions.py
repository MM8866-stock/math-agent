"""独立审查发现的图像选项身份边界回归；无网络纯函数验证。"""
from types import SimpleNamespace
import uuid

import pytest

from app.services.questions.figure_references import normalize_question_figures
from app.services.questions.option_figures import require_option_figure_binding
from app.services.questions.publishing import options_for_question
from app.services.questions.review import _copy_candidate_content
from app.services.questions.review_text import present_review_content
from app.services.imports.stages.extract import validate_visual_result
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.utils.errors import BusinessError
from tests.test_option_figure_identity import _bundle, _raw


@pytest.mark.parametrize("entries", [
    [{"label": "A", "text": ""}, {"label": "A", "text": ""}],
    [{"label": None, "text": ""}, {"label": "B", "text": "乙"}],
    [{"label": "I", "text": "甲"}, {"label": "B", "text": "乙"}],
    [{"label": "A", "text": 1}, {"label": "B", "text": "乙"}],
    [{"label": "A", "text": "甲"}, "乙"],
])
def test_publish_rejects_invalid_structured_option_identity(entries):
    with pytest.raises(BusinessError):
        require_option_figure_binding({"options": entries}, [{"role": "stem", "option_label": "A"}])


@pytest.mark.parametrize("entries", [
    [{"label": "A", "text": "甲"}, {"label": "A", "text": "乙"}],
    [{"label": "I", "text": "甲"}, {"label": "B", "text": "乙"}],
])
def test_recognition_rejects_invalid_option_identity(entries):
    with pytest.raises(ImportStageError):
        validate_visual_result(_bundle(), _raw(options=entries), source_order=1)


@pytest.mark.parametrize("middle", [{"option_label": None}, {}])
def test_null_reference_does_not_erase_nonempty_asset_label(middle):
    base = {"artifact_id": str(uuid.uuid4()), "path": "image.png", "role": "stem"}
    with pytest.raises(BusinessError):
        normalize_question_figures([{**base, "option_label": "A"}, {**base, **middle}, {**base, "option_label": "B"}])


@pytest.mark.parametrize("reverse", [False, True])
def test_unlabeled_and_labeled_recognition_refs_are_order_independent(reverse):
    base = {"figure_id": "fig1", "source_part_id": "p1", "role": "stem"}
    refs = [base, {**base, "option_label": "A"}]
    result = validate_visual_result(_bundle(), _raw(options=[{"label": "A", "text": ""}, {"label": "B", "text": "乙"}], figure_refs=refs[::-1] if reverse else refs), source_order=1)
    assert result["problems"] == []


def test_noncontinuous_text_labels_survive_new_and_existing_question_writes():
    options = {"options": [{"label": "B", "text": "甲"}, {"label": "D", "text": "乙"}]}
    candidate = SimpleNamespace(options_json=options, question_type="choice", stem_text="题干", answer_text="D", solution_text="解析", formulas=None, content_fingerprint="x")
    assert options_for_question(candidate, []) == options
    question = SimpleNamespace()
    _copy_candidate_content(candidate, question, figures=[{"role": "stem", "option_label": "D"}])
    assert question.options_json == options
    assert question.answer_text == "D"


def test_structured_presentation_cleans_wrappers_without_mutating_original():
    options = {"options": [{"label": "B", "text": "<div>甲</div>"}, {"label": "D", "text": "```txt\n乙\n```"}]}
    result = present_review_content(None, stem_text="题干", options_json=options)
    assert result["option_entries"] == [{"label": "B", "text": "甲"}, {"label": "D", "text": "乙"}]
    assert options["options"][0]["text"] == "<div>甲</div>"


def test_structured_presentation_recovers_source_text_by_explicit_label():
    result = present_review_content("题干\nA. 正确甲\nB. 正确乙", options_json={"options": [{"label": "B", "text": "坏乙"}, {"label": "A", "text": "坏甲"}]})
    assert result["option_entries"] == [{"label": "B", "text": "正确乙"}, {"label": "A", "text": "正确甲"}]


@pytest.mark.parametrize("changed", [
    {"question_key": "q-other"}, {"bundle_hash": "cd" * 32},
    {"source_part_id": "p-other"}, {"source_sha256": "cd" * 32},
])
def test_current_figure_scope_rejects_foreign_supplement(monkeypatch, changed):
    from app.models import ImportJob, ProcessingArtifact
    from app.services.questions.figure_references import validate_candidate_figure_sources_sync
    job_id, artifact_id = uuid.uuid4(), uuid.uuid4()
    row = SimpleNamespace(import_job_id=job_id, figures=[{"artifact_id": str(artifact_id), "role": "stem", "option_label": "A"}], split_evidence={"question_key": "q1", "bundle_hash": "ab" * 32})
    metadata = {"question_key": "q1", "bundle_hash": "ab" * 32, "source_part_id": "p1", "derived_from": "confirmed_part_png", "source_sha256": "ef" * 32, "rect": [1, 1, 5, 5], **changed}
    artifact = SimpleNamespace(import_job_id=job_id, artifact_type="question_figure", artifact_metadata=metadata)
    class DB:
        def get(self, model, key, **kwargs):
            return SimpleNamespace(id=job_id) if model is ImportJob else artifact if model is ProcessingArtifact else None
    monkeypatch.setattr("app.services.questions.source_review.load_current_bundle", lambda *a, **kw: {"parts": [{"part_id": "p1", "rect": [0, 0, 10, 10], "image_sha256": "ef" * 32}], "figure_assets": []})
    with pytest.raises(BusinessError):
        validate_candidate_figure_sources_sync(DB(), row, row.figures)
