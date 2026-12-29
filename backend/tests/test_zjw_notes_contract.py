"""仅用本地夹具核对组卷网原文备注：提取、恢复、候选、重解析，不触发外部请求。"""

import hashlib
import json
from types import SimpleNamespace
import uuid

import pytest

from app.services.imports.ai_review_config import RECOGNITION_STRATEGY
from app.services.imports.ai_review_materials import content_snapshot
from app.services.imports.ai_review_transcription_v7 import TRANSCRIPTION_V7_SCHEMA
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.questions import visual_reparse
from app.services.questions.content_provenance import candidate_content_provenance, mark_human_content_provenance
from app.services.questions.source_review import content_hash_of
from app.services.zjw import question_llm as zjw
from app.utils.errors import BusinessError
from tests.test_zjw_solution_figure_detection import _bundle, _response

BASE = {
    "source_edition": "annotated", "pipeline_version": "zjw-question-llm-v1",
    "extract_prompt_version": "zjw-question-vision-v6", "solution_locator": "zjw-mineru-v1",
    "recognition_strategy": RECOGNITION_STRATEGY, "ai_review": {"response_schema": TRANSCRIPTION_V7_SCHEMA},
}
OPT_IN = {**BASE, "zjw_notes_policy": "zjw-notes-v1"}
NOTE = r"【点睛】保留 $\frac{3}{2}$，不解题。"


def _raw(**changes):
    return {**_response(), "notes_text": NOTE, "notes_source_refs": ["answer"], **changes}


def _parse(raw):
    return zjw._validate_parsed_response(_bundle(), raw, source_order=1, edition="annotated", include_notes=True)


def _candidate(result, inputs=OPT_IN):
    rows = []
    db = SimpleNamespace(add=rows.append, flush=lambda: None)
    job = SimpleNamespace(id=uuid.uuid4(), stage_inputs=inputs)
    zjw._insert_candidate(db, job, {**result, "input_fingerprint": "x"})
    return rows[0]


def test_opt_in_prompt_and_fingerprint_do_not_change_historical_shape():
    bundle = _bundle()
    assert not zjw.uses_notes(BASE)
    assert "notes_text" not in zjw._vision_prompt(bundle)
    assert "notes_source_refs" not in zjw._vision_prompt(bundle)
    new = zjw._vision_prompt(bundle, include_notes=zjw.uses_notes(OPT_IN))
    assert '"notes_text":""' in new and '"notes_source_refs":[]' in new and "notes_uncertain" in new
    prior = hashlib.sha256(zjw._canonical({
        "bundle_hash": bundle["bundle_hash"], "content_hash": "h",
        "prompt": BASE["extract_prompt_version"], "runtime_prompt": BASE["extract_prompt_version"],
        "figure_contract": zjw.FIGURE_CONTRACT, "binding": None, "edition": "annotated",
    }).encode()).hexdigest()
    assert zjw._input_fingerprint(bundle, "h", BASE) == prior
    assert zjw._input_fingerprint(bundle, "h", OPT_IN) != prior
    for payload in ({"source_edition": "student"}, {"zjw_notes_policy": "future"}, {"solution_locator": None}):
        with pytest.raises(BusinessError):
            zjw.uses_notes({**OPT_IN, **payload})
    legacy = zjw._validate_parsed_response(bundle, _raw(), source_order=1, edition="annotated")
    candidate = _candidate(legacy, inputs=BASE)
    assert candidate.notes_text is None and "notes_source_refs" not in candidate.split_evidence


def test_notes_original_and_edit_do_not_modify_evidence_or_dedup_identity():
    result = _parse(_raw())
    assert result["solution"] == _response()["solution"]
    assert "notes_text" not in result["source_refs"] and len(result["source_refs"]) == 5
    assert result["notes_text"] == NOTE and result["notes_source_refs"] == ["answer"]
    candidate = _candidate(result)
    assert content_snapshot(candidate)["notes_text"] == NOTE
    assert candidate.split_evidence["notes_source_refs"] == ["answer"]
    assert candidate_content_provenance(candidate)["notes"] == {
        "source": "original", "content_hash": hashlib.sha256(NOTE.encode()).hexdigest(),
    }
    assert content_hash_of(candidate) == candidate.split_evidence["content_hash"]
    no_note = _candidate(_parse(_raw(notes_text="", notes_source_refs=[])))
    assert no_note.notes_text is None and not no_note.hard_gate_failed
    assert no_note.content_fingerprint == candidate.content_fingerprint
    assert no_note.split_evidence["content_hash"] != candidate.split_evidence["content_hash"]
    candidate.notes_text = "人工修订"
    mark_human_content_provenance(candidate, ["notes_text"], candidate=True)
    assert candidate_content_provenance(candidate)["notes"]["source"] == "human"
    assert content_hash_of(candidate) != candidate.split_evidence["content_hash"]
    assert candidate.split_evidence["notes_source_refs"] == ["answer"]


