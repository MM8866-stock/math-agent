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
from scripts.build_english_families import (
    candidates,
    compile_families,
    wiki_links,
    evaluate,
    GOLD,
    residuals,
)
from tests.test_english_ranking import BASE, get, ranked  # noqa: F401


def test_wiki_evidence_and_unlimited_hops():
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
        ("sustainably", "sustainable", "ety:af"),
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
    assert set(links) == {
        "sustainable",
        "sustainability",
        "sustainably",
        "unsustainably",
    }
    assert links["sustainably"]["head"] == "sustain"
    assert links["sustainability"]["depth"] == 2
    assert "skipper ← skip" in report["excluded"]
    assert links["unsustainably"]["head"] == "sustain"
    assert links["unsustainably"]["depth"] == 3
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
        from app.services.questions.english_rank_counts import rebuild

        rebuild(db)
        db.commit()
    page = await get(client, "families", pos="ADJ", prefix="dependent", page_size=1)
    assert page["total"] == 1
    row = page["items"][0]
    assert row == dict(
        headword="depend",
        members=["depend", "dependent"],
        derived_count=1,
        curriculum_level="junior",
        curriculum_source="default",
        representative=None,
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
    from app.services.questions.english_families import (
        excluded_lemmas,
        family_level,
        resolve_families,
    )

    links, groups, _ = family_index()
    for lemma, link in links.items():
        assert link["head"] not in links
        assert lemma in groups[link["head"]]
        assert links.heads.get(link["root"], link["root"]) == link["head"]
    assert curriculum_level("compute") == "unlisted"
    assert family_level("compute") == "unlisted"
    resolved = resolve_families()
    assert "compute" not in excluded_lemmas("primary", resolved)
    assert family_level("differ") == "senior_elective"
    assert "differ" not in excluded_lemmas("junior", resolved)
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


@pytest.mark.parametrize(
    ("name", "parts", "root", "label"),
    [
        ("af", ["en", "strength", "-en"], "strength", "af"),
        ("affix", ["en", "un-", "happy"], "happy", "affix"),
        ("pre", ["en", "un", "happy"], "happy", "pre"),
        ("prefix", ["en", "un", "happy"], "happy", "prefix"),
        ("con", ["en", "en", "light", "en"], "light", "con"),
        ("confix", ["en", "en", "light", "en"], "light", "confix"),
        ("surf", ["en", "history", "-ical"], "history", "surf"),
        ("surf", ["+suf", "en", "nature", "al"], "nature", "surf:suf"),
        (
            "ety",
            ["en", ":af", "psychology<alt:psycholog(y)>", "-ist"],
            "psychology",
            "ety:af",
        ),
        ("ety", ["en", ":pre", "dis-", "agree"], "agree", "ety:pre"),
        ("ety", ["en", ":suf", "weak", "-en<id:inchoative>"], "weak", "ety:suf"),
        ("suf", ["en", "science", "-ist"], "science", "suf"),
    ],
)
def test_template_direction(name, parts, root, label):
    args = {str(i): v for i, v in enumerate(parts, 1)}
    entry = {"word": "example", "etymology_templates": [{"name": name, "args": args}]}
    assert list(wiki_links(entry)) == [("example", root, label)]


def test_no_reconstructed_empty_root_or_foreign_borrowing():
    entry = {
        "word": "scientist",
        "etymology_templates": [
            {"name": "suf", "args": {"1": "en", "2": "", "3": "-ist"}},
            {"name": "ety", "args": {"1": "en", "2": ":bor", "3": "la:scientia"}},
            {
                "name": "suf",
                "args": {"1": "en", "2": "science", "3": "ist", "lang1": "la"},
            },
            {"name": "af", "args": {"1": "la", "2": "science", "3": "ist"}},
        ],
    }
    assert not list(wiki_links(entry))
    reverse = {"word": "science", "senses": [{"derived": [{"word": "scientist"}]}]}
    assert list(wiki_links(reverse)) == [("scientist", "science", "derived")]


def test_audit_and_spelling_never_create_edges():
    from collections import defaultdict

    words = {"study", "stud", "policy", "police", "natural", "nature", "flower", "flow"}
    observed = defaultdict(set)
    edges = candidates(
        words,
        [],
        [
            ("policy", "police", "related"),
            ("flower", "flow", "af"),
            ("natural", "nature", "surf"),
        ],
        observed,
    )
    links, report = compile_families(words, edges)
    assert set(links) == {"natural"}
    audit = residuals(words, {w: 1 for w in words}, observed, edges, links, report)
    assert audit["rejection_counts"] == {"显式剔除": 1, "仅相关词": 1}
    assert ["study", "stud", 1, "-y"] in audit["no_evidence"]
    assert len(links) + sum(audit["rejection_counts"].values()) == len(observed)


def test_same_length_parent_must_be_processed_first():
    edges = {
        "specialist": {"specialize": {"wordnet": ("derivation", "-st")}},
        "specialize": {"special": {"wiktionary": ("af", "-ize")}},
    }
    links, _ = compile_families({"specialist", "specialize", "special"}, edges)
    assert links["specialist"]["head"] == "special"
    assert links["specialist"]["depth"] == 2


def test_benchmark_and_required_family_roots():
    links = family_index()[0]
    with GOLD.open(encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    assert len(rows) == len({(r["word"], r["root"]) for r in rows})
    words = {r[k] for r in rows for k in ("word", "root")}
    result = evaluate(words, links)
    assert result["positive"]["total"] >= 200 and result["negative"]["total"] >= 50
    assert result["recall"] >= 0.95 and result["false_link_rate"] == 0
    assert evaluate(set(), links)["false_link_rate"] is None
    for head, members in {
        "nature": "natural",
        "important": "importance",
        "economy": "economic",
        "intelligent": "intelligence",
        "distance": "distant",
        "psychology": "psychological psychologist",
        "technology": "technological",
        "history": "historical",
        "strong": "strength strengthen",
        "weak": "weaken",
        "science": "scientist scientific",
        "allocate": "allocation",
    }.items():
        for word in members.split():
            assert links.heads.get(word) == head, word
    assert links["sustainably"]["root"] == "sustainable"
    assert links["natural"]["evidence"]["wiktionary"][0] == "surf:suf"
    assert links["psychologist"]["evidence"]["wiktionary"][0] == "ety:af"
    assert links["scientific"]["evidence"]["wiktionary"][0] == "derived"


def test_blocked_head_cannot_be_reached_via_intermediate():
    edges = {
        "emergency": {"emergent": {"wordnet": ("derivation", "-ency")}},
        "emergent": {"emerge": {"wordnet": ("derivation", "-ent")}},
    }
    links, report = compile_families({"emerge", "emergent", "emergency"}, edges)
    assert "emergency" not in links
    assert "emerge" in report["excluded"]["emergency ← emergent"]
    from scripts.build_english_families import BLOCKED

    for word, link in family_index()[0].items():
        assert (word, link["root"]) not in BLOCKED
        assert (word, link["head"]) not in BLOCKED


def test_guideline_families_and_opaque_boundaries():
    links = family_index()[0]
    for root, words in {
        "significant": "significance significantly insignificant",
        "produce": "product production productive productivity producer",
        "health": "healthy unhealthy healthily",
        "depend": "dependent independent independence dependence independently",
        "diverse": "diversity diversify",
        "satisfy": "satisfaction satisfied satisfying dissatisfied",
        "add": "addition additional additionally",
        "fortune": "fortunate unfortunate unfortunately",
        "enforce": "enforcement",
    }.items():
        assert root not in links
        for word in words.split():
            assert links[word]["head"] == root, word
    for word in "signify understate business realize responsible classroom homework emergency".split():
        assert word not in links
    assert links.heads.get("biodiversity") != "diverse"


def test_semantic_gate_directed_evidence_and_independent_root():
    words = {"strong", "strongly", "strongness", "strongish", "strongest"}
    rejected = {}
    edges = candidates(
        words,
        [("strongly", "strong", "pertainym", "a", "b", 4, 1)],
        [
            ("strongish", "strong", "af"),
            ("strongness", "strong", "related"),
            ("strongest", "stronge", "af"),
        ],
        roots=words,
        glosses={"strongish": "Somewhat strong."},
        synonyms={},
        rejected=rejected,
    )
    assert set(edges) == {"strongish"}
    assert rejected["strongly", "strong"] == "非前三义项且无释义支持"
    assert not candidates(
        words, [], [("strongish", "strong", "af")], glosses={}, synonyms={}
    )
    assert not candidates(
        words,
        [],
        [("strongish", "strong", "af")],
        roots=words - {"strong"},
        glosses={"strongish": "strong"},
        synonyms={},
    )


def test_independent_accuracy_and_pairs():
    from scripts.evaluate_english_families import evaluate_heads

    rows = [
        dict(lemma=w, expected_headword=h, confidence=c, note="")
        for w, h, c in [
            ("a", "a", "high"),
            ("b", "a", "high"),
            ("c", "a", "low"),
            ("d", "d", "high"),
        ]
    ]
    result = evaluate_heads(rows, {"b": {"head": "a"}, "c": {"head": "d"}})
    assert result["high"]["accuracy"] == 1
    assert result["all"]["accuracy"] == 0.75
    assert result["all"]["pair_precision"] == 0.5
    assert result["all"]["pair_recall"] == 1 / 3
    assert [item["lemma"] for item in result["errors"]] == ["c"]
    with pytest.raises(ValueError):
        evaluate_heads(rows + rows, {})


@pytest.mark.asyncio
@pytest.mark.usefixtures("ranked")
async def test_lexicon_overrides_api_audit_rebuild_and_guards(client, sync_session_factory):
    from app.models import AuditEvent
    from app.services.questions import english_families as families, english_rank_counts as counts

    # 1. 课标等级覆写：depend 默认初中，改为高中必修后“排除初中”应保留 depend
    resp = await client.put(
        f"{BASE}/curriculum-override",
        json={"lemma": "depend", "curriculum_level": "senior_required"},
    )
    assert resp.status_code == 200, resp.text
    assert resp.json() == {
        "lemma": "depend",
        "curriculum_level": "senior_required",
        "curriculum_source": "manual",
    }
    after_excl = await get(client, "families", exclude_level="junior")
    assert "depend" in {r["headword"] for r in after_excl["items"]}
    dep_detail = await get(client, "families/depend")
    assert dep_detail["curriculum_level"] == "senior_required"
    assert dep_detail["curriculum_source"] == "manual"
    # 恢复默认等级
    reset_curr = await client.delete(f"{BASE}/curriculum-override", params={"lemma": "depend"})
    assert reset_curr.status_code == 200, reset_curr.text
    assert reset_curr.json()["curriculum_source"] == "default"
    assert reset_curr.json()["curriculum_level"] == "junior"
    assert "depend" not in {
        r["headword"] for r in (await get(client, "families", exclude_level="junior"))["items"]
    }

    # 2. 词族归属覆写：将 depend 改归 rely（先查非根目标拒绝）
    with sync_session_factory() as db:
        rows = db.scalars(
            select(EnglishWordOccurrence).where(EnglishWordOccurrence.lemma == "rely")
        ).all()
        for row in rows:
            row.lemma = row.surface = "dependent"
            row.pos = "ADJ"
        counts.rebuild(db)
        db.commit()

    # dependent 是 depend 的子成员，禁止把 year 挂到非根词头 dependent 下
    nested = await client.put(
        f"{BASE}/families/override",
        json={"lemma": "year", "headword": "dependent"},
    )
    assert nested.status_code == 400, nested.text

    # 将 dependent 拆为独立词族
    split = await client.put(
        f"{BASE}/families/override",
        json={"lemma": "dependent", "headword": "dependent"},
    )
    assert split.status_code == 200, split.text
    assert split.json() == {"lemma": "dependent", "headword": "dependent", "family_source": "manual"}
    dep_after_split = await get(client, "families/dependent")
    assert dep_after_split["members"][0]["family_source"] == "manual"
    assert dep_after_split["members"][0]["evidence"] == ["人工独立词族"]
    assert "dependent" in {r["headword"] for r in (await get(client, "families"))["items"]}

    # 拆分后将 year 并入新的根词头 dependent，再核对快照回退与详情一致
    merged = await client.put(
        f"{BASE}/families/override",
        json={"lemma": "year", "headword": "dependent"},
    )
    assert merged.status_code == 200, merged.text
    merged_detail = await get(client, "families/dependent")
    assert {m["lemma"] for m in merged_detail["members"]} == {"dependent", "year"}

    # 校验防环：数据库异常写入互指记录时 resolve_families 不死循环
    with sync_session_factory() as db:
        from app.models.english_vocabulary import EnglishFamilyOverride

        db.add_all([
            EnglishFamilyOverride(lemma="cyca", headword="cycb"),
            EnglishFamilyOverride(lemma="cycb", headword="cyca"),
        ])
        db.flush()
        resolved = families.resolve_families(db)
        assert "cyca" not in resolved.heads and "cycb" not in resolved.heads
        db.rollback()

    # 恢复 year 与 dependent 默认归属
    for word in ("year", "dependent"):
        r = await client.delete(f"{BASE}/families/override", params={"lemma": word})
        assert r.status_code == 200, r.text
        assert r.json()["family_source"] == "default"
    assert "dependent" not in {r["headword"] for r in (await get(client, "families"))["items"]}
    with sync_session_factory() as db:
        actions = set(db.scalars(select(AuditEvent.action)).all())
        assert {
            "english_curriculum_override.manual_set",
            "english_curriculum_override.manual_reset",
            "english_family_override.manual_set",
            "english_family_override.manual_reset",
        } <= actions


@pytest.mark.asyncio
async def test_lexicon_overrides_require_auth(unauthenticated_client):
    headers = {"Authorization": "Bearer invalid"}
    assert (
        await unauthenticated_client.put(
            f"{BASE}/curriculum-override",
            json={"lemma": "depend", "curriculum_level": "senior_required"},
            headers=headers,
        )
    ).status_code == 401
    assert (
        await unauthenticated_client.delete(
            f"{BASE}/curriculum-override", params={"lemma": "depend"}, headers=headers
        )
    ).status_code == 401
    assert (
        await unauthenticated_client.put(
            f"{BASE}/families/override",
            json={"lemma": "dependent", "headword": "dependent"},
            headers=headers,
        )
    ).status_code == 401
    assert (
        await unauthenticated_client.delete(
            f"{BASE}/families/override", params={"lemma": "dependent"}, headers=headers
        )
    ).status_code == 401
