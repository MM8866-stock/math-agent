"""英语例句只读 API。"""

import pytest

from app.models import (
    EnglishCollocationOccurrence,
    EnglishQuestionSentence,
    EnglishWordOccurrence,
)
from tests.test_english_vocabulary_persistence import (
    _create_english_question,
    _create_paper_link,
)

BASE = "/api/v1/english-vocabulary"


@pytest.fixture
def corpus(clean_business_tables, sync_session_factory):
    with sync_session_factory() as session:
        for kind in ("single_choice", "translation", "guided_writing"):
            question = _create_english_question(
                session, stem_text="Go, go!", english_question_kind=kind
            )
            if kind == "single_choice":
                for title, year in (("B卷", 2025), ("A卷", 2024)):
                    _create_paper_link(
                        session, title=title, question=question
                    ).exam_year = year
            for i, (role, sentence) in enumerate(
                zip(
                    [
                        "passage",
                        "option",
                        "word_bank",
                        "given_word",
                        "item_stem",
                        "unclassified",
                    ],
                    ["😀 Go, go!", "went", "go", "go", "go", "go years ago"],
                    strict=True,
                )
            ):
                common = dict(
                    question_id=question.id, sentence_index=i, segment_role=role
                )
                session.add(EnglishQuestionSentence(**common, text=sentence))
                session.flush()
                for start in [2, 6] if i == 0 else [0]:
                    surface = "went" if i == 1 else "go"
                    session.add(
                        EnglishWordOccurrence(
                            **common,
                            lemma="go",
                            pos="VERB",
                            surface=surface,
                            char_start=start,
                            char_end=start + len(surface),
                        )
                    )
                if i == 5:
                    session.add(
                        EnglishCollocationOccurrence(
                            **common,
                            collocation_key="year ago",
                            display="year ago",
                            matched_text="years ago",
                            char_start=3,
                            char_end=12,
                            category="quantity_time",
                            sources=["test"],
                        )
                    )
        session.commit()


@pytest.mark.asyncio
async def test_examples(client, corpus):
    async def get(**params):
        response = await client.get(BASE + "/examples", params=params)
        assert response.status_code == 200, response.text
        return response.json()

    result = await get(lemma=" Went ", page_size=1)
    assert [
        result[k]
        for k in (
            "paper_count",
            "question_count",
            "occurrence_count",
            "tested_count",
            "context_count",
            "total",
        )
    ] == [2, 1, 7, 3, 4, 6]
    (first,) = result["items"]
    assert [first["text"][h["char_start"] : h["char_end"]] for h in first["hits"]] == [
        "Go",
        "go",
    ]
    assert [s["exam_year"] for s in first["sources"]] == [2025, 2024]
    assert (await get(lemma="go", sort="paper"))["items"][0]["sources"][0][
        "paper_title"
    ] == "A卷"
    assert (await get(lemma="go", page_size=1, page=2))["items"][0]["text"] == "went"
    tested = await get(lemma="go", year=2024, position="tested", pos="VERB")
    assert (
        tested["paper_count"] == 1
        and tested["occurrence_count"] == 3
        and tested["context_count"] == 0
    )
    assert (await get(lemma="go", position="context"))["occurrence_count"] == 4
    assert (await get(lemma="go", english_question_kind="reading_comprehension"))[
        "total"
    ] == 0
    assert (await get(lemma="go", pos="NOUN"))["total"] == 0
    for term in ("year ago", "years ago"):
        result = await get(collocation_key=term)
        assert result["occurrence_count"] == 1
        (item,) = result["items"]
        (hit,) = item["hits"]
        assert item["text"][hit["char_start"] : hit["char_end"]] == "years ago"


@pytest.mark.asyncio
async def test_suggestions(client, corpus):
    for term, key, display, pos in (
        ("went", "go", "go", "VERB"),
        ("years ago", "year ago", "years ago", None),
    ):
        for prefix in (term, term[:-1]):
            response = await client.get(BASE + "/suggestions", params={"q": prefix})
            (item,) = response.json()
            assert (item["key"], item["display"], item["pos"]) == (key, display, pos)
            assert item["exact"] == (term == prefix)
            assert item["question_count"] == 1


@pytest.mark.asyncio
async def test_validation(client):
    for params in (
        {},
        {"lemma": "go", "collocation_key": "go on"},
        {"lemma": "go", "page_size": 101},
        {"collocation_key": "go on", "pos": "VERB"},
        {"lemma": "%"},
        {"lemma": "  "},
    ):
        assert (await client.get(BASE + "/examples", params=params)).status_code == 422
    for q in ("go%", "123", "a" * 101, "go;", "-"):
        assert (
            await client.get(BASE + "/suggestions", params={"q": q})
        ).status_code == 422


@pytest.mark.asyncio
async def test_auth(unauthenticated_client):
    for path in ("/suggestions?q=go", "/examples?lemma=go"):
        response = await unauthenticated_client.get(
            BASE + path, headers={"Authorization": "Bearer invalid"}
        )
        assert response.status_code == 401
