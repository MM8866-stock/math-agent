import pytest

from app.pipeline import llm_splitter


@pytest.mark.asyncio
async def test_llm_splitter_uses_llm_questions(monkeypatch):
    async def fake_call(prompt: str):
        assert "MinerU Markdown 原文" in prompt
        return {
            "questions": [
                {
                    "question_no": 1,
                    "raw_markdown": r"1. 不论 $m$ 取何值，直线恒过定点 \_\_\_\_。",
                    "stem_text": r"不论 $m$ 取何值，直线恒过定点 \_\_\_\_。",
                    "options_json": None,
                    "answer_text": None,
                    "solution_text": None,
                    "question_type": "fill_blank",
                },
                {
                    "question_no": 2,
                    "raw_markdown": "2. 下列说法正确的是（ ）\nA. 对\nB. 错",
                    "stem_text": "下列说法正确的是（ ）",
                    "options_json": {"A": "对", "B": "错"},
                    "answer_text": None,
                    "solution_text": None,
                    "question_type": "choice",
                },
            ]
        }

    monkeypatch.setattr(llm_splitter.settings, "LLM_API_URL", "http://test/v1/chat/completions")
    monkeypatch.setattr(llm_splitter, "_call_llm_split", fake_call)

    result = await llm_splitter.split_markdown_with_llm(
        "1. 规则可能切错\n2. 规则也可能切错"
    )

    assert [item.question_no for item in result] == [1, 2]
    assert result[0].stem_text.endswith("____。")
    assert result[1].options_json == {"A": "对", "B": "错"}
