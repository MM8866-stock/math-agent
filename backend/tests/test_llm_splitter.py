import pytest

from app.pipeline import llm_splitter


@pytest.mark.asyncio
async def test_llm_splitter_uses_llm_questions(monkeypatch):
    async def fake_call(prompt: str, *args, **kwargs):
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
async def test_llm_splitter_failure_does_not_fall_back_to_rules(monkeypatch):
    async def fake_call(prompt: str):
        raise RuntimeError("429 model_cooldown")

    monkeypatch.setattr(llm_splitter.settings, "LLM_API_URL", "http://test/v1/chat/completions")
    monkeypatch.setattr(llm_splitter, "_call_llm_split", fake_call)

    with pytest.raises(RuntimeError, match="429 model_cooldown"):
        await llm_splitter.split_markdown_with_llm("1. 规则能切，但不能兜底")


@pytest.mark.asyncio
async def test_page_split_skips_non_question_page(monkeypatch):
    async def fake_call(prompt: str, *args, **kwargs):
        return {
            "questions": [
                {
                    "no": 1,
                    "raw": "1. 求 $1+1$。",
                    "stem": "求 $1+1$。",
                    "answer": "2",
                    "type": "fill_blank",
                }
            ]
        }

    monkeypatch.setattr(llm_splitter.settings, "LLM_API_URL", "http://test/v1/chat/completions")
    monkeypatch.setattr(llm_splitter.settings, "LLM_SPLIT_ROUTER_ENABLED", False)
    monkeypatch.setattr(llm_splitter, "_call_llm_split", fake_call)

    result = await llm_splitter.split_pages_with_llm(
        [(1, "# 第一章 集合\n学习目标"), (2, "1. 求 $1+1$。")],
        fallback_markdown="# 第一章\n1. 求 $1+1$。",
    )

    assert len(result) == 1
    assert result[0].question_no == 1
    assert result[0].answer_text == "2"
    assert result[0].source_page_start == 2


@pytest.mark.asyncio
async def test_page_split_fails_when_whole_document_has_no_questions(monkeypatch):
    async def fake_call(prompt: str):
        return {"questions": []}

    monkeypatch.setattr(llm_splitter.settings, "LLM_API_URL", "http://test/v1/chat/completions")
    monkeypatch.setattr(llm_splitter.settings, "LLM_SPLIT_ROUTER_ENABLED", False)
    monkeypatch.setattr(llm_splitter, "_call_llm_split", fake_call)

    with pytest.raises(RuntimeError, match="whole document"):
        await llm_splitter.split_pages_with_llm(
            [(1, "# 目录"), (2, "学习目标")],
            fallback_markdown="# 目录\n学习目标",
        )


@pytest.mark.asyncio
async def test_page_split_falls_back_to_rule_split_when_chunk_llm_returns_empty(monkeypatch):
    def make_metrics():
        return llm_splitter.LlmCallMetrics(
            model="test-model",
            prompt_version=llm_splitter.PROMPT_VERSION,
            prompt_hash="hash",
            prompt_chars=10,
            status_code=200,
            duration_ms=1.0,
        )

    async def fake_call(prompt: str, *args, **kwargs):
        if "是否包含高中数学题" in prompt:
            return (
                {
                    "has_questions": True,
                    "risk_level": "high",
                    "likely_cross_page": False,
                    "image_dense": False,
                    "reason": "force chunk",
                },
                make_metrics(),
            )
        return ({"questions": []}, make_metrics())

    monkeypatch.setattr(llm_splitter.settings, "LLM_API_URL", "http://test/v1/chat/completions")
    monkeypatch.setattr(llm_splitter, "_call_llm_split", fake_call)

    result = await llm_splitter.split_pages_with_llm(
        [(9, "1. 求 $1+1$。")],
        fallback_markdown="1. 求 $1+1$。",
    )

    assert len(result) == 1
    assert result[0].question_no == 1
    assert result[0].source_page_start == 9


