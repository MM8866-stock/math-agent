"""v3.1 保持编号兼容，识别按本问目标区分。"""

import csv
import json

import pytest

from app.services.knowledge_research.assessment_14m import recommend_14m
from app.services.knowledge_research.catalog import (
    DATA,
    DICTIONARY_V3,
    DICTIONARY_V3_1,
    load_s5b,
)

pytestmark = pytest.mark.unit


@pytest.fixture(scope="module")
def families():
    return load_s5b(version="v3.1")[1]


def test_identity_map_and_only_four_changes(families):
    assert len(load_s5b()[0]) == 288
    codes = [f["family_id"] for f in families]
    assert len(codes) == 245
    with (DATA / "family_map_v3_1.csv").open() as file:
        rows = list(csv.DictReader(file))
    assert [(r["版本"], r["旧ID"], r["新ID"]) for r in rows] == [
        ("v3", code, code) for code in codes
    ]
    assert [r["旧ID"] for r in rows if r["动作"] != "保留"] == ["TRIG-F15"]
    with DICTIONARY_V3.open() as old, DICTIONARY_V3_1.open() as new:
        changed = {
            json.loads(b)["family_id"] for a, b in zip(old, new, strict=True) if a != b
        }
    assert changed == {"TRIG-F15", "DERIV-F07", "FUNC-F08", "FUNC-F12"}
    trig = next(f for f in families if f["family_id"] == "TRIG-F15")
    assert (
        trig["canonical_name"]
        == "三角函数由单调性、零点、极值反求参数（ω、φ、区间长度）"
    )


@pytest.mark.parametrize(
    ("shared", "part", "first", "excluded"),
    [
        (
            "偶函数 f(x) 的图像如图。",
            "求不等式 f(x+1)f'(x)≥0 的解集。",
            "FUNC-F08",
            "FUNC-F12",
        ),
        ("", r"函数图象如图，解不等式 x\cdot f'(x)<0。", "FUNC-F08", "FUNC-F12"),
        ("", "已知 f 在 R 上严格递增，解不等式 f(x)>f(2x)。", "FUNC-F12", "FUNC-F08"),
        (
            r"设 f(x)=\sin(\omega x)。",
            r"在 [0,1] 上递增，求 \omega 的范围。",
            "TRIG-F15",
            "DERIV-F07",
        ),
        (
            "",
            "已知 y=cos(x+φ) 在 [0,1] 上单调，求 φ 的取值范围。",
            "TRIG-F15",
            "DERIV-F07",
        ),
        (
            "",
            r"若 \sin x 在 (0,m) 内恰有两个零点，求实数 m 的范围。",
            "TRIG-F15",
            "DERIV-F07",
        ),
        (
            "",
            r"若 \sin x 在 (0,m) 内有唯一的极大值点，求 m 的范围。",
            "TRIG-F15",
            "DERIV-F07",
        ),
        (
            "",
            r"若 f(x)=mx+\sin x 在 R 上严格递增，求实数 m 的取值范围。",
            "DERIV-F07",
            "TRIG-F15",
        ),
    ],
)
def test_boundaries(families, shared, part, first, excluded):
    hits = recommend_14m(shared, part, [], families)
    assert hits[0] == first
    assert excluded not in hits
