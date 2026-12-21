"""上海英语阅读篇别属于原卷，与题库排序和组卷顺序无关。"""

from uuid import uuid4

import pytest
from sqlalchemy import select

from app.models import PaperQuestion, Question, QuestionQuality, QuestionType
from app.services.questions.english_passage import reading_passages
from tests.test_question_api import _make_question_with_source


def _text(start, count, title="Notes from the island"):
    return title + "\n\n" + "\n".join(
        f"{n}. What is described here?\nA. East  B. West  C. North  D. South"
        for n in range(start, start + count)
    )


def _three(start):
    return {"first": _text(start, 4), "second": _text(start + 4, 3), "third": _text(start + 7, 4)}


@pytest.mark.parametrize("start", [36, 56, 71])
def test_english_abc_uses_original_numbers_not_query_order(start):
    texts = _three(start)
    assert reading_passages(dict(reversed(texts.items())), shanghai_exam=True) == {
        "first": "A", "second": "B", "third": "C",
    }
    assert not reading_passages(texts, shanghai_exam=False)


@pytest.mark.parametrize(("heading", "label"), [("(A)", "A"), ("（B）", "B"), ("Passage C", "C")])
def test_english_explicit_heading_can_identify_single_passage(heading, label):
    assert reading_passages({1: heading + "\n" + _text(2, 2)}, shanghai_exam=False) == {1: label}


def test_english_partial_papers_gaps_and_option_letters_are_not_passage_marks():
    texts = _three(56)
    assert not reading_passages({"second": texts["second"]}, shanghai_exam=True)
    for bad in (
        dict(texts, second=_text(61, 3)),
        dict(texts, third=_text(63, 3)),
        dict(texts, third=_text(63, 4).replace("D. South", "")),
        dict(texts, fourth=_text(67, 1)),
    ):
        assert not reading_passages(bad, shanghai_exam=True)
    for first_line in ("A. Choose one", "A bird flew by.", "Section B", "The answer is (C)."):
        assert not reading_passages({1: _text(40, 3, first_line)}, shanghai_exam=True)


@pytest.mark.parametrize("start", [36, 65])
def test_english_labels_only_first_three_verified_readings_in_older_papers(start):
    passages = _three(start)
    expected = {"first": "A", "second": "B", "third": "C"}
    fourth = _text(start + 11, 4)
    short_answer = "Read the letter.\n" + "\n".join(
        f"{n}. What did the author see?\n____{n}____" for n in range(start + 16, start + 20)
    )
    for extra in (fourth, "(D)\n" + fourth, short_answer):
        assert reading_passages({"extra": extra, **passages}, shanghai_exam=True) == expected
    for bad in (
        {"extra": fourth, "first": passages["first"], "third": passages["third"]},
        {**passages, "extra": _text(start + 10, 4)},
        {**passages, "extra": _text(start + 11, 4).replace("D. South", "")},
        {**passages, "extra": "Unknown missing questions"},
        {**passages, "extra": _text(start - 4, 4)},
    ):
        assert not reading_passages(bad, shanghai_exam=True)


async def _seed_readings(db_session, start):
    texts = list(_three(start).values())
    first, paper, job = await _make_question_with_source(
        db_session, stem_text=texts[0], question_type=QuestionType.subjective,
        region="上海", exam_type="高考真题", question_no=None,
    )
    paper.current_result_job_id = job.id
    paper.grade = first.grade = "高三"
    paper.subject = first.subject = "english"
    first.english_question_kind = "reading_comprehension"
    result = [first]
    for order, text in enumerate(texts[1:], 3):
        question = Question(
            subject="english", grade="高三", english_question_kind="reading_comprehension",
            question_type=QuestionType.subjective, quality_status=QuestionQuality.active,
            stem_text=text, created_by_job_id=job.id, content_fingerprint=uuid4().hex * 2,
        )
        db_session.add(question)
        await db_session.flush()
        db_session.add(PaperQuestion(paper_id=paper.id, question_id=question.id,
                                     source_order=order, linked_by_job_id=job.id))
        result.append(question)
    await db_session.flush()
    return paper, result


