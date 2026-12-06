"""Codex（gpt-6.2-sol）12 条审查问题的专项回归测试。"""
from __future__ import annotations

import json
import uuid
from types import SimpleNamespace

import httpx
import pytest

from app.services.imports import ai_review, batch_config_refresh
from app.services.imports.layout_text_semantics import LABEL_SCHEMA_VERSION_V6
from app.services.imports.stages import layout
from app.services.settings.model_providers import (
    ModelProviderHttpGateway,
    _apply_thinking_level,
    _parse_chat_sse_stream,
)


class _PublicResolver:
    async def resolve(self, hostname: str, port: int = 443) -> list[str]:
        return ["1.1.1.1"]


def test_p1_layout_targeted_patch_rejects_excluded_conflict():
    """P1-2: 重复块涉及 excluded 时必须回退整卷纠错，不得在题目单侧误删真实题干。"""
    leaves = [
        {"id": f"b{i}", "page_no": 1, "kind": "text", "rect": [0, i * 10, 100, i * 10 + 9], "text": f"t{i}"}
        for i in range(1, 8)
    ]
    payload = {
        "schema_version": LABEL_SCHEMA_VERSION_V6,
        "questions": [
            {
                "blocks": {"question_start": ["b1"], "question_body": ["b2", "b3"]},
                "graphic_bindings": [],
                "text_bindings": [],
            }
        ],
        "shared_materials": [],
        "excluded": [{"block_id": "b3", "reason": "header"}],
    }
    diagnostic_with_excluded_path = {
        "issues": [
            {
                "code": "DUPLICATE_BLOCK_ID",
                "count": 1,
                "examples": [
                    {
                        "block_id": "b3",
                        "paths": ["$.questions[0].blocks.question_body", "$.excluded[0]"],
                    }
                ],
            }
        ]
    }
    assert layout._build_targeted_patch_plan(payload, leaves, diagnostic_with_excluded_path) is None

    # 即使 diagnostic 只给了 block_ids 未给 paths，只要该块出现在 excluded 中也必须拒绝局部修补。
    diagnostic_block_ids_only = {
        "issues": [{"code": "DUPLICATE_BLOCK_ID", "count": 1, "block_ids": ["b3"]}],
    }
    assert layout._build_targeted_patch_plan(payload, leaves, diagnostic_block_ids_only) is None


@pytest.mark.asyncio
async def test_p1_generic_https_non_reasoning_endpoint_stays_non_streaming():
    """P1-3: 普通 HTTPS OpenAI 兼容端点不因 HTTPS 被强制切流式或注入 stream_options。"""
    seen = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        body = {
            "id": "chatcmpl-plain",
            "model": "custom-model",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": '{"ok":true}'}, "finish_reason": "stop"}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
        }
        return httpx.Response(200, json=body)

    gateway = ModelProviderHttpGateway(resolver=_PublicResolver(), transport=httpx.MockTransport(respond))
    result = await gateway.chat(
        api_url="https://api.custom-vendor.example/v1",
        api_key="k",
        model="custom-model",
        messages=[{"role": "user", "content": "hi"}],
        max_output_tokens=2048,
    )
    assert seen[0]["stream"] is False
    assert "stream_options" not in seen[0]
    assert result["choices"][0]["message"]["content"] == '{"ok":true}'


