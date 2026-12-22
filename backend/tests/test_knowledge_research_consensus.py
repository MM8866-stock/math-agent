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
    assert result["first"] == result["families"][0] == "B"
    assert set(result["families"]) == {"A", "B", "C"}
    assert result["issue"] == "转录错误" and result["issueNote"] == "依据"
    assert result["types"] == ["M11", "M13"]


def test_ties_are_flagged_even_with_lower_median():
    records = [vote("A", "简单", "其他问题") for _ in range(2)] + [vote("B"), vote("B")]
    for record in records[:2]:
        record["types"] = ["M11"]
    result, pending = consensus(records)
    assert pending == ["首选题族", "细分题型", "难度", "题目问题"]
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
