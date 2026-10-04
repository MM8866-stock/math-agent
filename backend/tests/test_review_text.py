"""模块职责：后端自动化测试（backend/tests/test_review_text.py）。"""

from __future__ import annotations

import pytest

from app.services.questions.normalization import strip_original_question_no
from app.services.questions.review_text import clean_review_markdown, present_review_content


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
