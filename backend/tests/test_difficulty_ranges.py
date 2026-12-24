"""上海卷题位边界、专题交集及整题和小问的区别。"""

import json

import pytest
from pydantic import ValidationError

from app.services.metadata.difficulty_ranges import (
    DIFFICULTY_RANGES_PATH,
    DifficultyRanges,
    difficulty_range,
    explain_range,
)


@pytest.mark.parametrize(
    "part,grade,conflict", [(1, "简单", True), (2, "中等", True), (3, "极难", False)]
)
def test_conic_parts(part, grade, conflict):
    result = explain_range("圆锥曲线", 20, part, 3, "subjective")
    assert result.allowed == {grade}
    assert result.conflict is conflict


@pytest.mark.parametrize(
    "topic,no,index,count,kind,expected",
    [
        ("圆锥曲线", 20, None, 3, "subjective", {"较难"}),
        ("圆锥曲线", None, None, 3, "subjective", None),
        ("导数", 21, 1, 3, "subjective", {"简单", "中等"}),
        ("导数", 20, 2, 3, "subjective", {"较难"}),
        ("导数", 20, 3, 3, "subjective", {"较难", "极难"}),
        ("立体几何", None, 1, 2, "proof", {"简单", "中等"}),
        ("立体几何", 17, 1, 2, "subjective", {"中等"}),
        ("概率统计", 19, 2, 2, "subjective", {"中等", "较难"}),
        ("数列", 21, 3, 3, "subjective", {"较难"}),
        ("数列新定义", 21, 3, 3, "subjective", {"较难", "极难"}),
        ("集合", 6, None, None, "fill_blank", {"简单"}),
        ("向量基础", 7, None, None, "fill_blank", {"中等"}),
        ("函数性质综合", 10, None, None, "fill_blank", {"中等"}),
        ("函数性质综合", 11, None, None, "fill_blank", {"较难", "极难"}),
        ("三角函数与解三角形", 12, None, None, "fill_blank", {"较难"}),
        ("复数", 13, None, None, "choice", {"简单", "中等"}),
        (None, 14, None, None, "choice", {"简单", "中等"}),
        ("新定义", 15, None, None, "choice", {"中等"}),
        ("新定义", 16, None, None, "choice", {"较难", "极难"}),
        (None, 18, None, None, "choice", None),
        ("未覆盖", 22, None, None, "subjective", None),
        (None, None, None, None, None, None),
    ],
)
def test_ranges(topic, no, index, count, kind, expected):
    assert difficulty_range(topic, no, index, count, kind) == expected


def test_disjoint_topic_wins():
    result = explain_range("复数", 11, None, None, "fill_blank")
    assert result.allowed == {"简单", "中等"}
    assert result.conflict


@pytest.mark.parametrize("index,count", [(0, 2), (3, 2), (None, 0)])
def test_invalid_part(index, count):
    with pytest.raises(ValueError):
        difficulty_range("导数", 20, index, count, "subjective")


@pytest.mark.parametrize("error", ["bounds", "overlap", "version"])
def test_invalid_table(error):
    data = json.loads(DIFFICULTY_RANGES_PATH.read_bytes())
    if error == "bounds":
        data["topics"]["集合"]["grades"] = ["中等", "简单"]
    elif error == "overlap":
        data["positions"][0]["end"] = 7
    else:
        data["version"] = "unknown"
    with pytest.raises(ValidationError):
        DifficultyRanges.model_validate_json(json.dumps(data))
