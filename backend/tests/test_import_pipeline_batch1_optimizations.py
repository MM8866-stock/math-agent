"""第一批导入优化回归测试：流式与思考开关、v6 整块简写与局部修补、AI 审核有界并发。无真实网络调用。"""

from __future__ import annotations

import json
import threading
import time
import uuid
from types import SimpleNamespace

import httpx
import pytest

from app.services.imports import ai_review
from app.services.imports.block_field_assembly import assemble_fields
from app.services.imports.layout_config import mineru_layout_config
from app.services.imports.layout_graphic_semantics import GRAPHIC_SEMANTICS_VERSION
from app.services.imports.layout_label_diagnostics import label_result_diagnostics
from app.services.imports.layout_labels_v6 import validate_block_labels_v6
from app.services.imports.layout_text_semantics import (
    LABEL_CONTRACT_SOURCE_COMPLETE as CONTRACT,
    LABEL_SCHEMA_VERSION_V6 as V6,
)
from app.services.imports.mineru_reuse_labels import question_block_roles
from app.services.imports.reuse_versions import BLOCK_FIELDS_VERSION
from app.services.imports.stages import layout
from app.services.imports.stages.prepare_pdf import ImportStageSuperseded
from app.services.settings.model_providers import (
    ModelProviderHttpGateway,
    _apply_thinking_level,
    _parse_chat_sse_stream,
)


class _PublicResolver:
    async def resolve(self, hostname: str, port: int = 443) -> list[str]:
        return ["1.1.1.1"]


def test_apply_thinking_level_explicitly_disables_thinking_on_siliconflow_and_dashscope():
    sf_payload = {"model": "deepseek-ai/DeepSeek-V4.1-Flash"}
    _apply_thinking_level(sf_payload, "chat_completions", "off", hostname="api.siliconflow.cn")
    assert sf_payload["enable_thinking"] is False

    dash_payload = {"model": "qwen3.6"}
    _apply_thinking_level(dash_payload, "chat_completions", "off", hostname="dashscope.aliyuncs.com")
    assert dash_payload["enable_thinking"] is False

    # OpenAI / 本地网关不注入非标 enable_thinking 字段；responses/anthropic 协议也不注入。
    openai_payload = {"model": "gpt-4o"}
    _apply_thinking_level(openai_payload, "chat_completions", "off", hostname="api.openai.com")
    assert "enable_thinking" not in openai_payload

    resp_payload = {"model": "deepseek"}
    _apply_thinking_level(resp_payload, "responses", "off", hostname="api.siliconflow.cn")
    assert "enable_thinking" not in resp_payload


def test_parse_chat_sse_stream_aggregates_content_finish_reason_and_usage():
    sse = (
        ": keep-alive\n\n"
        'data: {"id":"chatcmpl-1","model":"deepseek-v4.1","choices":[{"index":0,"delta":{"role":"assistant","content":"{\\"ok\\":"},"finish_reason":null}]}\n\n'
        'data: {"id":"chatcmpl-1","model":"deepseek-v4.1","choices":[{"index":0,"delta":{"content":"true}"},"finish_reason":"stop"}]}\n\n'
        'data: {"id":"chatcmpl-1","model":"deepseek-v4.1","choices":[],"usage":{"prompt_tokens":120,"completion_tokens":45,"total_tokens":165}}\n\n'
        "data: [DONE]\n\n"
    ).encode("utf-8")
    parsed = _parse_chat_sse_stream(sse, "fallback")
    assert parsed["id"] == "chatcmpl-1"
    assert parsed["model"] == "deepseek-v4.1"
    assert parsed["choices"][0]["message"]["content"] == '{"ok":true}'
    assert parsed["choices"][0]["finish_reason"] == "stop"
    assert parsed["usage"] == {"prompt_tokens": 120, "completion_tokens": 45, "total_tokens": 165}


