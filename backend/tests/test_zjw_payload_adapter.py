"""Tests for browser payload normalization."""

from app.services.zjw.parser import parse_zjw_html
from app.services.zjw.payload_adapter import BrowserPayloadError, adapt_browser_payload


def test_payload_adapter_sanitizes_and_reuses_parser_contract():
    """校验载荷适配先清洗 HTML 并复用解析器契约。"""
    adapted = adapt_browser_payload(
        {
            "source_url": "https://zujuan.xkw.com/gzsx/shijuan/123p1.html#current",
            "title": "浏览器提交试卷",
            "document_type": "pure_paper",
            "split_strategy": "rule",
            "paper_html": '<section><script>evil()</script><p>说明</p></section>',
            "questions": [
                {
                    "external_question_id": "q-1",
                    "question_no": "1",
                    "question_type_source": "单选题",
                    "content_html": '<p onclick="evil()">1. 题干 <img src="/assets/q1.png"></p>',
                    "answer_html": "<p>A</p>",
                    "solution_html": "<p>解析</p>",
                    "difficulty_coefficient": 0.85,
                    "knowledge_points": ["集合"],
                }
            ],
        }
    )
    parsed = parse_zjw_html(adapted.html, source_url=adapted.source_url)

    assert adapted.source_url == "https://zujuan.xkw.com/gzsx/shijuan/123p1.html"
    assert adapted.source_site == "zujuan.xkw.com"
    assert adapted.question_count == 1
    assert "removed_tag:script" in adapted.warnings
    assert "https://zujuan.xkw.com/assets/q1.png" in adapted.asset_urls
    assert parsed.title == "浏览器提交试卷"
    assert parsed.questions[0].question_type_norm == "choice"
    assert parsed.questions[0].difficulty_hint == "基础"


def test_payload_adapter_uses_questions_array_as_authoritative_source():
    """校验以 questions 数组为权威来源，忽略重复题块。"""
    adapted = adapt_browser_payload(
        {
            "source_url": "https://zujuan.xkw.com/gzsx/shijuan/123p1.html",
            "paper_html": '<article class="zjw-question" data-no="99"><p>重复题块</p></article>',
            "questions": [
                {
                    "question_no": "1",
                    "content_html": "<p>1. 权威题干</p>",
                }
            ],
        }
    )
    parsed = parse_zjw_html(adapted.html, source_url=adapted.source_url)

    assert adapted.question_count == 1
    assert len(parsed.questions) == 1
    assert parsed.questions[0].question_no == "1"
    assert "重复题块" not in parsed.questions[0].raw_text


def test_payload_adapter_rejects_cross_site_question_url():
    """校验跨站的题目来源链接被拒绝。"""
    try:
        adapt_browser_payload(
            {
                "source_url": "https://zujuan.xkw.com/gzsx/shijuan/123p1.html",
                "questions": [
                    {
                        "source_url": "https://zujuan.com/gzsx/shijuan/123p1.html",
                        "content_html": "<p>题干</p>",
                    }
                ],
            }
        )
    except BrowserPayloadError as exc:
        assert "同站" in str(exc)
    else:
        raise AssertionError("cross-site question source_url should be rejected")
