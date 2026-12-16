"""模块职责：后端自动化测试（backend/tests/test_review_text.py）。"""

from __future__ import annotations

import pytest

from app.services.questions.normalization import strip_original_question_no
from app.services.questions.review_text import (
    clean_option_list,
    clean_review_markdown,
    present_review_content,
)


def test_present_review_content_reads_new_wrapped_option_objects_in_order():
    """验证新版包装结构 options 下的选项对象按给定顺序转成展示文本并判定为选择题。"""
    presentation = present_review_content(
        None,
        stem_text="已知题干",
        options_json={
            "options": [
                {"label": "A", "text": "$0$"},
                {"label": "B", "text": r"$\frac{35}{7}$"},
                {"label": "C", "text": "$2$"},
                {"label": "D", "text": "$3$"},
            ]
        },
    )

    assert presentation["options"] == ["$0$", r"$\frac{35}{7}$", "$2$", "$3$"]
    assert presentation["question_type"] == "choice"


def test_present_review_content_reads_option_object_arrays_without_reordering():
    """验证裸选项对象数组按原顺序转成文本，缺少标签的项也不被重排或丢弃。"""
    presentation = present_review_content(
        None,
        stem_text="已知题干",
        options_json=[
            {"label": "B", "text": "第二项"},
            {"text": "缺省标签的第二个位置"},
        ],
    )

    assert presentation["options"] == ["第二项", "缺省标签的第二个位置"]
    assert presentation["question_type"] == "choice"


def test_present_review_content_keeps_legacy_string_options():
    """验证旧版字符串数组选项按原顺序转成展示文本并判定为选择题。"""
    presentation = present_review_content(
        None,
        stem_text="已知题干",
        options_json=["旧格式 A", "旧格式 B"],
    )

    assert presentation["options"] == ["旧格式 A", "旧格式 B"]
    assert presentation["question_type"] == "choice"


@pytest.mark.parametrize(
    "options_json",
    [
        {"options": [{"label": "A", "text": "有效"}, {"label": "B"}]},
        {
            "options": [
                {"label": "A", "text": "有效"},
                {"label": "B", "text": "```txt\n【题目标记】\nMAQBEGIN\n```"},
            ]
        },
    ],
)
def test_present_review_content_rejects_an_option_list_with_missing_or_empty_text(options_json):
    """验证选项缺 text 或只有代码块占位文本时整组选项被丢弃并保留传入的题型。"""
    presentation = present_review_content(None, options_json=options_json, question_type="unknown")

    assert presentation["options"] == []
    assert presentation["question_type"] == "unknown"


# 真实候选题（题号 29）：数学段里的填空线是 Markdown 转义写法 \_\_\_\_。
QUESTION_29_STEM = (
    "已知向量 $\\vec{a}=(1,5,-2)$、$\\vec{b}=(2,4,1)$、$\\vec{c}=(3,3,t)$，"
    "若向量 $\\vec{a}$、$\\vec{b}$、$\\vec{c}$ 共面，则 $t=\\_\\_\\_\\_$ ."
)


def test_present_review_content_keeps_markdown_escaped_underscores_inside_math():
    """验证数学段内 Markdown 转义的连续下划线原样保留，避免公式解析失败。"""
    presentation = present_review_content(None, stem_text=QUESTION_29_STEM)

    # 反转义公式里的 \_ 会让 KaTeX 把连续下划线当非法下标，整段公式退回源码显示。
    assert presentation["stem_text"] == QUESTION_29_STEM


def test_clean_review_markdown_unescapes_underscores_only_outside_math():
    """验证 clean_review_markdown 只反转义数学段之外的下划线，数学段原样保留。"""
    cleaned = clean_review_markdown("已知 $\\vec{a}$ 共面，则 \\_\\_\\_\\_\\_ ，向量 $t=\\_\\_$ ．")

    # 正文的填空线要还原成下划线，同一行里的数学段必须原样保留。
    assert cleaned == "已知 $\\vec{a}$ 共面，则 _____ ，向量 $t=\\_\\_$ ．"