@pytest.mark.asyncio
async def test_gateway_https_chat_streams_sse_and_sends_enable_thinking_false():
    seen = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        body = (
            'data: {"id":"chatcmpl-sf","model":"deepseek-ai/DeepSeek-V4.1-Flash","choices":[{"index":0,"delta":{"content":"{\\"a\\":1}"},"finish_reason":"stop"}],"usage":{"prompt_tokens":10,"completion_tokens":5,"total_tokens":15}}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, content=body.encode("utf-8"), headers={"Content-Type": "text/event-stream; charset=utf-8"})

    gateway = ModelProviderHttpGateway(resolver=_PublicResolver(), transport=httpx.MockTransport(respond))
    result = await gateway.chat(
        api_url="https://api.siliconflow.cn/v1",
        api_key="test-key",
        model="deepseek-ai/DeepSeek-V4.1-Flash",
        messages=[{"role": "user", "content": "hi"}],
        max_output_tokens=4096,
        default_thinking_level="off",
    )
    assert seen[0]["stream"] is True
    assert seen[0]["stream_options"] == {"include_usage": True}
    assert seen[0]["enable_thinking"] is False
    assert result["choices"][0]["message"]["content"] == '{"a":1}'
    assert result["usage"]["total_tokens"] == 15


@pytest.mark.asyncio
async def test_gateway_workbuddy_local_reasoning_streams_sse_and_honors_per_purpose_thinking():
    seen = []

    def respond(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        body = (
            ": heartbeat\n\n"
            'data: {"id":"wb-1","model":"global:deepseek-v4.1-flash","choices":[{"index":0,"delta":{"content":"{\\"ok\\":true}"},"finish_reason":"stop"}],"usage":{"prompt_tokens":20,"completion_tokens":4,"total_tokens":24}}\n\n'
            "data: [DONE]\n\n"
        )
        return httpx.Response(200, content=body.encode("utf-8"), headers={"Content-Type": "text/event-stream; charset=utf-8"})

    gateway = ModelProviderHttpGateway(resolver=_PublicResolver(), transport=httpx.MockTransport(respond))
    # 用途显式 thinking_level="off" 覆盖模型目录 default_thinking_level="max"，并在 workbuddy 上发送 reasoning_effort="none" + stream=True。
    result_off = await gateway.chat(
        api_url="http://127.0.0.1:7863/v1",
        api_key="wb-key",
        model="global:deepseek-v4.1-flash",
        messages=[{"role": "user", "content": "hi"}],
        max_output_tokens=128000,
        default_thinking_level="max",
        thinking_level="off",
        supports_reasoning=True,
    )
    assert seen[0]["stream"] is True
    assert seen[0]["stream_options"] == {"include_usage": True}
    assert seen[0]["reasoning_effort"] == "none"
    assert "enable_thinking" not in seen[0]
    assert result_off["choices"][0]["message"]["content"] == '{"ok":true}'

    # 用途显式 thinking_level="medium" 覆盖模型目录 default_thinking_level="max"。
    await gateway.chat(
        api_url="http://127.0.0.1:7863/v1",
        api_key="wb-key",
        model="global:deepseek-v4.1-flash",
        messages=[{"role": "user", "content": "hi"}],
        max_output_tokens=128000,
        default_thinking_level="max",
        thinking_level="medium",
        supports_reasoning=True,
    )
    assert seen[1]["stream"] is True
    assert seen[1]["reasoning_effort"] == "medium"

    # thinking_level="inherit" 沿用模型目录 default_thinking_level="max"。
    await gateway.chat(
        api_url="http://127.0.0.1:7863/v1",
        api_key="wb-key",
        model="global:deepseek-v4.1-flash",
        messages=[{"role": "user", "content": "hi"}],
        max_output_tokens=128000,
        default_thinking_level="max",
        thinking_level="inherit",
        supports_reasoning=True,
    )
    assert seen[2]["reasoning_effort"] == "max"


def _multi_block_fixture():
    texts = [
        ("p1b0", "1. 求函数 $f(x)=2^x$ 的值域。"),
        ("p1b1", "( 1 ) 试判断函数 $f(x)$ 的单调性."),
        ("p1b2", "【参考答案】$(0, +\\infty)$"),
        ("p1b3", "【详解】因为 $2^x > 0$，所以值域为 $(0, +\\infty)$。"),
        ("p1b4", "【标注】【知识点】指数函数值域"),
        ("p1b5", "2. 下列函数不是指数函数的是（ ）A. $y=2^{x+1}$ B. $y=3^x$"),
    ]
    return [
        {
            "id": bid, "page_no": 1, "kind": "text", "text": txt, "binding_text": txt,
            "rect": [10, 10 + i * 50, 300, 45 + i * 50], "reading_order": i, "label_input": True,
        }
        for i, (bid, txt) in enumerate(texts)
    ]


def test_v6_whole_block_shorthand_expands_canonically_and_assembles():
    blocks = _multi_block_fixture()
    payload = {
        "schema_version": V6,
        "questions": [
            {
                "question_key": "q0001", "question_no": "1", "section_key": None, "shared_material_keys": [],
                "blocks": {
                    "question_start": ["p1b0"],
                    "subquestion": ["p1b1"],
                    "answer": ["p1b2"],
                    "solution": ["p1b3", "p1b4"],
                },
                "graphic_bindings": [],
                "text_bindings": [
                    {"block_id": "p1b0", "field": "stem"},
                    {"block_id": "p1b1", "field": "stem"},
                    {"block_id": "p1b2", "field": "answer", "source_prefix": "【参考答案】"},
                    {"block_id": "p1b3", "field": "solution", "source_prefix": "【详解】"},
                    {"block_id": "p1b4", "field": "notes", "notes_role": "solution"},
                ],
            },
            {
                "question_key": "q0002", "question_no": "2", "section_key": None, "shared_material_keys": [],
                "blocks": {"question_start": ["p1b5"]},
                "graphic_bindings": [],
                "text_bindings": [
                    {
                        "block_id": "p1b5",
                        "segments": [
                            {"field": "stem", "source_text": "2. 下列函数不是指数函数的是（ ）"},
                            {"field": "option", "option_label": "A", "source_text": "A. $y=2^{x+1}$", "source_prefix": "A. "},
                            {"field": "option", "option_label": "B", "source_text": "B. $y=3^x$", "source_prefix": "B. "},
                        ],
                    }
                ],
            },
        ],
        "shared_materials": [], "excluded": [], "unresolved": [],
    }
    labels, _, _, error = validate_block_labels_v6(payload, blocks, label_contract_version=CONTRACT)
    assert error is None
    assert labels["p1b1"]["text_segments"] == [{"field": "stem", "source_text": "( 1 ) 试判断函数 $f(x)$ 的单调性."}]
    assert labels["p1b2"]["text_segments"] == [
        {"field": "answer", "source_text": "【参考答案】$(0, +\\infty)$", "source_prefix": "【参考答案】"}
    ]
    assert labels["p1b4"]["text_segments"] == [
        {"field": "notes", "source_text": "【标注】【知识点】指数函数值域", "notes_role": "solution"}
    ]

    # 展开后的 canonical text_segments 可直接被确定性字段组装消费。
    parts = [{"part_id": "pt1", "page_no": 1, "role": "question", "block_ids": ["p1b0", "p1b1", "p1b2", "p1b3", "p1b4"], "rect": [0, 0, 320, 300]}]
    rows = question_block_roles({"question_key": "q0001", "parts": parts}, parts, labels, {})
    bundle = {
        "question_key": "q0001", "bundle_hash": "a" * 64,
        "block_role_version": BLOCK_FIELDS_VERSION,
        "graphic_semantics_version": GRAPHIC_SEMANTICS_VERSION,
        "block_roles": rows, "parts": parts, "figure_assets": [],
    }
    content = {
        "version": BLOCK_FIELDS_VERSION, "bundle_hash": "a" * 64,
        "graphic_semantics_version": GRAPHIC_SEMANTICS_VERSION,
        "blocks": [{**row, "page_no": 1, "part_role": "question", "markdown": blocks[i]["binding_text"], "spans": []} for i, row in enumerate(rows)],
        "issues": [], "figure_sources": [],
    }
    assembled = assemble_fields(bundle, content)
    assert "( 1 ) 试判断函数 $f(x)$ 的单调性." in assembled["stem_markdown"]
    assert assembled["answer"] == "$(0, +\\infty)$"
    assert assembled["solution"] == "因为 $2^x > 0$，所以值域为 $(0, +\\infty)$。"
    assert assembled["notes_text"] == "【标注】【知识点】指数函数值域"


def test_v6_payload_omits_duplicate_text_and_appends_correction_after_blocks():
    blocks = _multi_block_fixture()
    base = layout._label_blocks_payload(blocks, max_chars=100000, text_bindings=True)
    parsed = json.loads(base)
    assert all("binding_text" in row and "text" not in row for row in parsed["blocks"])

    feedback = {"code": "LABELS_INVALID", "issues": [{"code": "TEXT_SOURCE_COVERAGE_INVALID", "count": 1}]}
    with_fb = layout._label_request_text(blocks, max_chars=100000, text_bindings=True, feedback=feedback)
    # 纠错追加在末尾，前半段与首次请求完全一致以命中前缀缓存。
    assert with_fb.startswith(base[:-1] + ',"label_correction":')
    assert json.loads(with_fb)["label_correction"]["action"] == "correct_and_reemit_full_document"


def test_diagnostics_preserve_safe_fixed_reason_codes_without_leaking_text():
    blocks = _multi_block_fixture()
    bad = {
        "schema_version": V6,
        "questions": [{
            "question_key": "q0001", "question_no": "1", "section_key": None, "shared_material_keys": [],
            "blocks": {"question_start": ["p1b0"], "solution": ["p1b4"]},
            "graphic_bindings": [],
            "text_bindings": [
                {"block_id": "p1b0", "field": "stem"},
                {"block_id": "p1b4", "field": "notes"},  # 缺少 notes_role
            ],
        }],
        "shared_materials": [], "excluded": [], "unresolved": [],
    }
    diag = label_result_diagnostics(bad, blocks, valid=False)
    issue = next(i for i in diag["issues"] if i["code"] == "TEXT_SOURCE_COVERAGE_INVALID")
    assert issue["count"] == 1
    assert issue["examples"][0]["block_id"] == "p1b4"
    assert issue["examples"][0]["reason"] == "notes_role_missing"
    assert "知识点" not in json.dumps(diag, ensure_ascii=False)


def test_targeted_patch_repairs_single_broken_question_without_reemitting_document(monkeypatch):
    blocks = _multi_block_fixture()
    first_payload = {
        "schema_version": V6,
        "questions": [
            {
                "question_key": "q0001", "question_no": "1", "section_key": None, "shared_material_keys": [],
                "blocks": {"question_start": ["p1b0"], "subquestion": ["p1b1"], "answer": ["p1b2"], "solution": ["p1b3", "p1b4"]},
                "graphic_bindings": [],
                "text_bindings": [
                    {"block_id": "p1b0", "field": "stem"},
                    {"block_id": "p1b1", "field": "stem"},
                    {"block_id": "p1b2", "field": "answer", "source_prefix": "【参考答案】"},
                    {"block_id": "p1b3", "field": "solution", "source_prefix": "【详解】"},
                    {"block_id": "p1b4", "field": "notes", "notes_role": "solution"},
                ],
            },
            {
                "question_key": "q0002", "question_no": "2", "section_key": None, "shared_material_keys": [],
                # 模拟实测复现的 DUPLICATE_BLOCK_ID：单行选择题同时放进 question_start 和 option
                "blocks": {"question_start": ["p1b5"], "option": ["p1b5"]},
                "graphic_bindings": [],
                "text_bindings": [
                    {
                        "block_id": "p1b5",
                        "segments": [
                            {"field": "stem", "source_text": "2. 下列函数不是指数函数的是（ ）"},
                            {"field": "option", "option_label": "A", "source_text": "A. $y=2^{x+1}$", "source_prefix": "A. "},
                            {"field": "option", "option_label": "B", "source_text": "B. $y=3^x$", "source_prefix": "B. "},
                        ],
                    }
                ],
            },
        ],
        "shared_materials": [], "excluded": [], "unresolved": [],
    }
    patch_reply = {
        "patches": [
            {
                "collection": "questions",
                "index": 1,
                "blocks": {"question_start": ["p1b5"]},
                "text_bindings": first_payload["questions"][1]["text_bindings"],
            }
        ]
    }
    chat_calls = []

    async def fake_chat(model, instruction, content, *, reject_duplicate_keys=False, label_call=False):
        chat_calls.append({"instruction": instruction, "content": content})
        return first_payload if len(chat_calls) == 1 else patch_reply

    monkeypatch.setattr(layout, "load_mineru_layout", lambda *a, **k: {
        "ok": True, "blocks": blocks, "diagnostics": [], "pages": [{"page_no": 1}],
        "schema_version": "mineru-page-blocks-v1", "artifact_hash": "hash",
        "source_artifact_id": "artifact", "coordinate_space": "mineru-page-points-3.4.4",
        "coordinate_transform_version": "mineru-display-space-v1", "page_count": 1, "parser": {},
    })
    monkeypatch.setattr(layout, "frozen_binding_images_ok", lambda *a, **k: (True, None))
    monkeypatch.setattr(layout, "load_frozen_model", lambda db, snap, *, purpose, images: SimpleNamespace(images=images, max_input_chars=100000))
    monkeypatch.setattr(layout, "_reference_pages", lambda *a, **k: [b"png-1"])
    monkeypatch.setattr(layout, "_chat", fake_chat)
    monkeypatch.setattr(layout, "_record_label_diagnostic", lambda *a, **k: None)

    attempt = {
        "job_id": "job", "external_calls": 0, "route_history": [],
        "stage_inputs": {"layout_config": mineru_layout_config(), "layout_binding": {"id": "b"}},
    }
    manifest = layout._locate_mineru(None, attempt, b"pdf")
    assert manifest is not None
    assert len(manifest["questions"]) == 2
    assert len(chat_calls) == 2
    # 第 2 次调用是紧凑块级修补，不含整卷图片与无关题块 p1b0。
    assert isinstance(chat_calls[1]["content"], str)
    assert "p1b5" in chat_calls[1]["content"]
    assert "p1b0" not in chat_calls[1]["content"]


def test_ai_review_concurrency_runs_in_parallel_and_aborts_on_superseded(monkeypatch):
    monkeypatch.setenv("AI_REVIEW_MAX_CONCURRENCY", "4")
    assert ai_review._ai_review_max_concurrency() == 4
    monkeypatch.setenv("AI_REVIEW_MAX_CONCURRENCY", "99")
    assert ai_review._ai_review_max_concurrency() == 16

    class DummyDb:
        def rollback(self):
            pass

    main_thread = threading.current_thread()
    active = 0
    peak = 0
    lock = threading.Lock()
    cids = tuple(uuid.uuid4() for _ in range(4))
    run = ai_review._Run(
        job_id=uuid.uuid4(), token="tok", owner="own", executor="exe",
        config_fingerprint="cfg", source_fingerprint="src",
        binding={"request_parameters": {"max_attempts": 2, "retry_delay_seconds": 0}},
        candidate_ids=cids,
    )

    def claim_on_main(db, r, cid):
        assert threading.current_thread() is main_thread
        return SimpleNamespace(candidate_id=cid, blockers=[])

    def prepare_on_main(db, r, claim, *, injected):
        assert threading.current_thread() is main_thread
        return {"bundle": {"problems": []}, "messages": []}, SimpleNamespace()

    def reserve_on_main(db, r, claim):
        assert threading.current_thread() is main_thread
        return 1, uuid.uuid4()

    def save_on_main(db, r, claim, req, decision, attempts):
        assert threading.current_thread() is main_thread

    def note_on_main(db, r, claim, attempt, *, retry):
        assert threading.current_thread() is main_thread

    def slow_network(r, model, req, logical_id):
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        time.sleep(0.08)
        with lock:
            active -= 1
        return "{}"

    monkeypatch.setattr(ai_review, "_claim_candidate", claim_on_main)
    monkeypatch.setattr(ai_review, "_prepare", prepare_on_main)
    monkeypatch.setattr(ai_review, "_reserve", reserve_on_main)
    monkeypatch.setattr(ai_review, "_note_attempt", note_on_main)
    monkeypatch.setattr(ai_review, "_save", save_on_main)
    monkeypatch.setattr(ai_review, "evaluate_response", lambda raw, req, blockers: SimpleNamespace(status="passed"))
    monkeypatch.setattr(ai_review, "_network_review", slow_network)
    ai_review._run_candidates_concurrently(DummyDb(), run, concurrency=4)
    assert peak >= 2

    # 任一主线程步骤遇到 Superseded 立即传播，并阻止后续排队候选题继续领取。
    claimed = []

    def fail_on_second(db, r, cid):
        claimed.append(cid)
        if cid == cids[1]:
            raise ImportStageSuperseded("STALE", "cancelled", retryable=False)
        return SimpleNamespace(candidate_id=cid, blockers=[])

    monkeypatch.setattr(ai_review, "_claim_candidate", fail_on_second)
    with pytest.raises(ImportStageSuperseded):
        ai_review._run_candidates_concurrently(DummyDb(), run, concurrency=2)
    assert len(claimed) == 2
