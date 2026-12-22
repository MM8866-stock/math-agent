"""v3 的历史映射、题族边界与属性线索。"""

import csv
import json

import pytest

from app.services.knowledge_research.assessment_14m import recommend_14m
from app.services.knowledge_research.catalog import DATA, DICTIONARY_V3, load_s5b

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def index():
    return load_s5b(version="v3")[0]


def test_complete_crosswalk(index):
    with (DATA / "family_map_v3.csv").open(encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    assert len(rows) == 288 + 251
    for version in ("v1", "v2"):
        source = load_s5b(version=version)[0]
        by_id = {r["旧ID"]: r for r in rows if r["版本"] == version}
        assert by_id.keys() == source.keys()
        for key, row in by_id.items():
            targets = row["新ID"].split(",")
            assert len(targets) == len(set(targets))
            assert set(targets) <= index.keys()
            if len(targets) > 1:
                assert all(t in row["说明"] for t in targets)
            if version == "v2" and row["动作"] == "改为属性":
                assert key not in index
                for target in targets:
                    f = index[target]
                    clue = next(c for c in f["tag_clues"] if c["source_id"] == key)
                    assert clue["rule"] == source[key]["executable_rule"]
                    assert clue["name"] == source[key]["canonical_name"]
                    assert clue["aliases"] == source[key]["handout_aliases"]
                    assert set(clue["tags"]) <= set(
                        f["method_tags"] + f["framing_tags"]
                    )
    assert len(index) == len({f["family_id"] for f in index.values()})
    old_sources = {
        e["source_id"] for f in source.values() for e in f["handout_evidence"]
    }
    assert old_sources <= {
        e["source_id"] for f in index.values() for e in f["handout_evidence"]
    }


@pytest.mark.parametrize("field", ["method_tags", "framing_tags"])
@pytest.mark.parametrize("value", [None, "单项", [1], [""], [" "], ["重复", "重复"]])
def test_invalid_tags(tmp_path, field, value):
    with DICTIONARY_V3.open() as file:
        row = json.loads(next(file))
    row[field] = value
    path = tmp_path / "bad.jsonl"
    path.write_text(json.dumps(row))
    with pytest.raises(ValueError, match="第 1 行无效"):
        load_s5b(path, version="v3")


def test_duplicate_rejected(tmp_path):
    with DICTIONARY_V3.open() as file:
        line = next(file)
    path = tmp_path / "bad.jsonl"
    path.write_text(line * 2)
    with pytest.raises(ValueError, match="重复"):
        load_s5b(path, version="v3")


def test_truncated_catalog_rejected(tmp_path):
    with DICTIONARY_V3.open() as file:
        line = next(file)
    path = tmp_path / "truncated.jsonl"
    path.write_text(line)
    with pytest.raises(ValueError, match="v3 题族数量异常"):
        load_s5b(path, version="v3")


def test_principles(index):
    for key, span in zip(
        ("FUNC-F08", "FUNC-F12", "DERIV-F07", "FUNC-F05"),
        ("M01–M03", "M04–M06", "M07–M10", "M11–M14"),
        strict=True,
    ):
        assert span in index[key]["seven_dimensions"]["target"]
    assert {"定义法", "复合法", "导数法"} <= set(index["FUNC-F08"]["method_tags"])
    assert {"端点效应", "参变分离", "主参换位", "隐零点"} <= set(
        index["AMGM-F10"]["method_tags"]
    )
    assert {"二倍角", "诱导公式"} <= set(index["TRIG-F03"]["method_tags"])
    assert {"柯西", "权方和"} <= set(index["AMGM-F04"]["method_tags"])
    assert index["NEWDEF-F04"]["topic"] == index["SEQ-F16"]["topic"]
    assert (
        index["DERIV-F12"]["topic"]
        == index["EXPLOG-F11"]["topic"]
        == index["FUNC-F08"]["topic"]
    )
    assert index["FUNC-F19"].get("empirical_s5b") is None


@pytest.mark.parametrize(
    ("stem", "expected", "excluded"),
    [
        ("求函数f(x)=x^3的单调区间。", "FUNC-F08", "DERIV-F07"),
        ("已知f(x)在区间I上严格递增，解不等式f(x+1)>f(2x)。", "FUNC-F12", "FUNC-F08"),
        (
            r"若函数y=\log_2(ax+1)在区间(1,2)上严格递增，求实数a的取值范围。",
            "DERIV-F07",
            "EXPLOG-F07",
        ),
        (
            r"已知分段函数f(x)=\begin{cases}x&x<1\\x+a&x\ge1\end{cases}是R上的增函数，求实数a的取值范围。",
            "FUNC-F05",
            "DERIV-F07",
        ),
        (
            "若关于x的不等式f(x)>a在区间(0,1)上恒成立，求实数a的取值范围。",
            "AMGM-F10",
            "DERIV-F19",
        ),
        ("对任意x存在y使得f(x)>g(y)，求实数a的取值范围。", "DERIV-F19", "AMGM-F10"),
        ("已知f(x+y)=f(x)+f(y)，求f(0)。", "FUNC-F19", "FUNC-F03"),
        ("设等差数列的首项为1，求公差。", "SEQ-F01", "SEQ-F04"),
    ],
)
def test_goals(index, stem, expected, excluded):
    hits = recommend_14m("", stem, [], list(index.values()))
    assert expected in hits
    assert excluded not in hits


def test_monotonicity_belongs_to_the_named_function(index):
    base = r"已知f(x)在R上递增，g(x)=\begin{cases}f(x)&x<0\\f(x-a)&x\ge0\end{cases}。"
    families = list(index.values())
    hits = recommend_14m(
        base, "若存在实数t，满足g(t+1)=g(t)，求实数a的取值范围。", [], families
    )
    assert {"FUNC-F05", "AMGM-F10"}.isdisjoint(hits)
    assert "FUNC-F05" in recommend_14m(
        base, "若g(x)在R上递增，求实数a的取值范围。", [], families
    )


def test_scope_review(index):
    old = load_s5b(version="v2")[0]
    with (DATA / "family_v3_syllabus.csv").open() as file:
        rows = list(csv.DictReader(file))
    assert {r["v2题族"] for r in rows} == {
        i
        for i, f in old.items()
        if any(d["syllabus"] != "in" for d in f["syllabus_details"])
    }
    for r in rows:
        evidence = r["题号与卷名或检索依据"]
        if r["复核标记"] == "in":
            assert 2 <= evidence.count("#") <= 3
        else:
            assert "检索" in evidence
        for target in r["v3承接"].split(","):
            assert {
                "content": r["内容"],
                "syllabus": r["复核标记"],
                "evidence": evidence,
            } in index[target]["syllabus_details"]
    assert {i for i, f in index.items() if f["syllabus"] == "out"} == {
        "SH-F04",
        "SH-F06",
        "CONIC-F12",
    }
    assert {i for i, f in index.items() if f["syllabus"] == "unverified"} == {
        "AMGM-F11"
    }
    assert all(
        index[i]["syllabus"] == "in"
        for i in ("TRIG-F16", "SEQ-F19", "SEQ-F20", "SOLID-F12", "STAT-F06", "PROB-F11")
    )


ADDITIONS = {
    "FUNC-F20": (10428, 5396, 11965),
    "FUNC-F21": (3905, 12994, 4200, 8670, 5228),
    "SOLID-F18": (3460, 10957, 3945),
    "SOLID-F19": (5310, 3841, 2372),
    "SOLID-F20": (4702, 25598),
    "TRIG-F24": (10343, 10326, 17186),
    "FUNC-F22": (3785, 3734, 3445),
    "FUNC-F23": (3785, 3932),
    "STAT-F09": (1031, 1723, 2415),
    "SEQ-F25": (27932, 5164),
    "STAT-F10": (1174, 1215),
    "FUNC-F24": (4093, 13185),
    "FUNC-F25": (60662, 4559, 6139, 7121),
    "FUNC-F26": (4165, 11036),
}


def test_fourteen_new_families(index):
    assert len(index) == 245
    assert index.keys() - load_s5b(version="v2")[0].keys() == ADDITIONS.keys() | {
        "FUNC-F19"
    }
    for key, numbers in ADDITIONS.items():
        f = index[key]
        assert {f"#{n}" for n in numbers} <= set(f["question_numbers"])
        assert f["knowledge_ids"] and f["handout_evidence"]
        assert f["syllabus"] == "in"
        assert all(f["math_contract"].values()) and all(f["seven_dimensions"].values())
        assert "empirical_s5b" not in f
    for key in ("FUNC-F20", "FUNC-F21"):
        assert "other" in str(index[key]["seven_dimensions"])


@pytest.mark.parametrize(
    ("stem", "target", "exclude"),
    [
        (
            "下列函数中，在区间(0,1)上是严格减函数的是（）",
            "FUNC-F20",
            {"FUNC-F08", "DERIV-F07", "FUNC-F21"},
        ),
        (
            "下列函数中，既是奇函数又是增函数的是（）",
            "FUNC-F21",
            {"FUNC-F10", "FUNC-F20", "FUNC-F12"},
        ),
        (
            "函数f(x)=[x]，其中[x]表示不超过x的最大整数，求f(-1.2)。",
            "FUNC-F24",
            {"FUNC-F25"},
        ),
        (r"函数f(x)=\max\{x,-x\}，求其值域。", "FUNC-F25", {"FUNC-F18"}),
        (
            "已知函数f(x)=|x-a|在区间[0,2]上的最大值为M，求M的最小值。",
            "FUNC-F26",
            {"FUNC-F25"},
        ),
        ("求不等式x<2的最大整数解。", None, {"FUNC-F24", "FUNC-F26"}),
        ("已知气温与海水温度正相关，对此描述正确的是（）", "STAT-F10", {"STAT-F07"}),
    ],
)
def test_new_boundaries(index, stem, target, exclude):
    hits = recommend_14m("", stem, [], list(index.values()))
    if target:
        assert target in hits
    assert not exclude.intersection(hits)
