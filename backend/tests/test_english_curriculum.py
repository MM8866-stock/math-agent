"""课标来源解析、等级覆盖及编译产物。"""

from collections import Counter
import json
from pathlib import Path

import pytest

from app.services.questions.english_curriculum import curriculum_level, excluded_lemmas
from scripts.build_english_curriculum import (
    Entry,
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
    for form in ("happily", "unhappy"):
        assert curriculum_level(form) == "unlisted"
        assert form not in excluded_lemmas("junior")
