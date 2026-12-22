"""题族 v2 映射、课程边界与冻结版本兼容性。"""

import csv
import json

import pytest

from app.services.knowledge_research.assessment_14m import recommend_14m
from app.services.knowledge_research.catalog import DATA, DICTIONARY_V2, load_s5b

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def catalog_v2():
    return load_s5b(version="v2")


def test_complete_mapping_and_retired_ids(catalog_v2):
    old, _, _ = load_s5b()
    new, families, reusable = catalog_v2
    with (DATA / "family_map_v2.csv").open(encoding="utf-8", newline="") as source:
        rows = list(csv.DictReader(source))
    assert len(rows) == len(old) == 288
    assert {r["旧ID"] for r in rows} == set(old)
    assert len(families) == len({f["family_id"] for f in families}) == 251
    retired = {
        f"{prefix}-F{n:02}"
        for prefix, numbers in (
            ("AMGM", range(12, 21)),
            ("VEC", (20, 21, 22)),
            ("INEQ", (13, 14)),
            ("DERIV", (15, 21)),
            ("NEWDEF", (1, 2, 3, 5, 6)),
            ("SH", (1, 2, 3, 5, 7, 8)),
            ("S5B", (1, *range(4, 13))),
        )
        for n in numbers
    }
    assert set(new) == set(old) - retired
    for row in rows:
        targets = row["新ID"].split(",")
        assert set(targets) <= new.keys()
        assert (row["旧ID"] in retired) == (row["动作"] in {"合并", "拆分"})
        if len(targets) > 1:
            assert all(t in row["说明"] for t in targets)
    assert reusable == {k for k, v in new.items() if v["status"] == "reusable"}
    for key, family in new.items():
        assert family["empirical_s5b"] == old[key]["empirical_s5b"]
        assert family["s5b_frozen_status"] == old[key]["s5b_frozen_status"]


def test_scope_and_mixed_content(catalog_v2):
    index, families, _ = catalog_v2
    assert {f["syllabus"] for f in families} == {"in", "out", "unverified"}
    assert {k for k, f in index.items() if f["syllabus"] == "out"} == {
        "SH-F04",
        "SH-F06",
        "CONIC-F12",
    }
    assert all(
        index[k]["syllabus"] == "unverified"
        for k in ("SEQ-F19", "SEQ-F20", "TRIG-F16", "STAT-F06")
    )
    assert "#1242" in index["TRIG-F17"]["syllabus_details"][0]["evidence"]
    assert "椭圆动点三角换元" in index["CONIC-F11"]["methods"]
    assert not any("三角换元" in a for a in index["CONIC-F12"]["handout_aliases"])


@pytest.mark.parametrize("problem", ["重复", "缺失", "非法", "无依据"])
def test_v2_rejects_invalid_rows(tmp_path, problem):
    with DICTIONARY_V2.open(encoding="utf-8") as source:
        row = json.loads(next(source))
    if problem == "缺失":
        del row["syllabus"]
    elif problem == "非法":
        row["syllabus"] = "unknown"
    elif problem == "无依据":
        row["syllabus"] = "out"
    path = tmp_path / "bad.jsonl"
    path.write_text((json.dumps(row) + "\n") * 2, encoding="utf-8")
    with pytest.raises(
        ValueError, match="题族重复" if problem == "重复" else "第 1 行无效"
    ):
        load_s5b(path, version="v2")


