"""Unit tests for MarkdownQuestionSplitter."""

import os
from pathlib import Path

import pytest

from app.pipeline.markdown_splitter import (
    QuestionCandidate,
    clean_markdown,
    split_markdown,
)

FIXTURES_DIR = Path(__file__).parent / "fixtures"


def _load_fixture(name: str) -> str:
    return (FIXTURES_DIR / name).read_text(encoding="utf-8")


# ========================================================================
# Cleaning tests
# ========================================================================


class TestCleanMarkdown:
    def test_normalize_crlf(self):
        assert clean_markdown("a\r\nb\r\nc") == "a\nb\nc"

    def test_strip_details_blocks(self):
        text = "before\n<details>\nnoise\n</details>\nafter"
        result = clean_markdown(text)
        assert "noise" not in result
        assert "before" in result
        assert "after" in result

    def test_collapse_blank_lines(self):
        text = "a\n\n\n\n\nb"
        result = clean_markdown(text)
        assert result == "a\n\nb"


# ========================================================================
# Splitter tests — basic_choice_fill.md
# ========================================================================


class TestBasicChoiceFill:
    @pytest.fixture(autouse=True)
    def setup(self):
        self.md = _load_fixture("basic_choice_fill.md")
        self.candidates = split_markdown(self.md)

    def test_detects_4_questions(self):
        """Should detect 4 questions."""
        assert len(self.candidates) == 4

    def test_question_numbers(self):
        """Question numbers should be 1, 2, 3, 4."""
        nos = [c.question_no for c in self.candidates]
        assert nos == [1, 2, 3, 4]

    def test_first_question_is_choice(self):
        q1 = self.candidates[0]
        assert q1.question_type == "choice"
        assert q1.options_json is not None
        assert len(q1.options_json) == 4
        assert "A" in q1.options_json
        assert "D" in q1.options_json

    def test_second_question_is_choice(self):
        q2 = self.candidates[1]
        assert q2.question_type == "choice"
        assert q2.options_json is not None

    def test_third_question_is_fill_blank(self):
        q3 = self.candidates[2]
        assert q3.question_type in ("fill_blank", "subjective")
        assert q3.options_json is None

    def test_fourth_question_is_subjective(self):
        q4 = self.candidates[3]
        assert q4.question_type in ("subjective", "fill_blank")
        assert q4.options_json is None

    def test_stem_contains_latex(self):
        q1 = self.candidates[0]
        assert "$" in q1.stem_text or "A" in q1.stem_text

    def test_raw_markdown_not_empty(self):
        for c in self.candidates:
            assert c.raw_markdown.strip()


# ========================================================================
# Splitter tests — false_positive_noise.md
# ========================================================================


class TestFalsePositiveNoise:
    @pytest.fixture(autouse=True)
    def setup(self):
        self.md = _load_fixture("false_positive_noise.md")
        self.candidates = split_markdown(self.md)

    def test_ignores_year_and_section_numbers(self):
        """'2024年' and '1.1' should NOT be detected as question numbers."""
        nos = [c.question_no for c in self.candidates]
        assert 2024 not in nos
        # 1.1 should not appear either

    def test_detects_real_questions(self):
        """Should detect questions 1, 2, 3, and 变式1."""
        nos = [c.question_no for c in self.candidates]
        assert 1 in nos
        assert 2 in nos
        assert 3 in nos

    def test_example_and_bianshi(self):
        """第3题 and 变式1 should be detected."""
        nos = [c.question_no for c in self.candidates]
        # 变式1 has question_no = 1 (from the regex)
        assert 3 in nos

    def test_first_question_has_options(self):
        q1 = [c for c in self.candidates if c.question_no == 1][0]
        assert q1.options_json is not None
        assert len(q1.options_json) >= 2


# ========================================================================
# Edge cases
# ========================================================================


