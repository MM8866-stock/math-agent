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

    # 流错误和断流按外部传输失败退避重试。
    assert ai_review._call_failure(ValueError("sse_stream_error")).code == "ai_review_call_failed"
    assert ai_review._call_failure(ValueError("incomplete_sse_stream")).code == "ai_review_call_failed"


@pytest.mark.parametrize("envelope,expected", [
    ({"error": {"message": "private provider error"}}, "ai_review_call_failed"),
    ({"status": "failed"}, "ai_review_call_failed"),
    ({"choices": [{"finish_reason": "failed"}]}, "ai_review_call_failed"),
    ({"choices": [{"finish_reason": "length"}]}, "ai_review_invalid_response"),
])
def test_review_gateway_distinguishes_provider_failure_and_model_truncation(monkeypatch, envelope, expected):
    async def chat(**_kwargs):
        return envelope

    monkeypatch.setattr(ai_review, "get_model_http_gateway", lambda: SimpleNamespace(chat=chat))
    run = SimpleNamespace(job_id=uuid.uuid4(), binding={"request_parameters": {"timeout_seconds": 5}})
    model = SimpleNamespace(api_url="https://example.invalid", api_key="key", model_name="review", temperature=0,
                            top_p=1, max_output_tokens=1000, api_path="/chat/completions", api_style="chat_completions",
                            custom_headers={}, default_thinking_level=None, provider_id=uuid.uuid4(),
                            binding_id=uuid.uuid4(), revision_id=uuid.uuid4())
    with pytest.raises(ai_review.ReviewFailure) as exc:
        ai_review._network_review(run, model, {"messages": []}, uuid.uuid4())
    assert exc.value.code == expected
    assert "private provider error" not in exc.value.message


