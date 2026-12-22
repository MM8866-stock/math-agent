"""纯标题核查，不连接数据库。"""

import pytest
from app.services.knowledge_research.paper_audit import (
    audit,
    sample_layer,
    year_candidates,
)

pytestmark = pytest.mark.unit


def paper(title, kind, *, grade="高三", year=2026, source=None):
    return dict(
        paper_title=title,
        source_title=source,
        grade=grade,
        exam_year=year,
        exam_type=kind,
    )


@pytest.mark.parametrize(
    "record,kind,suggestion",
    [
        (paper("高二第二次月考", "二模", grade="高二"), "高一高二误标模考", "阶段检测"),
        (
            paper("春季高考练习数学试题", "高考真题"),
            "高考真题混入练习或模拟",
            "专题练习",
        ),
        (paper("高三一模真题汇编", "一模"), "模考混入练习", "专题练习"),
        (paper("高三期末复习", "期末"), "阶段考试疑似练习", "专题练习"),
        (paper("高三2026届1月调研", "阶段检测", year=2025), "年份错位", "2026"),
        (paper("2026届高三2024年12月调研", "阶段检测"), "年份证据冲突", "待核"),
        (paper("高二期中", "期中", grade=None), "年级缺失", "高二"),
        (paper("高二期中", "期中", grade="高一"), "年级冲突", "高二"),
        (paper("高三模拟", "模拟预测"), "模拟预测待分流", "待核"),
    ],
)
def test_flagged(record, kind, suggestion):
    issues = audit(record)
    assert (kind, suggestion) in {(i.kind, i.suggestion) for i in issues}
    assert sample_layer(record, issues) == "待核"


def test_multiple_issues_and_conflicting_sources():
    missing = audit(paper("练习", None, grade=None, year=None))
    assert {i.field for i in missing} == {"grade", "exam_type", "exam_year"}
    conflict = paper("高一期中", "期中", grade="高一", source="高一期末")
    assert any(
        i.field == "exam_type" and i.suggestion == "待核" for i in audit(conflict)
    )
    assert year_candidates("2026届高三上学期一模", "高三")[0] == {2025, 2026}
    assert year_candidates("2026届高二下学期", "高二")[0] == {2025}
    assert year_candidates("2026届高一上学期9月", "高一")[0] == {2023}


@pytest.mark.parametrize(
    "title,kind,layer",
    [
        ("2026年上海春季高考", "高考真题", "高考"),
        ("高三第二次模拟考试", "二模", "模考"),
        ("高三期终考试", "期末", "阶段性考试"),
        ("高三一轮复习", "一轮复习", "练习类"),
        ("高三学业水平考试", "学业水平考试", "待核"),
        ("期末", "期末", "待核"),
    ],
)
def test_layers(title, kind, layer):
    record = paper(title, kind)
    assert sample_layer(record, audit(record)) == layer
