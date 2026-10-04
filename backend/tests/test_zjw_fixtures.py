"""Fixture inventory tests for the ZJW import integration."""

from __future__ import annotations

import json
import re
from pathlib import Path


FIXTURE_DIR = Path(__file__).parent / "fixtures" / "zjw"


def _read(name: str) -> str:
    return (FIXTURE_DIR / name).read_text(encoding="utf-8")


def _question_count(html: str) -> int:
    return len(re.findall(r'class="zjw-question"', html))


def test_pure_paper_fixtures_cover_at_least_50_questions():
    """校验纯试卷样本不少于 3 份且总题数不少于 50。"""
    papers = sorted(FIXTURE_DIR.glob("paper_pure_*.html"))

    assert len(papers) >= 3
    counts = [_question_count(path.read_text(encoding="utf-8")) for path in papers]

    assert sum(counts) >= 50
    assert any(18 <= count <= 22 for count in counts)


def test_pure_paper_fixtures_cover_required_structures():
    """校验纯试卷样本覆盖必需的结构标记。"""
    combined = "\n".join(path.read_text(encoding="utf-8") for path in FIXTURE_DIR.glob("paper_pure_*.html"))

    assert 'data-document-type="pure_paper"' in combined
    assert 'data-section="选择题"' in combined
    assert 'data-section="填空题"' in combined
    assert 'data-section="解答题"' in combined
    assert "zjw-detail-table" in combined
    assert "data-difficulty" in combined
    assert "data-knowledge" in combined
    assert "<img " in combined
    assert "答案/解析缺失但题干可用" in combined
    assert "zjw-answer-section" in combined
    assert "zjw-solution-section" in combined


def test_handout_fixture_is_distinct_from_pure_paper_route():
    """校验讲义样本与纯试卷走不同文档类型。"""
    handout = _read("handout_mixed_001.html")

    assert 'data-document-type="handout"' in handout
    assert "knowledge-block" in handout
    assert "example-block" in handout
    assert "variant-block" in handout
    assert _question_count(handout) >= 3


def test_fake_collector_report_has_blocked_and_discovered_cases():
    """校验假采集器报告同时包含受阻与发现用例。"""
    report = json.loads((FIXTURE_DIR / "collector" / "export-report.json").read_text(encoding="utf-8"))

    statuses = {item["status"] for item in report["inputs"]}
    blocked_reasons = {item.get("blocked_reason") for item in report["inputs"]}

    assert report["source"] == "fake_collector"
    assert report["network_access"] is False
    assert "discovered" in statuses
    assert "blocked" in statuses
    assert {"login_required", "captcha_required"} <= blocked_reasons


def test_mock_mineru_output_is_whole_paper_not_per_question():
    """校验 mock MinerU 输出是整卷而非逐题。"""
    full_md = (FIXTURE_DIR / "mock_mineru" / "full.md").read_text(encoding="utf-8")
    content_list = json.loads((FIXTURE_DIR / "mock_mineru" / "content_list_v2.json").read_text(encoding="utf-8"))

    assert "# 2026 高一数学函数单元卷 A" in full_md
    assert "## 一、选择题" in full_md
    assert "## 答案" in full_md
    assert isinstance(content_list, list)
    assert {item["page_idx"] for item in content_list} == {0, 1, 2}