def test_review_gateway_folds_system_instructions_into_user_message_without_mutating_request(monkeypatch):
    """验证 AI 审核出站时把 system 规范折叠进首条 user 消息且不篡改原 request。"""
    seen_messages = []

    async def chat(**kwargs):
        seen_messages.append(kwargs["messages"])
        return {"choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}

    monkeypatch.setattr(ai_review, "get_model_http_gateway", lambda: SimpleNamespace(chat=chat))
    run = SimpleNamespace(job_id=uuid.uuid4(), binding={"request_parameters": {"timeout_seconds": 5}})
    model = SimpleNamespace(api_url="https://example.invalid", api_key="key", model_name="review", temperature=0,
                            top_p=1, max_output_tokens=1000, api_path="/chat/completions", api_style="chat_completions",
                            custom_headers={}, default_thinking_level=None, provider_id=uuid.uuid4(),
                            binding_id=uuid.uuid4(), revision_id=uuid.uuid4())
    request = {
        "messages": [
            {"role": "system", "content": "STRICT SCHEMA RULES"},
            {"role": "user", "content": [{"type": "text", "text": "QUESTION JSON"}]},
        ]
    }
    ai_review._network_review(run, model, request, uuid.uuid4())
    assert len(seen_messages) == 1
    sent = seen_messages[0]
    assert len(sent) == 1 and sent[0]["role"] == "user"
    assert sent[0]["content"] == [
        {"type": "text", "text": "STRICT SCHEMA RULES"},
        {"type": "text", "text": "QUESTION JSON"},
    ]
    assert request["messages"][0]["role"] == "system"
    assert len(request["messages"][1]["content"]) == 1


def test_p2_gemini_explicit_off_sets_thinking_budget_zero():
    """P2: Gemini Flash 保留已保存的默认 off；Gemini Pro 跳过默认 off、显式 off 抛不可重试 BusinessError。"""
    from app.utils.errors import BusinessError

    # 1. Gemini 2.5 Pro 自动填充的默认 off（非显式覆盖）不注入 thinkingBudget=0。
    pro_default: dict[str, object] = {"contents": [], "generationConfig": {"temperature": 0.0}}
    _apply_thinking_level(
        pro_default, "google_generative_ai", "off",
        supports_reasoning=True, explicit_override=False, model="gemini-2.5-pro",
    )
    assert "thinkingConfig" not in pro_default["generationConfig"]

    # 2. Gemini 2.5 Flash 已保存的默认 off（supports_reasoning=True, 跟随默认）保留 thinkingBudget=0。
    flash_default: dict[str, object] = {"contents": [], "generationConfig": {"temperature": 0.0}}
    _apply_thinking_level(
        flash_default, "google_generative_ai", "off",
        supports_reasoning=True, explicit_override=False, model="gemini-2.5-flash",
    )
    assert flash_default["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}

    # 3. 用户显式覆盖 off + Gemini 2.5 Flash -> 下发 thinkingBudget=0。
    flash_explicit: dict[str, object] = {"contents": [], "generationConfig": {"temperature": 0.0}}
    _apply_thinking_level(
        flash_explicit, "google_generative_ai", "off", explicit_override=True, model="gemini-2.5-flash",
    )
    assert flash_explicit["generationConfig"]["thinkingConfig"] == {"thinkingBudget": 0}

    # 4. 用户显式覆盖 off + Gemini 2.5 Pro -> 显式抛不可重试 BusinessError。
    pro_explicit: dict[str, object] = {"contents": [], "generationConfig": {"temperature": 0.0}}
    with pytest.raises(BusinessError):
        _apply_thinking_level(
            pro_explicit, "google_generative_ai", "off", explicit_override=True, model="gemini-2.5-pro",
        )


def test_p2_dashscope_regional_maas_endpoint_enables_streaming():
    """P2: 阿里云 Model Studio 官方区域端点（如新加坡 maas.aliyuncs.com）保留流式，但不顺带注入 enable_thinking=False。"""
    from app.services.settings.model_providers import _should_stream_chat

    sg_target = SimpleNamespace(hostname="dashscope.ap-southeast-1.maas.aliyuncs.com")
    assert _should_stream_chat("chat_completions", sg_target, supports_reasoning=True) is True
    assert _should_stream_chat("chat_completions", SimpleNamespace(hostname="api.unknown.example"), supports_reasoning=False) is False
    sg_payload: dict[str, object] = {"model": "qwen3.7-plus"}
    _apply_thinking_level(
        sg_payload, "chat_completions", "off",
        hostname="dashscope.ap-southeast-1.maas.aliyuncs.com", supports_reasoning=False,
    )
    assert "enable_thinking" not in sg_payload


def test_p2_malformed_excluded_entry_falls_back_to_full_correction_without_type_error():
    """P2: excluded 结构畸形（如 block_ids=42）时返回 None 回退整卷纠错，不抛 TypeError。"""
    leaves = [
        {"id": f"b{i}", "page_no": 1, "kind": "text", "rect": [0, i * 10, 100, i * 10 + 9], "text": f"t{i}"}
        for i in range(1, 8)
    ]
    payload = {
        "schema_version": LABEL_SCHEMA_VERSION_V6,
        "questions": [
            {"blocks": {"question_start": ["b1"], "question_body": ["b2", "b3"]}, "graphic_bindings": [], "text_bindings": []}
        ],
        "shared_materials": [],
        "excluded": [{"block_ids": 42}],
    }
    diagnostic = {"issues": [{"code": "TEXT_BINDING_MISSING", "count": 1, "block_ids": ["b2"]}]}
    assert layout._build_targeted_patch_plan(payload, leaves, diagnostic) is None


def test_p1_ai_review_retry_queue_caps_prepared_requests_and_rolls_back_before_wait(monkeypatch):
    """P1+P2: 等待重试的已准备请求与在途请求合计不超过并发上限；异常退出时先 rollback 再等线程。"""
    import threading
    from app.services.imports.stages.prepare_pdf import ImportStageSuperseded

    active_prepared = 0
    peak_prepared = 0
    cids = tuple(uuid.uuid4() for _ in range(10))
    run = ai_review._Run(
        job_id=uuid.uuid4(), token="tok", owner="own", executor="exe",
        config_fingerprint="cfg", source_fingerprint="src",
        binding={"request_parameters": {"max_attempts": 2, "retry_delay_seconds": 0.05}},
        candidate_ids=cids,
    )

    class DummyDb:
        def __init__(self):
            self.events: list[str] = []

        def rollback(self):
            self.events.append("rollback")

    monkeypatch.setattr(ai_review, "_claim_candidate", lambda db, r, cid: SimpleNamespace(candidate_id=cid, blockers=()))
    monkeypatch.setattr(ai_review, "_reserve", lambda db, r, claim: (1, uuid.uuid4()))
    monkeypatch.setattr(ai_review, "_note_attempt", lambda db, r, claim, attempt, *, retry: None)
    monkeypatch.setattr(ai_review, "evaluate_response", lambda raw, req, *, blockers: SimpleNamespace(status="passed"))

    def fake_prepare(db, r, claim, *, injected):
        nonlocal active_prepared, peak_prepared
        active_prepared += 1
        peak_prepared = max(peak_prepared, active_prepared)
        return {"candidate_id": str(claim.candidate_id), "bundle": {"problems": []}, "messages": []}, SimpleNamespace()

    def fake_save(db, r, claim, request, decision, attempts, *, post_repair_verification=None):
        nonlocal active_prepared
        active_prepared -= 1

    monkeypatch.setattr(ai_review, "_prepare", fake_prepare)
    monkeypatch.setattr(ai_review, "_save", fake_save)

    seen_calls: dict[str, int] = {}

    def flaky_network(r, model, request, logical_id):
        cid = request["candidate_id"]
        seen_calls[cid] = seen_calls.get(cid, 0) + 1
        if seen_calls[cid] == 1:
            raise TimeoutError("fast transient error")
        return {"ok": True}

    monkeypatch.setattr(ai_review, "_network_review", flaky_network)
    ai_review._run_candidates_concurrently(DummyDb(), run, concurrency=3)
    assert peak_prepared <= 3

    # 验证异常退出时先 rollback 再等待慢线程结束（由 rollback 释放慢线程，确定性同步无时间竞态）。
    slow_started = threading.Event()
    slow_release = threading.Event()

    class SyncDb(DummyDb):
        def rollback(self):
            super().rollback()
            slow_release.set()

    db = SyncDb()
    cids2 = tuple(uuid.uuid4() for _ in range(2))
    run2 = ai_review._Run(
        job_id=uuid.uuid4(), token="tok", owner="own", executor="exe",
        config_fingerprint="cfg", source_fingerprint="src",
        binding={"request_parameters": {"max_attempts": 2, "retry_delay_seconds": 0}},
        candidate_ids=cids2,
    )

    def net_slow_and_fast(r, model, request, logical_id):
        if request["candidate_id"] == str(cids2[0]):
            slow_started.set()
            assert slow_release.wait(timeout=2.0)
            db.events.append("slow_done")
            return {"ok": True}
        assert slow_started.wait(timeout=2.0)
        return {"ok": True}

    def note_raises(db_arg, r, claim, attempt, *, retry):
        if claim.candidate_id == cids2[1]:
            raise ImportStageSuperseded("STALE", "cancelled", retryable=False)

    monkeypatch.setattr(ai_review, "_network_review", net_slow_and_fast)
    monkeypatch.setattr(ai_review, "_note_attempt", note_raises)
    with pytest.raises(ImportStageSuperseded):
        ai_review._run_candidates_concurrently(db, run2, concurrency=2)
    assert "rollback" in db.events and "slow_done" in db.events
    assert db.events.index("rollback") < db.events.index("slow_done")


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
    assert _require_mineru_region(require_token=False) is None
    with pytest.raises(BusinessError):
        _require_mineru_region(require_token=True)


def test_duplicate_mineru_dispatch_raises_superseded_and_does_not_fail_running_job(monkeypatch):
    """重复派发命中 MINERU_IN_PROGRESS 必须作为 ImportStageSuperseded 退出，不得把运行中的任务误杀为 IMPORT_STAGE_UNEXPECTED。"""
    from app.models import ImportJobStage, ImportJobStatus
    from app.services.imports.layout_config import mineru_layout_config
    from app.services.imports.stages.prepare_pdf import ImportStageError, ImportStageSuperseded
    from app.tasks.import_pipeline import dispatcher

    job_id = uuid.uuid4()
    job = SimpleNamespace(
        id=job_id,
        paper_id=uuid.uuid4(),
        status=ImportJobStatus.running,
        current_stage=ImportJobStage.mineru,
        cancel_requested=False,
        error_code=None,
        error_detail=None,
        trace_id="0" * 32,
        stage_inputs={
            "pipeline_version": "mineru-region-v1",
            "recognition_mode": "rule_assembly",
            "layout_config": mineru_layout_config(),
        },
        stage_states={"mineru": {"status": "running", "attempt_token": "live-token"}},
        stage_outputs={},
    )

    class FakeDb:
        def get(self, model, ident, **kwargs):
            return job if ident == job_id else None

        def commit(self):
            pass

        def rollback(self):
            pass

        def add(self, obj):
            pass

    def raise_in_progress(_db, _job_id, _stage):
        exc = ImportStageSuperseded("MINERU_IN_PROGRESS", "MinerU 阶段仍在处理中", retryable=False)
        assert isinstance(exc, ImportStageError)
        raise exc

    monkeypatch.setattr(dispatcher, "_run_stage", raise_in_progress)
    monkeypatch.setattr(dispatcher, "restore_import_trace", lambda _db, _job: "0" * 32)
    assert dispatcher.run_import_job(FakeDb(), job_id) is False
    assert job.status is ImportJobStatus.running
    assert job.error_code is None
    assert job.stage_states["mineru"]["status"] == "running"


def test_load_frozen_model_follows_active_binding_for_hot_swap(monkeypatch):
    """验证 load_frozen_model 按用途实时读取当前启用的模型与最新版本，并兼容降级 thinking_level。"""
    from app.models import ModelBindingStatus, ModelProvider
    from app.services.imports import recognition
    from app.utils.errors import BusinessError, ErrorCode

    old_binding_id = uuid.uuid4()
    active_binding_id = uuid.uuid4()
    provider_id = uuid.uuid4()
    revision_id = uuid.uuid4()
    active_binding = SimpleNamespace(
        id=active_binding_id,
        purpose="question_extract_vision",
        status=ModelBindingStatus.active,
        is_enabled=True,
        config_version=9,
        provider_id=provider_id,
        model_name="hot-swapped-vision-v2",
        parameters={"api_path": "/chat/completions"},
    )
    provider = SimpleNamespace(id=provider_id, version=3, is_enabled=True)
    revision = SimpleNamespace(
        id=revision_id,
        provider_id=provider_id,
        provider_version=3,
        revoked_at=None,
        api_key_ciphertext=b"cipher",
        api_base_url="https://hot.example/v1",
        api_style="chat_completions",
        headers_ciphertext=None,
        model_configs=[{
            "id": "hot-swapped-vision-v2",
            "supports_images": True,
            "supports_reasoning": True,
            "thinking_levels": ["minimal", "medium"],
            "max_output_tokens": 8192,
            "context_window": 128000,
        }],
    )
    policy = SimpleNamespace(
        parameters={"thinking_level": "xhigh", "temperature": 0.0, "max_attempts": 1}
    )

    class FakeDb:
        def scalar(self, stmt):
            sql = str(stmt)
            if "model_bindings" in sql:
                return active_binding
            if "model_provider_revisions" in sql:
                return revision
            return None

        def get(self, model, ident):
            if model is ModelProvider and ident == provider_id:
                return provider
            return None

    monkeypatch.setattr(recognition, "_decrypt_text", lambda _c: "plain-key")
    monkeypatch.setattr(recognition, "_decrypt_headers", lambda _h: {})
    monkeypatch.setattr(recognition, "current_policy_sync", lambda *_a, **_kw: policy)
    monkeypatch.setattr(
        recognition,
        "runtime_capabilities_sync",
        lambda *_a, **_kw: {
            "supports_images": True,
            "supports_reasoning": True,
            "thinking_levels": ["minimal", "medium"],
            "max_output_tokens": 8192,
            "context_window": 128000,
            "supports_temperature": True,
            "default_thinking_level": None,
        },
    )

    old_snapshot = {
        "binding_id": str(old_binding_id),
        "config_version": 1,
        "purpose": "question_extract_vision",
        "requested_purpose": "question_extract_vision",
        "provider_version": 1,
        "process_policy_version": 1,
        "request_parameters": {},
    }
    loaded = recognition.load_frozen_model(FakeDb(), old_snapshot, purpose="question_extract_vision", images=True)
    assert loaded.binding_id == active_binding_id
    assert loaded.config_version == 9
    assert loaded.model_name == "hot-swapped-vision-v2"
    assert loaded.api_url == "https://hot.example/v1"
    assert loaded.api_key == "plain-key"
    assert loaded.revision_id == revision_id
    assert loaded.thinking_level is None

    # 停用用途时仍按 MODEL_NOT_CONFIGURED 拦截
    active_binding.is_enabled = False
    with pytest.raises(BusinessError) as disabled_exc:
        recognition.load_frozen_model(FakeDb(), old_snapshot, purpose="question_extract_vision", images=True)
    assert disabled_exc.value.code == ErrorCode.MODEL_NOT_CONFIGURED

    # 凭证吊销时仍按 MODEL_NOT_CONFIGURED 拦截
    active_binding.is_enabled = True
    revision.revoked_at = "2026-12-15T16:00:00+00:00"
    with pytest.raises(BusinessError) as revoked_exc:
        recognition.load_frozen_model(FakeDb(), old_snapshot, purpose="question_extract_vision", images=True)
    assert revoked_exc.value.code == ErrorCode.MODEL_NOT_CONFIGURED
