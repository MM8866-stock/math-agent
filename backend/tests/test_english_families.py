"""离线证据、词族树与正式题词族统计。"""

import csv
import io
import json

import pytest
from sqlalchemy import select

from app.models.english_vocabulary import (
    EnglishCollocationOccurrence,
    EnglishWordOccurrence,
)
from app.services.questions.english_families import family_index
from scripts.build_english_families import candidates, compile_families, wiki_links
from tests.test_english_ranking import BASE, get, ranked  # noqa: F401


def test_wiki_evidence_and_two_hops():
    templates = [
        {"name": "suffix", "args": {"1": "en", "2": "sustainable", "3": "ly"}},
        {
            "name": "ety",
            "args": {
                "1": "en",
                "2": ":af",
                "3": "sustainable",
                "4": "-ly<id:adverbial>",
            },
        },
    ]
    wiki = list(wiki_links({"word": "sustainably", "etymology_templates": templates}))
    assert wiki == [
        ("sustainably", "sustainable", "suffix"),
        ("sustainably", "sustainable", "affix"),
    ]
    words = {
        "sustainably",
        "sustainable",
        "sustain",
        "sustainability",
        "unsustainably",
        "skipper",
        "skip",
        "home",
        "homework",
    }
    wn = [
        ("sustain", "sustainable", "derivation", "s", "t"),
        ("skipper", "skip", "derivation", "a", "b"),
    ]
    wiki += [
        ("sustainability", "sustainable", "suffix"),
        ("unsustainably", "sustainably", "prefix"),
        ("homework", "home", "derived"),
    ]
    links, report = compile_families(words, candidates(words, wn, wiki))
    assert set(links) == {"sustainable", "sustainability", "sustainably"}
    assert links["sustainably"]["head"] == "sustain"
    assert links["sustainability"]["depth"] == 2
    assert "skipper ← skip" in report["excluded"]
    assert report["capped"] == {"unsustainably": ["sustainably"]}
    compiled = family_index()[0]
    assert compiled["sustainably"]["root"] == "sustainable"
    assert compiled["sustainably"]["head"] == "sustain"
    assert compiled["sustainability"]["head"] == "sustain"


def test_multiple_roots_source_priority_and_order():
    words = {"friend", "friendly", "unfriendly"}
    options = {
        "friend": {"wordnet": ("derivation", "-ly")},
        "friendly": {"wiktionary": ("prefix", "un-")},
    }
    for order in (options, dict(reversed(options.items()))):
        links, report = compile_families(words, {"unfriendly": order})
        assert links["unfriendly"]["root"] == "friend"
        assert "unfriendly" in report["conflicts"]
    options["friendly"]["wordnet"] = ("antonym", "un-")
    assert (
        compile_families(words, {"unfriendly": options})[0]["unfriendly"]["root"]
        == "friendly"
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("ranked")
async def test_family_scope_and_exports(client, sync_session_factory):
    with sync_session_factory() as db:
        rows = db.scalars(
            select(EnglishWordOccurrence).where(EnglishWordOccurrence.lemma == "rely")
        ).all()
        for row in rows:
            row.lemma = row.surface = (
                "dependent" if row.segment_role == "option" else "depend"
            )
            row.pos = "ADJ" if row.lemma == "dependent" else "NOUN"
        for row in db.scalars(
            select(EnglishCollocationOccurrence).where(
                EnglishCollocationOccurrence.collocation_key == "rely on"
            )
        ):
            row.collocation_key = row.display = (
                "be dependent on" if row.segment_role == "option" else "codependentx on"
            )
        db.commit()
    page = await get(client, "families", pos="ADJ", prefix="dependent", page_size=1)
    assert page["total"] == 1
    row = page["items"][0]
    assert row == dict(
        headword="depend",
        members=["depend", "dependent"],
        derived_count=1,
        curriculum_level="junior",
        paper_count=3,
        question_count=2,
        total_count=5,
        tested_count=3,
    )
    removed = await get(client, "families", pos="ADJ", exclude_level="junior")
    assert removed["total"] == 0 and removed["excluded_count"] == 1
    empty = await get(client, "families", page=100)
    assert empty["items"] == [] and empty["total"] == 2
    detail = await get(client, "families/depend")
    assert detail["years"] == {"2023": 1, "2024": 1, "2025": 1}
    assert {r["pos"] for r in detail["members"]} == {"VERB", "ADJ", "NOUN"}
    assert next(r for r in detail["members"] if r["lemma"] == "dependent")["evidence"]
    assert {r["collocation_key"] for r in detail["collocations"]} == {
        "depend on",
        "be dependent on",
    }
    assert detail["collocations"][0]["total_count"] == 3
    narrow = await get(
        client,
        "families/depend",
        year_from=2025,
        english_question_kind="cloze",
        tested_only=True,
        category="other",
    )
    assert (
        narrow["paper_count"] == 1
        and narrow["total_count"] == 3
        and narrow["collocations"] == []
    )
    for route, params, size in [
        ("families", {"format": "csv", "page_size": 1}, 2),
        ("families/depend", {"export": "members"}, 3),
        ("families/depend", {"export": "collocations"}, 2),
    ]:
        response = await client.get(f"{BASE}/{route}", params=params)
        assert response.status_code == 200
        assert (
            len(list(csv.reader(io.StringIO(response.content.decode("utf-8-sig")))))
            == size + 1
        )


@pytest.mark.asyncio
async def test_family_validation(client):
    for path in (
        "families?page_size=101",
        "families?pos=XYZ",
        "families/depend?category=invalid",
        "families/test1",
        "families/depend?year_from=2025&year_to=2024",
    ):
        assert (await client.get(f"{BASE}/{path}")).status_code == 422
    assert (await client.get(f"{BASE}/families/nonexistentword")).status_code == 404


@pytest.mark.asyncio
async def test_family_auth(unauthenticated_client):
    for path in ("families", "families/depend"):
        assert (
            await unauthenticated_client.get(
                f"{BASE}/{path}", headers={"Authorization": "Bearer invalid"}
            )
        ).status_code == 401


def test_compiled_forest_invariants_and_grade_fallback():
    from app.services.questions.english_curriculum import curriculum_level
    from app.services.questions.english_families import family_level, excluded_heads

    links, groups, _ = family_index()
    for lemma, link in links.items():
        assert link["head"] not in links
        assert lemma in groups[link["head"]]
        assert link["evidence"] and link["depth"] in (1, 2)
        if link["depth"] == 2:
            assert links[link["root"]]["root"] == link["head"]
        else:
            assert link["head"] == link["root"]
    assert curriculum_level("compute") == "unlisted"
    assert family_level("compute") == "primary"
    assert "compute" in excluded_heads("primary")
    assert family_level("differ") == "senior_elective"
    assert "differ" not in excluded_heads("junior")
    assert not {"feed", "letter", "offer", "tender"} & links.keys()


@pytest.mark.asyncio
@pytest.mark.usefixtures("ranked")
async def test_single_member_families_equal_cli_and_page_order(client, capsys):
    from app import cli

    assert cli.main(["top-english-vocabulary", "--sort-by", "papers", "--json"]) == 0
    words = json.loads(capsys.readouterr().out)["items"]
    for page, word in enumerate(words, 1):
        result = await get(client, "families", page_size=1, page=page)
        (family,) = result["items"]
        assert family["headword"] == word["lemma"]
        for field in (
            "paper_count",
            "question_count",
            "total_count",
            "tested_count",
            "curriculum_level",
        ):
            assert family[field] == word[field]
