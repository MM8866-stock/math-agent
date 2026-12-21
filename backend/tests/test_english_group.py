"""上海英语阅读和完形的语篇、原题号与局部选项一一对应。"""
import pytest

from app.models import QuestionType
from app.services.questions.english_group import parse_english_group
from tests.test_question_api import _make_question_with_source

READING = "reading_comprehension"
PASSAGE = (
    "Field notes by Janet B. Jones\n\n1. Keep a diary\n\nWhat did you see?\n\n2. Draw a map\n\n"
    "| Time | Place |\n| --- | --- |\n| 9:00 | Pier |"
)
ITEMS = (
    "60. Who kept the diary?\nA. Lee\nB. Kim\nC. Zoe\nD. Jan\n\n"
    "61. Which place is mentioned?\n\nA. Pier    B. Station\n\nC. Park    D. Lake\n"
    "62. What does “field” refer to?\nA. job        B. land        C. trip        D. topic"
)
TEXT = PASSAGE + "\n\n" + ITEMS


def test_reading_retains_numbered_headings_table_and_item_boundaries():
    result = parse_english_group(READING, TEXT)
    assert result["passage"] == PASSAGE
    assert [(item["number"], item["stem"]) for item in result["items"]] == [
        ("60", "Who kept the diary?"), ("61", "Which place is mentioned?"), ("62", "What does “field” refer to?"),
    ]
    for item, expected in zip(result["items"], (["Lee", "Kim", "Zoe", "Jan"],
                                               ["Pier", "Station", "Park", "Lake"],
                                               ["job", "land", "trip", "topic"]), strict=True):
        assert item["options"] == [{"label": label, "text": option} for label, option in zip("ABCD", expected, strict=True)]


@pytest.mark.parametrize(("start", "space", "line"), [(21, "　　", "___"), (41, "  ", "____"), (41, " ", "_____")])
def test_cloze_matches_fifteen_original_blank_numbers_and_local_choices(start, space, line):
    passage = "Janet A. Jones observed " + ", ".join(f"{line}{no}{line}" for no in range(start, start + 15)) + "."
    items = [f"{no}." + space.join(f"{label}. word-{no}-{label}" for label in "ABCD")
             for no in range(start, start + 15)]
    result = parse_english_group("cloze", passage + "\n\n" + "\n".join(items))
    assert result["passage"] == passage
    assert len(result["items"]) == 15
    for no, item in enumerate(result["items"], start=start):
        assert item == {
            "number": str(no), "stem": "",
            "options": [{"label": label, "text": f"word-{no}-{label}"} for label in "ABCD"],
        }


@pytest.mark.parametrize(("kind", "raw"), [
    ("grammar_fill", TEXT), (None, TEXT), ("cloze", TEXT), (READING, ITEMS),
    (READING, TEXT.replace("B. Kim\n", "")), (READING, TEXT.replace("C. Park", "B. Park")),
    (READING, TEXT.replace("62.", "64.")), (READING, TEXT.replace("62.", "61.")),
    (READING, TEXT.replace("D. topic", "D.")), (READING, "Only a passage. What follows?"),
    ("cloze", "We ___21___ today.\n22.A. go  B. run  C. walk  D. swim"),
    ("cloze", "We ___21___ and ___22___.\n21.A. go  B. run  C. walk  D. swim"),
])
def test_ambiguous_or_incomplete_groups_preserve_original_fallback(kind, raw):
    assert parse_english_group(kind, raw) is None


@pytest.mark.asyncio
async def test_english_group_visible_in_library_detail_and_paper_without_rewriting_source(client, db_session):
    question, paper, _ = await _make_question_with_source(
        db_session, stem_text=TEXT, question_type=QuestionType.subjective, region="上海", question_no="60–62",
    )
    question.subject = paper.subject = "english"
    question.english_question_kind = READING
    await db_session.flush()
    listing = await client.get("/api/v1/questions", params={"subject": "english", "english_question_kind": READING})
    detail = await client.get(f"/api/v1/questions/{question.id}")
    original = await client.get(f"/api/v1/papers/{paper.id}/questions")
    for response in (listing, detail, original):
        assert response.status_code == 200, response.text
    for row in (listing.json()["items"][0], detail.json(), original.json()["items"][0]):
        assert row["english_question_kind"] == READING
        assert row["english_group"] == parse_english_group(READING, TEXT)
        assert row["stem_text"] == TEXT
    await db_session.refresh(question)
    assert question.stem_text == TEXT and not question.options_json
