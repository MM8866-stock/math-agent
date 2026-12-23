"""v3.3 增量、实证、兼标及题干检索边界。"""

import csv

import pytest

from app.services.knowledge_research.assessment_14m import recommend_14m
from app.services.knowledge_research.catalog import DATA, load_s5b

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def catalog():
    return load_s5b(version="v3.3")[0]


def test_version_map_and_changes(catalog):
    previous = load_s5b(version="v3.2")[0]
    assert len(load_s5b()[0]) == 288
    assert len(previous) == 245
    assert set(catalog) == set(previous) | {"INEQ-F15"}
    with (DATA / "family_map_v3_3.csv").open(encoding="utf-8-sig") as source:
        rows = list(csv.DictReader(source))
    assert len(rows) == len(catalog)
    assert {r["版本"] for r in rows} == {"v3.2"}
    assert {r["旧ID"]: r["新ID"] for r in rows} == {k: k for k in previous} | {
        "": "INEQ-F15"
    }
    with (DATA / "family_v3_3_changes.csv").open(encoding="utf-8-sig") as source:
        changes = list(csv.DictReader(source))
    changed = {r["题族"] for r in changes}
    assert changed == {"INEQ-F15", "S5B-F03", "SOLID-F17", "SET-F08", "CNT-F11"}
    for key, old in previous.items():
        new = catalog[key]
        diff = {
            field
            for field in old.keys() | new.keys()
            if field != "_compiled" and old.get(field) != new.get(field)
        }
        documented = {
            f for r in changes if r["题族"] == key for f in r["字段"].split("、")
        }
        assert diff == documented, key
    assert "反例构造" in catalog["SET-F08"]["method_tags"]
    assert "反例构造" not in previous["SET-F08"]["method_tags"]
    assert "上下界" in catalog["S5B-F03"]["seven_dimensions"]["target"]
    assert "区域面积" in catalog["SOLID-F17"]["seven_dimensions"]["target"]
    assert "真值" in catalog["SET-F08"]["seven_dimensions"]["target"]


def test_identity_family_contract(catalog):
    f = catalog["INEQ-F15"]
    assert f["canonical_name"] == "多项式恒等式与待定系数、赋值法求参"
    assert f["topic"] == "不等式" and f["syllabus"] == "in"
    assert f["knowledge_ids"] == ["required-1:2.1"]
    assert "2.1" in f["textbook_section"]
    assert len(set(f["question_numbers"])) >= 3
    assert len(f["seven_dimensions"]) == 7 and all(f["seven_dimensions"].values())
    assert all(f["math_contract"].values())
    assert {"待定系数法", "赋值法"} <= set(f["method_tags"])
    link = next(x for x in f["co_assign"] if x["family_id"] == "CNT-F11")
    assert link["rule_count"] > 0 and link["annotation_count"] == 0
    assert link | {"family_id": "INEQ-F15"} in catalog["CNT-F11"]["co_assign"]


@pytest.mark.parametrize(
    ("code", "shared", "part", "hit"),
    [
        (
            "INEQ-F15",
            r"若 $2x^2-3x-1=a(x+1)^2+b(x+1)+c$ 恒成立，",
            "求 a+b+c 的值",
            True,
        ),
        ("INEQ-F15", "", "对任意 t，at^2+b=3t^2+2 恒成立，求 a+b", True),
        ("INEQ-F15", "", "若不等式 x^2+ax+1≥0 恒成立，求 a 的范围", False),
        ("INEQ-F15", "", "已知多项式 x^2+ax+1=0 有两个不同实根，求 a 的范围", False),
        ("INEQ-F15", "", "求二项式 (1+x)^8 展开式中 x^2 的系数", False),
        ("INEQ-F15", "", "已知 f(x+1)=ax+b 对任意 x 恒成立，求 f(0)", False),
        (
            "S5B-F03",
            "500名选手成绩的平均数为82，方差为0.82，",
            "下列不可能的成绩是",
            True,
        ),
        ("S5B-F03", "", "样本的均值为5，方差为2，求其中单个数据的取值范围", True),
        ("S5B-F03", "", "求这组样本数据的平均数、方差、最大值", False),
        ("S5B-F03", "", "随机变量的均值和方差已知，求分布列中参数的最大值", False),
        (
            "SOLID-F17",
            "在正四面体ABCD中，点P在平面BCD上，",
            r"若 $|AP|\leq 2\sqrt{7}$，求点P所在区域的面积",
            True,
        ),
        ("SOLID-F17", "", "空间中动点P到定点A的距离等于3，求动点的轨迹", True),
        ("SOLID-F17", "", "平面直角坐标系中，动点P到定点A的距离为2，求轨迹", False),
        ("SET-F08", "", "命题“存在实数 x，y，z，使 x<y 或 y<z”的否定是", True),
        ("SET-F08", "", r"已知 p 真、q 假，判断 $p\land q$ 的真值", True),
        ("SET-F08", "", "写出命题‘空间中直线 a 与 b 相交或平行’的否定", True),
        ("SET-F08", "", "若 a>0 且 b>0，求 a+b 的最小值", False),
    ],
)
def test_stem_only_boundaries(catalog, code, shared, part, hit):
    assert (code in recommend_14m(shared, part, [], list(catalog.values()))) is hit
