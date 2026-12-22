"""四方合成时，预填值与是否达到共识分别判断。"""

import pytest

from app.services.knowledge_research.gold.consensus import consensus

pytestmark = pytest.mark.unit


def vote(first, grade="中等", issue=""):
    return dict(
        id="q/1",
        families=[first, "C"],
        first=first,
        grade=grade,
        issue=issue,
        issueNote="依据" if issue else "",
        types=["M11", "M13"],
        need=False,
        uncertain=False,
        newNote="",
        other="",
    )


def test_three_votes_and_secondary_families():
    records = [vote("B", issue="转录错误") for _ in range(3)] + [vote("A", "极难")]
    records[0]["types"].reverse()
    records[1]["families"].append("A")
    records[2]["families"].append("D")
    result, pending = consensus(records)
    assert not pending and not result["uncertain"]
    assert result["first"] == ""
    assert set(result["families"]) == {"A", "B", "C"}
    assert result["issue"] == "转录错误" and result["issueNote"] == "依据"
    assert result["types"] == ["M11", "M13"]


def test_ties_are_flagged_even_with_lower_median():
    records = [vote("A", "简单", "其他问题") for _ in range(2)] + [vote("B"), vote("B")]
    for record in records[:2]:
        record["types"] = ["M11"]
    result, pending = consensus(records)
    assert pending == ["难度", "题目问题"]
    assert result["families"] == ["A", "B", "C"]
    assert result["types"] == ["M11", "M13"]
    assert result["uncertain"] and result["grade"] == "简单"
    assert result["issue"] == result["issueNote"] == ""
    assert consensus(records[::-1])[0] == result


def test_four_distinct_grades_and_one_objection():
    records = [vote("A", g) for g in ("中等", "极难", "简单", "较难")]
    records[0].update(issue="其他问题", issueNote="待查")
    result, pending = consensus(records)
    assert result["grade"] == "中等" and pending == ["难度"]
    assert not result["issue"] and not result["issueNote"]
    with pytest.raises(ValueError):
        consensus(records[:3])


def test_votes_per_label_no_cap_no_order_and_one_vote_excluded():
    records = [vote("A") for _ in range(4)]
    for r in records:
        del r["first"]
    records[0].update(families=["A", "B", "C", "D", "E"], types=["M01", "M02"])
    records[1].update(families=["D", "B", "A"], types=["M01", "M03"])
    records[2].update(families=["C", "E"], types=["M02", "M03"])
    records[3].update(families=["Z"], types=["M04"])
    result, pending = consensus(records)
    assert not pending
    assert result["families"] == list("ABCDE")
    assert result["types"] == ["M01", "M02", "M03"]
    assert result["first"] == ""


def test_exclusive_tie_requires_resolution_and_no_family_is_invented(tmp_path):
    import json

    from app.services.knowledge_research.gold.score import disposition, labels

    records = [vote(x) for x in "ABCD"]
    for i, r in enumerate(records):
        r.update(families=[r["first"]], types=["none"] if i < 2 else ["M03"])
    result, pending = consensus(records)
    assert pending == ["题族无共识", "细分冲突"]
    assert not result["families"] and result["types"] == ["M03", "none"]
    assert result["uncertain"] and not result["need"]
    result["families"] = ["A"]
    path = tmp_path / "page.json"
    path.write_text(json.dumps([result]))
    assert disposition(labels(path, {"q/1"}, {"A"})["q/1"]) == "不确定"
    path.write_text(json.dumps([result | {"uncertain": False}]))
    with pytest.raises(ValueError):
        labels(path, {"q/1"}, {"A"})