@pytest.mark.asyncio
async def test_english_passage_filters_before_pagination_and_round_trips_through_paper(client, db_session):
    papers = [await _seed_readings(db_session, start) for start in (36, 71)]
    for index, letter in enumerate("ABC"):
        expected = {str(rows[index].id) for _, rows in papers}
        seen = set()
        for page in (1, 2):
            result = await client.get("/api/v1/questions", params={
                "english_reading_passage": letter, "page_size": 1, "page": page,
            })
            assert result.status_code == 200, result.text
            assert result.json()["total"] == 2
            row, = result.json()["items"]
            assert row["english_reading_passage"] == letter
            assert row["english_question_kind"] == "reading_comprehension"
            seen.add(row["id"])
        assert seen == expected
    paper, questions = papers[0]
    result = await client.get(f"/api/v1/papers/{paper.id}/questions")
    assert result.status_code == 200, result.text
    assert [q["english_reading_passage"] for q in result.json()["items"]] == list("ABC")
    b = await client.get(f"/api/v1/questions/{questions[1].id}")
    assert b.status_code == 200, b.text
    assert b.json()["english_reading_passage"] == "B"
    assert b.json()["stem_text"] == questions[1].stem_text
    for params in ({"english_reading_passage": "D"}, {"english_reading_passage": "A", "subject": "math"},
                   {"english_reading_passage": "B", "english_question_kind": "cloze"}):
        error = await client.get("/api/v1/questions", params=params)
        assert error.status_code in (400, 422), error.text


@pytest.mark.asyncio
async def test_english_reading_does_not_mix_different_versions_of_a_paper(client, db_session):
    paper, questions = await _seed_readings(db_session, 56)
    last = await db_session.scalar(select(PaperQuestion).where(
        PaperQuestion.paper_id == paper.id, PaperQuestion.question_id == questions[2].id,
    ))
    last.linked_by_job_id = None
    await db_session.flush()
    result = await client.get(f"/api/v1/papers/{paper.id}/questions")
    assert result.status_code == 200, result.text
    assert len(result.json()["items"]) == 3
    assert not any(row.get("english_reading_passage") for row in result.json()["items"])


@pytest.mark.asyncio
async def test_english_reading_does_not_transfer_labels_between_papers(client, db_session):
    paper, questions = await _seed_readings(db_session, 36)
    _, other, job = await _make_question_with_source(db_session, exam_year=2019, question_no=None)
    other.subject = "english"
    db_session.add(PaperQuestion(
        paper_id=other.id, question_id=questions[0].id, source_order=5, linked_by_job_id=job.id,
    ))
    await db_session.flush()
    result = await client.get("/api/v1/questions", params={"exam_year": 2019, "english_reading_passage": "A"})
    assert result.status_code == 200, result.text
    assert result.json()["total"] == 0
    detail = await client.get(f"/api/v1/questions/{questions[0].id}")
    assert detail.status_code == 200, detail.text
    assert not detail.json().get("english_reading_passage")
    original = await client.get(f"/api/v1/questions/{questions[0].id}", params={"paper_id": str(paper.id)})
    assert original.status_code == 200, original.text
    assert original.json()["english_reading_passage"] == "A"


@pytest.mark.asyncio
async def test_english_patch_preserves_label_and_conflicting_source_remains_unclassified(client, db_session, monkeypatch):
    from app.models import CandidateStatus, QuestionCandidate

    paper, questions = await _seed_readings(db_session, 56)
    second = questions[1]
    relation = await db_session.scalar(select(PaperQuestion).where(
        PaperQuestion.paper_id == paper.id, PaperQuestion.question_id == second.id,
    ))
    candidate = QuestionCandidate(
        import_job_id=relation.linked_by_job_id, source_order=relation.source_order,
        question_type=QuestionType.subjective, stem_text=second.stem_text,
        split_evidence={"english_question_kind": "reading_comprehension"},
        content_fingerprint=uuid4().hex * 2, status=CandidateStatus.approved,
    )
    db_session.add(candidate)
    await db_session.flush()
    relation.candidate_id = candidate.id
    await db_session.flush()
    monkeypatch.setattr("app.api.questions._dispatch_vector_refresh", lambda *_: None)
    url = f"/api/v1/questions/{second.id}"
    answer = await client.patch(url, json={"version": second.version, "answer_text": "60. A"})
    assert answer.status_code == 200, answer.text
    assert answer.json()["english_reading_passage"] == "B"
    edited = await client.patch(url, json={
        "version": answer.json()["version"], "stem_text": "Passage C\n" + answer.json()["stem_text"],
    })
    assert edited.status_code == 200, edited.text
    assert not edited.json().get("english_reading_passage")
    assert not (await client.get(url)).json().get("english_reading_passage")