@pytest.mark.parametrize(
    ("stem", "expected", "excluded"),
    [
        ("已知点B(1,2)，求以B为圆心、半径为3的圆的标准方程。", "LCIR-F05", "PROB-F09"),
        (r"随机变量X\sim B(6,0.4)，求P(X=2)。", "PROB-F09", "S5B-F02"),
        ("每人独立选择，求至少2人选甲的概率。", "PROB-F09", "S5B-F02"),
        ("随机变量X的期望为2，求概率p的范围。", "S5B-F02", "S5B-F03"),
        ("样本1,2,a,5的平均数为3，求a。", "S5B-F03", "S5B-F02"),
        (r"解不等式\sqrt{x+2}>x。", "INEQ-F12", "EXPLOG-F08"),
        (r"解不等式\log_2 x>1。", "EXPLOG-F08", "INEQ-F12"),
        (r"设x\in\mathbb{R}，比较2^x与3^x的大小。", "EXPLOG-F06", "SET-F01"),
        (r"求和\sum_{k=1}^{n}\frac{1}{k(k+1)}。", "SEQ-F13", "SEQ-F19"),
        (r"计算\sum_{i=1}^{+\infty}\frac{1}{3^i}。", "SEQ-F19", "SEQ-F20"),
        (
            "称二阶导数恒正的函数具有性质M，判断函数是否具有性质M。",
            "DERIV-F22",
            "SEQ-F23",
        ),
        ("求直线AB和平面BCD所成的线面角，用反三角函数表示。", "SOLID-F08", "TRIG-F16"),
        (r"已知集合A和B，求A\cap B。", "SET-F03", "SET-F01"),
        (
            r"分段函数f(x)=\begin{cases}x&x>0\\-x&x\le0\end{cases}，求不等式f(x)>1的解集。",
            "FUNC-F04",
            "SH-F06",
        ),
        (
            r"已知x,y满足\begin{cases}x+y\le 3\\x-y\ge 1\end{cases}，求x+y的最大值。",
            "SH-F06",
            "FUNC-F04",
        ),
        (r"在数列中记A=\{x\mid x=a_n\}，讨论值集。", "SEQ-F24", "SET-F01"),
    ],
)
def test_rules_match_normalized_goals(catalog_v2, stem, expected, excluded):
    hits = recommend_14m("", stem, [], catalog_v2[1])
    assert expected in hits
    assert excluded not in hits


def test_evidence_and_math_contracts(catalog_v2):
    old = load_s5b()[0]
    index = catalog_v2[0]
    sources = {
        item["source_id"]
        for family in index.values()
        for item in family["handout_evidence"]
    }
    assert all(not key.startswith("#") for key in sources)
    assert {
        item["source_id"]
        for family in old.values()
        for item in family["handout_evidence"]
        if not item["source_id"].startswith("#")
    } <= sources
    assert set(old["SH-F01"]["handout_aliases"]) <= set(
        index["FUNC-F15"]["handout_aliases"]
    )
    assert "圆的标准方程问题" in index["LCIR-F05"]["handout_aliases"]
    assert "C1-008-5-008" in {
        item["source_id"] for item in index["LCIR-F05"]["handout_evidence"]
    }
    assert "#26527" in index["CONIC-F12"]["question_numbers"]
    assert "单射" in index["FUNC-F15"]["math_contract"]["premise"]
    assert "≤" in index["FUNC-F08"]["seven_dimensions"]["quantifier_logic"]
    assert "严格" in index["FUNC-F12"]["math_contract"]["premise"]
    assert index["COMP-F07"]["knowledge_ids"] == ["required-2:9.3"]
    assert not any("数列" in name for name in index["CONIC-F03"]["handout_aliases"])
    assert all(
        bool(family["knowledge_ids"]) == (family["syllabus"] != "out")
        for family in index.values()
    )
    reviewed = {i for i, f in old.items() if f["s5b_frozen_status"] != "reusable"}
    assert reviewed - index.keys() == {"S5B-F12"}
    assert len(reviewed) == 12
    for key in reviewed & index.keys():
        assert index[key]["status"] == "reusable"
        assert len(set(index[key]["question_numbers"])) >= 2


def test_review_records_and_per_family_deltas(catalog_v2):
    with (DATA / "family_v2_changes.csv").open(encoding="utf-8", newline="") as data:
        changes = list(csv.DictReader(data))
    ids = {row["编号"] for row in changes}
    assert len(ids) == len(changes)
    assert {f"E{i:02}" for i in range(1, 99)} <= ids
    assert {"K-E01", "K-E02", "K-E03"} <= ids
    assert all(all(row.values()) for row in changes)

    with (DATA / "family_v2_candidates.csv").open(encoding="utf-8", newline="") as data:
        deltas = list(csv.DictReader(data))
    assert len(deltas) == 288
    assert {r["旧ID"] for r in deltas} == set(load_s5b()[0])
    for row in deltas:
        previous = int(row["v1候选小问"])
        current = int(row["v2同ID候选小问"])
        assert current - previous == int(row["变化"])
        assert current - previous == int(row["新增入围"]) - int(row["原有不再入围"])
        if row["旧ID"] not in catalog_v2[0]:
            assert current == 0


def test_vector_conditions_route_by_goal(catalog_v2):
    families = catalog_v2[1]
    common = "已知椭圆上有两点A、B，O为原点。"
    product = r"\overrightarrow{OA}\cdot\overrightarrow{OB}"
    for goal, family_id in [
        (f"求{product}的值。", "CONIC-F20"),
        (f"证明{product}为常数。", "CONIC-F24"),
        (f"求{product}的取值范围。", "CONIC-F26"),
    ]:
        hits = recommend_14m(common, goal, [], families)
        assert family_id in hits
