"""ZJW 规则切题策略测试。"""

from pathlib import Path

from app.services.zjw.parser import parse_zjw_html
from app.services.zjw.paper_rule_splitter import split_markdown_candidates


FIXTURE_DIR = Path(__file__).parent / "fixtures" / "zjw"


def test_rule_splitter_matches_real_zjw_pure_paper_fixture_without_llm():
    parsed = parse_zjw_html(
        (FIXTURE_DIR / "paper_pure_001.html").read_text(encoding="utf-8"),
        source_url="https://zujuan.xkw.com/gzsx/shijuan/10001p1.html",
    )
    markdown = "\n\n".join(question.raw_text for question in parsed.questions)

    chunks = split_markdown_candidates(markdown)

    assert [item.question_no for item in chunks] == [str(number) for number in range(1, 21)]
    assert all(item.content_markdown == markdown[item.markdown_span["start"] : item.markdown_span["end"]].strip() for item in chunks)


def test_rule_splitter_matches_common_anchor_variants_without_llm():
    markdown = "【题号】1 第一题题干\n\n（2）第二题题干\n\n3. 第三题题干"

    chunks = split_markdown_candidates(markdown)

    assert [item.question_no for item in chunks] == ["1", "2", "3"]
    assert [item.markdown_span["start"] for item in chunks] == [
        0,
        markdown.index("（2）"),
        markdown.index("3."),
    ]


def test_rule_splitter_preserves_duplicate_and_missing_question_numbers():
    markdown = "1. 第一题\n\n1. 第二题\n\n$x=1$\n\n无题号附加题"

    chunks = split_markdown_candidates(markdown)

    assert [item.question_no for item in chunks] == ["1", "1", None]
    assert "无题号附加题" in chunks[-1].content_markdown


def test_rule_splitter_returns_single_unnumbered_candidate():
    markdown = "证明：任意实数 $x$ 均满足命题。"

    chunks = split_markdown_candidates(markdown)

    assert len(chunks) == 1
    assert chunks[0].question_no is None
    assert chunks[0].markdown_span == {"start": 0, "end": len(markdown)}


def test_rule_splitter_does_not_treat_section_headings_or_options_as_questions():
    markdown = "一、选择题\n\n1. 第一题\nA. 甲\nB. 乙\n\n二、填空题\n\n2. 第二题____。"

    chunks = split_markdown_candidates(markdown)

    assert [item.question_no for item in chunks] == ["1", "2"]
    assert "A. 甲" in chunks[0].content_markdown
    assert "二、填空题" not in chunks[0].content_markdown