def test_p2_sse_parser_rejects_error_events_and_incomplete_streams():
    """P2-4: SSE 聚合器必须拦截流内 error 事件及缺失结束标记的半截流。"""
    errored_after_content = (
        'data: {"id":"c1","model":"m","choices":[{"index":0,"delta":{"content":"{\\"ok\\":true}"},"finish_reason":null}]}\n\n'
        'event: error\n'
        'data: {"message":"upstream aborted"}\n\n'
    ).encode("utf-8")
    with pytest.raises(ValueError, match="sse_stream_error"):
        _parse_chat_sse_stream(errored_after_content, "m")

    json_error_chunk = (
        'data: {"id":"c1","model":"m","choices":[{"index":0,"delta":{"content":"hi"},"finish_reason":null}]}\n\n'
        'data: {"error":{"message":"rate limit"}}\n\n'
    ).encode("utf-8")
    with pytest.raises(ValueError, match="sse_stream_error"):
        _parse_chat_sse_stream(json_error_chunk, "m")

    truncated_no_done = (
        'data: {"id":"c1","model":"m","choices":[{"index":0,"delta":{"content":"{\\"ok\\":true}"},"finish_reason":null}]}\n\n'
    ).encode("utf-8")
    with pytest.raises(ValueError, match="incomplete_sse_stream"):
        _parse_chat_sse_stream(truncated_no_done, "m")

    # ai_review._call_failure 将流错误/截断归类为可重试的 ai_review_invalid_response。
    assert ai_review._call_failure(ValueError("sse_stream_error")).code == "ai_review_invalid_response"
    assert ai_review._call_failure(ValueError("incomplete_sse_stream")).code == "ai_review_invalid_response"


def test_p2_gemini_explicit_off_sets_thinking_budget_zero():
    """P2-5: Gemini 显式关闭思考必须下发 thinkingBudget=0，而非静默省略。"""
    payload: dict[str, object] = {"contents": [], "generationConfig": {"temperature": 0.0}}
    _apply_thinking_level(payload, "google_generative_ai", "off")
    assert payload["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}


def test_p2_ai_review_retry_feedback_respects_frozen_char_budget():
    """P2-7: 逐题审核重试反馈必须计入冻结的 max_input_chars 预算，剩余空间不足时省略。"""
    tight_request = {
        "messages": [{"role": "system", "content": "sys"}, {"role": "user", "content": "data"}],
        "_prompt_char_count": 995,
        "_max_input_chars": 1000,
    }
    res_tight = ai_review._with_retry_feedback(tight_request, "field_checks.stem_text invalid")
    assert len(res_tight["messages"]) == 2

    roomy_request = {
        "messages": [{"role": "system", "content": "sys"}, {"role": "user", "content": "data"}],
        "_prompt_char_count": 900,
        "_max_input_chars": 1000,
    }
    res_roomy = ai_review._with_retry_feedback(roomy_request, "x" * 300)
    assert len(res_roomy["messages"]) == 3
    appended = res_roomy["messages"][-1]["content"]
    assert 900 + len(appended) <= 1000


def test_p2_batch_config_refresh_detects_mixed_original_snapshots():
    """P2-11: 批次中排队条目已刷新而失败条目仍用旧快照时，必须按原配置分组识别。"""
    id_queued = uuid.uuid4()
    id_failed = uuid.uuid4()
    payload = {
        "pipeline_version": "zjw-question-llm-v1",
        "extract_prompt_version": "old-v1",
        "pending_execution_configs": {
            "snapshots": {
                "2": {"pipeline_version": "zjw-question-llm-v1", "extract_prompt_version": "new-v2"},
            },
            "items": {str(id_queued): "2"},
        },
    }
    items = [SimpleNamespace(id=id_queued), SimpleNamespace(id=id_failed)]
    groups = batch_config_refresh._original_groups(payload, items)
    assert len(groups) == 2
    assert sum(len(group_ids) for _, _, group_ids in groups) == 2


def test_p2_relocate_does_not_require_mineru_token_in_recognition_guard(monkeypatch):
    """P2-8: 重新定位复用已有 MinerU 产物，移除 MINERU_TOKEN 时不阻塞校验；新建/重解析仍强校验。"""
    from app.config import settings
    from app.services.imports.recognition import _require_mineru_region
    from app.utils.errors import BusinessError

    monkeypatch.setattr(settings, "MINERU_REGION_ENABLED", True)
    monkeypatch.setattr(settings, "MINERU_TOKEN", "")
    _require_mineru_region(require_token=False)
    with pytest.raises(BusinessError):
        _require_mineru_region(require_token=True)
