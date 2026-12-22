"""题族 v2 映射、课程边界与冻结版本兼容性。"""

import csv
import json

import pytest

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
        "SH-F04", "SH-F06", "CONIC-F12"
    }
    assert all(index[k]["syllabus"] == "unverified" for k in (
        "SEQ-F19", "SEQ-F20", "TRIG-F16", "STAT-F06"
    ))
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
    with pytest.raises(ValueError, match="题族重复" if problem == "重复" else "第 1 行无效"):
        load_s5b(path, version="v2")
