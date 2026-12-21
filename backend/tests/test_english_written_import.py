"""英语笔试导入、重解析与正式题分类回归。"""
from types import SimpleNamespace

import pytest

from app.models import Question
from app.models.question import ENGLISH_WRITTEN_KINDS
from app.services.imports.english_recognition import (
    ENGLISH_QUESTION_KINDS, is_english_audio_kind, resolve_bundle_english_meta,
)
from app.services.imports.stages import extract
from app.services.imports.stages.prepare_pdf import ImportStageError
from app.services.questions.publishing import PublishingError, publish_candidate
from app.services.zjw import question_llm
from tests.test_import_identity import _add_candidate, _seed_paper_and_job
from tests.test_zjw_question_mvp import db as db


def test_written_kinds_cover_all_non_audio_tasks():
    assert set(ENGLISH_WRITTEN_KINDS) == {k for k in ENGLISH_QUESTION_KINDS if not is_english_audio_kind(k)}
    assert {"grammar_fill", "vocabulary_bank", "cloze", "reading_comprehension",
            "sentence_restoration", "summary_writing", "translation", "guided_writing"} <= set(ENGLISH_WRITTEN_KINDS)


@pytest.mark.parametrize("kind", ["speaking", "listening_fill", "listening_choice", "listening_group"])
def test_pdf_skips_only_verified_audio_and_preserves_written_order(kind):
    job = SimpleNamespace(stage_inputs={"subject": "english"}, stage_outputs={"regions": {
        "english_questions": {"k": {"block_ids": ["b"], "english_question_kind": kind}},
    }})
    bundle = {"question_key": "k", "parts": [{"block_ids": ["b"]}]}
    assert extract._verified_english_audio({"_english_meta": resolve_bundle_english_meta(job, bundle)})
    bundle["parts"][0]["source"] = "manual"
    assert not extract._verified_english_audio({"_english_meta": resolve_bundle_english_meta(job, bundle)})
    rows = [{"english_question_kind": "reading_comprehension", "source_order": 2},
            {"english_question_kind": kind, "source_order": 3}, {"source_order": 4}]
    assert extract._written_pdf_results(job, rows) == [rows[0], rows[2]]
    assert extract._written_pdf_results(SimpleNamespace(stage_inputs={"subject": "math"}), rows) == rows
    for insert in (extract._insert_mineru_candidate, question_llm._insert_candidate):
        with pytest.raises(ImportStageError, match="听力或口语"):
            insert(None, job, rows[1])


def test_publish_written_kind_prevents_cross_kind_merge_and_rejects_unclassified_audio(db):
    paper, job = _seed_paper_and_job(db, subject="english")
    paper.stage, paper.grade, paper.region = "high_school", "高三", "上海"
    job.stage_inputs = {"subject": "english", "grade": "高三"}
    db.flush()

    def publish(order, kind):
        candidate = _add_candidate(db, job, stem_text="Write about your school.", source_order=order)
        candidate.split_evidence = {"english_question_kind": kind}
        return publish_candidate(db, candidate=candidate, paper_id=paper.id, job_id=job.id, kind="active",
                                 embedding_version=None, copy_embedding=False).question_id

    first = publish(1, "translation")
    second = publish(2, "guided_writing")
    assert first != second
    assert db.get(Question, first).english_question_kind == "translation"
    assert db.get(Question, second).english_question_kind == "guided_writing"
    for order, kind in enumerate(("speaking", "listening_group", None, "unknown"), 3):
        with pytest.raises(PublishingError, match="笔试题型"):
            publish(order, kind)
