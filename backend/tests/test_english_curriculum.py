"""课标来源解析、等级覆盖及编译产物。"""

from collections import Counter
from io import BytesIO
import json
from pathlib import Path

import pytest

from app.services.questions.english_curriculum import (
    curriculum_entry,
    curriculum_level,
    excluded_lemmas,
)
from scripts.build_english_curriculum import (
    Entry,
    affix,
    derive,
    lexical_links,
    compile_levels,
    parse_columns,
    parse_entry,
    parse_geography,
    parse_verbs,
)


@pytest.mark.parametrize(
    ("cell", "expected"),
    [
        ("child (pl. children)", Entry("child", ("children",))),
        ("be (am, is, are)", Entry("be", ("am", "is", "are"))),
        ("mother (mum AmE mom) *", Entry("mother", ("mum", "mom"), 1)),
        ("kilometre (AmE kilometer)", Entry("kilometre", ("kilometer",))),
        ("lab (=laboratory)", Entry("lab", ("laboratory",))),
        ("AI (= artificial intelligence)", Entry("ai", ("artificial intelligence",))),
        ("toward(s)", Entry("toward", ("towards",))),
        ("kung fu", Entry("kung fu")),
        ("abandon**", Entry("abandon", (), 2)),
        ("directory **", Entry("directory", (), 2)),
        ("due to*", Entry("due to", (), 1)),
    ],
)
def test_entries(cell, expected):
    assert parse_entry(cell) == expected


def test_layout_headers_continuations_and_errors():
    errors = []
    entries = parse_columns(
        "I        K\nI        kilo (kilogramme,\njoke     kilogram)\n"
        "policeman / policewoman (pl.    promise\npolicemen / policewomen)        pronounce\n"
        "     - 131 -\ninvalid!?\n",
        errors,
    )
    assert errors == ["invalid!?"]
    assert entries == [
        Entry("i"),
        Entry("joke"),
        Entry("kilo", ("kilogramme", "kilogram")),
        Entry("promise"),
        Entry("policeman", ("policewoman", "policemen", "policewomen")),
        Entry("pronounce"),
    ]
    assert parse_verbs(
        "go    went    gone\nread /ri:d/    read /red/    read /red/", []
    ) == [Entry("go", ("went", "gone")), Entry("read")]
    assert parse_geography("The United States of    n.\nAmerica (USA)", []) == [
        Entry("the united states of america", ("usa",))
    ]


def test_precedence_and_supplements():
    levels, _, diff = compile_levels(
        [Entry("tv", ("television",)), Entry("go")],
        [Entry("tv"), Entry("go", stars=1), Entry("depend")],
        [
            Entry("television"),
            Entry("depend", stars=2),
            Entry("other"),
            Entry("abc", stars=1),
            Entry("xyz", stars=2),
        ],
        [Entry("first")],
        [Entry("go", ("went", "gone"))],
    )
    assert diff == ["other"]
    assert levels == {
        "tv": "primary",
        "television": "primary",
        "depend": "junior",
        "other": "junior",
        "abc": "senior_required",
        "xyz": "senior_elective",
        "first": "primary",
        "go": "primary",
        "went": "primary",
        "gone": "primary",
    }


def test_compiled_2022_2020_dictionary():
    data = json.loads(
        (
            Path(__file__).parents[1] / "app/data/english/curriculum_levels.json"
        ).read_text(encoding="utf-8")
    )
    assert Counter(data["levels"].values()) == {
        "primary": 680,
        "junior": 1316,
        "senior_required": 364,
        "senior_elective": 942,
    }
    assert "children" in data["aliases"]["child"]
    assert "africa" in data["geographical"]
    assert curriculum_level("CHILDREN") == curriculum_level("child") == "primary"
    assert curriculum_level("went") == curriculum_level("go") == "primary"
    for form in ("january", "monday", "twelfth", "television", "mom"):
        assert form in excluded_lemmas("primary")
    for form in ("laboratory", "kilometer", "kung fu", "agreement"):
        assert curriculum_level(form) == "junior"
        assert form not in excluded_lemmas("primary")
    for form in ("happily", "unhappy", "happiness"):
        assert curriculum_entry(form) == ("primary", "happy")
        assert form in excluded_lemmas("primary")
    assert curriculum_entry("researcher") == ("junior", "research")
    assert curriculum_entry("unhappily") == ("unlisted", None)
    assert curriculum_entry("business") == ("junior", None)
    assert curriculum_entry("classroom")[1] is None
    assert curriculum_entry("homework")[1] is None
    for word, item in data["derivations"].items():
        assert item["root"] in data["levels"]
        assert item["level"] == data["levels"][item["root"]]
        assert item["source"] and item["target"]
        assert affix(item["root"], word, item["relation"]) == item["affix"]


