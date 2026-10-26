"""逐题识别的等待预算与缓存、租约边界。"""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.services.zjw import question_llm as pipeline


@pytest.mark.asyncio
@pytest.mark.parametrize("configured, expected", [(120, 600), (600, 600), (900, 900)])
async def test_vision_passes_extended_budget_to_gateway(monkeypatch, configured, expected):
    """校验精识别按扩展预算调用网关，且不改写模型配置。"""
    model = SimpleNamespace(
        api_url="https://model.example", api_key="test-key", model_name="test-model",
        api_path="/chat/completions", timeout_seconds=configured,
        max_output_tokens=4096, api_style="chat_completions", custom_headers={},
    )
    job = SimpleNamespace(stage_inputs={"extract_binding": {}}, cancel_requested=False, status="running")
    db = SimpleNamespace(get=lambda *_args, **_kwargs: job)
    gateway = SimpleNamespace(chat=AsyncMock(return_value={"choices": [{"finish_reason": "stop", "message": {"content": '{"ok": true}'}}]}))
    monkeypatch.setattr(pipeline, "load_frozen_model", lambda *_args, **_kwargs: model)
    monkeypatch.setattr(pipeline, "get_model_http_gateway", lambda: gateway)
    prepared = {"bundle": {"question_key": "q0021", "parts": [], "figure_assets": []}, "images": [], "assets": []}

    assert await pipeline._vision(db, "job", prepared) == {"ok": True}
    assert gateway.chat.await_args.kwargs["timeout_seconds"] == expected
    assert model.timeout_seconds == configured


@pytest.mark.parametrize("configured", [120, 600, 900])
def test_lease_covers_network_retry_and_format_correction(configured):
    """校验租约覆盖网络重试与格式纠正所需时间。"""
    now = datetime(2026, 10, 3, tzinfo=timezone.utc)
    inputs = {"extract_binding": {"request_parameters": {"timeout_seconds": configured}}}
    expires = datetime.fromisoformat(pipeline._expiry(now, inputs=inputs))
    assert (expires - now).total_seconds() >= 4 * max(600, configured) + 60


def test_execution_budget_does_not_invalidate_successful_cache(monkeypatch):
    """校验执行预算变化不会让已成功的缓存失效。"""
    inputs = {"extract_binding": {"request_parameters": {"timeout_seconds": 120}}}
    fingerprint = pipeline._input_fingerprint({"bundle_hash": "same"}, "hash", inputs)
    monkeypatch.setattr(pipeline, "_VISION_TIMEOUT_SECONDS", 900)
    assert pipeline._input_fingerprint({"bundle_hash": "same"}, "hash", inputs) == fingerprint
    assert inputs["extract_binding"]["request_parameters"]["timeout_seconds"] == 120
