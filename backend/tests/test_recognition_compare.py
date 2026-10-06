"""严格比较纯函数回归；不需要数据库或外部模型。"""
from copy import deepcopy

import pytest

from app.services.imports.recognition_compare import (
    ComparisonInvalid, compare_exact, validate_comparison, validate_recheck,
)


def question(stem="x² + 1 = 2"):
    return {"stem_markdown": stem, "options": [], "answer": "", "solution": ""}


def test_agreement_only_normalizes_line_endings():
    assert compare_exact(question("x\r\ny"), question("x\ny"))["status"] == "agreed"


@pytest.mark.parametrize("stem", ["x2 + 1 = 2", "x² + 1 = 3", "x_2 + 1 = 2", "x²+1=2", "x² − 1 = 2"])
def test_math_and_whitespace_are_preserved(stem):
    result = compare_exact(question(), question(stem))
    assert result["status"] == "conflicted"
    assert result == compare_exact(question(), question(stem))


@pytest.mark.parametrize("value", [None, {}, question(""), {**question(), "options": ["A"]}])
def test_invalid_is_not_agreement(value):
    assert compare_exact(question(), value)["status"] == "incomplete"


def model_result(a, b):
    result = deepcopy(compare_exact(a, b))
    return {"conflicts": [{k: v for k, v in item.items() if k != "id"} for item in result["conflicts"]]}


def test_validate_references_and_coverage():
    a, b = question(), question("x³ + 1 = 2")
    raw = model_result(a, b)
    assert validate_comparison(raw, a, b)["status"] == "conflicted"
    with pytest.raises(ComparisonInvalid):
        validate_comparison({"conflicts": []}, a, b)
    raw["conflicts"][0]["a"]["text"] = "invented"
    with pytest.raises(ComparisonInvalid):
        validate_comparison(raw, a, b)


def test_compare_cannot_rewrite_or_choose_winner():
    with pytest.raises(ComparisonInvalid):
        validate_comparison({"conflicts": [], "winner": "a"}, question(), question())


def test_recheck_explains_every_conflict_and_student_stays_blank():
    comparison = compare_exact(question(), question("x³"))
    key = comparison["conflicts"][0]["id"]
    raw = {"suggestion": {**question(), "answer": "invented", "solution": "invented"},
           "explanations": {key: "原图不清晰"}, "unresolved": [key]}
    result = validate_recheck(raw, comparison, student=True)
    assert result["status"] == "uncertain"
    assert result["suggestion"]["answer"] == result["suggestion"]["solution"] == ""
    raw["explanations"] = {}
    with pytest.raises(ComparisonInvalid):
        validate_recheck(raw, comparison, student=False)