def test_uncertainty_is_not_absence_and_manual_fallback_never_saves_bad_notes():
    candidate = _candidate(_parse(_raw(notes_text="", notes_source_refs=[], problems=["notes_uncertain"])))
    assert candidate.hard_gate_failed and "notes_uncertain" in candidate.split_evidence["problems"]
    # 清单外的“归属不明”不被丢弃，归为未分类疑点仍阻断。
    free = _candidate(_parse(_raw(notes_text="", notes_source_refs=[], problems=["归属不明"])))
    assert free.hard_gate_failed and free.split_evidence["problems"] == ["unclassified_problem"]
    bad = ImportStageError("QUESTION_EXTRACT_INVALID", "bad", retryable=False)
    manual = _candidate(zjw._manual_result(_bundle(), 1, bad))
    assert manual.notes_text is None and manual.split_evidence["manual_content_required"]
    assert "notes_source_refs" not in manual.split_evidence


@pytest.mark.parametrize("raw", [
    _response(), _raw(notes_text=None), _raw(notes_text="  "), _raw(notes_text="\0"),
    _raw(notes_text="$x"), _raw(notes_text="\ud800"), _raw(notes_source_refs=[1]),
    _raw(notes_source_refs=[]), _raw(notes_source_refs=["answer", "answer"]), _raw(notes_text=""),
])
def test_invalid_notes_share_the_single_existing_correction(raw):
    calls = []

    def invoke(correction):
        calls.append(correction)
        return raw if correction is None else _raw()

    result = zjw._recognize_prepared(_bundle(), invoke, source_order=1, edition="annotated", include_notes=True)
    expected = "非法空字符" if raw.get("notes_text") in ("\0", "\ud800") else "notes_"
    assert len(calls) == 2 and result["notes_text"] == NOTE and expected in calls[1]


@pytest.mark.parametrize("change", [
    {"notes_source_refs": ["q0009-answer"], "notes_text": "", "problems": ["格式错"]},
    {"question_key": "q0009"}, {"question_no": "9"}, {"notes_source_refs": ["q0009-answer"]},
])
def test_identity_conflict_not_corrected_or_adopted(change):
    calls = []

    def invoke(correction):
        calls.append(correction)
        return _raw(**change)

    with pytest.raises(ImportStageError) as error:
        zjw._recognize_prepared(_bundle(), invoke, source_order=1, edition="annotated", include_notes=True)
    assert not error.value.retryable and calls == [None]


def test_cache_and_reparse_preserve_original_evidence(monkeypatch):
    bundle = _bundle()
    result = zjw._with_fingerprint(_parse(_raw()), {"bundle": bundle, "content_hash": "h"}, OPT_IN)
    cached = json.loads(json.dumps(zjw._public_result(result)))
    question = {"question_key": "q0001", "content_hash": "h"}
    job = SimpleNamespace(
        stage_inputs=OPT_IN, stage_outputs={"zjw_questions": {"questions": {"q0001": {"bundle": bundle, "result": cached}}}},
        stage_states={"extracting_questions": {"questions": {"q0001": {"status": "succeeded", "content_hash": "h"}}}},
    )
    assert zjw._cached(job, question) == result
    job.stage_inputs = BASE
    assert zjw._cached(job, question) is None
    job.stage_inputs = OPT_IN
    del cached["notes_source_refs"]
    with pytest.raises(ImportStageError) as error:
        zjw._cached(job, question)
    assert error.value.code == "ZJW_SOURCE_CHANGED" and not error.value.retryable

    monkeypatch.setattr(zjw, "read_zjw_part_bytes", lambda *_a: b"fixture")
    monkeypatch.setattr(visual_reparse, "reserve_call", lambda *_a, **_kw: object())
    request = {"id": "op", "configuration_hash": "test", "input_fingerprint": "input",
               "operation_snapshot": {"request_parameters": {"max_input_chars": 50000}}}

    def extractor(_bundle, _images, messages):
        assert "notes_source_refs" in messages[0]["content"][0]["text"]
        return _raw()

    repair = visual_reparse._recognize_zjw(None, job, bundle, 1, "", request, "test", 1, extractor=extractor)
    assert repair["vision_reparse"]["output"]["notes_text"] == NOTE
    assert repair["vision_reparse"]["output"]["notes_source_refs"] == ["answer"]
    assert repair["vision_reparse"]["zjw_notes_policy"] == OPT_IN["zjw_notes_policy"]
