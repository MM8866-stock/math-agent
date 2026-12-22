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
