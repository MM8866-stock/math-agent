"""用量解析、费用换算与单价解析的纯函数测试。"""

import pytest

from app.services.settings.usage_accounting import (
    UsageCounts,
    compute_cost_micros,
    parse_price,
    parse_usage,
)


@pytest.mark.parametrize(
    ("api_style", "usage", "expected"),
    [
        (
            "chat_completions",
            {"prompt_tokens": 37, "completion_tokens": 8, "total_tokens": 45},
            UsageCounts(input=37, output=8, total=45),
        ),
        (
            "responses",
            {"input_tokens": 120, "output_tokens": 30, "total_tokens": 150},
            UsageCounts(input=120, output=30, total=150),
        ),
        (
            "anthropic_messages",
            {"input_tokens": 5, "output_tokens": 7},
            UsageCounts(input=5, output=7, total=12),
        ),
        (
            "google_generative_ai",
            {
                "promptTokenCount": 11,
                "candidatesTokenCount": 3,
                "totalTokenCount": 14,
            },
            UsageCounts(input=11, output=3, total=14),
        ),
    ],
)
def test_parse_usage_reads_each_protocol(api_style, usage, expected):
    """四种协议的字段名各自取对，输入/输出/总数都能读到。"""

    assert parse_usage({"choices": [], "usage": usage}, api_style) == expected


def test_parse_usage_derives_total_from_input_and_output():
    """上游只给拆分时用两者之和补总数。"""

    assert parse_usage({"usage": {"prompt_tokens": 10, "completion_tokens": 4}}, "chat_completions") == UsageCounts(
        input=10, output=4, total=14
    )


def test_parse_usage_keeps_split_empty_when_only_total_is_present():
    """只有总数时只记总数，拆分留空，费用无从计算。"""

    assert parse_usage({"usage": {"total_tokens": 45}}, "chat_completions") == UsageCounts(
        total=45
    )


def test_parse_usage_ignores_partial_split_for_total():
    """只有输入没有输出时不能凭空补总数。"""

    assert parse_usage({"usage": {"prompt_tokens": 10}}, "chat_completions") == UsageCounts(
        input=10
    )


@pytest.mark.parametrize(
    "value",
    [True, False, -1, 1.5, "12", None, [12]],
)
def test_parse_usage_rejects_bool_negative_and_non_integers(value):
    """bool、负数、浮点、字符串一律记为空，不按字符数估算。"""

    payload = {"usage": {"prompt_tokens": value, "completion_tokens": value}}
    assert parse_usage(payload, "chat_completions") == UsageCounts()


@pytest.mark.parametrize(
    "payload",
    [None, [], "usage", {"usage": None}, {"usage": []}, {"usage": "45"}],
)
def test_parse_usage_tolerates_missing_or_invalid_usage(payload):
    """没有 usage、usage 不是对象时全部为空。"""

    assert parse_usage(payload, "chat_completions") == UsageCounts()


def test_parse_usage_ignores_other_protocol_field_names():
    """协议不匹配时不串字段：responses 读不到 chat 的字段名。"""

    assert parse_usage(
        {"usage": {"prompt_tokens": 10, "completion_tokens": 4}}, "responses"
    ) == UsageCounts()


def test_parse_usage_ignores_zero_and_keeps_it_known():
    """0 是已知用量，不是缺失。"""

    assert parse_usage(
        {"usage": {"prompt_tokens": 0, "completion_tokens": 0}}, "chat_completions"
    ) == UsageCounts(input=0, output=0, total=0)


@pytest.mark.parametrize(
    ("input_tokens", "output_tokens", "input_price", "output_price", "expected"),
    [
        (1_000_000, 0, 1, 4, 1),
        (1_000_001, 0, 1, 4, 2),
        (0, 1_000_000, 1, 4, 4),
        (500_000, 500_000, 2, 2, 2),
        (1, 0, 1, 1, 1),
        (0, 0, 0, 0, 0),
        (37, 8, 1_000_000, 4_000_000, 69),
        (None, 8, 1, 4, None),
        (37, None, 1, 4, None),
        (37, 8, None, 4, None),
        (37, 8, 1, None, None),
        (True, 8, 1, 4, None),
        (-1, 8, 1, 4, None),
        (37, 8, -1, 4, None),
    ],
)
def test_compute_cost_micros_ceils_and_requires_every_input(
    input_tokens, output_tokens, input_price, output_price, expected
):
    """费用向上取整到微元；任一输入缺失或非法时为空。"""

    assert (
        compute_cost_micros(input_tokens, output_tokens, input_price, output_price)
        == expected
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (None, None),
        ("0", 0),
        ("1", 1_000_000),
        ("4.0000", 4_000_000),
        ("0.000001", 1),
        ("1000", 1_000_000_000),
        ("1000.000000", 1_000_000_000),
        (" 2.5 ", 2_500_000),
        ("0001.5", 1_500_000),
    ],
)
def test_parse_price_accepts_decimal_strings(text, expected):
    """合法十进制字符串转成微元；空值表示未定价。"""

    assert parse_price(text) == expected


@pytest.mark.parametrize(
    "text",
    ["", "  ", "-1", "+1", "1e3", "1.2345678", "1000.000001", "1001", "abc", "1,5", "1_000"],
)
def test_parse_price_rejects_invalid_input(text):
    """非法价格抛 ValueError，不静默按 0 处理。"""

    with pytest.raises(ValueError):
        parse_price(text)


def test_parse_price_rejects_non_string_values():
    """非字符串（除 None）一律拒绝。"""

    with pytest.raises(ValueError):
        parse_price(1)