def test_lmf_only_direct_lexical_evidence_and_one_step():
    xml = b"""<LexicalResource><Lexicon>
    <LexicalEntry><Lemma writtenForm="happy"/><Sense id="h">
      <SenseRelation relType="antonym" target="u"/>
      <SenseRelation relType="similar" target="n"/>
    </Sense></LexicalEntry>
    <LexicalEntry><Lemma writtenForm="unhappy"/><Sense id="u"/></LexicalEntry>
    <LexicalEntry><Lemma writtenForm="happiness"/><Sense id="n"/></LexicalEntry>
    <LexicalEntry><Lemma writtenForm="happily"/><Sense id="a">
      <SenseRelation relType="pertainym" target="h"/>
    </Sense></LexicalEntry>
    <LexicalEntry><Lemma writtenForm="unhappily"/><Sense id="x">
      <SenseRelation relType="pertainym" target="u"/>
    </Sense></LexicalEntry>
    </Lexicon></LexicalResource>"""
    result = derive({"happy": "primary"}, lexical_links(BytesIO(xml)))
    assert set(result) == {"happily", "unhappy"}
    assert result["unhappy"] == dict(
        root="happy",
        level="primary",
        affix="un-",
        relation="antonym",
        source="h",
        target="u",
    )
    assert result["happily"]["relation"] == "pertainym"


@pytest.mark.parametrize(
    ("root", "word", "expected"),
    [
        ("simple", "simply", "-ly"),
        ("run", "runner", "-er"),
        ("write", "writer", "-er"),
        ("happy", "happiness", "-ness"),
        ("possible", "possibility", "-ity"),
        ("decide", "decision", "-sion"),
        ("legal", "illegal", "il-"),
        ("possible", "impossible", "im-"),
        ("use", "reuse", "re-"),
        ("class", "classroom", None),
        ("home", "homework", None),
        ("big", "large", None),
    ],
)
def test_affix_requires_spelling(root, word, expected):
    assert affix(root, word, "derivation") == expected


def test_negative_prefix_exceptions_and_direct_level_priority():
    assert curriculum_entry("simply") == ("junior", "simple")
    assert affix("use", "reuse", "antonym") is None
    assert affix("happy", "unhappy", "pertainym") is None
    assert affix("read", "reader", "antonym") is None
    links = [
        (a, b, "derivation", "a", "b")
        for a, b in (
            ("business", "busy"),
            ("skipper", "skip"),
            ("eat", "eater"),
            ("read", "reader"),
            ("quiet", "silent"),
            ("teach", "teacher"),
        )
    ]
    levels = {
        "busy": "primary",
        "skip": "junior",
        "eat": "junior",
        "eater": "primary",
        "read": "primary",
        "reader": "senior_required",
        "quiet": "junior",
        "teach": "primary",
    }
    result = derive(levels, links)
    assert set(result) == {"reader", "teacher"}
    assert result["reader"]["level"] == "primary"


@pytest.mark.parametrize(
    ("root", "word"),
    [
        ("important", "importance"),
        ("intelligent", "intelligence"),
        ("distant", "distance"),
        ("evident", "evidence"),
        ("economy", "economic"),
        ("technology", "technological"),
        ("psychology", "psychologist"),
        ("science", "scientist"),
        ("science", "scientific"),
        ("strength", "strengthen"),
        ("sustainable", "sustainability"),
        ("possible", "possibility"),
        ("educate", "education"),
        ("identify", "identification"),
        ("organize", "organization"),
        ("curious", "curiosity"),
        ("basic", "basically"),
        ("natural", "naturally"),
        ("history", "historical"),
        ("weaken", "weakening"),
    ],
)
def test_directed_alternations(root, word):
    assert affix(root, word, "derivation", family=True)
    assert not affix(root, word, "antonym")
