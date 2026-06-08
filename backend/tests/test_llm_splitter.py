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


@pytest.mark.asyncio
async def test_llm_splitter_repairs_inline_teacher_answer(monkeypatch):
    async def fake_call(prompt: str):
        return {
            "questions": [
                {
                    "question_no": 1,
                    "raw_markdown": "1. 化简 $a+b$.\n\n【答案】A\n\n【解析】利用向量加法。",
                    "stem_text": "化简 $a+b$.\n\n【答案】A",
                    "options_json": {"A": "x", "B": "y"},
                    "answer_text": None,
                    "solution_text": None,
                    "question_type": "choice",
                }
            ]
        }

    monkeypatch.setattr(llm_splitter.settings, "LLM_API_URL", "http://test/v1/chat/completions")
    monkeypatch.setattr(llm_splitter, "_call_llm_split", fake_call)

    result = await llm_splitter.split_markdown_with_llm("1. 化简")

    assert result[0].answer_text == "A"
    assert result[0].solution_text == "利用向量加法。"
    assert "【答案】" not in result[0].stem_text


@pytest.mark.asyncio
async def test_call_llm_split_retries_transient_proxy_error(monkeypatch):
    monkeypatch.setattr(llm_splitter.settings, "LLM_API_URL", "http://test/v1/chat/completions")
    monkeypatch.setattr(llm_splitter.settings, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(llm_splitter.settings, "LLM_TIMEOUT", 1)
    monkeypatch.setattr(llm_splitter, "LLM_RETRY_DELAYS_SECONDS", (0.0, 0.0))

    calls = {"count": 0}

    class FakeResponse:
        headers = {}

        def __init__(self, status_code, payload):
            self.status_code = status_code
            self._payload = payload
            self.text = llm_splitter.json.dumps(payload)

        def json(self):
            return self._payload

    class FakeAsyncClient:
        def __init__(self, timeout):
            self.timeout = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, *args, **kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                return FakeResponse(502, {"error": {"message": "auth_unavailable"}})
            return FakeResponse(
                200,
                {
                    "id": "resp_split_test",
                    "choices": [{"message": {"content": '{"questions": []}'}}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 2, "total_tokens": 3},
                },
            )

    monkeypatch.setattr(llm_splitter.httpx, "AsyncClient", FakeAsyncClient)

    data, metrics = await llm_splitter._call_llm_split("prompt")

    assert data == {"questions": []}
    assert calls["count"] == 2
    assert metrics.status_code == 200
    assert metrics.total_tokens == 3
    assert metrics.error_message is None