@pytest.mark.asyncio
async def test_split_chunks_merge_normal_pages_and_isolate_image_dense(monkeypatch):
    monkeypatch.setattr(llm_splitter.settings, "LLM_SPLIT_ROUTER_ENABLED", False)

    chunks = await llm_splitter._build_split_chunks(
        [
            (1, "1. 求 $1+1$。"),
            (2, "2. 求 $2+2$。"),
            (3, "3. 观察图形。\n![](a.png)\n![](b.png)\n![](c.png)"),
            (4, "4. 求 $4+4$。"),
        ]
    )

    assert [(chunk.page_start, chunk.page_end, chunk.route) for chunk in chunks] == [
        (1, 2, "normal"),
        (3, 3, "high_risk"),
        (4, 4, "normal"),
    ]


def test_route_decision_does_not_upgrade_cross_page_low_risk_to_high_risk():
    decision = llm_splitter.SplitRouteDecision(
        page_no=1,
        has_questions=True,
        risk_level="low",
        likely_cross_page=True,
        image_dense=False,
        reason="cross-page only",
    )

    assert decision.route == "normal"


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


@pytest.mark.asyncio
async def test_call_llm_split_reports_read_timeout_details(monkeypatch):
    monkeypatch.setattr(llm_splitter.settings, "LLM_API_URL", "http://test/v1/chat/completions")
    monkeypatch.setattr(llm_splitter.settings, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(llm_splitter.settings, "LLM_SPLIT_MODEL", "test-split-model")
    monkeypatch.setattr(llm_splitter.settings, "LLM_TIMEOUT", 1)
    monkeypatch.setattr(llm_splitter, "LLM_RETRY_DELAYS_SECONDS", (0.0, 0.0))

    calls = {"count": 0}

    class FakeAsyncClient:
        def __init__(self, timeout):
            self.timeout = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, *args, **kwargs):
            calls["count"] += 1
            raise llm_splitter.httpx.ReadTimeout("")

    monkeypatch.setattr(llm_splitter.httpx, "AsyncClient", FakeAsyncClient)

    with pytest.raises(llm_splitter.LlmSplitCallError) as exc_info:
        await llm_splitter._call_llm_split("prompt")

    message = str(exc_info.value)
    assert calls["count"] == 3
    assert "attempt 1: ReadTimeout" in message
    assert "attempt 2: ReadTimeout" in message
    assert "attempt 3: ReadTimeout" in message
    assert "timeout=1s" in message
    assert "model=test-split-model" in message
    assert "api_url=http://test/v1/chat/completions" in message
    assert exc_info.value.metrics.error_message == message


@pytest.mark.asyncio
async def test_call_llm_split_does_not_retry_rate_limit(monkeypatch):
    monkeypatch.setattr(llm_splitter.settings, "LLM_API_URL", "http://test/v1/chat/completions")
    monkeypatch.setattr(llm_splitter.settings, "LLM_API_KEY", "test-key")
    monkeypatch.setattr(llm_splitter.settings, "LLM_TIMEOUT", 1)
    monkeypatch.setattr(llm_splitter, "LLM_RETRY_DELAYS_SECONDS", (0.0, 0.0))

    calls = {"count": 0}

    class FakeResponse:
        headers = {}
        status_code = 429
        text = '{"error":{"message":"model_cooldown"}}'

        def json(self):
            return {"error": {"message": "model_cooldown"}}

    class FakeAsyncClient:
        def __init__(self, timeout):
            self.timeout = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def post(self, *args, **kwargs):
            calls["count"] += 1
            return FakeResponse()

    monkeypatch.setattr(llm_splitter.httpx, "AsyncClient", FakeAsyncClient)

    with pytest.raises(llm_splitter.LlmSplitCallError, match="model_cooldown"):
        await llm_splitter._call_llm_split("prompt")

    assert calls["count"] == 1
