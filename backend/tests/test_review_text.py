from __future__ import annotations

import pytest

from app.services.questions.review_text import present_review_content


def test_present_review_content_reads_new_wrapped_option_objects_in_order():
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
    presentation = present_review_content(None, options_json=options_json, question_type="unknown")

    assert presentation["options"] == []
    assert presentation["question_type"] == "unknown"
