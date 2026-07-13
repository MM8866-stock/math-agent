"""ZJW 规则切题策略测试。"""

import importlib
from pathlib import Path
from types import SimpleNamespace
import uuid

import pytest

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


def test_rule_splitter_stops_before_real_mock_mineru_answer_sections():
    markdown = (FIXTURE_DIR / "mock_mineru" / "full.md").read_text(encoding="utf-8")

    chunks = split_markdown_candidates(markdown)

    assert [item.question_no for item in chunks] == ["1", "2", "3", "9", "10", "15", "16"]
    assert all("## 答案" not in item.content_markdown for item in chunks)
    assert all("## 解析" not in item.content_markdown for item in chunks)


def test_trailing_unnumbered_candidate_stops_at_answer_region():
    markdown = (
        "1. 第一题题干\nA. 甲 B. 乙\n\n"
        "补充条件与说明。\n\n"
        "无题号附加题正文。\n\n"
        "## 答案\nA\n\n## 解析\n第一题解析。"
    )

    chunks = split_markdown_candidates(markdown)

    assert [item.question_no for item in chunks] == ["1", None]
    assert chunks[-1].content_markdown == "无题号附加题正文。"
    assert chunks[-1].markdown_span["end"] <= markdown.index("## 答案")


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


def test_pure_paper_strategy_adapter_matches_expected_questions_without_orm():
    from app.services.zjw.paper_rule_splitter import split_pure_paper_questions

    questions = [_source_question(1), _source_question(2)]
    markdown = "1. 第一题题干\n\n2. 第二题题干"
    blocks = [
        SimpleNamespace(
            id=uuid.uuid4(),
            page_no=1,
            markdown_text=markdown,
            text=markdown,
        )
    ]

    result = split_pure_paper_questions(
        source_questions=questions,
        full_markdown=markdown,
        ocr_blocks=blocks,
    )

    assert result.status == "succeeded"
    assert [match.source_question for match in result.matches] == questions
    assert [match.markdown_span["start"] for match in result.matches] == [
        0,
        markdown.index("2."),
    ]
    assert all(match.block_ids == [str(blocks[0].id)] for match in result.matches)


def test_split_strategy_router_keeps_pure_paper_off_llm():
    from app.services.zjw.split_strategy_router import ZjwSplitRequest, run_zjw_split

    called = False

    def fail_if_called(_markdown):
        nonlocal called
        called = True
        raise AssertionError("pure_paper must not call LLM")

    routed = run_zjw_split(
        ZjwSplitRequest(
            document_type="pure_paper",
            split_strategy="rule",
            source_questions=[_source_question(1)],
            full_markdown="1. 题干",
            ocr_blocks=[],
        ),
        handout_llm_splitter=fail_if_called,
    )

    assert routed.route == "paper_rule"
    assert called is False
    assert len(routed.matches) == 1


def test_split_strategy_router_rejects_pure_paper_llm_strategy():
    from app.services.zjw.split_strategy_router import ZjwSplitRequest, run_zjw_split

    with pytest.raises(ValueError, match="pure_paper"):
        run_zjw_split(
            ZjwSplitRequest(
                document_type="pure_paper",
                split_strategy="llm",
                source_questions=[_source_question(1)],
                full_markdown="1. 题干",
                ocr_blocks=[],
            ),
            handout_llm_splitter=lambda _markdown: [],
        )


def test_split_strategy_router_routes_handout_to_llm_mock():
    from app.services.zjw.split_strategy_router import ZjwSplitRequest, run_zjw_split

    calls: list[str] = []
    routed = run_zjw_split(
        ZjwSplitRequest(
            document_type="handout",
            split_strategy="llm",
            source_questions=[_source_question(1)],
            full_markdown="知识点讲解\n例题 1：题干",
            ocr_blocks=[],
        ),
        handout_llm_splitter=lambda markdown: calls.append(markdown) or [],
    )

    assert routed.route == "handout_llm"
    assert calls == ["知识点讲解\n例题 1：题干"]


@pytest.mark.parametrize(
    "module_name",
    [
        "app.services.zjw.split_strategy_router",
        "app.services.zjw.pipeline_bridge",
        "app.services.zjw.import_orchestrator",
    ],
)
def test_zjw_strategy_chain_modules_import_without_removed_orm(module_name):
    assert importlib.import_module(module_name) is not None


def _source_question(number: int) -> SimpleNamespace:
    return SimpleNamespace(
        id=uuid.uuid4(),
        source_order=number,
        question_no=str(number),
        question_no_norm=number,
        section_title="选择题",
        question_type_norm="choice",
        raw_text=f"第 {number} 题题干",
        answer_html_path=None,
        solution_html_path=None,
        status="parsed",
        error_code=None,
        error_message=None,
    )
