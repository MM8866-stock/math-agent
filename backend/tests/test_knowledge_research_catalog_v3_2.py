"""多归属保留历史编号、课程范围及全部可执行的匹配条件。"""

import csv
import re

import pytest

from app.services.knowledge_research.catalog import DATA, check_cross_links, load_s5b

pytestmark = pytest.mark.unit


def test_identity_and_symmetric_evidenced_links():
    old = load_s5b(version="v3.1")[0]
    new = load_s5b(version="v3.2")[0]
    with (DATA / "family_map_v3_2.csv").open() as file:
        assert [
            (r["版本"], r["旧ID"], r["新ID"], r["动作"]) for r in csv.DictReader(file)
        ] == [("v3.1", key, key, "保留") for key in old]
    assert list(old) == list(new)
    for key, f in new.items():
        assert all(
            ref in new
            for field in ("seven_dimensions", "math_contract", "executable_rule")
            for ref in re.findall(r"[A-Z]+-F[0-9]{2}", str(f[field]))
        )
        for field in (
            "canonical_name",
            "topic",
            "syllabus",
            "knowledge_ids",
            "textbook_section",
        ):
            assert f[field] == old[key][field]
        for field, value in f["executable_rule"].items():
            if field != "counterexample_reason":
                assert value == old[key]["executable_rule"][field]
        for link in f["co_assign"]:
            assert link["annotation_count"] + link["rule_count"] > 0
            assert link["family_id"] != key
            assert (link | {"family_id": key}) in new[link["family_id"]]["co_assign"]
    assert any(x["family_id"] == "FUNC-F04" for x in new["FUNC-F05"]["co_assign"])
    assert not any(x["family_id"] == "CONIC-F24" for x in new["CONIC-F17"]["co_assign"])


def test_invalid_links():
    link = dict(family_id="B", when="同时考查", annotation_count=1, rule_count=0)
    reverse = link | dict(family_id="A")
    for left, right in [
        ([link], []),
        ([link, link], [reverse]),
        ([reverse], []),
        ([link | dict(family_id="Z")], []),
        ([link | dict(annotation_count=0)], [reverse]),
        ([link], [reverse | dict(when="不相符")]),
    ]:
        with pytest.raises(ValueError):
            check_cross_links({"A": dict(co_assign=left), "B": dict(co_assign=right)})