def test_clean_review_markdown_keeps_multiline_display_math_untouched():
    """验证多行块级公式内部的转义下划线不被反转义。"""
    cleaned = clean_review_markdown("$$\nt=\\_\\_\\_\\_\n$$")

    assert cleaned == "$$\nt=\\_\\_\\_\\_\n$$"


@pytest.mark.parametrize(
    ("stem", "number", "expected"),
    [
        ("2. 下列说法正确的是________.(填上所有正确命题的序号)。", "2", "下列说法正确的是________.(填上所有正确命题的序号)。"),
        ("2．已知 $x=2.5$", "2", "已知 $x=2.5$"),
        ("2. 已知", None, "2. 已知"),
        ("2. 已知", "3", "2. 已知"),
        ("2.5 是小数", "2", "2.5 是小数"),
        ("2. 5 是数字", "2", "2. 5 是数字"),
        ("(1) 求值", "1", "(1) 求值"),
        ("$2. x$ 是公式", "2", "$2. x$ 是公式"),
    ],
)
def test_strip_original_question_no_only_on_matching_top_level_number(stem, number, expected):
    """验证仅当题号与题干顶层编号完全一致时才剥离该编号，其余情况保留原文。"""
    assert strip_original_question_no(stem, number) == expected
    assert strip_original_question_no(expected, number) == expected


def test_review_presentation_removes_number_only_from_stem_not_source():
    """验证复核展示只从题干剥离题号，原始 markdown 字段保持原样。"""
    source = "2. 已知 $x=2.5$"
    presentation = present_review_content(source, stem_text=source, question_no="2")
    assert presentation["stem_text"] == "已知 $x=2.5$"
    assert presentation["markdown"] == source
    assert present_review_content(None, stem_text=source, question_no="2")["stem_text"] == "已知 $x=2.5$"


_REVIEW_TABLE = (
    "<table>\n"
    "<tr><td>颗粒物密度</td><td>101.02</td><td>87.02</td><td>57.47</td><td>21.85</td>"
    "<td>11.76</td><td>8.86</td><td>5.03</td><td>4.63</td><td>3.86</td></tr>\n"
    "<tr><td>二氧化硫密度</td><td>119.47</td><td>81.94</td><td>53.20</td><td>9.16</td>"
    "<td>6.60</td><td>4.40</td><td>3.31</td><td>3.35</td><td>3.86</td></tr>\n"
    "</table>"
)


def test_review_preserves_original_two_by_ten_table():
    """校验评审视图完整保留题干中的原始表格。"""
    stem = "17. 数据如下：\n\n" + _REVIEW_TABLE + "\n\n(1)求概率。"
    view = present_review_content(stem, stem_text=stem, question_no="17")
    assert _REVIEW_TABLE in view["stem_text"]
    assert view["stem_text"].startswith("数据如下：")
    assert view["stem_text"].endswith("(1)求概率。")
    assert view["options"] == []
    assert clean_review_markdown(_REVIEW_TABLE) == _REVIEW_TABLE


def test_table_contents_are_not_mistaken_for_options():
    """校验表格内容不会被误判为选项。"""
    table = "<table><tr><td>\nA. 数据A\nB. 数据B\n</td></tr></table>"
    view = present_review_content("数据如下：\n" + table + "\n请比较。")
    assert table in view["stem_text"]
    assert view["options"] == []


def test_table_question_numbers_do_not_cut_option_contents():
    """校验表格内的题号不会切断选项内容。"""
    table = "<table><tr><td>\n1. 数据一\n2. 数据二\n</td></tr></table>"
    view = present_review_content("选择：\nA. " + table + "\nB. 无表格")
    assert view["options"] == [table, "无表格"]


def test_option_table_keeps_formula_and_merged_cells():
    """校验选项表格保留公式与合并单元格。"""
    table = '<table><tr><th colspan="2">值</th></tr><tr><td>$x^2$</td><td></td></tr></table>'
    assert clean_option_list([{"label": "A", "text": table}]) == [table]


def test_markdown_data_table_is_unchanged():
    """校验 markdown 数据表格原样保留。"""
    table = "| 项目 | 值 |\n| --- | --- |\n| $x$ | 1 |"
    assert clean_review_markdown(table) == table