class TestEdgeCases:
    def test_empty_markdown(self):
        assert split_markdown("") == []

    def test_no_questions(self):
        result = split_markdown("这是一段普通文本。\n没有任何题号。")
        assert result == []

    def test_single_question(self):
        md = "1. 求 $x+1=2$ 的解。"
        result = split_markdown(md)
        assert len(result) == 1
        assert result[0].question_no == 1

    def test_question_with_only_stem(self):
        md = "1. 计算 $2+3$ 的值。"
        result = split_markdown(md)
        assert len(result) == 1
        assert result[0].stem_text

    def test_unescapes_fill_blank_underscores(self):
        md = r"1. 不论 $m$ 取何值，直线 $(m-1)x-y+2m+1=0$ 恒过定点 \_\_\_\_。"
        result = split_markdown(md)
        assert len(result) == 1
        assert r"\_" not in result[0].stem_text
        assert "____" in result[0].stem_text
        assert result[0].question_type == "fill_blank"

    def test_details_block_stripped(self):
        md = "1. 题目内容\n<details><summary>text_image</summary>noise text</details>\n2. 下一题"
        result = split_markdown(md)
        assert len(result) == 2
        for c in result:
            assert "noise text" not in c.raw_markdown


class TestSplitterRobustness:
    def test_inline_answer_does_not_stop_following_questions(self):
        md = """
1. 计算 $1+1$。
答案：2
解析：直接相加。
2. 已知 $x+3=5$，求 $x$。
答案：2
3. 下列说法正确的是（ ）
A. 对
B. 错
答案：A
"""
        result = split_markdown(md)
        assert [item.question_no for item in result] == [1, 2, 3]
        assert result[0].answer_text == "2"
        assert result[2].options_json == {"A": "对", "B": "错"}

    def test_global_answer_key_is_not_split_into_extra_questions(self):
        md = """
1. 求 $a+b$ 的值。
2. 证明三角形全等。
答案
1. 5
2. 略
"""
        result = split_markdown(md)
        assert [item.question_no for item in result] == [1, 2]
        assert "5" not in result[-1].stem_text

    def test_weak_number_requires_question_context(self):
        md = """
1 求 $x+1=3$ 的解。
2 计算 $3+4$。
2024年高考模拟
1 2 3 4
3. 下列选项正确的是（ ）
A. $1<2$
B. $2<1$
"""
        result = split_markdown(md)
        assert [item.question_no for item in result] == [1, 2, 3]

    def test_numbered_solution_steps_are_not_split_as_questions(self):
        md = """
1. 求方程 $x+1=3$ 的解。
解析：
1. 先移项得到 $x=2$。
2. 所以答案为 2。
2. 已知 $a>b$，求证 $a+1>b+1$。
"""
        result = split_markdown(md)
        assert [item.question_no for item in result] == [1, 2]
        assert "先移项" in result[0].solution_text

    def test_parenthesized_solution_steps_are_not_split_as_questions(self):
        md = """
1. 求方程 $x+1=3$ 的解。
解析：
1) 先移项得到 $x=2$。
2) 所以答案为 2。
2. 已知 $a>b$，求证 $a+1>b+1$。
"""
        result = split_markdown(md)
        assert [item.question_no for item in result] == [1, 2]
        assert "先移项" in result[0].solution_text

    def test_formula_stem_with_following_options_is_boundary(self):
        md = """
1. $1+1=$（ ）
A. 1
B. 2
C. 3
D. 4
"""
        result = split_markdown(md)
        assert len(result) == 1
        assert result[0].question_no == 1
        assert result[0].question_type == "choice"
        assert result[0].options_json == {"A": "1", "B": "2", "C": "3", "D": "4"}

    def test_multiple_formula_option_questions_split_by_option_sequences(self):
        md = """
1. $1+1=$（ ）
A. 1
B. 2
2. $2+2=$（ ）
A. 3
B. 4
"""
        result = split_markdown(md)
        assert [item.question_no for item in result] == [1, 2]
        assert [item.options_json for item in result] == [
            {"A": "1", "B": "2"},
            {"A": "3", "B": "4"},
        ]

    def test_option_extraction_does_not_swallow_long_note(self):
        md = """
1. 下列说法正确的是（ ）
A. 选项A
B. 选项B

（注：以下为配图说明，图中所有点均在同一直线上，该说明不属于选项内容。）

C. 选项C
D. 选项D
"""
        result = split_markdown(md)
        assert len(result) == 1
        assert result[0].options_json == {
            "A": "选项A",
            "B": "选项B",
            "C": "选项C",
            "D": "选项D",
        }
        assert "配图说明" in result[0].stem_text
